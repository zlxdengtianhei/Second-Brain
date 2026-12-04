"""Batch cross-domain home re-evaluation with evidence cooldown (`rehome` / `sb rehome`).

Separated from ingest so home-domain migration is audited per domain pair with
strict anti-oscillation guards backed by ``_data/secondbrain/placement_log.jsonl``:
- **Evidence cooldown:** once a card has moved across domains, a subsequent cross-domain
  move is allowed only if ``new_evidence`` cites at least one source SHA not present in
  the card's prior cross-domain placement log entries;
- **30-day lock:** a card moved across domains >= 2 times within 30 days is automatically
  locked and escalated for human review instead of moving automatically.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Sequence

from . import bridges
from . import levels
from . import placement
from . import pointers as pointer_store
from .vault import Snapshot, pillars_of, read_snapshot

COOLDOWN_WINDOW_DAYS = 30
LOCK_MOVE_COUNT = 2


def _parse_iso(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def scan_domain_pair(
    snapshot: Snapshot,
    domain_a: str,
    domain_b: str,
    *,
    pointer_rows: Sequence[dict] | None = None,
) -> dict:
    """Scan cross-domain pointers and bilingual candidate pairs between ``domain_a`` and ``domain_b``."""
    pair = {domain_a, domain_b}
    if pointer_rows is None and getattr(snapshot, 'root', None) is not None:
        pointer_rows = pointer_store.load(snapshot.root)
    cross_ptrs = []
    for row in pointer_rows or ():
        if row.get('kind') != pointer_store.POINTER:
            continue
        cid = row.get('into')
        card = snapshot.cards.get(cid)
        if card is None:
            continue
        if {card.domain, row.get('domain')} == pair:
            cross_ptrs.append({
                'card_id': cid,
                'title': card.title,
                'home_domain': card.domain,
                'home_pillar': card.fm.get('pillar'),
                'pointer_domain': row.get('domain'),
                'pointer_pillar': row.get('pillar'),
            })
    bilingual_candidates = [
        c for c in bridges.candidate_pairs(snapshot.cards)
        if set(c.get('domains') or ()) == pair
    ]
    return {
        'status': 'scanned',
        'domains': sorted(pair),
        'pointers': cross_ptrs,
        'bilingual_candidates': bilingual_candidates,
    }


def check_cooldown(
    root: Path | str,
    card_id: str,
    new_evidence: Sequence[str],
    *,
    now: datetime | None = None,
    log_entries: Sequence[Mapping] | None = None,
) -> tuple[bool, str]:
    """Check whether ``card_id`` is eligible for another cross-domain home move.

    Returns ``(allowed, reason)``:
    - ``(False, 'locked_human_review: ...')`` if moved across domains >= 2 times in the past 30 days;
    - ``(False, 'cooldown_no_new_evidence: ...')`` if previously moved and ``new_evidence`` adds no new source SHA;
    - ``(True, 'ok')`` otherwise.
    """
    entries = list(log_entries) if log_entries is not None else placement.load_log(Path(root))
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = ref_now - timedelta(days=COOLDOWN_WINDOW_DAYS)

    prior_cross_moves: list[dict] = []
    seen_evidence: set[str] = set()
    recent_count = 0

    for entry in entries:
        moves = entry.get('moves') or ()
        matched = [
            m for m in moves
            if isinstance(m, Mapping)
            and m.get('card_id') == card_id
            and m.get('from_domain') != m.get('to_domain')
        ]
        if not matched:
            continue
        prior_cross_moves.append(dict(entry))
        for ev in entry.get('evidence') or ():
            if isinstance(ev, str) and ev.strip():
                seen_evidence.add(ev.strip())
        ts = _parse_iso(entry.get('at'))
        if ts is not None and ts >= cutoff:
            recent_count += len(matched)

    if recent_count >= LOCK_MOVE_COUNT:
        return (
            False,
            f'locked_human_review: card {card_id!r} moved across domains {recent_count} times within '
            f'{COOLDOWN_WINDOW_DAYS} days (threshold={LOCK_MOVE_COUNT})',
        )

    cleaned_new = {str(e).strip() for e in (new_evidence or ()) if isinstance(e, str) and e.strip()}
    if prior_cross_moves:
        fresh = cleaned_new - seen_evidence
        if not fresh:
            return (
                False,
                f'cooldown_no_new_evidence: card {card_id!r} was relocated previously; rehome requires '
                f'at least one new source SHA not in prior placement_log evidence',
            )

    return True, 'ok'


def apply_rehome(
    root: Path | str,
    decisions_list: Sequence[Mapping],
    *,
    job_id: str | None = None,
    apply: bool = False,
    snapshot: Snapshot | None = None,
    now: datetime | None = None,
) -> dict:
    """Apply a batch of cross-domain home decisions subject to evidence cooldown and 30-day lock.

    Each decision dict has: ``card_id``, ``to_domain``, ``to_pillar``, optional ``to_topic``,
    ``evidence`` (list of source SHAs), and ``reason``.
    Approved moves execute atomically through :func:`secondbrain.placement.apply`, leaving a
    reverse pointer in each card's previous domain pillar so domain self-containment never breaks.
    """
    root = Path(root)
    snap = snapshot or read_snapshot(root)
    effective_job_id = job_id or f'rehome-{uuid.uuid4().hex[:12]}'
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_iso = now_dt.isoformat(timespec='seconds')
    log_entries = placement.load_log(root)

    moves: list[placement.Move] = []
    add_pointers: list[dict] = []
    all_evidence: list[str] = []
    reasons: list[str] = []
    approved: list[dict] = []
    blocked: list[dict] = []
    locked_for_human: list[dict] = []

    for item in decisions_list or ():
        cid = str(item.get('card_id') or '')
        to_dom = str(item.get('to_domain') or '')
        to_pil = str(item.get('to_pillar') or '')
        to_top = item.get('to_topic')
        ev = [str(e).strip() for e in (item.get('evidence') or ()) if isinstance(e, str) and e.strip()]
        why = str(item.get('reason') or '')

        if cid not in snap.cards:
            blocked.append({'card_id': cid, 'reason': f'card not found: {cid!r}'})
            continue
        card = snap.cards[cid]
        if card.domain == to_dom:
            blocked.append({'card_id': cid, 'reason': f'card already homed in {to_dom!r}'})
            continue
        if to_pil not in pillars_of(snap, to_dom):
            blocked.append({'card_id': cid, 'reason': f'target pillar {to_pil!r} not in domain {to_dom!r}'})
            continue

        ok, gate_reason = check_cooldown(root, cid, ev, now=now_dt, log_entries=log_entries)
        if not ok:
            record = {'card_id': cid, 'from_domain': card.domain, 'to_domain': to_dom, 'reason': gate_reason}
            if gate_reason.startswith('locked_human_review'):
                locked_for_human.append(record)
            else:
                blocked.append(record)
            continue

        moves.append(placement.Move(card_id=cid, to_domain=to_dom, to_pillar=to_pil, to_topic=to_top))
        old_pil = card.fm.get('pillar')
        if old_pil:
            add_pointers.append(pointer_store.make_row(
                card.domain, old_pil, cid, at=now_iso, job_id=effective_job_id,
                topic=levels.stored_topic(old_pil, card.fm.get('topic')),
            ))
        all_evidence.extend(ev)
        if why:
            reasons.append(f'{cid}: {why}')
        approved.append({
            'card_id': cid, 'from_domain': card.domain, 'from_pillar': old_pil,
            'to_domain': to_dom, 'to_pillar': to_pil, 'evidence': ev,
        })

    if not moves:
        return {
            'status': 'unchanged',
            'job_id': effective_job_id,
            'approved': approved,
            'blocked': blocked,
            'locked_for_human': locked_for_human,
            'changed_files': 0,
            'paths': (),
        }

    pplan = placement.PlacementPlan(
        moves=tuple(moves),
        add_pointers=tuple(add_pointers),
        reason='; '.join(reasons) or f'rehome {len(moves)} card(s)',
        evidence=tuple(dict.fromkeys(all_evidence)),
        rebuild_entries=True,
        rebuild_all_mocs=False,
    )
    pres = placement.apply(
        root, pplan, job_id=effective_job_id, check_invariants=True,
        dry_run=not apply, snapshot=snap, record_log=True,
    )
    return {
        'status': pres.status,
        'job_id': pres.job_id,
        'approved': approved,
        'blocked': blocked,
        'locked_for_human': locked_for_human,
        'changed_files': pres.changed_files,
        'paths': pres.paths,
        'rollback': pres.rollback,
    }
