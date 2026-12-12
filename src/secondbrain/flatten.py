"""`sb flatten`: move a map to three levels (domain, pillar, card), its topics kept as the pillars' sections.

Each pillar of the map loses its topics: its cards then stand directly under it (:mod:`secondbrain.levels`), and
each topic becomes a section of the pillar, listed by card id in the taxonomy file (in the taxonomy's topic order;
a card filed under a topic the taxonomy does not list, such as a number YAML read from ``topic: 1.10``, gets a
section of that name after them). The pillar page keeps its headings; only where they are stored changes: the
taxonomy, not the card. The command changes only what that takes, in one recoverable transaction: the ``topics``
lists and ``sections`` of the taxonomy file, the ``topic`` line of each classified card of the map (every other byte
of the card stays), the ``topic`` of their registry notes, and the generated map pages (rebuilt; a pillar page the
new map no longer has is removed). It makes no judgement of meaning, so it asks no model: the topics a card was
filed under are kept in the result (``topics_before``), and `sb recover --rollback <job>` puts every byte back.
Without ``apply`` it only plans.

Cards without a valid pillar keep their frontmatter; they stay on the map's unclassified page, as before.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import replace
from pathlib import Path

from . import layout as layouts
from . import levels
from .classification import projection_changes, snapshot_checks, writable_snapshot
from .curation import _serialise_taxonomy
from .moc import BC_FRONTMATTER, _safe_segment, build_mocs
from .store import Change, apply_changes, digest, read_bytes
from .vault import DELETE, parse_note, patch_frontmatter, read_snapshot, with_topic

#: A generated pillar page's file name (``NN<stem>--NN.md``, :func:`secondbrain.moc._pillar_filename`).
_PAGE_RE = re.compile(r'^\d{2}.*--\d{2}\.md$')


def generated_page(lay, rel: str, raw: bytes | None) -> bool:
    """True for a map page the program wrote: a pillar page by name, under a map folder, with the generated head."""
    if raw is None or not lay.is_moc_page(rel):
        return False
    rest = rel[len(lay.mocs) + 1:].split('/')
    return len(rest) == 2 and bool(_PAGE_RE.match(rest[1])) and raw.startswith(BC_FRONTMATTER.encode('utf-8'))


def stale_pages(root: Path, moc: str, projection) -> list[Change]:
    """Removals of the generated pillar pages in ``moc``'s folder that ``projection`` no longer writes (a pillar the
    rebuilt map no longer has, or has under another number); a page the owner wrote stays."""
    lay = layouts.of(root)
    folder = Path(root, *lay.mocs.split('/'), _safe_segment(moc, 'moc'))
    out = []
    if folder.is_dir():
        for page in sorted(folder.iterdir()):
            prel = page.relative_to(root).as_posix()
            if prel in projection.files or not page.is_file():
                continue
            raw = read_bytes(root, prel)
            if generated_page(lay, prel, raw):
                out.append(Change(prel, digest(raw), None))
    return out


def referrers(root: Path, removed: list[str], written: dict) -> dict:
    """``{removed page: [files that name it]}``: the Markdown files of the vault, as ``written`` (path: bytes) will
    leave them, that still name a page in ``removed`` by its file name; pages without one are left out."""
    from .relocate import _iter_md
    if not removed:
        return {}
    gone = set(removed)
    names = {rel: rel.rsplit('/', 1)[-1][:-3] for rel in removed}
    found = {rel: set() for rel in removed}
    documents = dict(_iter_md(root))
    documents.update({rel: raw for rel, raw in written.items() if rel.endswith('.md')})
    for rel, raw in documents.items():
        if rel in gone:
            continue
        text = raw.decode('utf-8')
        for page, name in names.items():
            if name in text:
                found[page].add(rel)
    return {page: sorted(files) for page, files in found.items() if files}


def _section_name(topic) -> str | None:
    """A stored topic as a section name (YAML may have read ``1.10`` as a number); ``None`` for none."""
    if topic is None or isinstance(topic, bool):
        return None
    text = str(topic).strip()
    return text or None


def _job_id(moc: str, fingerprint: str) -> str:
    return 'flatten-' + digest(json.dumps([moc, fingerprint], ensure_ascii=False).encode('utf-8'))[:16]


def plan(root: Path, domain: str) -> dict:
    """The changes that move ``domain``'s map to three levels, and what they do (staged via :mod:`secondbrain.placement`)."""
    from . import placement, pointers as pointer_store
    root = Path(root)
    snapshot = read_snapshot(root)
    writable_snapshot(snapshot)
    domains = snapshot.catalog.get('domains') or {}
    if domain not in domains:
        raise ValueError(f'unknown domain: {domain}')
    moc = domains[domain]['moc']
    sharing = sorted(d for d, m in domains.items() if m.get('moc') == moc)
    taxonomy = snapshot.taxonomies.get(moc)
    if not isinstance(taxonomy, dict) or not isinstance(taxonomy.get('pillars'), list):
        raise ValueError(f'map {moc!r} has no taxonomy file to flatten')
    flat = copy.deepcopy(taxonomy)
    topics_by_pillar = {}
    for p in flat['pillars']:
        if isinstance(p, dict) and isinstance(p.get('name'), str):
            if not levels.is_flat(p):
                topics_by_pillar[p['name']] = list(p.get('topics') or [])
            p['topics'] = [p['name']]
    pillars = {p['name']: p for p in flat['pillars'] if isinstance(p, dict) and isinstance(p.get('name'), str)}

    topics_before, unclassified = {}, []
    move_objs: list[placement.Move] = []
    # the topic each card (or pointer) was filed under, per four-level pillar: it becomes that pillar's section
    filed: dict[str, dict[str, list]] = {name: {t: [] for t in dict.fromkeys(ts)}
                                         for name, ts in topics_by_pillar.items()}
    for card in sorted((c for c in snapshot.cards.values() if c.domain in sharing), key=lambda c: c.path):
        stored, _ = parse_note(card.raw)
        if stored.get('pillar') not in pillars:
            unclassified.append(card.id)
            continue
        if 'topic' not in stored:
            continue
        topics_before[card.id] = stored.get('topic')
        if stored['pillar'] in filed and _section_name(stored.get('topic')):
            filed[stored['pillar']].setdefault(_section_name(stored['topic']), []).append(card.id)
        move_objs.append(placement.Move(card.id, card.domain, stored['pillar'], stored['pillar']))

    # Also clear stored topic on any cross-domain pointer in this flattened map
    ptr_moves: list[placement.PointerMove] = []
    for row in pointer_store.load(root):
        if row.get('domain') in sharing and row.get('pillar') in pillars and 'topic' in row:
            ptr_moves.append(placement.PointerMove(row['domain'], row['pillar'], row['pillar'], row['into']))
            if row['pillar'] in filed and _section_name(row.get('topic')):
                filed[row['pillar']].setdefault(_section_name(row['topic']), []).append(row['into'])
    for name, by_topic in filed.items():
        kept = [s for s in pillars[name].get('sections') or [] if isinstance(s, dict)]
        taken = {s.get('name') for s in kept}
        pillars[name]['sections'] = kept + [{'name': t, 'cards': ids} for t, ids in by_topic.items() if t not in taken]

    pplan = placement.plan(
        snapshot,
        moves=move_objs,
        pointer_moves=ptr_moves,
        taxonomy_overrides={moc: flat},
        reason=f'flatten {domain}',
        rebuild_entries=False,
        review_page_mode='none',
        rebuild_all_mocs=False,
        affected_domains=tuple(sharing),
        only_placement_lines=True,
    )
    job = _job_id(moc, snapshot.fingerprint)
    staged = placement._stage(root, pplan, snapshot=snapshot, job_id=job, record_log=bool(move_objs or ptr_moves))
    return {'snapshot': snapshot, 'changes': staged.changes, 'moc': moc, 'domains': sharing,
            'job_id': job, 'placement_plan': pplan,
            'report': {'moc': moc, 'domains': sharing, 'pillars': len(pillars),
                       'pillars_flattened': len(topics_by_pillar), 'topics_removed': topics_by_pillar,
                       'sections_written': {n: len(pillars[n]['sections']) for n in filed},
                       'cards_changed': len(topics_before), 'cards_unclassified_kept': unclassified,
                       'pages_written': staged.pages_written, 'pages_removed': staged.pages_removed,
                       'topics_before': topics_before, 'projection_issues': staged.projection.issues}}


def run(root: Path, *, domain: str, apply: bool = False, job_id: str | None = None) -> dict:
    """Plan, or with ``apply`` write, the move of ``domain``'s map to three levels via :mod:`secondbrain.placement`."""
    from . import placement
    p = plan(root, domain)
    report = p['report']
    job = job_id or p['job_id']
    record_log = bool(p['placement_plan'].moves or p['placement_plan'].pointer_moves)
    res = placement.apply(root, p['placement_plan'], job_id=job, dry_run=not apply,
                          snapshot=p['snapshot'], record_log=record_log)
    if res.status == 'planned':
        return {'status': 'planned', 'job_id': job, 'changed_files': res.changed_files,
                'paths': list(res.paths), **report}
    if res.status == 'unchanged':
        return {'status': 'unchanged', 'job_id': job, **report}
    return {'status': 'applied', 'job_id': job, 'changed_files': res.changed_files,
            'rollback': res.rollback, **report}
