"""Reversible knowledge card merging and cross-time unmerging (`merge`).

Single authoritative executor for merging knowledge into canonical cards and
reversing mistaken merges:

- Append-only ledger at ``_data/secondbrain/merge_ledger.jsonl`` (``schema: "sb.merge/1"``).
  Active merge rows record ``canonical``, ``source``, structured ``origin`` plus its
  T1 rendered snapshot ``origin.render``, forward ``ops`` (``add_prop``, ``replace_prop``,
  ``add_question``, ``add_relation``, ``set_field``), external ``relinks``, and any
  cross-domain ``pointer``. Unmerging appends a ``status: "unmerged"`` tombstone row
  without mutating prior history.
- T1 in-memory roundtrip gate (:func:`verify_roundtrip`, 0 LLM calls): runs the
  inverse operations in memory before committing and verifies (1) restored canonical
  ``cards.content_digest`` == ``canonical.digest_before``, (2) restored origin bytes
  == ``origin.render``, and (3) every external relink restores byte-for-byte. On
  failure, raises :class:`RoundtripFailed` (or writes a ``needs-review`` card when
  ``fallback_needs_review=True`` so zero content is lost).
- Atomic ``home == new_domain`` relocate + merge: when a cross-domain merge selects
  the incoming domain as ``home``, relocating the canonical card, leaving a pointer
  in the old domain's pillar, applying merged content, and appending the ledger all
  commit in **one atomic store transaction** through :func:`secondbrain.placement.apply`.
- T3 evolution-safe :func:`unmerge`: never blindly writes frozen ``origin.render``
  bytes to disk. Re-renders the restored card through :func:`secondbrain.cards.render_card`
  after remapping vanished pillars via :func:`secondbrain.placement.resolve_pillar`
  (falling back to the domain's first surviving pillar + ``status: needs-review`` if
  none can be resolved) and updating external relations/wikilinks to current card
  titles. Preserves propositions/questions added after the merge, checks I1–I7 before
  commit, and appends a ``mode="migrate"`` review event when review logs exist.
"""
from __future__ import annotations

import copy
import json
import re
import unicodedata
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from . import cards as cardfmt
from . import config
from . import layout as layouts
from . import levels
from . import placement
from . import pointers as pointer_store
from .store import Change, digest, read_bytes
from .vault import (
    DELETE,
    Card,
    Snapshot,
    append_list_items,
    parse_note,
    patch_frontmatter,
    pillars_of,
    read_snapshot,
    with_topic,
)

SCHEMA = 'sb.merge/1'
_WIKI_LINK_RE = re.compile(r'\[\[([^\]|#^]+)(\|[^\]]+)?\]\]')


# ---------------------------------------------------------------------------
# Exceptions (with explicit CLI exit codes)
# ---------------------------------------------------------------------------
class MergeError(ValueError):
    """Base error for merge / unmerge operations."""

    exit_code: int = 2


class RoundtripFailed(MergeError):
    """Raised when the T1 in-memory roundtrip verification gate fails."""

    exit_code: int = 2


class MergeNotFoundError(MergeError):
    """Raised when ``merge_id`` does not exist or has already been unmerged."""

    exit_code: int = 2


class UnmergeConflictError(MergeError):
    """Raised when merged lines on the canonical card were modified after merge."""

    exit_code: int = 3

    def __init__(self, message: str, conflicts: Sequence[dict] = ()):
        self.conflicts = list(conflicts)
        super().__init__(message)


class UnmergeDependencyError(MergeError):
    """Raised when a later active merge modified lines introduced by this merge."""

    exit_code: int = 4

    def __init__(self, message: str, dependencies: Sequence[str] = ()):
        self.dependencies = list(dependencies)
        super().__init__(message)


class UnmergeOccupiedError(MergeError):
    """Raised when the restored origin card id or file path is already occupied."""

    exit_code: int = 5


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class MergePlan:
    """In-memory staged merge ready for :func:`verify_roundtrip` and :func:`apply_merge`."""

    merge_id: str
    job_id: str
    canonical_id: str
    canonical_before_bytes: bytes
    canonical_after_bytes: bytes
    canonical_before_path: str
    canonical_after_path: str
    origin_render_bytes: bytes
    ledger_row: dict
    pointer_row: dict | None = None
    relocate_move: placement.Move | None = None
    relink_before_bytes: dict[str, bytes] = field(default_factory=dict)
    relink_after_bytes: dict[str, bytes] = field(default_factory=dict)
    relink_paths: dict[str, str] = field(default_factory=dict)
    fallback_domain: str | None = None
    fallback_pillar: str | None = None
    fallback_topic: str | None = None
    affected_domains: tuple[str, ...] = ()


@dataclass(frozen=True)
class MergeResult:
    """Outcome of :func:`apply_merge`."""

    status: str  # 'planned' | 'applied' | 'fallback_needs_review'
    merge_id: str
    job_id: str
    canonical_id: str
    canonical_path: str
    relocated: bool = False
    pointer_written: dict | None = None
    fallback_card_id: str | None = None
    fallback_card_path: str | None = None
    fallback_reason: str | None = None
    changed_files: int = 0
    paths: tuple[str, ...] = ()
    rollback: str | None = None


@dataclass
class UnmergePlan:
    """Dry-run or ready-to-apply plan for :func:`unmerge`."""

    merge_id: str
    canonical_id: str
    canonical_path: str
    canonical_before_sha: str
    canonical_after_bytes: bytes
    origin_id: str
    origin_domain: str
    origin_pillar: str
    origin_path: str
    origin_render_bytes: bytes
    origin_status: str
    canonical_after_path: str = ''
    canonical_return_move: placement.Move | None = None
    pillar_remapped: dict | None = None
    pillar_fallback: dict | None = None
    relink_updates: dict[str, tuple[str, str, bytes]] = field(default_factory=dict)  # cid -> (path, before_sha, after)
    remove_pointers: tuple[tuple[str, str, str], ...] = ()
    tombstone: dict = field(default_factory=dict)
    conflicts: tuple[dict, ...] = ()
    warnings: tuple[str, ...] = ()
    affected_domains: tuple[str, ...] = ()
    registry_after_bytes: bytes | None = None
    registry_before_sha: str | None = None


@dataclass(frozen=True)
class UnmergeResult:
    """Outcome of :func:`unmerge`."""

    status: str  # 'planned' | 'applied'
    merge_id: str
    job_id: str
    canonical_id: str
    origin_id: str
    origin_domain: str
    origin_pillar: str
    origin_path: str
    origin_status: str
    canonical_returned_to: dict | None = None
    pillar_remapped: dict | None = None
    pillar_fallback: dict | None = None
    conflicts_kept: tuple[dict, ...] = ()
    warnings: tuple[str, ...] = ()
    review_migrated: bool = False
    changed_files: int = 0
    paths: tuple[str, ...] = ()
    rollback: str | None = None


# ---------------------------------------------------------------------------
# Ledger helpers
# ---------------------------------------------------------------------------
def _question_id(text: str) -> str:
    """FNV-1a 32-bit hash matching :func:`secondbrain.review_registry.question_id`."""
    t = unicodedata.normalize('NFKC', str(text)).lower()
    norm = ' '.join(t.split())
    h = 0x811C9DC5
    for b in norm.encode('utf-8'):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f'h:{h:08x}'


def _now_iso(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec='seconds')


