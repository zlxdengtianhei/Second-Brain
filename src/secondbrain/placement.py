"""Single authoritative location executor for SecondBrain (`placement`).

Every change to where a card, pointer, or pillar lives goes through this module:
card frontmatter (``domain``/``pillar``/``topic`` and ``flashcards/<domain>`` tag),
``notes_registry.json``, taxonomy YAML, ``pointers.jsonl`` (moving pointers on split
or renamed pillars and removing self-pointers when a card moves into a domain that
pointed to it), generated MOC/HOME/review pages, and append-only
``_data/secondbrain/placement_log.jsonl``.

Before any transaction commits, :func:`verify_invariants` checks I1–I7 on the
in-memory post-snapshot. Any violation raises :class:`InvariantError` and aborts
the entire transaction without touching disk.
"""
from __future__ import annotations

import copy
import difflib
import json
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from . import cards as cardfmt
from . import jobs
from . import layout as layouts
from . import levels
from . import membership
from . import pointers as pointer_store
from .classification import projection_changes, snapshot_checks, writable_snapshot
from .curation import _serialise_taxonomy
from .flatten import referrers, stale_pages
from .moc import build_mocs
from .store import Change, Conflict, apply_changes, digest, read_bytes, read_state, write_json
from .vault import (
    DELETE,
    Card,
    Snapshot,
    parse_note,
    patch_frontmatter,
    pillars_of,
    placement_updates,
    read_snapshot,
    with_topic,
)

SCHEMA = 'sb.placement/1'
RECAP_INVALIDATIONS_REL = 'recap_invalidations.json'
_WIKI_LINK_RE = re.compile(r'\[\[([^\]|#^]+)')
_INLINE_CODE_RE = re.compile(r'`[^`\n]*`')
_FENCE_RE = re.compile(r'```.*?```', re.S)


# ---------------------------------------------------------------------------
# Public data structures & exceptions
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Move:
    """Move a canonical card to ``(to_domain, to_pillar[, to_topic])``."""

    card_id: str
    to_domain: str
    to_pillar: str
    to_topic: str | None = None


@dataclass(frozen=True)
class PointerMove:
    """Re-home an existing cross-domain pointer from ``old_pillar`` to ``new_pillar``."""

    domain: str
    old_pillar: str
    new_pillar: str
    into: str
    new_topic: str | None = None


@dataclass(frozen=True)
class InvariantViolation:
    """One structural invariant (I1–I7) failure."""

    code: str
    detail: str


class InvariantError(ValueError):
    """Raised before commit when one or more invariants I1–I7 fail."""

    def __init__(self, violations: Sequence[InvariantViolation]):
        self.violations = list(violations)
        lines = '\n'.join(f'- [{v.code}] {v.detail}' for v in self.violations)
        super().__init__(f'Placement aborted by invariant check ({len(self.violations)} violation(s)):\n{lines}')


@dataclass(frozen=True)
class PlacementPlan:
    """Declarative placement transaction plan."""

    moves: tuple[Move, ...] = ()
    pointer_moves: tuple[PointerMove, ...] = ()
    add_pillars: tuple[dict, ...] = ()
    remove_pillars: tuple[tuple[str, str], ...] = ()
    add_pointers: tuple[dict, ...] = ()
    remove_pointers: tuple[tuple[str, str, str], ...] = ()
    taxonomy_overrides: dict[str, dict] = field(default_factory=dict)
    catalog_override: dict | None = None
    pillar_map: dict[str, dict[str, object]] = field(default_factory=dict)
    reason: str = ''
    evidence: tuple[str, ...] = ()
    rebuild_entries: bool = True
    review_page_mode: str = 'if_exists'  # 'if_exists' | 'always' | 'none'
    rebuild_all_mocs: bool = True
    affected_domains: tuple[str, ...] | None = None
    keep_records: tuple[dict, ...] = ()
    touched_pillars: tuple[tuple[str, str], ...] = ()
    strict_invariants: bool = False
    only_placement_lines: bool = False
    #: what a change of the page structure did (sections, pillar groups, retired entries) and why; a plan that only
    #: edits the taxonomy is logged when it carries these, so "why did this page change" has an answer
    structure: tuple[dict, ...] = ()


@dataclass(frozen=True)
class PlacementResult:
    """Result of planning or applying a :class:`PlacementPlan`."""

    status: str  # 'planned' | 'applied' | 'unchanged'
    job_id: str
    changed_files: int
    paths: tuple[str, ...]
    moves: tuple[dict, ...]
    pointer_moves: tuple[dict, ...]
    removed_self_pointers: tuple[dict, ...]
    pillar_map: dict[str, dict[str, object]]
    pages_written: int
    pages_removed: tuple[str, ...]
    entry_pages_written: tuple[str, ...]
    projection_metrics: dict
    projection_issues: tuple[dict, ...]
    log_entry: dict | None = None
    rollback: str | None = None
    job_state: dict | None = None


@dataclass
class _Staged:
    snapshot: Snapshot
    projected: Snapshot
    pointers_after: list[dict]
    changes: list[Change]
    checks: dict
    projection: object
    pages_written: int
    pages_removed: list[str]
    entry_pages_written: list[str]
    moved_records: list[dict]
    pointer_move_records: list[dict]
    removed_self_pointers: list[dict]
    pillar_map: dict[str, dict[str, object]]
    log_entry: dict | None
    touched_pillars: set[tuple[str, str]]
    affected_domains: set[str]


# ---------------------------------------------------------------------------
# Extension seam: relocate hooks
# ---------------------------------------------------------------------------
RelocateHook = Callable[[Path, PlacementResult], None]
_RELOCATE_HOOKS: list[RelocateHook] = []


def register_relocate_hook(hook: RelocateHook) -> None:
    """Register a post-commit hook invoked after every applied placement."""
    if hook not in _RELOCATE_HOOKS:
        _RELOCATE_HOOKS.append(hook)


def unregister_relocate_hook(hook: RelocateHook) -> None:
    """Remove a previously registered post-commit hook."""
    if hook in _RELOCATE_HOOKS:
        _RELOCATE_HOOKS.remove(hook)


