"""Single authoritative membership query and default overlap notice for SecondBrain.

Every reader (MOC maps, HOME, PillarGraph, daily review page, review queue/status,
``explain``, ``export``, ``topics``, ``regroup``) asks this module "what belongs to
a domain or pillar?" instead of filtering ``snapshot.cards`` directly. A domain's
members are its canonical home cards **plus** canonical cards of other domains that
are mounted into this domain via :mod:`secondbrain.pointers`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence

from . import labels, levels
from . import pointers as pointer_store

#: Relation types that indicate strong same-concept overlap (plain ``similar_to`` and ``contrasts_with`` are excluded).
OVERLAP_RELATION_TYPES = frozenset({'same_concept_as'})


def domain_display_name(snapshot, domain: str) -> str:
    """Human-readable display name for ``domain`` (``title`` -> ``moc`` -> raw slug)."""
    catalog = getattr(snapshot, 'catalog', None)
    domains = catalog.get('domains') if isinstance(catalog, Mapping) else None
    meta = domains.get(domain) if isinstance(domains, Mapping) else None
    if isinstance(meta, Mapping):
        for key in ('title', 'moc'):
            val = meta.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return domain


@dataclass(frozen=True)
class Member:
    """One membership binding of a card in a domain/pillar."""

    card_id: str
    via: str  # 'home' | 'pointer'
    domain: str
    pillar: str | None
    topic: str | None
    home_domain: str
    home_pillar: str | None
    pointer_domains: tuple[str, ...] = ()


def _resolve_pointers(snapshot, pointer_rows: Sequence[dict] | None) -> list[dict]:
    if pointer_rows is not None:
        return [r for r in pointer_rows if isinstance(r, dict) and r.get('kind') == pointer_store.POINTER]
    root = getattr(snapshot, 'root', None)
    if root is None:
        return []
    return pointer_store.load(root)


def _flat_pillars(snapshot) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    catalog = snapshot.catalog if isinstance(getattr(snapshot, 'catalog', None), dict) else {}
    taxonomies = getattr(snapshot, 'taxonomies', None) or {}
    for domain, meta in (catalog.get('domains') or {}).items():
        moc = meta.get('moc') if isinstance(meta, dict) else None
        tax = taxonomies.get(moc) if isinstance(moc, str) else None
        if not isinstance(tax, dict):
            continue
        for p in tax.get('pillars') or []:
            if isinstance(p, dict) and isinstance(p.get('name'), str) and levels.is_flat(p):
                out.add((domain, p['name']))
    return out


def _pointer_domains_map(snapshot, rows: Sequence[dict]) -> dict[str, tuple[str, ...]]:
    by_card: dict[str, set[str]] = {}
    cards = snapshot.cards
    for row in rows:
        cid = row.get('into')
        dom = row.get('domain')
        if not isinstance(cid, str) or not isinstance(dom, str) or not dom:
            continue
        card = cards.get(cid)
        if card is None or card.domain == dom:
            continue
        by_card.setdefault(cid, set()).add(dom)
    return {cid: tuple(sorted(doms)) for cid, doms in by_card.items()}


def members(snapshot, pointer_rows: Sequence[dict] | None = None,
            domain: str | None = None, pillar: str | None = None) -> list[Member]:
    """Return every member (home cards + cross-domain pointers) matching ``domain`` / ``pillar``.

    Ordering is deterministic: ``(domain, pillar or '', 0 if home else 1, card_id)``.
    Duplicate ``(domain, pillar, card_id)`` entries collapse in favor of ``via='home'``.
    """
    rows = _resolve_pointers(snapshot, pointer_rows)
    ptr_map = _pointer_domains_map(snapshot, rows)
    flat = _flat_pillars(snapshot)
    cards = snapshot.cards

    by_key: dict[tuple[str, str | None, str], Member] = {}

    for card in cards.values():
        c_pillar = card.fm.get('pillar')
        c_topic = card.fm.get('topic')
        if domain is not None and card.domain != domain:
            continue
        if pillar is not None and c_pillar != pillar:
            continue
        key = (card.domain, c_pillar, card.id)
        by_key[key] = Member(
            card_id=card.id,
            via='home',
            domain=card.domain,
            pillar=c_pillar,
            topic=c_topic,
            home_domain=card.domain,
            home_pillar=c_pillar,
            pointer_domains=ptr_map.get(card.id, ()),
        )

    for row in rows:
        cid = row.get('into')
        r_dom = row.get('domain')
        r_pillar = row.get('pillar')
        if not isinstance(cid, str) or not isinstance(r_dom, str) or not r_dom:
            continue
        card = cards.get(cid)
        if card is None or card.domain == r_dom:
            continue
        if domain is not None and r_dom != domain:
            continue
        if pillar is not None and r_pillar != pillar:
            continue
        key = (r_dom, r_pillar, cid)
        if key in by_key:
            continue
        r_topic = row.get('topic')
        if not r_topic and r_pillar and (r_dom, r_pillar) in flat:
            r_topic = r_pillar
        by_key[key] = Member(
            card_id=cid,
            via='pointer',
            domain=r_dom,
            pillar=r_pillar,
            topic=r_topic,
            home_domain=card.domain,
            home_pillar=card.fm.get('pillar'),
            pointer_domains=ptr_map.get(cid, ()),
        )

    return sorted(by_key.values(), key=lambda m: (m.domain, m.pillar or '', 0 if m.via == 'home' else 1, m.card_id))


def domains_of(card_id: str, snapshot, pointer_rows: Sequence[dict] | None = None) -> tuple[str, ...]:
    """All domains ``card_id`` belongs to: ``home_domain`` first, followed by sorted pointer domains."""
    card = snapshot.cards.get(card_id)
    if card is None:
        return ()
    rows = _resolve_pointers(snapshot, pointer_rows)
    others = sorted({
        row['domain'] for row in rows
        if row.get('into') == card_id and isinstance(row.get('domain'), str)
        and row['domain'] and row['domain'] != card.domain
    })
    return (card.domain, *others)


def _active_merge_ids(ledger_rows: Iterable[Mapping]) -> set[str]:
    active: set[str] = set()
    unmerged: set[str] = set()
    for row in ledger_rows or ():
        if not isinstance(row, Mapping):
            continue
        mid = row.get('merge_id')
        if not isinstance(mid, str) or not mid:
            continue
        status = row.get('status')
        if status == 'unmerged':
            unmerged.add(mid)
        elif status == 'active':
            active.add(mid)
    return active - unmerged


def _active_merge_count(card_id: str, ledger_rows: Iterable[Mapping]) -> int:
    live = _active_merge_ids(ledger_rows)
    if not live:
        return 0
    seen: set[str] = set()
    for row in ledger_rows or ():
        if not isinstance(row, Mapping) or row.get('status') != 'active':
            continue
        mid = row.get('merge_id')
        if mid not in live or mid in seen:
            continue
        canonical = row.get('canonical')
        if isinstance(canonical, Mapping) and canonical.get('id') == card_id:
            seen.add(mid)
    return len(seen)


def _has_active_merge(card_id: str, ledger_rows: Iterable[Mapping]) -> bool:
    return _active_merge_count(card_id, ledger_rows) > 0


def _distinct_source_count(card) -> int:
    sources = card.fm.get('sources') or []
    if not isinstance(sources, list):
        return 0
    keys = set()
    for s in sources:
        if isinstance(s, Mapping):
            ident = s.get('sha256') or s.get('path') or s.get('locator')
            if ident:
                keys.add(str(ident))
        elif isinstance(s, str) and s.strip():
            keys.add(s.strip())
    return len(keys)


@dataclass(frozen=True)
class OverlapIndex:
    """What :func:`overlap_notice` reads about the whole vault, gathered once: who points at a card with a strong
    overlap relation or ``split_from`` it, and the merge-ledger and open-conflict rows. A map build asks the notice
    of every card, so it builds this once (each card scanning every other card made a build quadratic in the
    vault's size)."""

    incoming: Mapping[str, frozenset]
    ledger_rows: Sequence[Mapping]
    conflict_rows: Sequence[Mapping]


def overlap_index(snapshot, ledger_rows: Iterable[Mapping] | None = None,
                  conflict_rows: Iterable[Mapping] | None = None) -> OverlapIndex:
    """The :class:`OverlapIndex` of ``snapshot`` (ledger and conflicts read from the vault when not given)."""
    incoming: dict[str, set[str]] = {}
    for other in snapshot.cards.values():
        parent = other.fm.get('split_from')
        if isinstance(parent, str) and parent and parent != other.id:
            incoming.setdefault(parent, set()).add('split_from')
        for rel in other.fm.get('relations') or ():
            if isinstance(rel, Mapping) and rel.get('type') in OVERLAP_RELATION_TYPES:
                target = rel.get('target')
                if isinstance(target, str) and target != other.id:
                    incoming.setdefault(target, set()).add(str(rel['type']))
    return OverlapIndex({cid: frozenset(tags) for cid, tags in incoming.items()},
                        tuple(_resolve_ledger(snapshot, ledger_rows)),
                        tuple(_resolve_conflicts(snapshot, conflict_rows)))


def _overlap_relation_tags(card, index: OverlapIndex) -> list[str]:
    tags: set[str] = set(index.incoming.get(card.id, ()))
    for rel in card.fm.get('relations') or ():
        if isinstance(rel, Mapping) and rel.get('type') in OVERLAP_RELATION_TYPES:
            tags.add(str(rel['type']))
    if card.fm.get('split_from'):
        tags.add('split_from')
    return sorted(tags)


def _resolve_ledger(snapshot, ledger_rows: Iterable[Mapping] | None) -> Sequence[Mapping]:
    if ledger_rows is not None:
        return list(ledger_rows)
    root = getattr(snapshot, 'root', None)
    if root is None:
        return ()
    from . import merge
    return merge.load_ledger(root)


def _resolve_conflicts(snapshot, conflict_rows: Iterable[Mapping] | None) -> Sequence[Mapping]:
    if conflict_rows is not None:
        return list(conflict_rows)
    root = getattr(snapshot, 'root', None)
    if root is None:
        return ()
    from .pipelines.ingest import open_conflicts
    return open_conflicts(root, snapshot)


def _has_open_conflict(card_id: str, conflict_rows: Iterable[Mapping]) -> bool:
    for row in conflict_rows or ():
        if not isinstance(row, Mapping):
            continue
        if row.get('card') == card_id or row.get('with') == card_id:
            return True
    return False


def overlap_notice(card, snapshot, pointer_rows: Sequence[dict] | None = None,
                   ledger_rows: Iterable[Mapping] | None = None,
                   conflict_rows: Iterable[Mapping] | None = None,
                   *, language: str = 'zh', index: OverlapIndex | None = None) -> str | None:
    """Return a concise one-sentence possible-overlap notice, or ``None`` for an independent card.

    Covers four high-signal triggers:
    1. Cross-domain shared card (mounted via >= 1 pointer in another domain);
    2. Multi-source merged card (active entry in ``merge_ledger`` or >= 2 distinct sources);
    3. Strong conceptual overlap / lineage (``same_concept_as`` or ``split_from``);
    4. Unresolved factual conflict in ``conflicts.jsonl`` matching ``card`` or ``with``.

    ``index`` (:func:`overlap_index`) replaces ``ledger_rows`` and ``conflict_rows`` when given; a caller that asks
    for many cards builds it once.
    """
    if isinstance(card, str):
        card = snapshot.cards.get(card)
    if card is None:
        return None

    lang = 'zh' if language == 'zh' else 'en'
    all_domains = domains_of(card.id, snapshot, pointer_rows)
    other_domains = [d for d in all_domains if d != card.domain]

    if index is None:
        index = overlap_index(snapshot, ledger_rows, conflict_rows)
    active_merge_count = _active_merge_count(card.id, index.ledger_rows)
    distinct_sources = _distinct_source_count(card)
    is_multi_source = active_merge_count >= 1 or distinct_sources >= 2

    rel_tags = _overlap_relation_tags(card, index)
    has_conflict = _has_open_conflict(card.id, index.conflict_rows)

    if not other_domains and not is_multi_source and not rel_tags and not has_conflict:
        return None

    T = labels.overlap(lang)
    reasons: list[str] = []
    if other_domains:
        home_name = domain_display_name(snapshot, card.domain)
        other_names = T['list_sep'].join(domain_display_name(snapshot, d) for d in other_domains)
        reasons.append(T['cross_domain'].format(home=home_name, others=other_names))
    if is_multi_source:
        if distinct_sources >= 2 and active_merge_count >= 2:
            reasons.append(T['multi_source_merges'].format(n=distinct_sources, m=active_merge_count))
        elif distinct_sources >= 2:
            reasons.append(T['multi_source'].format(n=distinct_sources))
        elif active_merge_count >= 2:
            reasons.append(T['multi_source_active_count'].format(m=active_merge_count))
        else:
            reasons.append(T['multi_source_active'])
    if rel_tags:
        reasons.append(T['relations'].format(tags=T['list_sep'].join(rel_tags)))
    if has_conflict:
        reasons.append(T['conflict'])
    return T['prefix'] + T['sep'].join(reasons) + T['end']