def make_merge_id(now: datetime | None = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stamp = dt.strftime('%Y%m%dT%H%M%SZ')
    return f'mrg-{stamp}-{uuid.uuid4().hex[:8]}'


def load_ledger(root: Path | str | None) -> list[dict]:
    """Read every valid ``sb.merge/1`` row from ``_data/secondbrain/merge_ledger.jsonl``."""
    if root is None:
        return []
    raw = read_bytes(Path(root), layouts.of(root).merge_ledger)
    if not raw:
        return []
    out: list[dict] = []
    for line in raw.decode('utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get('schema') == SCHEMA:
            out.append(row)
    return out


def active_merges(root: Path | str | None) -> list[dict]:
    """Return every active merge ledger row not superseded by an ``unmerged`` tombstone."""
    rows = load_ledger(root)
    unmerged: set[str] = set()
    for row in rows:
        if row.get('status') == 'unmerged' and isinstance(row.get('merge_id'), str):
            unmerged.add(row['merge_id'])
    return [
        row for row in rows
        if row.get('status') == 'active'
        and isinstance(row.get('merge_id'), str)
        and row['merge_id'] not in unmerged
    ]


def find_merge(root: Path | str, merge_id: str) -> tuple[dict | None, dict | None]:
    """Return ``(active_row, tombstone_row)`` for ``merge_id``."""
    active_row = None
    tombstone_row = None
    for row in load_ledger(root):
        if row.get('merge_id') != merge_id:
            continue
        if row.get('status') == 'active':
            active_row = row
        elif row.get('status') == 'unmerged':
            tombstone_row = row
    return active_row, tombstone_row


def append_ledger_change(root: Path, rows: Sequence[dict]) -> Change:
    """Build a :class:`Change` appending ``rows`` to ``merge_ledger.jsonl`` without mutating old lines."""
    rel = layouts.of(root).merge_ledger
    before = read_bytes(root, rel)
    extra = ''.join(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str) + '\n' for r in rows).encode('utf-8')
    after = (before or b'') + extra
    return Change(rel, None if before is None else digest(before), after)


def make_split_record(from_card: str, to_cards: Sequence[str], *, job_id: str,
                      reason: str = '', at: str | None = None) -> dict:
    """Build an append-only ``op: "split"`` ledger entry for card digestion splits."""
    return {
        'schema': SCHEMA,
        'op': 'split',
        'status': 'split',
        'split_id': f'spl-{uuid.uuid4().hex[:12]}',
        'at': at or _now_iso(),
        'job_id': job_id,
        'from_card': from_card,
        'to_cards': list(to_cards),
        'reason': reason,
    }


# ---------------------------------------------------------------------------
# Origin snapshot construction & structured parsing
# ---------------------------------------------------------------------------
def _detect_language(body: str, fallback: str = 'en') -> str:
    for lang, h in cardfmt.HEADINGS.items():
        if f'## {h["propositions"]}' in body or f'## {h["essence"]}' in body:
            return lang
    return fallback if fallback in cardfmt.HEADINGS else 'en'


def build_origin_snapshot(
    meta: Mapping,
    fields: Mapping,
    relations: Sequence[cardfmt.Relation | Mapping] = (),
    *,
    language: str = 'en',
    diagram: str | None = None,
    render_bytes: bytes | None = None,
) -> dict:
    """Build the ``origin`` ledger object containing structured fields and T1 rendered bytes."""
    norm_rels: list[dict] = []
    rel_objs: list[cardfmt.Relation] = []
    rel_titles: dict[str, str] = {}
    for r in relations or ():
        if isinstance(r, cardfmt.Relation):
            rel_objs.append(r)
            item = {'type': r.type, 'target': r.target}
            if r.note:
                item['note'] = r.note
            if r.tier:
                item['tier'] = r.tier
            norm_rels.append(item)
            if r.target_title:
                rel_titles[r.target] = r.target_title
        elif isinstance(r, Mapping) and isinstance(r.get('type'), str) and isinstance(r.get('target'), str):
            target_title = str(r.get('target_title') or r.get('title') or '')
            rel_objs.append(cardfmt.Relation(r['type'], r['target'], target_title, r.get('note'), r.get('tier')))
            item = {'type': r['type'], 'target': r['target']}
            if r.get('note'):
                item['note'] = r['note']
            if r.get('tier'):
                item['tier'] = r['tier']
            norm_rels.append(item)
            if target_title:
                rel_titles[r['target']] = target_title

    meta_dict = dict(meta)
    fields_dict = {
        'essence': str(fields.get('essence') or ''),
        'propositions': [str(p) for p in (fields.get('propositions') or ())],
        'intuition': fields.get('intuition'),
        'confusions': [str(c) for c in (fields.get('confusions') or ())],
        'flashcards': [{'q': str(fc['q']), 'a': str(fc['a'])} for fc in (fields.get('flashcards') or ())],
    }
    if render_bytes is None:
        render_bytes = cardfmt.render_card(meta_dict, fields_dict, rel_objs, language=language, diagram=diagram)

    created_val = meta_dict.get('created')
    if hasattr(created_val, 'isoformat'):
        created_val = created_val.isoformat()

    return {
        'id': str(meta_dict.get('id') or ''),
        'title': str(meta_dict.get('title') or ''),
        'domain': str(meta_dict.get('domain') or ''),
        'pillar': meta_dict.get('pillar'),
        'topic': meta_dict.get('topic'),
        'kind': str(meta_dict.get('kind') or 'concept'),
        'status': str(meta_dict.get('status') or 'confirmed'),
        'tags': list(meta_dict.get('tags') or []),
        'aliases': list(meta_dict.get('aliases') or []),
        'sources': copy.deepcopy(list(meta_dict.get('sources') or [])),
        'created': created_val,
        'fields': fields_dict,
        'relations': norm_rels,
        'relation_titles': rel_titles,
        'language': language,
        'diagram': diagram,
        'render': render_bytes.decode('utf-8'),
        'render_sha256': digest(render_bytes),
    }


def origin_from_card_bytes(raw: bytes, *, language: str | None = None,
                           title_of=None) -> dict:
    """Build an ``origin`` ledger object from an existing rendered card's bytes."""
    fm, body = parse_note(raw)
    lang = language or _detect_language(body)
    parts = cardfmt.sections(body)
    h = cardfmt.HEADINGS[lang]
    essence = cardfmt.essence_of(body)
    props = list(cardfmt.propositions_of(body) or [])
    flashcards = list(cardfmt.flashcards_of(body) or [])
    intuition = None
    confusions: list[str] = []
    int_sec = parts.get(h['intuition'])
    if int_sec:
        for line in int_sec.splitlines():
            s = line.strip()
            if s.startswith(f'- {h["intuition_label"]}'):
                intuition = s[len(f'- {h["intuition_label"]}'):].strip()
            elif s.startswith(f'- {h["contrast_label"]}'):
                confusions.append(s[len(f'- {h["contrast_label"]}'):].strip())
    diagram = parts.get(h['diagram'])
    rels = []
    for r in fm.get('relations') or ():
        if isinstance(r, Mapping) and isinstance(r.get('type'), str) and isinstance(r.get('target'), str):
            t_title = title_of(r['target']) if title_of else ''
            rels.append(cardfmt.Relation(r['type'], r['target'], t_title or '', r.get('note'), r.get('tier')))
    fields = {
        'essence': essence,
        'propositions': props,
        'intuition': intuition,
        'confusions': confusions,
        'flashcards': flashcards,
    }
    return build_origin_snapshot(fm, fields, rels, language=lang, diagram=diagram, render_bytes=raw)


# ---------------------------------------------------------------------------
# Card body / frontmatter symmetric forward & inverse ops
# ---------------------------------------------------------------------------
def _section_bounds(lines: list[str], heading: str) -> tuple[int, int, int] | None:
    """Return ``(header_idx, content_end_idx, next_header_idx)`` for ``## <heading>``, or None."""
    target = f'## {heading}'
    start = next((i for i, line in enumerate(lines) if line.rstrip() == target), None)
    if start is None:
        return None
    nxt = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
    end = nxt
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1
    return start, end, nxt


def _apply_card_ops(
    raw: bytes,
    *,
    merge_id: str,
    add_props: Sequence[str] = (),
    replace_props: Mapping[int, str] | Sequence[tuple[int | str, str]] = (),
    add_flashcards: Sequence[Mapping[str, str]] = (),
    add_relations: Sequence[Mapping] = (),
    set_fields: Mapping[str, str] | None = None,
    add_source: Mapping | None = None,
    title_of=None,
    language: str | None = None,
) -> tuple[bytes, list[dict]]:
    """Apply merge operations to canonical card bytes and return ``(new_bytes, ops)``."""
    fm, body = parse_note(raw)
    lang = _detect_language(body, fallback=language or config.active().card_language)
    h = cardfmt.HEADINGS[lang]
    lines = body.split('\n')
    ops: list[dict] = []

    # 1. set_fields (e.g. essence)
    for field_name, new_val in (set_fields or {}).items():
        if field_name not in ('essence',):
            raise MergeError(f'unsupported set_field target: {field_name!r}')
        bounds = _section_bounds(lines, h[field_name])
        if bounds is None:
            raise MergeError(f'canonical card lacks section for field {field_name!r}')
        start, end, _ = bounds
        old_val = '\n'.join(lines[start + 1:end]).strip()
        new_clean = cardfmt._patch_line(new_val)
        if old_val != new_clean:
            lines[start + 1:end] = [new_clean]
            ops.append({'op': 'set_field', 'field': field_name, 'before': old_val, 'after': new_clean})

    # 2. replace_props + add_props
    p_bounds = _section_bounds(lines, h['propositions'])
    if (replace_props or add_props) and p_bounds is None:
        raise MergeError('canonical card lacks propositions section')
    if p_bounds is not None:
        start, end, _ = p_bounds
        prop_indices = [i for i in range(start + 1, end) if cardfmt._PROPOSITION.match(lines[i].strip())]
        prop_texts = [cardfmt._PROPOSITION.match(lines[i].strip()).group(2).strip() for i in prop_indices]

        rep_items = list(replace_props.items()) if isinstance(replace_props, Mapping) else list(replace_props)
        for key, new_text in rep_items:
            new_clean = cardfmt._patch_line(new_text)
            if isinstance(key, int):
                if not 1 <= key <= len(prop_indices):
                    raise MergeError(f'replace_prop index P{key} out of range 1..{len(prop_indices)}')
                idx = key - 1
            else:
                key_clean = cardfmt._one_line(str(key))
                idx = next((i for i, t in enumerate(prop_texts) if t == key_clean), None)
                if idx is None:
                    raise MergeError(f'replace_prop text not found on canonical card: {key!r}')
            old_text = prop_texts[idx]
            if old_text != new_clean:
                lines[prop_indices[idx]] = f'- P{idx + 1}. {new_clean}'
                prop_texts[idx] = new_clean
                ops.append({'op': 'replace_prop', 'before': old_text, 'after': new_clean})

        existing_props = set(prop_texts)
        next_num = len(prop_texts) + 1
        fresh_lines: list[str] = []
        for p in add_props:
            clean = cardfmt._patch_line(p)
            if not clean or clean in existing_props:
                continue
            existing_props.add(clean)
            fresh_lines.append(f'- P{next_num}. {clean}')
            next_num += 1
            ops.append({'op': 'add_prop', 'text': clean})
        if fresh_lines:
            lines[end:end] = fresh_lines

    # 3. add_flashcards (batch append; skip only exact verbatim identical lines)
    if add_flashcards:
        f_bounds = _section_bounds(lines, h['flashcards'])
        created_fc_section = False
        existing_fc_lines: set[str] = set()
        if f_bounds is not None:
            f_start, f_end, _ = f_bounds
            for i in range(f_start + 1, f_end):
                s = lines[i].strip()
                if s:
                    existing_fc_lines.add(s)
        to_add_fc: list[tuple[str, str]] = []
        for fc in add_flashcards:
            q = cardfmt._patch_line(fc['q'])
            a = cardfmt._patch_line(fc['a'])
            line_str = f'{q}::{a}'
            if not q or not a or line_str in existing_fc_lines:
                continue
            existing_fc_lines.add(line_str)
            to_add_fc.append((q, line_str))

        if to_add_fc:
            if f_bounds is None:
                created_fc_section = True
                if lines and lines[-1] != '':
                    lines.append('')
                lines.append(f'## {h["flashcards"]}')
                insert_at = len(lines)
                lines.extend(line_str for _, line_str in to_add_fc)
                lines.append('')
            else:
                _, insert_at, _ = f_bounds
                lines[insert_at:insert_at] = [line_str for _, line_str in to_add_fc]
            for idx_fc, (q, line_str) in enumerate(to_add_fc):
                op_entry = {'op': 'add_question', 'q_id': _question_id(q), 'line': line_str}
                if created_fc_section and idx_fc == 0:
                    op_entry['created_section'] = True
                ops.append(op_entry)

    new_body = '\n'.join(lines)
    head = raw[:len(raw) - len(body.encode('utf-8'))]
    out = head + new_body.encode('utf-8')

    # 4. add_source (tagged with merge_id so unmerge removes only this merge's source entry)
    if add_source is not None:
        had_sources_key = 'sources' in fm
        src_entry = dict(add_source)
        src_entry['merge_id'] = merge_id
        out = append_list_items(out, 'sources', [src_entry])
        if not had_sources_key:
            ops.append({'op': 'add_source', 'merge_id': merge_id, 'created_key': True})

    # 5. add_relations
    had_relations_key = 'relations' in fm
    existing_rel_keys = {
        (r.get('type'), r.get('target'))
        for r in (fm.get('relations') or [])
        if isinstance(r, Mapping)
    }
    fresh_rels: list[dict] = []
    for r in add_relations or ():
        if not isinstance(r, Mapping) or not r.get('type') or not r.get('target'):
            continue
        k = (r['type'], r['target'])
        if k in existing_rel_keys:
            continue
        existing_rel_keys.add(k)
        rel_clean = {'type': str(r['type']), 'target': str(r['target'])}
        if r.get('note'):
            rel_clean['note'] = str(r['note'])
        if r.get('tier'):
            rel_clean['tier'] = str(r['tier'])
        fresh_rels.append(rel_clean)

    if fresh_rels:
        fm_before_rel, body_before_rel = parse_note(out)
        rel_bounds_before = _section_bounds(body_before_rel.split('\n'), h['related'])
        had_related_section = rel_bounds_before is not None
        was_none_placeholder = False
        if rel_bounds_before is not None:
            rb_s, rb_e, _ = rel_bounds_before
            present = [ln.strip() for ln in body_before_rel.split('\n')[rb_s + 1:rb_e] if ln.strip()]
            was_none_placeholder = bool(present) and all(
                x in {hv['none'] for hv in cardfmt.HEADINGS.values()} for x in present
            )
        out = append_list_items(out, 'relations', fresh_rels)
        fm2, body2 = parse_note(out)
        shown = [
            cardfmt.Relation(r['type'], r['target'], (title_of or (lambda _: ''))(r['target']),
                             r.get('note'), r.get('tier'))
            for r in fresh_rels
        ]
        whole = [
            cardfmt.Relation(e['type'], e['target'], (title_of or (lambda _: ''))(e['target']),
                             e.get('note'), e.get('tier'))
            for e in (fm2.get('relations') or [])
            if isinstance(e, Mapping) and isinstance(e.get('target'), str)
        ]
        body3 = cardfmt.add_related(body2, shown, language=lang, all_relations=whole)
        out = out[:len(out) - len(body2.encode('utf-8'))] + body3.encode('utf-8')
        for idx_r, r in enumerate(fresh_rels):
            op_r: dict = {'op': 'add_relation', 'relation': r}
            if idx_r == 0:
                if not had_relations_key:
                    op_r['created_key'] = True
                if not had_related_section:
                    op_r['created_section'] = True
                elif was_none_placeholder:
                    op_r['was_none'] = True
            ops.append(op_r)

    return out, ops


def _renumber_propositions(lines: list[str], heading: str) -> None:
    bounds = _section_bounds(lines, heading)
    if bounds is None:
        return
    start, end, _ = bounds
    n = 1
    for i in range(start + 1, end):
        m = cardfmt._PROPOSITION.match(lines[i].strip())
        if m:
            lines[i] = f'- P{n}. {m.group(2).strip()}'
            n += 1


def _remove_related_line(lines: list[str], heading: str, rel: Mapping, title_of, lang: str,
                         *, created_section: bool = False, was_none: bool = False) -> bool:
    bounds = _section_bounds(lines, heading)
    if bounds is None:
        return False
    start, end, nxt = bounds
    target_title = (title_of(rel['target']) if title_of else '') or ''
    rel_type = rel.get('type', '')
    removed_idx = None
    for i in range(end - 1, start, -1):
        ln = lines[i]
        if target_title and f'[[{target_title}]]' in ln and rel_type in ln:
            removed_idx = i
            break
    if removed_idx is None:
        # Fallback: match by rel_type + any wikilink if target title was unavailable
        for i in range(end - 1, start, -1):
            ln = lines[i]
            if f'- {rel_type}::' in ln or f'— {rel_type}' in ln:
                removed_idx = i
                break
    if removed_idx is not None:
        lines.pop(removed_idx)
        # Recompute bounds after pop
        bounds = _section_bounds(lines, heading)
        if bounds is not None:
            s2, e2, nxt2 = bounds
            # Clean up empty <details> if extension block became empty
            sec_lines = lines[s2 + 1:nxt2]
            opened = next((j for j, ln in enumerate(sec_lines) if ln.startswith('<details>')), None)
            closed = next((j for j, ln in enumerate(sec_lines) if ln.strip() == '</details>'), None)
            if opened is not None and closed is not None:
                ext_items = [ln for ln in sec_lines[opened + 1:closed] if ln.strip().startswith('- ')]
                if not ext_items:
                    del lines[s2 + 1 + opened:s2 + 1 + closed + 1]
                else:
                    lines[s2 + 1 + opened] = re.sub(r'\d+', str(len(ext_items)), lines[s2 + 1 + opened], count=1)
            bounds = _section_bounds(lines, heading)
            if bounds is not None:
                s3, e3, nxt3 = bounds
                remaining = [ln for ln in lines[s3 + 1:e3] if ln.strip()]
                if not remaining:
                    if created_section:
                        del lines[s3:nxt3]
                    elif was_none:
                        lines[s3 + 1:e3] = [cardfmt.HEADINGS[lang]['none']]
        return True
    return False


def _invert_card_ops(
    raw: bytes,
    ops: Sequence[Mapping],
    *,
    merge_id: str,
    force_keep: bool = False,
    title_of=None,
    language: str | None = None,
    title_renames: Mapping[str, str] | None = None,
) -> tuple[bytes, list[dict]]:
    """Invert recorded ``ops`` on canonical card bytes.

    Preserves propositions/questions added after the merge. When ``title_renames`` is
    supplied (e.g. a linked card was renamed between T1 and T3), matches either the
    original text or its wikilink-updated equivalent cleanly. Returns
    ``(restored_bytes, conflicts)``.
    """
    fm, body = parse_note(raw)
    lang = _detect_language(body, fallback=language or config.active().card_language)
    h = cardfmt.HEADINGS[lang]
    lines = body.split('\n')
    conflicts: list[dict] = []
    removed_rels: list[tuple[str, str]] = []
    created_fc_section = False
    created_sources_key = False
    created_relations_key = False

    def _matches(current: str, recorded: str) -> bool:
        if current == recorded:
            return True
        if title_renames and _update_wikilinks_in_text(recorded, title_renames) == current:
            return True
        return False

    for op in reversed(list(ops)):
        kind = op.get('op')
        if kind == 'add_prop':
            text = op.get('text', '')
            bounds = _section_bounds(lines, h['propositions'])
            found_idx = None
            if bounds is not None:
                start, end, _ = bounds
                for i in range(end - 1, start, -1):
                    m = cardfmt._PROPOSITION.match(lines[i].strip())
                    if m and _matches(m.group(2).strip(), text):
                        found_idx = i
                        break
            if found_idx is not None:
                lines.pop(found_idx)
                _renumber_propositions(lines, h['propositions'])
            else:
                conflicts.append({'op': 'add_prop', 'text': text, 'detail': 'added proposition was modified or removed'})

        elif kind == 'replace_prop':
            before_txt = op.get('before', '')
            after_txt = op.get('after', '')
            bounds = _section_bounds(lines, h['propositions'])
            found_idx = None
            if bounds is not None:
                start, end, _ = bounds
                for i in range(end - 1, start, -1):
                    m = cardfmt._PROPOSITION.match(lines[i].strip())
                    if m and _matches(m.group(2).strip(), after_txt):
                        found_idx = i
                        break
            if found_idx is not None:
                m = cardfmt._PROPOSITION.match(lines[found_idx].strip())
                restored_txt = _update_wikilinks_in_text(before_txt, title_renames) if title_renames else before_txt
                lines[found_idx] = f'- P{m.group(1)}. {restored_txt}'
            else:
                conflicts.append({
                    'op': 'replace_prop', 'before': before_txt, 'after': after_txt,
                    'detail': 'replaced proposition was subsequently modified',
                })

        elif kind == 'add_question':
            line_txt = op.get('line', '')
            if op.get('created_section'):
                created_fc_section = True
            bounds = _section_bounds(lines, h['flashcards'])
            found_idx = None
            if bounds is not None:
                start, end, _ = bounds
                for i in range(end - 1, start, -1):
                    if _matches(lines[i].strip(), line_txt):
                        found_idx = i
                        break
            if found_idx is not None:
                lines.pop(found_idx)
            else:
                conflicts.append({'op': 'add_question', 'line': line_txt, 'detail': 'added question was modified or removed'})

        elif kind == 'add_source':
            if op.get('created_key'):
                created_sources_key = True

        elif kind == 'add_relation':
            if op.get('created_key'):
                created_relations_key = True
            rel = op.get('relation') or {}
            rtype, rtarget = rel.get('type'), rel.get('target')
            if isinstance(rtype, str) and isinstance(rtarget, str):
                removed_rels.append((rtype, rtarget))
                _remove_related_line(
                    lines, h['related'], rel, title_of, lang,
                    created_section=bool(op.get('created_section')),
                    was_none=bool(op.get('was_none')),
                )

        elif kind == 'set_field':
            field_name = op.get('field')
            before_val = op.get('before', '')
            after_val = op.get('after', '')
            if field_name in h:
                bounds = _section_bounds(lines, h[field_name])
                if bounds is not None:
                    start, end, _ = bounds
                    current_val = '\n'.join(lines[start + 1:end]).strip()
                    if _matches(current_val, after_val):
                        restored_v = _update_wikilinks_in_text(before_val, title_renames) if title_renames else before_val
                        lines[start + 1:end] = [restored_v]
                    else:
                        conflicts.append({
                            'op': 'set_field', 'field': field_name,
                            'before': before_val, 'after': after_val, 'current': current_val,
                            'detail': f'field {field_name!r} was modified after merge',
                        })

    if created_fc_section:
        bounds = _section_bounds(lines, h['flashcards'])
        if bounds is not None:
            s_fc, e_fc, nxt_fc = bounds
            if not any(ln.strip() for ln in lines[s_fc + 1:e_fc]):
                del lines[s_fc:nxt_fc]
                while len(lines) >= 2 and lines[-1] == '' and lines[-2] == '':
                    lines.pop()

    new_body = '\n'.join(lines)
    head = raw[:len(raw) - len(body.encode('utf-8'))]
    out = head + new_body.encode('utf-8')

    # Update frontmatter: strip merge_id sources and removed relations
    fm_updates: dict = {}
    sources = fm.get('sources')
    if isinstance(sources, list):
        filtered_sources = [s for s in sources if not (isinstance(s, Mapping) and s.get('merge_id') == merge_id)]
        if filtered_sources != sources:
            fm_updates['sources'] = DELETE if (not filtered_sources and created_sources_key) else filtered_sources
    if removed_rels and isinstance(fm.get('relations'), list):
        rem_set = set(removed_rels)
        filtered_rels = [
            r for r in fm['relations']
            if not (isinstance(r, Mapping) and (r.get('type'), r.get('target')) in rem_set)
        ]
        if filtered_rels != fm['relations']:
            fm_updates['relations'] = DELETE if (not filtered_rels and created_relations_key) else filtered_rels
    if fm_updates:
        out = patch_frontmatter(out, fm_updates)

    return out, conflicts


# ---------------------------------------------------------------------------
# External card relink forward & inverse helpers
# ---------------------------------------------------------------------------
def _replace_fm_target(raw: bytes, old_target: str, new_target: str) -> bytes | None:
    """In-place line replacement for ``target: <old_target>`` inside frontmatter to preserve exact YAML formatting."""
    from .vault import _locate_frontmatter
    fm_start, closer, _ = _locate_frontmatter(raw)
    fm_text = raw[fm_start:closer].decode('utf-8')
    pattern = re.compile(rf'^([ \t]+target:[ \t]*)(["\']?){re.escape(old_target)}\2([ \t]*)$', re.M)
    new_fm_text, count = pattern.subn(rf'\g<1>\g<2>{new_target}\g<2>\g<3>', fm_text)
    if count == 0:
        return None
    return raw[:fm_start] + new_fm_text.encode('utf-8') + raw[closer:]


def _apply_relink_to_bytes(raw: bytes, relink: Mapping, *, before_title: str = '', after_title: str = '') -> bytes:
    """Apply one forward relink entry (``relations`` or ``wikilink``) to an external card."""
    where = relink.get('where')
    before_val = str(relink.get('before') or '')
    after_val = str(relink.get('after') or '')
    fm, body = parse_note(raw)
    if where == 'relations':
        exact = _replace_fm_target(raw, before_val, after_val)
        if exact is not None:
            out = exact
        else:
            rels = fm.get('relations')
            changed = False
            new_rels = []
            for r in rels or []:
                if isinstance(r, Mapping) and r.get('target') == before_val:
                    nr = dict(r)
                    nr['target'] = after_val
                    new_rels.append(nr)
                    changed = True
                else:
                    new_rels.append(r)
            out = patch_frontmatter(raw, {'relations': new_rels}) if changed else raw
        if before_title and after_title and before_title != after_title:
            _, body2 = parse_note(out)
            new_body = body2.replace(f'[[{before_title}]]', f'[[{after_title}]]')
            out = out[:len(out) - len(body2.encode('utf-8'))] + new_body.encode('utf-8')
        return out
    if where == 'wikilink':
        new_body = body.replace(f'[[{before_val}]]', f'[[{after_val}]]')
        return raw[:len(raw) - len(body.encode('utf-8'))] + new_body.encode('utf-8')
    return raw


def _invert_relink_on_bytes(raw: bytes, relink: Mapping, *,
                            before_title: str = '', after_title: str = '') -> bytes:
    """Invert one relink entry only where the card still carries ``after``."""
    where = relink.get('where')
    before_val = str(relink.get('before') or '')
    after_val = str(relink.get('after') or '')
    fm, body = parse_note(raw)
    if where == 'relations':
        exact = _replace_fm_target(raw, after_val, before_val)
        if exact is not None:
            out = exact
        else:
            rels = fm.get('relations')
            changed = False
            new_rels = []
            for r in rels or []:
                if isinstance(r, Mapping) and r.get('target') == after_val:
                    nr = dict(r)
                    nr['target'] = before_val
                    new_rels.append(nr)
                    changed = True
                else:
                    new_rels.append(r)
            out = patch_frontmatter(raw, {'relations': new_rels}) if changed else raw
        if after_title and before_title and after_title != before_title:
            _, body2 = parse_note(out)
            new_body = body2.replace(f'[[{after_title}]]', f'[[{before_title}]]')
            out = out[:len(out) - len(body2.encode('utf-8'))] + new_body.encode('utf-8')
        return out
    if where == 'wikilink':
        if f'[[{after_val}]]' not in body:
            return raw
        new_body = body.replace(f'[[{after_val}]]', f'[[{before_val}]]')
        return raw[:len(raw) - len(body.encode('utf-8'))] + new_body.encode('utf-8')
    return raw


# ---------------------------------------------------------------------------
# Public API: plan_merge, verify_roundtrip, apply_merge
# ---------------------------------------------------------------------------
def plan_merge(
    snapshot: Snapshot,
    canonical_id: str,
    origin: Mapping,
    *,
    add_props: Sequence[str] = (),
    replace_props: Mapping[int, str] | Sequence[tuple[int | str, str]] = (),
    add_flashcards: Sequence[Mapping[str, str]] = (),
    add_relations: Sequence[Mapping] = (),
    set_fields: Mapping[str, str] | None = None,
    add_source: Mapping | None = None,
    relinks: Sequence[Mapping] = (),
    home_domain: str | None = None,
    home_pillar: str | None = None,
    home_topic: str | None = None,
    pointer: Mapping | None = None,
    source_info: Mapping | None = None,
    job_id: str | None = None,
    merge_id: str | None = None,
    title_of=None,
    language: str | None = None,
    now: datetime | None = None,
) -> MergePlan:
    """Stage a reversible merge entirely in memory (zero disk writes, zero LLM calls)."""
    if canonical_id not in snapshot.cards:
        raise MergeError(f'canonical card not found: {canonical_id!r}')
    canonical = snapshot.cards[canonical_id]
    lay = snapshot.layout or layouts.DEFAULT
    mid = merge_id or make_merge_id(now)
    jid = job_id or f'merge-{mid}'
    now_iso = _now_iso(now)

    def _title(cid: str) -> str:
        if title_of is not None:
            t = title_of(cid)
            if t:
                return t
        c = snapshot.cards.get(cid)
        return c.title if c is not None else ''

    origin_dict = copy.deepcopy(dict(origin))
    if 'render' not in origin_dict or not isinstance(origin_dict['render'], str):
        raise MergeError('origin snapshot must include UTF-8 "render" text')
    origin_render_bytes = origin_dict['render'].encode('utf-8')
    origin_dict.setdefault('render_sha256', digest(origin_render_bytes))

    digest_before = cardfmt.content_digest(canonical.raw)

    # Apply merge ops to canonical content (content_digest is placement-independent)
    canonical_merged_bytes, ops = _apply_card_ops(
        canonical.raw,
        merge_id=mid,
        add_props=add_props,
        replace_props=replace_props,
        add_flashcards=add_flashcards,
        add_relations=add_relations,
        set_fields=set_fields,
        add_source=add_source,
        title_of=_title,
        language=language,
    )

    # Handle home == new_domain atomic relocation + reverse pointer in old domain
    relocate_move: placement.Move | None = None
    relocated_from: dict | None = None
    pointer_row: dict | None = None
    ledger_pointer: dict | None = None
    canonical_after_path = canonical.path
    affected_domains: set[str] = {canonical.domain}

    target_home_domain = home_domain or canonical.domain
    if target_home_domain != canonical.domain:
        dest_pillars = pillars_of(snapshot, target_home_domain)
        dest_pillar = home_pillar or origin_dict.get('pillar')
        if not dest_pillar or dest_pillar not in dest_pillars:
            raise MergeError(
                f'home relocation target pillar {dest_pillar!r} not in domain {target_home_domain!r} taxonomy'
            )
        old_pillar = canonical.fm.get('pillar')
        old_stored_topic = levels.stored_topic(old_pillar, canonical.fm.get('topic'))
        relocated_from = {
            'domain': canonical.domain,
            'pillar': old_pillar,
            'topic': old_stored_topic,
        }
        relocate_move = placement.Move(
            card_id=canonical_id,
            to_domain=target_home_domain,
            to_pillar=dest_pillar,
            to_topic=home_topic,
        )
        # Update placement frontmatter on the merged bytes so the new file carries BOTH relocation and merge
        fm_m, body_m = parse_note(canonical_merged_bytes)
        merged_card_stub = replace(canonical, raw=canonical_merged_bytes, fm=fm_m, body=body_m)
        canonical_after_bytes, _, _ = placement._relocated_card_bytes(
            merged_card_stub, relocate_move, dest_pillars, only_placement_lines=False,
        )
        canonical_after_path = lay.card_path(target_home_domain, canonical.path.rsplit('/', 1)[1])
        if old_pillar:
            pointer_row = pointer_store.make_row(
                canonical.domain, old_pillar, canonical_id,
                at=now_iso, job_id=jid, merge_id=mid,
                topic=old_stored_topic,
            )
            ledger_pointer = {'domain': canonical.domain, 'pillar': old_pillar, 'into': canonical_id}
        affected_domains.add(target_home_domain)
    else:
        canonical_after_bytes = canonical_merged_bytes
        if pointer is not None:
            p_dom = pointer.get('domain')
            p_pil = pointer.get('pillar')
            if p_dom and p_pil and p_dom != canonical.domain:
                pointer_row = pointer_store.make_row(
                    p_dom, p_pil, canonical_id,
                    at=now_iso, job_id=jid, merge_id=mid,
                    topic=pointer.get('topic'),
                )
                ledger_pointer = {'domain': p_dom, 'pillar': p_pil, 'into': canonical_id}
                affected_domains.add(p_dom)

    digest_after = cardfmt.content_digest(canonical_after_bytes)

    # Apply external relinks in memory
    norm_relinks: list[dict] = []
    relink_before_bytes: dict[str, bytes] = {}
    relink_after_bytes: dict[str, bytes] = {}
    relink_paths: dict[str, str] = {}
    origin_title = str(origin_dict.get('title') or '')
    canon_title = canonical.title
    for rl in relinks or ():
        cid = rl.get('card')
        if not isinstance(cid, str) or cid not in snapshot.cards:
            continue
        ext_card = snapshot.cards[cid]
        if cid not in relink_before_bytes:
            relink_before_bytes[cid] = ext_card.raw
            relink_after_bytes[cid] = ext_card.raw
            relink_paths[cid] = ext_card.path
            affected_domains.add(ext_card.domain)
        rl_entry = {
            'card': cid,
            'where': str(rl.get('where') or 'relations'),
            'before': str(rl.get('before') or ''),
            'after': str(rl.get('after') or ''),
        }
        relink_after_bytes[cid] = _apply_relink_to_bytes(
            relink_after_bytes[cid], rl_entry, before_title=origin_title, after_title=canon_title,
        )
        norm_relinks.append(rl_entry)

    src_block = dict(source_info or {})
    src_record = {
        'path': str(src_block.get('path') or ''),
        'sha256': str(src_block.get('sha256') or ''),
        'locator': str(src_block.get('locator') or ''),
    }

    canonical_record = {
        'id': canonical_id,
        'domain': target_home_domain,
        'digest_before': digest_before,
        'digest_after': digest_after,
    }
    if relocated_from is not None:
        canonical_record['relocated_from'] = relocated_from

    ledger_row = {
        'schema': SCHEMA,
        'merge_id': mid,
        'status': 'active',
        'at': now_iso,
        'job_id': jid,
        'canonical': canonical_record,
        'source': src_record,
        'origin': origin_dict,
        'ops': ops,
        'relinks': norm_relinks,
        'pointer': ledger_pointer,
    }

    return MergePlan(
        merge_id=mid,
        job_id=jid,
        canonical_id=canonical_id,
        canonical_before_bytes=canonical.raw,
        canonical_after_bytes=canonical_after_bytes,
        canonical_before_path=canonical.path,
        canonical_after_path=canonical_after_path,
        origin_render_bytes=origin_render_bytes,
        ledger_row=ledger_row,
        pointer_row=pointer_row,
        relocate_move=relocate_move,
        relink_before_bytes=relink_before_bytes,
        relink_after_bytes=relink_after_bytes,
        relink_paths=relink_paths,
        fallback_domain=home_domain or origin_dict.get('domain') or canonical.domain,
        fallback_pillar=home_pillar or origin_dict.get('pillar') or canonical.fm.get('pillar'),
        fallback_topic=home_topic if home_topic is not None else origin_dict.get('topic'),
        affected_domains=tuple(sorted(affected_domains)),
    )


def verify_roundtrip(plan: MergePlan, *, title_of=None) -> None:
    """T1 in-memory roundtrip gate (0 LLM calls).

    Verifies three invariants strictly in memory before any bytes touch disk:
    1. Inverting ``ledger_row['ops']`` on ``canonical_after_bytes`` yields a card whose
       :func:`cards.content_digest` equals ``canonical.digest_before``;
    2. Restored origin bytes equal ``origin.render`` (and match ``origin.render_sha256``);
    3. Inverting ``ledger_row['relinks']`` on every modified external card yields
       byte-for-byte identical bytes to before the merge.

    Raises :class:`RoundtripFailed` if any check fails.
    """
    row = plan.ledger_row
    ops = row.get('ops') or []
    mid = row.get('merge_id') or plan.merge_id
    canon_info = row.get('canonical') or {}
    expected_before = canon_info.get('digest_before')

    # 1. Canonical roundtrip
    restored_canon, conflicts = _invert_card_ops(
        plan.canonical_after_bytes, ops, merge_id=mid, force_keep=False, title_of=title_of,
    )
    if conflicts:
        raise RoundtripFailed(f'T1 roundtrip conflict while inverting canonical ops: {conflicts}')
    actual_before = cardfmt.content_digest(restored_canon)
    if actual_before != expected_before:
        raise RoundtripFailed(
            f'T1 roundtrip canonical content_digest mismatch: restored={actual_before} != before={expected_before}'
        )

    # 2. Origin bytes roundtrip
    origin = row.get('origin') or {}
    origin_render = origin.get('render')
    if not isinstance(origin_render, str):
        raise RoundtripFailed('T1 roundtrip failed: origin.render missing')
    restored_origin_bytes = origin_render.encode('utf-8')
    if restored_origin_bytes != plan.origin_render_bytes:
        raise RoundtripFailed('T1 roundtrip failed: origin.render bytes do not match staged origin')
    if origin.get('render_sha256') and digest(restored_origin_bytes) != origin['render_sha256']:
        raise RoundtripFailed('T1 roundtrip failed: origin.render_sha256 mismatch')

    # 3. External relinks roundtrip
    origin_title = str(origin.get('title') or '')
    canon_fm, _ = parse_note(plan.canonical_before_bytes)
    canon_title = str(canon_fm.get('title') or '')
    relinks_by_card: dict[str, list[dict]] = {}
    for rl in row.get('relinks') or ():
        cid = rl.get('card')
        if isinstance(cid, str):
            relinks_by_card.setdefault(cid, []).append(rl)
    for cid, before_bytes in plan.relink_before_bytes.items():
        cur_bytes = plan.relink_after_bytes.get(cid, before_bytes)
        for rl in reversed(relinks_by_card.get(cid, [])):
            cur_bytes = _invert_relink_on_bytes(cur_bytes, rl, before_title=origin_title, after_title=canon_title)
        if cur_bytes != before_bytes:
            raise RoundtripFailed(f'T1 roundtrip failed: external relink on {cid!r} did not restore byte-for-byte')


def _registry_with_card(
    root: Path,
    snapshot: Snapshot,
    card_id: str,
    path: str,
    fm: Mapping,
    *,
    canonical_reloc: tuple[str, str, str, str, str | None] | None = None,
) -> tuple[Change | None, dict]:
    lay = snapshot.layout or layouts.of(root)
    reg_raw = read_bytes(root, lay.registry)
    if reg_raw is None:
        return None, {}
    data = json.loads(reg_raw)
    notes = data.get('notes')
    if not isinstance(notes, list):
        return None, data
    stored_topic = levels.stored_topic(fm.get('pillar'), fm.get('topic'))
    entry = {
        'id': card_id,
        'title': fm.get('title') or '',
        'path': path,
        'domain': fm.get('domain') or '',
        'pillar': fm.get('pillar'),
        **({'topic': stored_topic} if stored_topic is not None else {}),
        'kind': fm.get('kind') or 'concept',
        'status': fm.get('status') or 'confirmed',
    }
    replaced = False
    for i, n in enumerate(notes):
        if isinstance(n, dict) and n.get('id') == card_id:
            notes[i] = entry
            replaced = True
            break
    if not replaced:
        notes.append(entry)
    if canonical_reloc is not None:
        c_id, c_path, c_dom, c_pil, c_top = canonical_reloc
        for i, n in enumerate(notes):
            if isinstance(n, dict) and n.get('id') == c_id:
                updated_n = dict(n)
                updated_n['path'] = c_path
                updated_n['domain'] = c_dom
                updated_n['pillar'] = c_pil
                if c_top is None:
                    updated_n.pop('topic', None)
                else:
                    updated_n['topic'] = c_top
                notes[i] = updated_n
                break
    after = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    if after == reg_raw:
        return None, data
    return Change(lay.registry, digest(reg_raw), after), data


def _fallback_write_needs_review(
    root: Path,
    snapshot: Snapshot,
    plan: MergePlan,
    reason: str,
    *,
    job_id: str,
    dry_run: bool = False,
) -> MergeResult:
    """When T1 roundtrip fails, do not merge: write origin as a ``needs-review`` card linked to canonical."""
    lay = snapshot.layout or layouts.of(root)
    origin = copy.deepcopy(plan.ledger_row['origin'])
    target_domain = plan.fallback_domain or origin.get('domain') or snapshot.cards[plan.canonical_id].domain
    dest_pillars = pillars_of(snapshot, target_domain)
    target_pillar = plan.fallback_pillar
    if not target_pillar or target_pillar not in dest_pillars:
        target_pillar = next(iter(dest_pillars), None)
    if not target_pillar:
        raise MergeError(f'no pillar available in domain {target_domain!r} for needs-review fallback')

    canon_card = snapshot.cards[plan.canonical_id]
    cat = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    known_rel_types = set(cat.get('relation_types') or ())
    rel_type = 'similar_to' if 'similar_to' in known_rel_types else (
        'same_concept_as' if 'same_concept_as' in known_rel_types else (
            next(iter(sorted(known_rel_types)), 'related_to')
        )
    )

    origin_id = origin.get('id') or f'kc_nr-{uuid.uuid4().hex[:8]}'
    if origin_id in snapshot.cards:
        origin_id = f'{origin_id}-nr-{uuid.uuid4().hex[:4]}'
    title = origin.get('title') or origin_id
    path = lay.card_path(target_domain, f'{title}.md')
    if read_bytes(root, path) is not None:
        title = f'{title} ({origin_id})'
        path = lay.card_path(target_domain, f'{title}.md')

    tags = [t for t in (origin.get('tags') or []) if not str(t).startswith('flashcards/')]
    tags.append(f'flashcards/{target_domain}')
    rels = [r for r in (origin.get('relations') or []) if isinstance(r, Mapping)]
    if not any(r.get('target') == plan.canonical_id for r in rels):
        rels.append({'type': rel_type, 'target': plan.canonical_id, 'note': 'merge roundtrip fallback'})

    meta = {
        'id': origin_id,
        'title': title,
        'kind': origin.get('kind') or 'concept',
        'domain': target_domain,
        'pillar': target_pillar,
        **({'topic': levels.stored_topic(target_pillar, plan.fallback_topic)}
           if levels.stored_topic(target_pillar, plan.fallback_topic) is not None else {}),
        'tags': tags,
        'aliases': list(origin.get('aliases') or []),
        'sources': copy.deepcopy(list(origin.get('sources') or [])),
        'relations': rels,
        'status': 'needs-review',
        'created': origin.get('created') or _now_iso()[:10],
    }
    lang = origin.get('language') or config.active().card_language
    fields = origin.get('fields') or {
        'essence': title, 'propositions': [title], 'flashcards': [],
    }
    rel_objs = [
        cardfmt.Relation(
            r['type'], r['target'],
            (snapshot.cards[r['target']].title if r['target'] in snapshot.cards else ''),
            r.get('note'), r.get('tier'),
        )
        for r in rels if r.get('target') in snapshot.cards
    ]
    card_bytes = cardfmt.render_card(meta, fields, rel_objs, language=lang, diagram=origin.get('diagram'))

    extra_changes: list[Change] = [Change(path, None, card_bytes)]
    reg_change, _ = _registry_with_card(root, snapshot, origin_id, path, meta)
    if reg_change is not None:
        extra_changes.append(reg_change)

    pplan = placement.PlacementPlan(
        reason=f'roundtrip fallback needs-review card {origin_id}: {reason}',
        rebuild_entries=True,
        rebuild_all_mocs=False,
        affected_domains=(target_domain,),
    )
    pres = placement.apply(
        root, pplan, job_id=job_id, extra_changes=extra_changes,
        check_invariants=True, dry_run=dry_run, snapshot=snapshot, record_log=False,
    )
    return MergeResult(
        status='planned' if dry_run else 'fallback_needs_review',
        merge_id=plan.merge_id,
        job_id=pres.job_id,
        canonical_id=plan.canonical_id,
        canonical_path=canon_card.path,
        fallback_card_id=origin_id,
        fallback_card_path=path,
        fallback_reason=reason,
        changed_files=pres.changed_files,
        paths=pres.paths,
        rollback=pres.rollback,
    )


def apply_merge(
    root: Path | str,
    plan: MergePlan,
    *,
    snapshot: Snapshot | None = None,
    job_id: str | None = None,
    verify: bool = True,
    fallback_needs_review: bool = False,
    dry_run: bool = False,
    check_invariants: bool = True,
) -> MergeResult:
    """Commit a staged :class:`MergePlan` in a single atomic transaction.

    When ``plan.relocate_move`` is set (``home == new_domain``), canonical relocation,
    reverse pointer in the old domain, merged card content, external relinks, and
    ``merge_ledger.jsonl`` append all execute inside **one** atomic ``placement.apply``
    transaction; any error rolls back the entire transaction cleanly.
    """
    root = Path(root)
    snap = snapshot or read_snapshot(root)
    effective_job_id = job_id or plan.job_id

    def _title(cid: str) -> str:
        c = snap.cards.get(cid)
        return c.title if c is not None else ''

    if verify:
        try:
            verify_roundtrip(plan, title_of=_title)
        except RoundtripFailed as exc:
            if fallback_needs_review:
                return _fallback_write_needs_review(
                    root, snap, plan, str(exc), job_id=effective_job_id, dry_run=dry_run,
                )
            raise

    extra_changes: list[Change] = []
    if plan.relocate_move is not None:
        # PlacementPlan.moves writes canonical_after_path with before=None; extra_changes overrides its
        # bytes with the merged+relocated content inside the SAME atomic transaction.
        extra_changes.append(Change(plan.canonical_after_path, None, plan.canonical_after_bytes))
    else:
        before_sha = digest(plan.canonical_before_bytes)
        if plan.canonical_after_bytes != plan.canonical_before_bytes:
            extra_changes.append(Change(plan.canonical_after_path, before_sha, plan.canonical_after_bytes))

    for cid, after_bytes in plan.relink_after_bytes.items():
        before_bytes = plan.relink_before_bytes[cid]
        if after_bytes != before_bytes:
            extra_changes.append(Change(plan.relink_paths[cid], digest(before_bytes), after_bytes))

    extra_changes.append(append_ledger_change(root, [plan.ledger_row]))

    src_sha = plan.ledger_row.get('source', {}).get('sha256') or ''
    pplan = placement.PlacementPlan(
        moves=(plan.relocate_move,) if plan.relocate_move is not None else (),
        add_pointers=(plan.pointer_row,) if plan.pointer_row is not None else (),
        reason=f'merge {plan.merge_id} into {plan.canonical_id}',
        evidence=(src_sha,) if src_sha else (),
        rebuild_entries=True,
        rebuild_all_mocs=False,
        affected_domains=plan.affected_domains or (snap.cards[plan.canonical_id].domain,),
    )
    pres = placement.apply(
        root, pplan, job_id=effective_job_id, extra_changes=extra_changes,
        check_invariants=check_invariants, dry_run=dry_run, snapshot=snap,
        record_log=plan.relocate_move is not None,
    )
    return MergeResult(
        status='planned' if dry_run else 'applied',
        merge_id=plan.merge_id,
        job_id=pres.job_id,
        canonical_id=plan.canonical_id,
        canonical_path=plan.canonical_after_path,
        relocated=plan.relocate_move is not None,
        pointer_written=plan.pointer_row,
        changed_files=pres.changed_files,
        paths=pres.paths,
        rollback=pres.rollback,
    )


# ---------------------------------------------------------------------------
# Public API: T3 evolution-safe plan_unmerge & unmerge
# ---------------------------------------------------------------------------
def _parse_origin_structured(origin: Mapping) -> tuple[dict, dict, list[dict], str, str | None]:
    """Extract structured ``(meta, fields, relations, language, diagram)`` from an ``origin`` block."""
    if isinstance(origin.get('fields'), Mapping) and origin.get('id'):
        meta = {
            'id': origin['id'],
            'title': origin.get('title') or origin['id'],
            'kind': origin.get('kind') or 'concept',
            'domain': origin.get('domain') or '',
            'pillar': origin.get('pillar'),
            'topic': origin.get('topic'),
            'tags': list(origin.get('tags') or []),
            'aliases': list(origin.get('aliases') or []),
            'sources': copy.deepcopy(list(origin.get('sources') or [])),
            'status': origin.get('status') or 'confirmed',
            'created': origin.get('created') or _now_iso()[:10],
        }
        fields = copy.deepcopy(dict(origin['fields']))
        rels = copy.deepcopy(list(origin.get('relations') or []))
        lang = str(origin.get('language') or config.active().card_language)
        diagram = origin.get('diagram')
        return meta, fields, rels, lang, diagram

    # Legacy fallback: parse structured fields from origin.render, NEVER write raw frozen bytes directly
    raw = str(origin.get('render') or '').encode('utf-8')
    parsed = origin_from_card_bytes(raw)
    return _parse_origin_structured(parsed)


def _find_dependents(rows: Sequence[dict], target_row: Mapping) -> list[str]:
    """Return active merge_ids recorded after ``target_row`` that modified lines it introduced."""
    target_id = target_row.get('merge_id')
    canon_id = (target_row.get('canonical') or {}).get('id')
    introduced: set[str] = set()
    for op in target_row.get('ops') or ():
        if op.get('op') == 'add_prop' and isinstance(op.get('text'), str):
            introduced.add(op['text'])
        elif op.get('op') == 'replace_prop' and isinstance(op.get('after'), str):
            introduced.add(op['after'])
        elif op.get('op') == 'set_field' and isinstance(op.get('after'), str):
            introduced.add(op['after'])
    if not introduced:
        return []

    unmerged = {r.get('merge_id') for r in rows if r.get('status') == 'unmerged'}
    seen_target = False
    deps: list[str] = []
    for r in rows:
        mid = r.get('merge_id')
        if mid == target_id and r.get('status') == 'active':
            seen_target = True
            continue
        if not seen_target or r.get('status') != 'active' or mid in unmerged:
            continue
        if (r.get('canonical') or {}).get('id') != canon_id:
            continue
        for op in r.get('ops') or ():
            if op.get('op') in ('replace_prop', 'set_field') and op.get('before') in introduced:
                deps.append(str(mid))
                break
    return deps


def _follow_merged_target(target_id: str, snapshot: Snapshot, active_rows: Sequence[dict]) -> str | None:
    """If ``target_id`` no longer exists because it was merged into another card, return its surviving canonical."""
    cur = target_id
    visited: set[str] = set()
    while cur not in snapshot.cards and cur not in visited:
        visited.add(cur)
        nxt = None
        for r in active_rows:
            if (r.get('origin') or {}).get('id') == cur:
                nxt = (r.get('canonical') or {}).get('id')
                break
        if not nxt:
            return None
        cur = nxt
    return cur if cur in snapshot.cards else None


def _update_wikilinks_in_text(text: str, title_renames: Mapping[str, str]) -> str:
    if not text or not title_renames:
        return text

    def _sub(m):
        target = m.group(1).strip()
        alias = m.group(2) or ''
        new_t = title_renames.get(target)
        if new_t:
            return f'[[{new_t}{alias}]]'
        return m.group(0)

    return _WIKI_LINK_RE.sub(_sub, text)


def plan_unmerge(
    root: Path | str,
    merge_id: str,
    *,
    force_keep: bool = False,
    by: str = 'sb unmerge',
    reason: str = '',
    snapshot: Snapshot | None = None,
    now: datetime | None = None,
) -> UnmergePlan:
    """Build a T3 evolution-safe unmerge plan without touching disk.

    Enforces exit code contracts:
    - 2 (:class:`MergeNotFoundError`): unknown or already-unmerged ``merge_id``;
    - 3 (:class:`UnmergeConflictError`): merged lines on canonical were modified (unless ``force_keep=True``);
    - 4 (:class:`UnmergeDependencyError`): a later active merge modified lines introduced here;
    - 5 (:class:`UnmergeOccupiedError`): ``origin.id`` or destination file path is already occupied.
    """
    root = Path(root)
    snap = snapshot or read_snapshot(root)
    lay = snap.layout or layouts.of(root)

    all_rows = load_ledger(root)
    active_row, tombstone_row = find_merge(root, merge_id)
    if active_row is None:
        raise MergeNotFoundError(f'merge_id not found in merge ledger: {merge_id!r}')
    if tombstone_row is not None:
        raise MergeNotFoundError(f'merge_id already unmerged: {merge_id!r}')

    # 1. Dependency chain check (LIFO) -> exit 4
    deps = _find_dependents(all_rows, active_row)
    if deps:
        raise UnmergeDependencyError(
            f'cannot unmerge {merge_id!r}: later active merge(s) depend on lines it introduced: {", ".join(deps)}',
            dependencies=deps,
        )

    canon_id = (active_row.get('canonical') or {}).get('id')
    if not isinstance(canon_id, str) or canon_id not in snap.cards:
        raise MergeNotFoundError(f'canonical card {canon_id!r} for merge {merge_id!r} no longer exists')
    canonical = snap.cards[canon_id]

    origin_raw_block = active_row.get('origin') or {}
    meta, fields, rels, lang, diagram = _parse_origin_structured(origin_raw_block)
    origin_id = str(meta['id'])
    origin_domain = str(meta['domain'])
    origin_pillar = meta.get('pillar')
    origin_title = str(meta['title'])

    # 2. Check target id occupation -> exit 5
    if origin_id in snap.cards:
        raise UnmergeOccupiedError(f'origin card id {origin_id!r} already exists in vault')

    # 3. Resolve evolved pillar (T2 regroup/repillar pillar split or rename)
    warnings: list[str] = []
    pillar_remapped: dict | None = None
    pillar_fallback: dict | None = None
    current_pillars = pillars_of(snap, origin_domain)
    if not current_pillars:
        raise MergeError(f'origin domain {origin_domain!r} has no pillars in current vault taxonomy')

    resolved_pillar = origin_pillar
    restored_status = str(meta.get('status') or 'confirmed')
    if not resolved_pillar or resolved_pillar not in current_pillars:
        mapped = placement.resolve_pillar(root, origin_domain, str(origin_pillar or ''),
                                          card_id=origin_id, snapshot=snap)
        if mapped and mapped in current_pillars:
            resolved_pillar = mapped
            pillar_remapped = {'from': origin_pillar, 'to': mapped}
            warnings.append(f'remapped vanished pillar {origin_pillar!r} -> {mapped!r}')
        else:
            fallback_p = next(iter(current_pillars))
            resolved_pillar = fallback_p
            restored_status = 'needs-review'
            pillar_fallback = {'from': origin_pillar, 'to': fallback_p, 'status': 'needs-review'}
            warnings.append(
                f'could not trace vanished pillar {origin_pillar!r}; fell back to {fallback_p!r} with needs-review'
            )

    origin_path = lay.card_path(origin_domain, f'{origin_title}.md')
    if read_bytes(root, origin_path) is not None:
        raise UnmergeOccupiedError(f'origin card path already exists on disk: {origin_path}')

    # 4. Compute title_renames first so both canonical inversion and origin re-render handle renamed external cards
    live_merges = [r for r in active_merges(root) if r.get('merge_id') != merge_id]
    old_rel_titles = dict(origin_raw_block.get('relation_titles') or {})
    title_renames: dict[str, str] = {}
    for cid_old, t_old in old_rel_titles.items():
        if cid_old in snap.cards and snap.cards[cid_old].title != t_old:
            title_renames[t_old] = snap.cards[cid_old].title

    # 5. Invert ops on canonical card (keeping post-merge additions like P9)
    def _title_of(cid: str) -> str:
        c = snap.cards.get(cid)
        return c.title if c is not None else ''

    canon_after_bytes, conflicts = _invert_card_ops(
        canonical.raw,
        active_row.get('ops') or (),
        merge_id=merge_id,
        force_keep=force_keep,
        title_of=_title_of,
        title_renames=title_renames,
    )
    if conflicts and not force_keep:
        raise UnmergeConflictError(
            f'cannot unmerge {merge_id!r}: {len(conflicts)} merged item(s) were modified after merge '
            f'(re-run with --force-keep to keep those edits)',
            conflicts=conflicts,
        )

    # 5b. Return canonical back to its pre-merge home if this merge relocated it (home == new_domain)
    canonical_after_path = canonical.path
    canonical_return_move: placement.Move | None = None
    canonical_reloc_reg: tuple[str, str, str, str, str | None] | None = None
    relocated_from = (active_row.get('canonical') or {}).get('relocated_from')
    if isinstance(relocated_from, Mapping):
        old_dom = relocated_from.get('domain')
        if isinstance(old_dom, str) and old_dom and old_dom != canonical.domain:
            old_pillars = pillars_of(snap, old_dom)
            if not old_pillars:
                warnings.append(
                    f'canonical return domain {old_dom!r} has no pillars in current taxonomy; keeping canonical in {canonical.domain!r}'
                )
            else:
                old_pil_raw = str(relocated_from.get('pillar') or '')
                if old_pil_raw and old_pil_raw in old_pillars:
                    ret_pillar = old_pil_raw
                else:
                    mapped_ret = placement.resolve_pillar(
                        root, old_dom, old_pil_raw, card_id=canon_id, snapshot=snap,
                    )
                    if mapped_ret and mapped_ret in old_pillars:
                        ret_pillar = mapped_ret
                        warnings.append(
                            f'remapped canonical return pillar {old_pil_raw!r} -> {mapped_ret!r} in {old_dom}'
                        )
                    else:
                        ret_pillar = next(iter(old_pillars))
                        warnings.append(
                            f'could not trace canonical return pillar {old_pil_raw!r} in {old_dom}; fell back to {ret_pillar!r}'
                        )
                old_top_raw = relocated_from.get('topic')
                if levels.is_flat(old_pillars[ret_pillar]):
                    ret_topic = None
                else:
                    valid_topics = list(old_pillars[ret_pillar].get('topics') or ())
                    ret_topic = old_top_raw if old_top_raw in valid_topics else (valid_topics[0] if valid_topics else None)
                canonical_return_move = placement.Move(
                    card_id=canon_id,
                    to_domain=old_dom,
                    to_pillar=ret_pillar,
                    to_topic=ret_topic,
                )
                fm_inv, body_inv = parse_note(canon_after_bytes)
                inv_stub = replace(canonical, raw=canon_after_bytes, fm=fm_inv, body=body_inv)
                canon_after_bytes, _, _ = placement._relocated_card_bytes(
                    inv_stub, canonical_return_move, old_pillars, only_placement_lines=False,
                )
                canonical_after_path = lay.card_path(old_dom, canonical.path.rsplit('/', 1)[1])
                if read_bytes(root, canonical_after_path) is not None:
                    raise UnmergeOccupiedError(
                        f'canonical return path already exists on disk: {canonical_after_path}'
                    )
                canonical_reloc_reg = (
                    canon_id,
                    canonical_after_path,
                    old_dom,
                    ret_pillar,
                    levels.stored_topic(ret_pillar, ret_topic),
                )

    # 6. Re-render origin via current cards.render_card() with live relation/wikilink titles (never raw frozen bytes!)

    live_rels_fm: list[dict] = []
    live_rel_objs: list[cardfmt.Relation] = []
    seen_rk: set[tuple[str, str]] = set()
    for r in rels:
        if not isinstance(r, Mapping) or not r.get('type') or not r.get('target'):
            continue
        tgt = str(r['target'])
        if tgt not in snap.cards:
            followed = _follow_merged_target(tgt, snap, live_merges)
            if followed is None:
                warnings.append(f'dropped dangling relation ({r["type"]}, {tgt}) whose target no longer exists')
                continue
            if tgt in old_rel_titles:
                title_renames[old_rel_titles[tgt]] = snap.cards[followed].title
            tgt = followed
        if tgt == origin_id:
            continue
        rk = (str(r['type']), tgt)
        if rk in seen_rk:
            continue
        seen_rk.add(rk)
        cur_title = snap.cards[tgt].title
        if tgt in old_rel_titles and old_rel_titles[tgt] != cur_title:
            title_renames[old_rel_titles[tgt]] = cur_title
        r_clean = {'type': str(r['type']), 'target': tgt}
        if r.get('note'):
            r_clean['note'] = str(r['note'])
        if r.get('tier'):
            r_clean['tier'] = str(r['tier'])
        live_rels_fm.append(r_clean)
        live_rel_objs.append(cardfmt.Relation(r_clean['type'], tgt, cur_title, r_clean.get('note'), r_clean.get('tier')))

    # Also check any wikilink in fields that matches an alias of a renamed card
    all_current_titles = {c.title for c in snap.cards.values()}
    alias_to_title: dict[str, str] = {}
    for c in snap.cards.values():
        for al in (c.fm.get('aliases') or ()):
            if isinstance(al, str) and al.strip():
                alias_to_title.setdefault(al.strip(), c.title)
    for text_src in [fields.get('essence') or '', *(fields.get('propositions') or ()),
                     fields.get('intuition') or '', *(fields.get('confusions') or ())]:
        for m in _WIKI_LINK_RE.finditer(str(text_src)):
            t_ref = m.group(1).strip()
            if t_ref not in all_current_titles and t_ref not in title_renames and t_ref in alias_to_title:
                title_renames[t_ref] = alias_to_title[t_ref]

    updated_fields = {
        'essence': _update_wikilinks_in_text(str(fields.get('essence') or ''), title_renames),
        'propositions': [_update_wikilinks_in_text(str(p), title_renames) for p in (fields.get('propositions') or ())],
        'intuition': (_update_wikilinks_in_text(str(fields['intuition']), title_renames)
                      if fields.get('intuition') else None),
        'confusions': [_update_wikilinks_in_text(str(c), title_renames) for c in (fields.get('confusions') or ())],
        'flashcards': [
            {
                'q': _update_wikilinks_in_text(str(fc['q']), title_renames),
                'a': _update_wikilinks_in_text(str(fc['a']), title_renames),
            }
            for fc in (fields.get('flashcards') or ())
        ],
    }

    resolved_pillar_rec = current_pillars[resolved_pillar]
    if levels.is_flat(resolved_pillar_rec):
        stored_topic = None
    else:
        valid_topics = list(resolved_pillar_rec.get('topics') or ())
        orig_top = meta.get('topic')
        stored_topic = orig_top if orig_top in valid_topics else (valid_topics[0] if valid_topics else None)
    tags = [t for t in (meta.get('tags') or []) if not str(t).startswith('flashcards/')]
    tags.append(f'flashcards/{origin_domain}')

    restored_meta = {
        'id': origin_id,
        'title': origin_title,
        'kind': meta.get('kind') or 'concept',
        'domain': origin_domain,
        'pillar': resolved_pillar,
        **({'topic': stored_topic} if stored_topic is not None else {}),
        'tags': tags,
        'aliases': list(meta.get('aliases') or []),
        'sources': copy.deepcopy(list(meta.get('sources') or [])),
        'relations': live_rels_fm,
        'status': restored_status,
        'created': meta.get('created') or _now_iso(now)[:10],
    }
    origin_rerendered_bytes = cardfmt.render_card(
        restored_meta, updated_fields, live_rel_objs, language=lang, diagram=diagram,
    )

    # 6. Restore external relinks where external card still holds ``after``
    relink_updates: dict[str, tuple[str, str, bytes]] = {}
    affected_domains: set[str] = {canonical.domain, origin_domain}
    relinks_by_card: dict[str, list[dict]] = {}
    for rl in active_row.get('relinks') or ():
        cid = rl.get('card')
        if isinstance(cid, str) and cid in snap.cards:
            relinks_by_card.setdefault(cid, []).append(rl)
    for cid, rl_list in relinks_by_card.items():
        ext = snap.cards[cid]
        cur = ext.raw
        for rl in reversed(rl_list):
            cur = _invert_relink_on_bytes(cur, rl, before_title=origin_title, after_title=canonical.title)
        if cur != ext.raw:
            relink_updates[cid] = (ext.path, ext.sha256, cur)
            affected_domains.add(ext.domain)

    # 7. Remove pointers associated with this merge_id
    current_ptrs = pointer_store.load(root)
    remove_ptrs = tuple(
        (r['domain'], r['pillar'], r['into'])
        for r in current_ptrs
        if r.get('kind') == pointer_store.POINTER and r.get('merge_id') == merge_id
    )
    for p_dom, _, _ in remove_ptrs:
        affected_domains.add(p_dom)
    if canonical_return_move is not None:
        affected_domains.add(canonical_return_move.to_domain)

    # 8. Registry update restoring origin entry (and canonical's returned home when relocated)
    reg_change, _ = _registry_with_card(
        root, snap, origin_id, origin_path, restored_meta, canonical_reloc=canonical_reloc_reg,
    )

    tombstone = {
        'schema': SCHEMA,
        'merge_id': merge_id,
        'status': 'unmerged',
        'at': _now_iso(now),
        'by': by,
        'reason': reason,
    }

    return UnmergePlan(
        merge_id=merge_id,
        canonical_id=canon_id,
        canonical_path=canonical.path,
        canonical_before_sha=canonical.sha256,
        canonical_after_bytes=canon_after_bytes,
        canonical_after_path=canonical_after_path,
        canonical_return_move=canonical_return_move,
        origin_id=origin_id,
        origin_domain=origin_domain,
        origin_pillar=resolved_pillar,
        origin_path=origin_path,
        origin_render_bytes=origin_rerendered_bytes,
        origin_status=restored_status,
        pillar_remapped=pillar_remapped,
        pillar_fallback=pillar_fallback,
        relink_updates=relink_updates,
        remove_pointers=remove_ptrs,
        tombstone=tombstone,
        conflicts=tuple(conflicts),
        warnings=tuple(warnings),
        affected_domains=tuple(sorted(affected_domains)),
        registry_after_bytes=reg_change.after if reg_change is not None else None,
        registry_before_sha=reg_change.before_sha256 if reg_change is not None else None,
    )


def _migrate_review_progress(root: Path, canonical_id: str, origin_id: str, *,
                             domain: str, merge_id: str, now: datetime | None = None) -> bool:
    """Append a ``mode="migrate"`` review event moving ``(domain, canonical_id)`` -> ``(domain, origin_id)``."""
    from . import reviews
    if not reviews.available():
        return False
    rdir = reviews.review_dir(root)
    if not rdir.exists():
        return False
    rr = reviews._registry()
    if not hasattr(rr, 'migrate_progress'):
        return False
    return bool(rr.migrate_progress(
        rdir, from_card=canonical_id, to_card=origin_id, domain=domain,
        device=rr.default_device_id(), now=now or reviews.now_local(),
        reason=f'unmerge {merge_id}', cache_dir=reviews.cache_dir(root),
    ))


def unmerge(
    root: Path | str,
    merge_id: str,
    *,
    apply: bool = False,
    force_keep: bool = False,
    by: str = 'sb unmerge',
    reason: str = '',
    job_id: str | None = None,
    snapshot: Snapshot | None = None,
    now: datetime | None = None,
) -> UnmergeResult:
    """Plan (``apply=False``) or execute (``apply=True``) a T3 evolution-safe unmerge."""
    root = Path(root)
    snap = snapshot or read_snapshot(root)
    lay = snap.layout or layouts.of(root)
    uplan = plan_unmerge(
        root, merge_id, force_keep=force_keep, by=by, reason=reason, snapshot=snap, now=now,
    )
    effective_job_id = job_id or f'unmerge-{merge_id}'

    extra_changes: list[Change] = []
    if uplan.canonical_return_move is not None:
        # Combine placement return move with inverted canonical body in the same atomic transaction
        extra_changes.append(Change(uplan.canonical_after_path, None, uplan.canonical_after_bytes))
    elif uplan.canonical_after_bytes != snap.cards[uplan.canonical_id].raw:
        extra_changes.append(Change(uplan.canonical_path, uplan.canonical_before_sha, uplan.canonical_after_bytes))
    extra_changes.append(Change(uplan.origin_path, None, uplan.origin_render_bytes))
    for _, (rpath, rbefore, rafter) in sorted(uplan.relink_updates.items()):
        extra_changes.append(Change(rpath, rbefore, rafter))
    if uplan.registry_after_bytes is not None:
        extra_changes.append(Change(lay.registry, uplan.registry_before_sha, uplan.registry_after_bytes))
    extra_changes.append(append_ledger_change(root, [uplan.tombstone]))

    pplan = placement.PlacementPlan(
        moves=(uplan.canonical_return_move,) if uplan.canonical_return_move is not None else (),
        remove_pointers=uplan.remove_pointers,
        reason=f'unmerge {merge_id}: restore {uplan.origin_id} from {uplan.canonical_id}',
        rebuild_entries=True,
        rebuild_all_mocs=False,
        affected_domains=uplan.affected_domains,
    )
    pres = placement.apply(
        root, pplan, job_id=effective_job_id, extra_changes=extra_changes,
        check_invariants=True, dry_run=not apply, snapshot=snap,
        record_log=bool(uplan.canonical_return_move is not None),
    )

    review_migrated = False
    if apply:
        review_migrated = _migrate_review_progress(
            root, uplan.canonical_id, uplan.origin_id,
            domain=uplan.origin_domain, merge_id=merge_id, now=now,
        )

    returned_info = (
        {
            'domain': uplan.canonical_return_move.to_domain,
            'pillar': uplan.canonical_return_move.to_pillar,
            'topic': uplan.canonical_return_move.to_topic,
            'path': uplan.canonical_after_path,
        }
        if uplan.canonical_return_move is not None
        else None
    )

    return UnmergeResult(
        status='applied' if apply else 'planned',
        merge_id=merge_id,
        job_id=pres.job_id,
        canonical_id=uplan.canonical_id,
        origin_id=uplan.origin_id,
        origin_domain=uplan.origin_domain,
        origin_pillar=uplan.origin_pillar,
        origin_path=uplan.origin_path,
        origin_status=uplan.origin_status,
        canonical_returned_to=returned_info,
        pillar_remapped=uplan.pillar_remapped,
        pillar_fallback=uplan.pillar_fallback,
        conflicts_kept=uplan.conflicts,
        warnings=uplan.warnings,
        review_migrated=review_migrated,
        changed_files=pres.changed_files,
        paths=pres.paths,
        rollback=pres.rollback,
    )