def _invalidate_explain_recaps(root: Path, result: PlacementResult) -> None:
    """Built-in hook: mark explain pillar recaps stale for every pillar touched by a relocation."""
    touched: set[tuple[str, str]] = set()
    for m in result.moves:
        if m.get('from_domain') and m.get('from_pillar'):
            touched.add((m['from_domain'], m['from_pillar']))
        if m.get('to_domain') and m.get('to_pillar'):
            touched.add((m['to_domain'], m['to_pillar']))
    for pm in result.pointer_moves:
        if pm.get('domain') and pm.get('old_pillar'):
            touched.add((pm['domain'], pm['old_pillar']))
        if pm.get('domain') and pm.get('new_pillar'):
            touched.add((pm['domain'], pm['new_pillar']))
    for dom, mapping in (result.pillar_map or {}).items():
        for old_p, new_p in mapping.items():
            touched.add((dom, old_p))
            if isinstance(new_p, str):
                touched.add((dom, new_p))
            elif isinstance(new_p, list):
                for p in new_p:
                    if isinstance(p, str):
                        touched.add((dom, p))
    if not touched:
        return
    try:
        raw = read_state(root, RECAP_INVALIDATIONS_REL)
        data = json.loads(raw.decode('utf-8')) if raw else {}
        if not isinstance(data, dict):
            data = {}
        now = datetime.now(timezone.utc).isoformat(timespec='microseconds')
        for dom, pil in sorted(touched):
            data[f'{dom}|{pil}'] = now
        write_json(root, RECAP_INVALIDATIONS_REL, data)
    except (OSError, ValueError):
        pass


register_relocate_hook(_invalidate_explain_recaps)


def load_recap_invalidations(root: Path) -> dict[tuple[str, str], str]:
    """Read ``{(domain, pillar): iso_timestamp}`` invalidated by placement moves."""
    if root is None:
        return {}
    try:
        raw = read_state(Path(root), RECAP_INVALIDATIONS_REL)
    except (OSError, ValueError):
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode('utf-8'))
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[tuple[str, str], str] = {}
    for k, v in data.items():
        if isinstance(k, str) and '|' in k and isinstance(v, str):
            dom, pil = k.split('|', 1)
            out[(dom, pil)] = v
    return out


# ---------------------------------------------------------------------------
# Placement log & cross-time pillar resolution (T3 unmerge seam)
# ---------------------------------------------------------------------------
def load_log(root: Path) -> list[dict]:
    """Read every valid ``sb.placement/1`` entry from ``_data/secondbrain/placement_log.jsonl``."""
    raw = read_bytes(Path(root), layouts.of(root).placement_log)
    if not raw:
        return []
    out: list[dict] = []
    for line in raw.decode('utf-8').splitlines():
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


