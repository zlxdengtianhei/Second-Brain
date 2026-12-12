"""Cross-domain pointers: one canonical card, referenced from other domains' pillars by stable card id.

A pointer row records that a concept whose canonical card stands in one domain also belongs to
``(domain, pillar)`` of another domain:

    {"kind": "pointer", "domain": ..., "pillar": ..., "into": "<card_id>", "at": ..., "job_id": ...}

Optional fields: ``merge_id`` (links the pointer to the merge ledger entry that created it) and ``topic``
(for 4-level vaults). Pointer rows never store file hashes (``into_sha``) or ``bridge`` records: identity
is the immutable ``card_id``, and content changes are tracked via :func:`secondbrain.cards.content_digest`.

The file is append-friendly JSON lines; the last row per key ``(POINTER, domain, pillar, into)`` wins.
"""
from __future__ import annotations

import json

from . import layout as layouts
from .store import Change, digest, read_bytes

#: The sole row kind kept in ``pointers.jsonl``.
POINTER = 'pointer'


def key(row: dict) -> tuple:
    """Identity key of a pointer row: ``(POINTER, domain, pillar, into)``."""
    return (POINTER, row.get('domain'), row.get('pillar'), row.get('into'))


def make_row(domain: str, pillar: str, into: str, *, at: str, job_id: str,
             merge_id: str | None = None, topic: str | None = None) -> dict:
    """Build a canonical pointer row (never carries ``into_sha``)."""
    row = {'kind': POINTER, 'domain': domain, 'pillar': pillar, 'into': into, 'at': at, 'job_id': job_id}
    if merge_id:
        row['merge_id'] = merge_id
    if topic:
        row['topic'] = topic
    return row


def _clean(row: dict) -> dict:
    """Strip retired fields (such as ``into_sha``) while preserving pointer metadata."""
    return {k: v for k, v in row.items() if k != 'into_sha'}


def load(root) -> list[dict]:
    """The pointer rows the vault holds, one per key (the last written), in first-written order."""
    raw = read_bytes(root, layouts.of(root).pointers)
    rows: dict = {}
    if not raw:
        return []
    for line in raw.decode('utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a half-written line: the rows before it stand
        if not isinstance(row, dict) or row.get('kind') != POINTER:
            continue
        rows[key(row)] = _clean(row)
    return list(rows.values())


def merge(rows: list[dict], new: list[dict]) -> list[dict]:
    """``rows`` with ``new`` pointer rows written over their keys (a new key is appended at the end)."""
    out = {key(row): _clean(row) for row in rows if isinstance(row, dict) and row.get('kind') == POINTER}
    for row in new:
        if not isinstance(row, dict) or row.get('kind') != POINTER:
            raise ValueError(f'pointers.jsonl only accepts kind={POINTER!r} rows, got {row!r}')
        out[key(row)] = _clean(row)
    return list(out.values())


def dump(rows: list[dict]) -> bytes:
    """The file's bytes: one JSON line per pointer row, keys sorted so the same rows give the same bytes."""
    cleaned = [_clean(row) for row in rows if isinstance(row, dict) and row.get('kind') == POINTER]
    return ''.join(json.dumps(row, ensure_ascii=False, sort_keys=True) + '\n' for row in cleaned).encode('utf-8')


def change(root, rows: list[dict]) -> Change | None:
    """The write that makes the file hold ``rows``, or None when it already does."""
    rel = layouts.of(root).pointers
    before = read_bytes(root, rel)
    after = dump(rows)
    if before == after:
        return None
    if before is None and after == b'':
        return None
    return Change(rel, None if before is None else digest(before), after)


def pointers(rows: list[dict], *, domain: str | None = None, pillar: str | None = None) -> list[dict]:
    """The pointer rows of one domain (and pillar, when given)."""
    return [row for row in rows if row.get('kind') == POINTER
            and (domain is None or row.get('domain') == domain)
            and (pillar is None or row.get('pillar') == pillar)]


def into(rows: list[dict], card: str) -> list[dict]:
    """Every pointer row that points at ``card``."""
    return [row for row in rows if row.get('kind') == POINTER and row.get('into') == card]


def remove_by_merge_id(rows: list[dict], merge_id: str) -> list[dict]:
    """Return ``rows`` without any pointer created by ``merge_id``."""
    return [row for row in rows if not (row.get('kind') == POINTER and row.get('merge_id') == merge_id)]
