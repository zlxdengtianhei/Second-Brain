"""Batch card digestion maintenance (`card_digest` / `sb digest`).

Separated from ingest so no single model call is overloaded:
- Oversize proposition count (default signal line 12, configurable — never a hard merge cap)
  and active merged cards are scanned per pillar and reviewed in batch;
- Same-level splitting writes new sibling cards with frontmatter ``split_from`` lineage
  (surfaced in :func:`secondbrain.cards.view` and :func:`secondbrain.membership.overlap_notice`
  to prevent merge-split oscillation) and appends an ``op: "split"`` record to
  ``_data/secondbrain/merge_ledger.jsonl`` inside one atomic ``placement.apply`` transaction;
- Suspect merges are reversed directly via :func:`secondbrain.merge.unmerge`.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

from . import cards as cardfmt
from . import config
from . import layout as layouts
from . import levels
from . import merge as merge_mod
from . import placement
from .store import Change, digest, read_bytes
from .vault import Snapshot, parse_note, pillars_of, read_snapshot

#: Default signal threshold (never a hard ingest refusal limit).
PROPOSITION_SIGNAL = 12


def scan(
    snapshot: Snapshot,
    *,
    threshold: int = PROPOSITION_SIGNAL,
    domain: str | None = None,
    pillar: str | None = None,
    ledger_rows: Sequence[Mapping] | None = None,
) -> dict:
    """Scan a vault for cards at or above ``threshold`` propositions or carrying active merges, grouped by pillar."""
    if ledger_rows is None and getattr(snapshot, 'root', None) is not None:
        ledger_rows = merge_mod.active_merges(snapshot.root)
    merges_by_card: dict[str, list[str]] = {}
    for row in ledger_rows or ():
        if row.get('status') != 'active':
            continue
        cid = (row.get('canonical') or {}).get('id')
        mid = row.get('merge_id')
        if isinstance(cid, str) and isinstance(mid, str):
            merges_by_card.setdefault(cid, []).append(mid)

    by_pillar: dict[tuple[str, str], dict] = {}
    for card in sorted(snapshot.cards.values(), key=lambda c: c.id):
        c_dom = card.domain
        c_pil = str(card.fm.get('pillar') or '')
        if domain is not None and c_dom != domain:
            continue
        if pillar is not None and c_pil != pillar:
            continue
        props = cardfmt.propositions_of(card.body) or []
        fcs = cardfmt.flashcards_of(card.body) or []
        mids = merges_by_card.get(card.id, [])
        is_oversize = len(props) >= threshold
        if not is_oversize and not mids:
            continue
        bucket = by_pillar.setdefault(
            (c_dom, c_pil),
            {'domain': c_dom, 'pillar': c_pil, 'oversize_cards': [], 'active_merged_cards': []},
        )
        if is_oversize:
            bucket['oversize_cards'].append({
                'id': card.id,
                'title': card.title,
                'proposition_count': len(props),
                'flashcard_count': len(fcs),
                'split_from': card.fm.get('split_from'),
            })
        if mids:
            bucket['active_merged_cards'].append({
                'id': card.id,
                'title': card.title,
                'merge_ids': mids,
                'proposition_count': len(props),
            })

    pillars = sorted(
        by_pillar.values(),
        key=lambda p: (-(len(p['oversize_cards']) + len(p['active_merged_cards'])), p['domain'], p['pillar']),
    )
    return {
        'status': 'scanned',
        'threshold': threshold,
        'pillars': pillars,
        'oversize_count': sum(len(p['oversize_cards']) for p in pillars),
        'active_merged_count': sum(len(p['active_merged_cards']) for p in pillars),
    }


def prepare_pillar_batch(
    snapshot: Snapshot,
    domain: str,
    pillar: str,
    *,
    threshold: int = PROPOSITION_SIGNAL,
    ledger_rows: Sequence[Mapping] | None = None,
) -> dict:
    """Build one batch review packet for all oversize or actively-merged cards in ``(domain, pillar)``."""
    summary = scan(snapshot, threshold=threshold, domain=domain, pillar=pillar, ledger_rows=ledger_rows)
    cards_payload = []
    seen: set[str] = set()
    for p in summary['pillars']:
        for row in p['oversize_cards'] + p['active_merged_cards']:
            cid = row['id']
            if cid in seen or cid not in snapshot.cards:
                continue
            seen.add(cid)
            cards_payload.append(cardfmt.view(snapshot.cards[cid], 'full', include_flashcards=False))
    return {
        'domain': domain,
        'pillar': pillar,
        'threshold': threshold,
        'cards': cards_payload,
        'pillars': summary['pillars'],
    }


def apply_split(
    root: Path | str,
    from_card_id: str,
    new_cards: Sequence[Mapping],
    *,
    keep_propositions: Sequence[str] | None = None,
    job_id: str | None = None,
    reason: str = '',
    apply: bool = False,
    snapshot: Snapshot | None = None,
) -> dict:
    """Split sibling cards off ``from_card_id``, stamping ``split_from`` lineage and ``op: "split"`` ledger.

    Each item in ``new_cards`` specifies: ``id`` (optional), ``title``, ``essence``,
    ``propositions``, optional ``flashcards``, ``kind``, ``pillar``, ``relations``.
    Commits atomically via :func:`secondbrain.placement.apply` with I1–I7 verification.
    """
    root = Path(root)
    snap = snapshot or read_snapshot(root)
    lay = snap.layout or layouts.of(root)
    if from_card_id not in snap.cards:
        raise ValueError(f'source card not found: {from_card_id!r}')
    if not new_cards:
        raise ValueError('new_cards must contain at least one split card specification')

    parent = snap.cards[from_card_id]
    lang = (snap.catalog or {}).get('language') if isinstance(snap.catalog, dict) else None
    lang = lang if lang in cardfmt.HEADINGS else config.active().card_language
    effective_job_id = job_id or f'digest-{uuid.uuid4().hex[:12]}'
    today = datetime.now(timezone.utc).date().isoformat()

    extra_changes: list[Change] = []
    created_ids: list[str] = []
    created_paths: list[str] = []
    reg_entries: list[dict] = []
    affected_domains: set[str] = {parent.domain}

    # Optional narrowing of parent card propositions
    if keep_propositions is not None:
        fm_p, body_p = parse_note(parent.raw)
        parent_lang = merge_mod._detect_language(body_p, fallback=lang)
        h = cardfmt.HEADINGS[parent_lang]
        lines = body_p.split('\n')
        bounds = merge_mod._section_bounds(lines, h['propositions'])
        if bounds is not None:
            s_idx, e_idx, _ = bounds
            lines[s_idx + 1:e_idx] = [f'- P{i}. {cardfmt._one_line(p)}' for i, p in enumerate(keep_propositions, 1)]
            new_body_p = '\n'.join(lines)
            head_p = parent.raw[:len(parent.raw) - len(body_p.encode('utf-8'))]
            extra_changes.append(Change(parent.path, parent.sha256, head_p + new_body_p.encode('utf-8')))

    used_ids = set(snap.cards)
    for spec in new_cards:
        title = str(spec.get('title') or '').strip()
        if not title:
            raise ValueError('each split card specification requires a non-empty title')
        cid = str(spec.get('id') or '').strip() or f'kc_{cardfmt.slugify(title) or uuid.uuid4().hex[:8]}'
        if cid in used_ids:
            raise ValueError(f'split card id already exists: {cid!r}')
        used_ids.add(cid)

        dom = str(spec.get('domain') or parent.domain)
        pil = str(spec.get('pillar') or parent.fm.get('pillar') or '')
        dest_pillars = pillars_of(snap, dom)
        if pil not in dest_pillars:
            raise ValueError(f'split card pillar {pil!r} is not in domain {dom!r} taxonomy')
        top = levels.stored_topic(pil, spec.get('topic'))
        rel_path = lay.card_path(dom, f'{title}.md')
        if read_bytes(root, rel_path) is not None or rel_path in created_paths:
            raise ValueError(f'split card path already exists: {rel_path}')

        rels_fm = list(spec.get('relations') or [])
        if not any(isinstance(r, Mapping) and r.get('target') == from_card_id for r in rels_fm):
            rels_fm.append({'type': 'similar_to', 'target': from_card_id, 'note': f'split from {parent.title}'})

        meta = {
            'id': cid,
            'title': title,
            'kind': str(spec.get('kind') or parent.fm.get('kind') or 'concept'),
            'domain': dom,
            'pillar': pil,
            **({'topic': top} if top is not None else {}),
            'tags': ['review', f'flashcards/{dom}'],
            'aliases': list(spec.get('aliases') or []),
            'sources': list(parent.fm.get('sources') or []),
            'relations': rels_fm,
            'split_from': from_card_id,
            'status': str(spec.get('status') or 'confirmed'),
            'created': today,
        }
        fields = {
            'essence': str(spec.get('essence') or title),
            'propositions': [str(p) for p in (spec.get('propositions') or [])],
            'intuition': spec.get('intuition'),
            'confusions': list(spec.get('confusions') or []),
            'flashcards': [{'q': str(fc['q']), 'a': str(fc['a'])} for fc in (spec.get('flashcards') or [])],
        }
        if not fields['propositions']:
            raise ValueError(f'split card {cid!r} must have at least one proposition')
        rel_objs = [
            cardfmt.Relation(
                r['type'], r['target'],
                (snap.cards[r['target']].title if r['target'] in snap.cards else ''),
                r.get('note'), r.get('tier'),
            )
            for r in rels_fm if isinstance(r, Mapping) and r.get('target') in snap.cards
        ]
        raw_new = cardfmt.render_card(meta, fields, rel_objs, language=lang)
        extra_changes.append(Change(rel_path, None, raw_new))
        created_ids.append(cid)
        created_paths.append(rel_path)
        affected_domains.add(dom)
        reg_entries.append({
            'id': cid, 'title': title, 'path': rel_path, 'domain': dom, 'pillar': pil,
            **({'topic': top} if top is not None else {}),
            'kind': meta['kind'], 'status': meta['status'],
        })

    # Update notes_registry.json
    reg_raw = read_bytes(root, lay.registry)
    if reg_raw is not None:
        reg_data = json.loads(reg_raw)
        if isinstance(reg_data, dict) and isinstance(reg_data.get('notes'), list):
            reg_data['notes'] = reg_data['notes'] + reg_entries
            reg_after = (json.dumps(reg_data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            extra_changes.append(Change(lay.registry, digest(reg_raw), reg_after))

    split_record = merge_mod.make_split_record(from_card_id, created_ids, job_id=effective_job_id, reason=reason)
    extra_changes.append(merge_mod.append_ledger_change(root, [split_record]))

    pplan = placement.PlacementPlan(
        reason=reason or f'card_digest split {from_card_id} -> {", ".join(created_ids)}',
        rebuild_entries=True,
        rebuild_all_mocs=False,
        affected_domains=tuple(sorted(affected_domains)),
    )
    pres = placement.apply(
        root, pplan, job_id=effective_job_id, extra_changes=extra_changes,
        check_invariants=True, dry_run=not apply, snapshot=snap, record_log=False,
    )
    return {
        'status': 'applied' if apply else 'planned',
        'job_id': pres.job_id,
        'from_card': from_card_id,
        'to_cards': created_ids,
        'paths': created_paths,
        'split_record': split_record,
        'changed_files': pres.changed_files,
        'rollback': pres.rollback,
    }


def apply_unmerge(
    root: Path | str,
    merge_id: str,
    *,
    apply: bool = False,
    force_keep: bool = False,
    reason: str = '',
) -> dict:
    """Delegate suspect merge reversal directly to :func:`secondbrain.merge.unmerge`."""
    res = merge_mod.unmerge(root, merge_id, apply=apply, force_keep=force_keep, by='sb digest', reason=reason)
    return asdict(res)