def _append_log_change(root: Path, entry: dict) -> Change:
    rel = layouts.of(root).placement_log
    before = read_bytes(root, rel)
    line = (json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n').encode('utf-8')
    after = (before or b'') + line
    return Change(rel, None if before is None else digest(before), after)


def resolve_pillar(root: Path, domain: str, old_pillar: str, *,
                   card_id: str | None = None, snapshot: Snapshot | None = None) -> str | None:
    """Trace ``(domain, old_pillar)`` through ``placement_log.jsonl`` to its current surviving pillar.

    Handles chained renames/splits across time (T1 → T2 → T3):
    - If ``card_id`` is provided, prefers the exact move/pointer_move for that card;
    - Otherwise follows ``pillar_map[domain]`` (1-to-1 string or 1-to-many split list);
    - Returns ``None`` if the traced pillar no longer exists in the domain's taxonomy.
    """
    snap = snapshot or read_snapshot(Path(root))
    current_pillars = set(pillars_of(snap, domain))
    entries = load_log(Path(root))

    cur: str | None = old_pillar
    for entry in entries:
        if cur is None:
            break
        # 1. Exact per-card trace if requested
        if card_id is not None:
            matched = None
            for m in entry.get('moves') or ():
                if (isinstance(m, dict) and m.get('card_id') == card_id
                        and m.get('from_domain') == domain and m.get('from_pillar') == cur
                        and m.get('to_domain') == domain and isinstance(m.get('to_pillar'), str)):
                    matched = m['to_pillar']
            if matched is None:
                for pm in entry.get('pointer_moves') or ():
                    if (isinstance(pm, dict) and pm.get('into') == card_id
                            and pm.get('domain') == domain and pm.get('old_pillar') == cur
                            and isinstance(pm.get('new_pillar'), str)):
                        matched = pm['new_pillar']
            if matched is not None:
                cur = matched
                continue

        # 2. Pillar-level map trace
        dmap = (entry.get('pillar_map') or {}).get(domain)
        if isinstance(dmap, dict) and cur in dmap:
            mapped = dmap[cur]
            if isinstance(mapped, str):
                cur = mapped
            elif isinstance(mapped, list) and mapped:
                surviving = [p for p in mapped if isinstance(p, str) and p in current_pillars]
                cur = surviving[0] if surviving else (mapped[0] if isinstance(mapped[0], str) else None)
            else:
                cur = None

    if cur is not None and cur in current_pillars:
        return cur
    return None


# ---------------------------------------------------------------------------
# Invariant verification (I1–I7)
# ---------------------------------------------------------------------------
def _dangling_wikilinks(snapshot: Snapshot, *, root: Path | None = None,
                        written_files: Mapping[str, bytes] | None = None) -> list[tuple[str, str]]:
    """Return ``[(card_id, target)]`` for unresolved ``[[Title]]`` wikilinks in card bodies."""
    known_titles: set[str] = set()
    known_stems: set[str] = set()
    known_paths: set[str] = set()
    for c in snapshot.cards.values():
        if c.title:
            known_titles.add(c.title)
        for alias in (c.fm.get('aliases') or ()):
            if isinstance(alias, str) and alias.strip():
                known_titles.add(alias.strip())
        stem = c.path.rsplit('/', 1)[-1].removesuffix('.md')
        known_stems.add(stem)
        known_paths.add(c.path.removesuffix('.md'))
    if written_files:
        for rel in written_files:
            known_paths.add(rel.removesuffix('.md'))
            known_stems.add(rel.rsplit('/', 1)[-1].removesuffix('.md'))

    broken: list[tuple[str, str]] = []
    for cid, card in sorted(snapshot.cards.items()):
        text = _FENCE_RE.sub('', card.body or '')
        text = _INLINE_CODE_RE.sub('', text)
        for raw_target in _WIKI_LINK_RE.findall(text):
            target = raw_target.strip()
            if not target:
                continue
            norm = target.removesuffix('.md').lstrip('/')
            if norm in known_titles or norm in known_stems or norm in known_paths:
                continue
            if root is not None:
                if (Path(root) / (norm + '.md')).is_file() or (Path(root) / norm).is_file():
                    continue
            broken.append((cid, target))
    return broken


def _unclassified_cards(snapshot: Snapshot) -> set[str]:
    bad: set[str] = set()
    for cid, card in snapshot.cards.items():
        p = card.fm.get('pillar')
        t = card.fm.get('topic')
        pillars = pillars_of(snapshot, card.domain)
        if not p or not t or p not in pillars:
            bad.add(cid)
            continue
        p_topics = set(pillars[p].get('topics') or ())
        if t not in p_topics:
            bad.add(cid)
    return bad


def _registry_drift_cards(snapshot: Snapshot) -> set[str]:
    """Return card ids whose ``notes_registry.json`` entry already disagrees with card frontmatter."""
    drifted: set[str] = set()
    reg = snapshot.registry if isinstance(snapshot.registry, dict) else {}
    notes = reg.get('notes') if isinstance(reg.get('notes'), list) else None
    if not notes:
        return drifted
    reg_by_id = {n['id']: n for n in notes if isinstance(n, dict) and isinstance(n.get('id'), str)}
    for cid, card in snapshot.cards.items():
        note = reg_by_id.get(cid)
        if note is None:
            continue
        if ('domain' in note and note['domain'] != card.domain) or (
            'path' in note and note['path'] != card.path
        ) or ('pillar' in note and note['pillar'] != card.fm.get('pillar')):
            drifted.add(cid)
            continue
        stored_topic = levels.stored_topic(card.fm.get('pillar'), card.fm.get('topic'))
        if 'topic' in note and stored_topic is not None and note['topic'] != stored_topic:
            drifted.add(cid)
    return drifted


def baseline_exemptions(snapshot: Snapshot, *, root: Path | None = None) -> tuple[set[str], set[tuple[str, str]], set[str]]:
    """Pre-existing vault issues before a transaction: ``(unclassified, dangling_links, registry_drift)``."""
    return (
        _unclassified_cards(snapshot),
        set(_dangling_wikilinks(snapshot, root=root)),
        _registry_drift_cards(snapshot),
    )


def verify_invariants(
    snapshot: Snapshot,
    pointer_rows: Sequence[dict] | None = None,
    *,
    before_digests: Mapping[str, str] | None = None,
    touched_pillars: Iterable[tuple[str, str]] = (),
    expected_card_ids: Iterable[str] | None = None,
    kept_pillars: Iterable[tuple[str, str]] = (),
    allowed_unclassified: Iterable[str] = (),
    allowed_dangling_links: Iterable[tuple[str, str]] = (),
    allowed_registry_drift: Iterable[str] = (),
    projection=None,
    root: Path | None = None,
    removed_pages: Sequence[str] = (),
    written_files: Mapping[str, bytes] | None = None,
) -> list[InvariantViolation]:
    """Mechanically check invariants I1–I7 on ``(snapshot, pointer_rows)``.

    Returns an empty list when all invariants hold; otherwise lists every violation found.
    """
    violations: list[InvariantViolation] = []
    rows = list(pointer_rows) if pointer_rows is not None else (
        pointer_store.load(snapshot.root) if getattr(snapshot, 'root', None) else []
    )
    allowed_uncls = set(allowed_unclassified)
    allowed_links = set(allowed_dangling_links)
    allowed_drift = set(allowed_registry_drift)
    kept_set = set(kept_pillars)

    # -- I1: Card conservation, content_digest invariance, unclassified == 0 --
    if expected_card_ids is not None:
        exp = set(expected_card_ids)
        cur = set(snapshot.cards)
        if cur != exp:
            missing = sorted(exp - cur)
            extra = sorted(cur - exp)
            violations.append(InvariantViolation(
                'I1_card_set_changed',
                f'card id set changed (missing={missing[:5]}, extra={extra[:5]})',
            ))

    if before_digests is not None:
        for cid, old_dig in sorted(before_digests.items()):
            card = snapshot.cards.get(cid)
            if card is None:
                violations.append(InvariantViolation('I1_card_missing', f'card {cid} disappeared'))
                continue
            if card.raw:
                try:
                    new_dig = cardfmt.content_digest(card.raw)
                except Exception as exc:
                    violations.append(InvariantViolation('I1_digest_error', f'{cid}: {exc}'))
                    continue
                if new_dig != old_dig:
                    violations.append(InvariantViolation(
                        'I1_content_digest_changed',
                        f'card {cid} content_digest changed ({old_dig[:12]} -> {new_dig[:12]})',
                    ))

    uncls = sorted(_unclassified_cards(snapshot) - allowed_uncls)
    if uncls:
        violations.append(InvariantViolation(
            'I1_unclassified',
            f'{len(uncls)} unclassified/invalid card(s): {uncls[:8]}',
        ))

    # -- I2: notes_registry.json consistent with frontmatter --
    reg = snapshot.registry if isinstance(snapshot.registry, dict) else {}
    notes = reg.get('notes') if isinstance(reg.get('notes'), list) else None
    if notes:
        reg_by_id = {n['id']: n for n in notes if isinstance(n, dict) and isinstance(n.get('id'), str)}
        for cid, card in sorted(snapshot.cards.items()):
            if cid in allowed_drift:
                continue
            note = reg_by_id.get(cid)
            if note is None:
                continue
            if 'domain' in note and note['domain'] != card.domain:
                violations.append(InvariantViolation(
                    'I2_registry_mismatch',
                    f'{cid}: registry domain {note["domain"]!r} != card domain {card.domain!r}',
                ))
            if 'path' in note and note['path'] != card.path:
                violations.append(InvariantViolation(
                    'I2_registry_mismatch',
                    f'{cid}: registry path {note["path"]!r} != card path {card.path!r}',
                ))
            if 'pillar' in note and note['pillar'] != card.fm.get('pillar'):
                violations.append(InvariantViolation(
                    'I2_registry_mismatch',
                    f'{cid}: registry pillar {note["pillar"]!r} != card pillar {card.fm.get("pillar")!r}',
                ))
            stored_topic = levels.stored_topic(card.fm.get('pillar'), card.fm.get('topic'))
            if 'topic' in note and stored_topic is not None and note['topic'] != stored_topic:
                violations.append(InvariantViolation(
                    'I2_registry_mismatch',
                    f'{cid}: registry topic {note["topic"]!r} != card topic {stored_topic!r}',
                ))

    # -- I3: Pointer validity (into exists, (domain, pillar) in taxonomy, no self-pointer, no dup keys) --
    seen_ptr_keys: set[tuple] = set()
    for row in rows:
        if not isinstance(row, dict) or row.get('kind') != pointer_store.POINTER:
            violations.append(InvariantViolation('I3_pointer_invalid_kind', f'non-pointer row: {row!r}'))
            continue
        k = pointer_store.key(row)
        if k in seen_ptr_keys:
            violations.append(InvariantViolation('I3_pointer_duplicate_key', f'duplicate pointer key: {k!r}'))
        seen_ptr_keys.add(k)
        cid = row.get('into')
        dom = row.get('domain')
        pil = row.get('pillar')
        card = snapshot.cards.get(cid) if isinstance(cid, str) else None
        if card is None:
            violations.append(InvariantViolation('I3_pointer_dangling_into', f'pointer target missing: {cid!r}'))
        elif card.domain == dom:
            violations.append(InvariantViolation(
                'I3_pointer_self',
                f'self-pointer: card {cid} already has home domain {dom!r}',
            ))
        dom_pillars = pillars_of(snapshot, dom) if isinstance(dom, str) else {}
        if not isinstance(pil, str) or pil not in dom_pillars:
            violations.append(InvariantViolation(
                'I3_pointer_invalid_pillar',
                f'pointer ({dom!r}, {pil!r}) -> {cid!r} not in domain taxonomy',
            ))

    # -- I4: pointer_pillar_missing == 0 (via MOC projection) --
    proj = projection if projection is not None else build_mocs(snapshot, pointers=rows)
    for issue in proj.issues:
        if issue.get('code') == 'pointer_pillar_missing':
            violations.append(InvariantViolation(
                'I4_pointer_pillar_missing',
                f'pointer_pillar_missing for card={issue.get("card")!r} domain={issue.get("domain")!r} '
                f'pillar={issue.get("pillar")!r}',
            ))

    # -- I5: Zero dangling [[Title]] wikilinks + zero referrers to removed pages --
    broken = [pair for pair in _dangling_wikilinks(snapshot, root=root or getattr(snapshot, 'root', None),
                                                   written_files=written_files)
              if pair not in allowed_links]
    if broken:
        sample = ', '.join(f'{cid} -> [[{t}]]' for cid, t in broken[:5])
        violations.append(InvariantViolation(
            'I5_dangling_wikilink',
            f'{len(broken)} dangling wikilink(s): {sample}',
        ))

    if removed_pages and (root or getattr(snapshot, 'root', None)):
        linked = referrers(root or snapshot.root, list(removed_pages), dict(written_files or {}))
        if linked:
            shown = '; '.join(f'{page} <- {", ".join(files)}' for page, files in linked.items())
            violations.append(InvariantViolation('I5_removed_page_referrer', f'removed pages still referenced: {shown}'))

    # -- I6: a page the plan touched is not left where only a split or a new domain could answer its lines
    #    (secondbrain.pagelines.beyond_sections), unless a keep record names it: a page sections can still hold is
    #    the cheaper step's to finish (`sb regroup` sections it next); `sb regroup` itself checks its own decision
    #    against the lines exactly --
    touched_set = set(touched_pillars)
    if touched_set:
        from .moc import page_plan
        from .pagelines import beyond_sections, grouped_capacity, over_line, whole
        doms = sorted({d for d, _ in touched_set})
        for page in whole(page_plan(snapshot, pointers=rows, domains=doms)):
            if page.kind not in ('pillar', 'map'):
                continue
            for dom in page.domains:
                key = (dom, page.pillar)  # a map's root page is (domain, None)
                if key not in touched_set or key in kept_set or not beyond_sections(page):
                    continue
                shown = ', '.join(f"{x['line']} {x['value']} > {x['limit']}" for x in over_line(page)[:3])
                violations.append(InvariantViolation(
                    'I6_touched_page_beyond_sections',
                    f'touched page {page.path!r} ({key!r}) lists {page.items} items, more than sections can hold '
                    f'({grouped_capacity()}), and is past its lines without a keep record: {shown}',
                ))

    # -- I7: Entry reachable card set == membership.members for every built MOC --
    catalog_domains = (snapshot.catalog or {}).get('domains') or {}
    mocs_metrics = (proj.metrics or {}).get('mocs') or {}
    moc_files_text = {k: v.decode('utf-8', errors='replace') for k, v in (proj.files or {}).items()}
    for moc_title, m_info in mocs_metrics.items():
        moc_doms = m_info.get('domains') or []
        expected_ids = {
            m.card_id for d in moc_doms for m in membership.members(snapshot, rows, domain=d)
            if m.card_id in snapshot.cards
        }
        # Collect every card path linked in this MOC's generated pages
        moc_root = m_info.get('root', '')
        moc_dir = moc_root[:-3] + '/' if moc_root.endswith('.md') else ''
        relevant_text = '\n'.join(
            txt for rel, txt in moc_files_text.items()
            if rel == moc_root or (moc_dir and rel.startswith(moc_dir))
        )
        missing_reach = [
            cid for cid in sorted(expected_ids)
            if snapshot.cards[cid].path not in relevant_text
        ]
        if missing_reach:
            violations.append(InvariantViolation(
                'I7_reachability_mismatch',
                f'MOC {moc_title!r} missing {len(missing_reach)} member(s) in rendered pages: {missing_reach[:5]}',
            ))

    return violations


# ---------------------------------------------------------------------------
# Planning & staging
# ---------------------------------------------------------------------------
def plan(
    snapshot: Snapshot,
    *,
    moves: Sequence[Move] = (),
    pointer_moves: Sequence[PointerMove] = (),
    add_pillars: Sequence[dict] = (),
    remove_pillars: Sequence[tuple[str, str]] = (),
    add_pointers: Sequence[dict] = (),
    remove_pointers: Sequence[tuple[str, str, str]] = (),
    taxonomy_overrides: Mapping[str, dict] | None = None,
    catalog_override: dict | None = None,
    pillar_map: Mapping[str, Mapping[str, object]] | None = None,
    reason: str = '',
    evidence: Sequence[str] = (),
    rebuild_entries: bool = True,
    review_page_mode: str = 'if_exists',
    rebuild_all_mocs: bool = True,
    affected_domains: Sequence[str] | None = None,
    keep_records: Sequence[dict] = (),
    touched_pillars: Sequence[tuple[str, str]] = (),
    strict_invariants: bool = False,
    only_placement_lines: bool = False,
    structure: Sequence[dict] = (),
) -> PlacementPlan:
    """Validate basic plan shapes against ``snapshot`` and return a :class:`PlacementPlan`."""
    catalog = catalog_override if catalog_override is not None else (snapshot.catalog or {})
    domains = catalog.get('domains') or {}
    seen_cards: set[str] = set()
    for m in moves:
        if m.card_id not in snapshot.cards:
            raise ValueError(f'no card {m.card_id}')
        if m.card_id in seen_cards:
            raise ValueError(f'card {m.card_id} appears twice in placement moves')
        seen_cards.add(m.card_id)
        if m.to_domain not in domains:
            raise ValueError(f'unknown target domain: {m.to_domain}')
    return PlacementPlan(
        moves=tuple(moves),
        pointer_moves=tuple(pointer_moves),
        add_pillars=tuple(dict(p) for p in add_pillars),
        remove_pillars=tuple(remove_pillars),
        add_pointers=tuple(dict(p) for p in add_pointers),
        remove_pointers=tuple(remove_pointers),
        taxonomy_overrides={k: copy.deepcopy(v) for k, v in (taxonomy_overrides or {}).items()},
        catalog_override=copy.deepcopy(catalog_override) if catalog_override is not None else None,
        pillar_map={d: dict(mp) for d, mp in (pillar_map or {}).items()},
        reason=reason,
        evidence=tuple(evidence),
        rebuild_entries=rebuild_entries,
        review_page_mode=review_page_mode,
        rebuild_all_mocs=rebuild_all_mocs,
        affected_domains=tuple(affected_domains) if affected_domains is not None else None,
        keep_records=tuple(dict(k) for k in keep_records),
        touched_pillars=tuple(touched_pillars),
        strict_invariants=strict_invariants,
        only_placement_lines=only_placement_lines,
        structure=tuple(dict(x) for x in structure),
    )


def _only_placement_lines(before: bytes, after: bytes) -> bool:
    a, b = before.decode('utf-8').splitlines(), after.decode('utf-8').splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        if not all(line.split(':', 1)[0] in ('pillar', 'topic') for line in a[i1:i2] + b[j1:j2]):
            return False
    return True


def _apply_taxonomy_edits(snapshot: Snapshot, p: PlacementPlan, catalog: dict) -> dict[str, dict]:
    """Compute updated taxonomies per MOC title from ``taxonomy_overrides``, ``add_pillars``, ``remove_pillars``."""
    domains_meta = catalog.get('domains') or {}
    updated_tax: dict[str, dict] = {}
    for moc_title, tax in p.taxonomy_overrides.items():
        updated_tax[moc_title] = copy.deepcopy(tax)

    def ensure_tax(domain: str) -> tuple[str, dict]:
        meta = domains_meta.get(domain)
        if not isinstance(meta, dict) or not meta.get('moc'):
            raise ValueError(f'domain {domain!r} has no MOC in catalog')
        moc_title = meta['moc']
        if moc_title not in updated_tax:
            base = snapshot.taxonomies.get(moc_title)
            if not isinstance(base, dict) or not isinstance(base.get('pillars'), list):
                raise ValueError(f'map {moc_title!r} has no taxonomy file')
            updated_tax[moc_title] = copy.deepcopy(base)
        return moc_title, updated_tax[moc_title]

    for spec in p.add_pillars:
        dom = spec['domain']
        name = spec['name'].strip()
        why = (spec.get('why') or '').strip()
        _moc, tax = ensure_tax(dom)
        existing = [x for x in tax['pillars'] if isinstance(x, dict) and x.get('name') == name]
        if existing:
            if why:
                existing[0]['why'] = why
            continue
        max_order = max((int(x.get('order') or 0) for x in tax['pillars'] if isinstance(x, dict)), default=0)
        order = spec.get('order') if isinstance(spec.get('order'), int) else max_order + 1
        entry = {'name': name, 'order': order, 'why': why or name,
                 'topics': list(spec.get('topics') or [name]),
                 **({'group': spec['group']} if spec.get('group') else {})}
        tax['pillars'].append(entry)

    for dom, name in p.remove_pillars:
        _moc, tax = ensure_tax(dom)
        tax['pillars'] = [x for x in tax['pillars'] if not (isinstance(x, dict) and x.get('name') == name)]

    # Normalize topics on edited taxonomies
    for moc_title, tax in list(updated_tax.items()):
        for pillar in tax.get('pillars') or ():
            if isinstance(pillar, dict) and isinstance(pillar.get('name'), str):
                pillar['topics'] = levels.pillar_topics(pillar)
    return updated_tax


def _relocated_card_bytes(card: Card, move: Move, target_pillars: dict, *, only_placement_lines: bool = False) -> tuple[bytes, dict, str]:
    """Patch a card's frontmatter for ``move``; body stays byte-identical."""
    target_pillar_obj = target_pillars.get(move.to_pillar)
    if move.to_topic is not None:
        topic_val = move.to_topic
    elif target_pillar_obj is not None and levels.is_flat(target_pillar_obj):
        topic_val = move.to_pillar
    else:
        topic_val = card.fm.get('topic') or move.to_pillar

    patches = placement_updates(move.to_pillar, topic_val)
    if move.to_domain != card.domain:
        patches['domain'] = move.to_domain
        old_tag = f'flashcards/{card.domain}'
        tags = card.fm.get('tags')
        if isinstance(tags, list):
            swapped = [f'flashcards/{move.to_domain}' if t == old_tag else t for t in tags]
            if swapped != tags:
                patches['tags'] = swapped
        elif tags == old_tag:
            patches['tags'] = f'flashcards/{move.to_domain}'

    raw = patch_frontmatter(card.raw, patches)
    fm, body = parse_note(raw)
    if body != card.body:
        raise ValueError(f'placement would change card body: {card.id}')
    if only_placement_lines and move.to_domain == card.domain:
        stored, _ = parse_note(card.raw)
        if ({k: v for k, v in stored.items() if k not in ('pillar', 'topic')}
                != {k: v for k, v in fm.items() if k not in ('pillar', 'topic')}
                or not _only_placement_lines(card.raw, raw)):
            raise ValueError(f'the move would change more of the card than its pillar line: {card.id}')
    return raw, fm, body


def _stage(
    root: Path,
    p: PlacementPlan,
    *,
    snapshot: Snapshot | None = None,
    job_id: str | None = None,
    extra_changes: Sequence[Change] = (),
    check_invariants: bool = True,
    record_log: bool = True,
) -> _Staged:
    root = Path(root)
    lay = layouts.of(root)
    snap = snapshot or read_snapshot(root)
    writable_snapshot(snap)

    before_digests = {cid: cardfmt.content_digest(c.raw) for cid, c in snap.cards.items() if c.raw}
    before_unclassified = _unclassified_cards(snap) if not p.strict_invariants else set()
    before_dangling = set(_dangling_wikilinks(snap, root=root)) if not p.strict_invariants else set()
    before_drift = _registry_drift_cards(snap) if not p.strict_invariants else set()

    catalog_after = p.catalog_override if p.catalog_override is not None else snap.catalog
    updated_taxonomies = _apply_taxonomy_edits(snap, p, catalog_after)
    all_taxonomies = {**snap.taxonomies, **updated_taxonomies}
    temp_snap = replace(snap, catalog=catalog_after, taxonomies=all_taxonomies)

    changes: list[Change] = []

    # 1. Catalog change (e.g., domcreate)
    if p.catalog_override is not None:
        cat_before = read_bytes(root, lay.catalog)
        cat_after_bytes = (json.dumps(catalog_after, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        if cat_before != cat_after_bytes:
            changes.append(Change(lay.catalog, None if cat_before is None else digest(cat_before), cat_after_bytes))

    # 2. Taxonomy YAML changes
    for moc_title in sorted(updated_taxonomies):
        tax_rel = lay.taxonomy_path(moc_title)
        tax_before = read_bytes(root, tax_rel)
        tax_after = _serialise_taxonomy(updated_taxonomies[moc_title])
        if tax_before != tax_after:
            changes.append(Change(tax_rel, None if tax_before is None else digest(tax_before), tax_after))

    # 3. Card moves (same-domain pillar/topic updates + cross-domain file moves)
    updated_cards = dict(snap.cards)
    moved_records: list[dict] = []
    affected_domains: set[str] = set(p.affected_domains or ())
    touched_pillars: set[tuple[str, str]] = set(p.touched_pillars)
    planned_dest_paths: set[str] = set()

    for move in p.moves:
        card = snap.cards[move.card_id]
        dest_pillars = pillars_of(temp_snap, move.to_domain)
        if move.to_pillar not in dest_pillars:
            raise ValueError(f'target pillar {move.to_pillar!r} not in domain {move.to_domain!r} taxonomy')
        new_raw, new_fm, new_body = _relocated_card_bytes(
            card, move, dest_pillars, only_placement_lines=p.only_placement_lines,
        )
        new_path = (lay.card_path(move.to_domain, card.path.rsplit('/', 1)[1])
                    if move.to_domain != card.domain else card.path)
        if move.to_domain != card.domain:
            if new_path in planned_dest_paths or read_bytes(root, new_path) is not None:
                raise Conflict(f'Move target exists already: {new_path}')
            planned_dest_paths.add(new_path)
            changes.append(Change(new_path, None, new_raw))
            changes.append(Change(card.path, card.sha256, None))
        elif new_raw != card.raw:
            changes.append(Change(card.path, card.sha256, new_raw))

        updated_cards[card.id] = replace(
            card,
            path=new_path,
            domain=move.to_domain,
            raw=new_raw,
            fm=with_topic(new_fm, dest_pillars),
            body=new_body,
            sha256=digest(new_raw),
        )
        moved_records.append({
            'card_id': card.id,
            'from_domain': card.domain,
            'from_pillar': card.fm.get('pillar'),
            'to_domain': move.to_domain,
            'to_pillar': move.to_pillar,
            'to_topic': updated_cards[card.id].fm.get('topic'),
        })
        affected_domains.update({card.domain, move.to_domain})
        if card.fm.get('pillar'):
            touched_pillars.add((card.domain, card.fm['pillar']))
        touched_pillars.add((move.to_domain, move.to_pillar))

    # 4. notes_registry.json updates
    registry_after_dict = copy.deepcopy(snap.registry) if isinstance(snap.registry, dict) else {}
    registry_raw = read_bytes(root, lay.registry)
    if registry_raw is not None and p.moves:
        data = json.loads(registry_raw)
        notes = data.get('notes') if isinstance(data, dict) else None
        if isinstance(notes, list):
            index = {n['id']: i for i, n in enumerate(notes) if isinstance(n, dict) and isinstance(n.get('id'), str)}
            reg_changed = False
            for move in p.moves:
                idx = index.get(move.card_id)
                if idx is None:
                    continue
                new_card = updated_cards[move.card_id]
                note = dict(notes[idx])
                if move.to_domain != snap.cards[move.card_id].domain:
                    note['path'] = new_card.path
                    note['domain'] = new_card.domain
                stored_topic = levels.stored_topic(new_card.fm.get('pillar'), new_card.fm.get('topic'))
                if 'pillar' in note or move.to_domain == snap.cards[move.card_id].domain:
                    note['pillar'] = new_card.fm.get('pillar')
                if stored_topic is None:
                    note.pop('topic', None)
                elif 'topic' in note or 'pillar' in note or move.to_domain == snap.cards[move.card_id].domain:
                    note['topic'] = stored_topic
                if note != notes[idx]:
                    notes[idx] = note
                    reg_changed = True
            if reg_changed:
                reg_bytes = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
                if reg_bytes != registry_raw:
                    changes.append(Change(lay.registry, digest(registry_raw), reg_bytes))
            registry_after_dict = data

    # 5. pointers.jsonl synchronization (explicit PointerMove + pillar_map auto-remap + self-pointer cleanup)
    current_ptrs = pointer_store.load(root)
    explicit_pm: dict[tuple[str, str, str], PointerMove] = {
        (pm.domain, pm.old_pillar, pm.into): pm for pm in p.pointer_moves
    }
    explicit_remove = set(p.remove_pointers)
    now_iso = datetime.now(timezone.utc).isoformat(timespec='seconds')
    effective_job_id = job_id or f'placement-{uuid.uuid4().hex[:12]}'

    next_ptrs: list[dict] = []
    pointer_move_records: list[dict] = []
    removed_self_pointers: list[dict] = []
    pillar_map = {d: dict(mp) for d, mp in p.pillar_map.items()}

    for row in current_ptrs:
        r_dom = row.get('domain')
        r_pil = row.get('pillar')
        r_into = row.get('into')
        if (r_dom, r_pil, r_into) in explicit_remove:
            continue
        target_card = updated_cards.get(r_into)
        # Auto-remove self-pointer when card moved into this pointer's domain
        if target_card is not None and target_card.domain == r_dom:
            removed_self_pointers.append({'domain': r_dom, 'pillar': r_pil, 'into': r_into})
            affected_domains.add(r_dom)
            continue

        pm = explicit_pm.get((r_dom, r_pil, r_into))
        if pm is not None:
            updated_row = dict(row)
            updated_row['pillar'] = pm.new_pillar
            if pm.new_topic is not None:
                updated_row['topic'] = pm.new_topic
            elif 'topic' in updated_row:
                dest_pils = pillars_of(temp_snap, r_dom)
                if pm.new_pillar in dest_pils and levels.is_flat(dest_pils[pm.new_pillar]):
                    updated_row.pop('topic', None)
            updated_row['at'] = now_iso
            updated_row['job_id'] = effective_job_id
            next_ptrs.append(updated_row)
            pointer_move_records.append({
                'domain': r_dom, 'old_pillar': r_pil, 'new_pillar': pm.new_pillar, 'into': r_into,
            })
            affected_domains.add(r_dom)
            touched_pillars.add((r_dom, r_pil))
            touched_pillars.add((r_dom, pm.new_pillar))
            continue

        # Auto-remap via pillar_map if old_pillar was mapped to a single successor
        mapped = (pillar_map.get(r_dom) or {}).get(r_pil)
        if isinstance(mapped, str) and mapped != r_pil:
            updated_row = dict(row)
            updated_row['pillar'] = mapped
            dest_pils = pillars_of(temp_snap, r_dom)
            if mapped in dest_pils and levels.is_flat(dest_pils[mapped]):
                updated_row.pop('topic', None)
            updated_row['at'] = now_iso
            updated_row['job_id'] = effective_job_id
            next_ptrs.append(updated_row)
            pointer_move_records.append({
                'domain': r_dom, 'old_pillar': r_pil, 'new_pillar': mapped, 'into': r_into,
            })
            affected_domains.add(r_dom)
            touched_pillars.add((r_dom, r_pil))
            touched_pillars.add((r_dom, mapped))
            continue

        next_ptrs.append(dict(row))

    if p.add_pointers:
        next_ptrs = pointer_store.merge(next_ptrs, list(p.add_pointers))
        for ap in p.add_pointers:
            if isinstance(ap.get('domain'), str):
                affected_domains.add(ap['domain'])
    else:
        # Deduplicate in case two pointers moved onto the same (domain, pillar, into)
        next_ptrs = pointer_store.merge([], next_ptrs)

    ptr_change = pointer_store.change(root, next_ptrs)
    if ptr_change is not None:
        changes.append(ptr_change)

    # 6. Apply caller extra_changes (e.g., Wave 2 atomic merge + placement) before building post-snapshot
    extra_by_path = {c.relative_path: c for c in extra_changes}
    change_index = {c.relative_path: i for i, c in enumerate(changes)}
    for c in extra_changes:
        if c.relative_path in change_index:
            idx = change_index[c.relative_path]
            existing_c = changes[idx]
            changes[idx] = Change(c.relative_path, existing_c.before_sha256, c.after)
        else:
            change_index[c.relative_path] = len(changes)
            changes.append(c)
        if c.relative_path == lay.registry and c.after is not None:
            try:
                parsed_reg = json.loads(c.after.decode('utf-8'))
                if isinstance(parsed_reg, dict):
                    registry_after_dict = parsed_reg
            except ValueError:
                pass
        if lay.is_card(c.relative_path) and c.after is not None:
            fm_x, body_x = parse_note(c.after)
            cid_x = fm_x.get('id')
            dom_x = lay.card_domain(c.relative_path) or fm_x.get('domain') or ''
            if isinstance(cid_x, str):
                updated_cards[cid_x] = Card(
                    id=cid_x, title=str(fm_x.get('title') or ''), domain=dom_x,
                    path=c.relative_path, raw=c.after,
                    fm=with_topic(fm_x, pillars_of(temp_snap, dom_x)),
                    body=body_x, sha256=digest(c.after),
                )
                affected_domains.add(dom_x)

    projected = replace(
        snap,
        cards=updated_cards,
        registry=registry_after_dict,
        catalog=catalog_after,
        taxonomies=all_taxonomies,
    )

    # 7. Rebuild generated MOC pages, stale page removals, HOME + daily review page
    moc_scope = None if p.rebuild_all_mocs else (affected_domains or None)
    projection = build_mocs(projected, affected_domains=moc_scope, pointers=next_ptrs)
    pages = projection_changes(root, projection)
    changes.extend(pages)

    # Determine which MOCs may have stale pages removed
    mocs_to_clean = sorted(updated_taxonomies)
    if not mocs_to_clean and p.rebuild_all_mocs:
        mocs_to_clean = sorted(projection.metrics.get('mocs', {}))
    stale: list[Change] = []
    seen_stale: set[str] = set()
    for moc_title in mocs_to_clean:
        for sc in stale_pages(root, moc_title, projection):
            if sc.relative_path not in seen_stale:
                seen_stale.add(sc.relative_path)
                stale.append(sc)
    changes.extend(stale)

    entry_pages: list[Change] = []
    written_files = dict(projection.files)
    if p.rebuild_entries:
        from .projections import current_day, entry_projection, planned_paths, review_projection
        from .reviews import available as reviews_available
        written, removed = planned_paths(changes)
        day = current_day()
        entries = entry_projection(projected, day, final_paths=written | set(projection.files), removed_paths=removed)
        written_files.update(entries.files)
        reviews_proj = None
        if p.review_page_mode != 'none' and reviews_available():
            candidate_rev = review_projection(projected, day, extra_targets=entries.files)
            if p.review_page_mode == 'always' or any(
                rel.endswith('.md') and read_bytes(root, rel) is not None for rel in candidate_rev.files
            ):
                reviews_proj = candidate_rev
                written_files.update(reviews_proj.files)
        entry_pages = projection_changes(root, entries) + (
            projection_changes(root, reviews_proj) if reviews_proj else []
        )
        changes.extend(entry_pages)

    # 8. Check removed-page referrers (preserve Conflict semantics expected by repillar/domcreate!)
    removed_page_paths = [c.relative_path for c in stale]
    if removed_page_paths:
        linked = referrers(root, removed_page_paths, written_files)
        if linked:
            shown = '; '.join(f'{page} ← {", ".join(files)}' for page, files in linked.items())
            raise Conflict(
                f'pages this move removes or renames are still named by files the program does not write: '
                f'{shown}. Change those links first.'
            )

    # 9. Append placement_log.jsonl entry when structural placement changes occurred
    log_entry: dict | None = None
    if record_log and (moved_records or pointer_move_records or removed_self_pointers or pillar_map or p.keep_records
                       or p.structure):
        log_entry = {
            'schema': SCHEMA,
            'at': now_iso,
            'job_id': effective_job_id,
            'moves': moved_records,
            'pointer_moves': pointer_move_records,
            'pillar_map': pillar_map,
            'reason': p.reason,
            'evidence': list(p.evidence),
            **({'removed_self_pointers': removed_self_pointers} if removed_self_pointers else {}),
            **({'keep_records': list(p.keep_records)} if p.keep_records else {}),
            **({'structure': list(p.structure)} if p.structure else {}),
        }
        changes.append(_append_log_change(root, log_entry))

    # 10. Verify I1–I7 BEFORE commit on in-memory post-snapshot!
    if check_invariants:
        # Exclude cards intentionally modified by extra_changes from before_digests check
        extra_card_ids = {
            cid for cid, card in updated_cards.items()
            if card.path in extra_by_path
        }
        digests_to_check = {cid: dig for cid, dig in before_digests.items() if cid not in extra_card_ids}
        kept_pillars = {
            (k['domain'], k['pillar']) for k in p.keep_records
            if isinstance(k, dict) and k.get('domain') and k.get('pillar')
        }
        # Only enforce I6 on pillars explicitly marked as touched_pillars in the plan (e.g. regroup)
        i6_pillars = set(p.touched_pillars)
        full_proj = projection if p.rebuild_all_mocs else build_mocs(projected, pointers=next_ptrs)
        touched_ids = {m.card_id for m in p.moves} | extra_card_ids
        allowed_drift = before_drift - touched_ids
        violations = verify_invariants(
            projected,
            next_ptrs,
            before_digests=digests_to_check,
            touched_pillars=i6_pillars,
            expected_card_ids=set(snap.cards) | extra_card_ids,
            kept_pillars=kept_pillars,
            allowed_unclassified=before_unclassified,
            allowed_dangling_links=before_dangling,
            allowed_registry_drift=allowed_drift,
            projection=full_proj,
            root=root,
            removed_pages=removed_page_paths,
            written_files=written_files,
        )
        if violations:
            raise InvariantError(violations)

    checks = snapshot_checks(snap, changes)
    return _Staged(
        snapshot=snap,
        projected=projected,
        pointers_after=next_ptrs,
        changes=changes,
        checks=checks,
        projection=projection,
        pages_written=len(pages),
        pages_removed=removed_page_paths,
        entry_pages_written=[c.relative_path for c in entry_pages],
        moved_records=moved_records,
        pointer_move_records=pointer_move_records,
        removed_self_pointers=removed_self_pointers,
        pillar_map=pillar_map,
        log_entry=log_entry,
        touched_pillars=touched_pillars,
        affected_domains=affected_domains,
    )


def apply(
    root: Path,
    placement_plan: PlacementPlan,
    *,
    job_id: str | None = None,
    extra_changes: Sequence[Change] = (),
    check_invariants: bool = True,
    dry_run: bool = False,
    snapshot: Snapshot | None = None,
    extra_checks: Mapping[str, str | None] | None = None,
    finish_job_update: dict | None = None,
    record_log: bool = True,
) -> PlacementResult:
    """Execute ``placement_plan`` atomically after verifying I1–I7.

    - ``dry_run=True`` stages and verifies I1–I7 without writing anything to disk.
    - ``extra_changes`` joins caller changes (such as Wave 2's ``merge`` writes) into the
      **same atomic store transaction**.
    - ``finish_job_update`` (optional) commits via :func:`secondbrain.jobs.finish_transaction`
      for maintenance job workflows (``relocate``, ``domcreate``, ``curation``).
    """
    root = Path(root)
    effective_job_id = job_id or f'placement-{uuid.uuid4().hex[:12]}'
    staged = _stage(
        root,
        placement_plan,
        snapshot=snapshot,
        job_id=effective_job_id,
        extra_changes=extra_changes,
        check_invariants=check_invariants,
        record_log=record_log,
    )
    if dry_run:
        return PlacementResult(
            status='planned',
            job_id=effective_job_id,
            changed_files=len(staged.changes),
            paths=tuple(c.relative_path for c in staged.changes),
            moves=tuple(staged.moved_records),
            pointer_moves=tuple(staged.pointer_move_records),
            removed_self_pointers=tuple(staged.removed_self_pointers),
            pillar_map=staged.pillar_map,
            pages_written=staged.pages_written,
            pages_removed=tuple(staged.pages_removed),
            entry_pages_written=tuple(staged.entry_pages_written),
            projection_metrics=staged.projection.metrics,
            projection_issues=tuple(staged.projection.issues),
            log_entry=staged.log_entry,
        )

    if not staged.changes:
        job_state = None
        if finish_job_update is not None:
            job_state = jobs.update(root, effective_job_id, **finish_job_update)
        return PlacementResult(
            status='unchanged',
            job_id=effective_job_id,
            changed_files=0,
            paths=(),
            moves=tuple(staged.moved_records),
            pointer_moves=tuple(staged.pointer_move_records),
            removed_self_pointers=tuple(staged.removed_self_pointers),
            pillar_map=staged.pillar_map,
            pages_written=0,
            pages_removed=(),
            entry_pages_written=(),
            projection_metrics=staged.projection.metrics,
            projection_issues=tuple(staged.projection.issues),
            log_entry=None,
            job_state=job_state,
        )

    checks = dict(staged.checks)
    if extra_checks:
        for k, v in extra_checks.items():
            if k not in checks:
                checks[k] = v

    job_state = None
    if finish_job_update is not None:
        update_payload = dict(finish_job_update)
        if 'projection_metrics' not in update_payload:
            update_payload['projection_metrics'] = staged.projection.metrics
        job_state = jobs.finish_transaction(root, effective_job_id, update_payload, staged.changes, checks=checks)
        applied_paths = tuple(job_state.get('applied_paths') or [c.relative_path for c in staged.changes])
    else:
        tx = apply_changes(root, effective_job_id, staged.changes, checks=checks)
        applied_paths = tuple(tx.get('paths') or [])

    result = PlacementResult(
        status='applied',
        job_id=effective_job_id,
        changed_files=len(applied_paths),
        paths=applied_paths,
        moves=tuple(staged.moved_records),
        pointer_moves=tuple(staged.pointer_move_records),
        removed_self_pointers=tuple(staged.removed_self_pointers),
        pillar_map=staged.pillar_map,
        pages_written=staged.pages_written,
        pages_removed=tuple(staged.pages_removed),
        entry_pages_written=tuple(staged.entry_pages_written),
        projection_metrics=staged.projection.metrics,
        projection_issues=tuple(staged.projection.issues),
        log_entry=staged.log_entry,
        rollback=f'sb recover {effective_job_id} --rollback',
        job_state=job_state,
    )
    for hook in list(_RELOCATE_HOOKS):
        hook(root, result)
    return result


def notify_relocated(
    root: Path,
    *,
    job_id: str,
    moves: Sequence[dict] = (),
    pointer_moves: Sequence[dict] = (),
    removed_self_pointers: Sequence[dict] = (),
    paths: Sequence[str] = (),
    log_entry: dict | None = None,
) -> PlacementResult:
    """Invoke registered ``_RELOCATE_HOOKS`` for transactions that committed relocations outside ``placement.apply``."""
    result = PlacementResult(
        status='applied',
        job_id=job_id,
        changed_files=len(paths),
        paths=tuple(paths),
        moves=tuple(moves),
        pointer_moves=tuple(pointer_moves),
        removed_self_pointers=tuple(removed_self_pointers),
        pillar_map={},
        pages_written=0,
        pages_removed=(),
        entry_pages_written=(),
        projection_metrics={},
        projection_issues=(),
        log_entry=log_entry,
    )
    for hook in list(_RELOCATE_HOOKS):
        hook(Path(root), result)
    return result
