"""Learning order on map pages: which cards of a section, of a topic or of the cards in no section come first,
and which sections of a pillar.

A reader of a pillar page learns it top to bottom, so the page lists first what the rest builds on. The card
relations are the prerequisite graph: a card that another card depends on, is a part of, is an example of, is a step
of, tests or is derived from comes before it (:data:`BEFORE`). The graph is sparse, so where no relation decides, a
card's level (1 = first steps, 5 = advanced; 3 when none is known) does, then how many cards of the same run build
on it (more first), then the order the map already had. Where `sb guide` wrote a reading order for the pillar, the
callers pass a card's place in it as its level and order by :data:`AFTER_READING_ORDER` only: part and whole
(:data:`PART`) are left to that order, since a whole is sometimes the overview read first and sometimes the
comparison of its parts read last (sb_split_forms 12-21: of 13 part-whole pairs judged blind, 7 agreed with
whole-first).

This module decides the order of what a page lists; :func:`secondbrain.moc.learning_order` and
:func:`secondbrain.moc.prerequisite_cycles` stay what the review queue and ``sb status`` read (four prerequisite edges,
cycles reported vault-wide), and nothing here changes them. Pure functions: no file, no model.
"""
from __future__ import annotations

import heapq
from collections import Counter

#: For a relation ``A <type> B``: which card a reader learns first, ``'target'`` (B) or ``'self'`` (A). Types not
#: listed (similar_to, contrasts_with, same_concept_as, ...) say nothing about order.
BEFORE = {
    'depends_on': 'target', 'follows': 'target', 'part_of': 'target', 'specializes': 'target',
    'example_of': 'target', 'step_of': 'target', 'tests': 'target', 'derived_from': 'target',
    'required_by': 'self', 'precedes': 'self', 'has_part': 'self', 'generalizes': 'self',
    'has_example': 'self', 'has_step': 'self', 'tested_by': 'self', 'derives': 'self',
}
#: Part and whole: in :data:`BEFORE` (the whole first) unless a reading order places them.
PART = frozenset(('part_of', 'has_part'))
#: The relations a reading order written by `sb guide` cannot override: :data:`BEFORE` without :data:`PART`.
AFTER_READING_ORDER = {k: v for k, v in BEFORE.items() if k not in PART}
#: The level of a card no level is known for (levels run from 1, first steps, to 5, advanced).
DEFAULT_LEVEL = 3
#: How many relations, all pointing one way between two sections (or two pillars), make their order a strong
#: constraint (:func:`check_order`, :func:`broken`).
STRONG = 2


def _relations(card):
    rels = card.fm.get('relations') if card is not None else None
    return [r for r in rels if isinstance(r, dict)] if isinstance(rels, list) else []


def edges(card_ids, cards, kinds=None) -> dict:
    """``{first: {later, ...}}`` among ``card_ids``: the relations of ``kinds`` (default :data:`BEFORE`) whose two
    cards are both in ``card_ids`` (``cards`` maps id -> card; a missing card has no relations)."""
    kinds = BEFORE if kinds is None else kinds
    wanted = set(card_ids)
    out: dict = {}
    for cid in wanted:
        for rel in _relations(cards.get(cid)):
            side, tgt = kinds.get(rel.get('type')), rel.get('target')
            if side is None or not isinstance(tgt, str) or tgt not in wanted or tgt == cid:
                continue
            first, later = (tgt, cid) if side == 'target' else (cid, tgt)
            out.setdefault(first, set()).add(later)
    return out


def order_cards(card_ids, cards, levels=None, rank=None, kinds=None) -> tuple[list, list]:
    """``card_ids`` in learning order, and the issues found: ``(ordered_ids, issues)``.

    Kahn's topological sort over :func:`edges` (of ``kinds``, default :data:`BEFORE`); of the cards whose
    predecessors are all placed, the one with the smallest key goes next: (level, minus the number of cards here
    that come after it, ``rank``, id). ``levels``
    maps id -> 1..5 (missing: :data:`DEFAULT_LEVEL`); ``rank`` maps id -> the order the map had (missing: last).
    A cycle drops no card: when every card left waits for another, a cycle is broken where nothing outside it
    leads in (a strongly connected group of the cards left, :func:`strongly_connected`, with no edge into it from
    another group): its card of smallest key goes next, and the sort goes on as before. So a card outside every
    cycle never goes before a card it builds on. One ``page_order_cycle`` issue names the cards so placed before a
    predecessor of their own cycle. Empty input gives ``([], [])``.
    """
    ids = list(dict.fromkeys(card_ids))
    levels = levels or {}
    rank = rank or {}
    after = edges(ids, cards, kinds)
    indeg = Counter()
    for later in after.values():
        for cid in later:
            indeg[cid] += 1

    def key(cid):
        level = levels.get(cid, DEFAULT_LEVEL)
        if not isinstance(level, int) or isinstance(level, bool):
            level = DEFAULT_LEVEL
        return (level, -len(after.get(cid, ())), rank.get(cid, 10 ** 9), cid)

    ready = [(key(c), c) for c in ids if indeg[c] == 0]
    heapq.heapify(ready)
    left = set(ids)
    order, forced = [], []
    while left:
        if ready:
            _, cid = heapq.heappop(ready)
            if cid not in left:
                continue
        else:  # every card left waits for another one left: break a cycle that nothing left leads into
            cid = min(_source_cycles(left, after), key=key)
            forced.append(cid)
        left.discard(cid)
        order.append(cid)
        for later in sorted(after.get(cid, ())):
            if later not in left:
                continue
            indeg[later] -= 1
            if indeg[later] == 0:
                heapq.heappush(ready, (key(later), later))
    issues = []
    if forced:
        issues.append({'code': 'page_order_cycle', 'card_ids': sorted(forced),
                       'detail': "these cards' order relations lead back to themselves, so each was listed before "
                                 'a card it builds on; every card is kept'})
    return order, issues


def strongly_connected(nodes, after) -> list[list]:
    """The strongly connected groups of the graph ``after`` (``{node: {next, ...}}``) reached from ``nodes``: each
    group sorted, the groups sorted, a node in no cycle a group of one. Tarjan's algorithm without recursion, roots
    and successors taken in sorted order, so the result does not depend on set order. The one walk both the page
    order (:func:`order_cards`) and the learning-order cycles (:func:`secondbrain.moc.prerequisite_cycles`) use."""
    index, low, on_stack, stack, groups = {}, {}, set(), [], []
    for root in sorted(nodes):
        if root in index:
            continue
        work = [(root, iter(sorted(after.get(root, ()))))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            child = next(children, None)
            if child is not None:
                if child not in index:
                    index[child] = low[child] = len(index)
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(after.get(child, ())))))
                elif child in on_stack:
                    low[node] = min(low[node], index[child])
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.append(member)
                    if member == node:
                        break
                groups.append(sorted(group))
    return sorted(groups)


def _source_cycles(left, after) -> list:
    """The cards of the cycles among ``left`` that no other card of ``left`` leads into: where a cycle can be broken
    without placing a card before a predecessor outside its cycle. Called when every card left waits for another,
    so each such group holds two cards or more."""
    inside = {c: {d for d in after.get(c, ()) if d in left} for c in left}
    groups = strongly_connected(left, inside)
    where = {c: i for i, group in enumerate(groups) for c in group}
    fed = {where[d] for c in left for d in inside[c] if where[d] != where[c]}
    return [c for i, group in enumerate(groups) if i not in fed for c in group]


def section_constraints(sections, cards) -> list[tuple[str, str, int]]:
    """``[(first, later, n)]``: section ``first`` holds what ``n`` relations of :data:`BEFORE` say comes before
    cards of section ``later``, and no relation points the other way between the two. ``sections`` is
    ``[(name, card_ids)]``. Pairs with relations both ways constrain nothing. Sorted by (-n, first, later)."""
    where = {}
    for name, ids in sections:
        for cid in ids:
            where.setdefault(cid, name)
    all_ids = list(where)
    count = Counter()
    for first, laters in edges(all_ids, cards).items():
        for later in laters:
            a, b = where[first], where[later]
            if a != b:
                count[(a, b)] += 1
    out = [(a, b, n) for (a, b), n in count.items() if not count.get((b, a))]
    out.sort(key=lambda t: (-t[2], t[0], t[1]))
    return out


def check_order(order, constraints, *, strong=STRONG) -> tuple[list, list]:
    """``order`` (section or pillar names, as the map has them) kept wherever it keeps the strong constraints, and
    the program fixes made: ``(order, fixes)``. A constraint ``(first, later, n)`` is strong when ``n >= strong``.

    A name listed before one of its strong prerequisites moves behind it; everything else keeps its place (a
    topological sort that always takes the earliest name in ``order`` that is free to go). A cycle of strong
    constraints is broken at the earliest name. ``fixes`` is one line per strong constraint the given order broke."""
    names = list(dict.fromkeys(order))
    pos = {n: i for i, n in enumerate(names)}
    hard = [(a, b, n) for a, b, n in constraints if n >= strong and a in pos and b in pos and a != b]
    preds: dict = {}
    succ: dict = {}
    for a, b, _ in hard:
        preds.setdefault(b, set()).add(a)
        succ.setdefault(a, set()).add(b)
    waiting = {n: len(preds.get(n, ())) for n in names}
    ready = [pos[n] for n in names if waiting[n] == 0]
    heapq.heapify(ready)
    left = set(names)
    out = []
    while left:
        if ready:
            i = heapq.heappop(ready)
            name = names[i]
            if name not in left:
                continue
        else:
            name = min(left, key=pos.get)
        left.discard(name)
        out.append(name)
        for later in succ.get(name, ()):
            if later in left:
                waiting[later] -= 1
                if waiting[later] == 0:
                    heapq.heappush(ready, pos[later])
    fixes = [f'{b!r} moved after {a!r}: {n} relation(s) say {a!r} comes first, none the other way'
             for a, b, n in hard if pos[b] < pos[a] and out.index(b) > out.index(a)]
    return out, fixes



def broken(order, constraints, *, strong=STRONG) -> list[tuple[str, list[tuple[str, int]]]]:
    """The strong constraints ``order`` breaks, by the name listed too early: ``[(name, [(first, n), ...])]`` in
    ``order``'s order, where each ``first`` is listed after ``name`` although ``n >= strong`` relations, none the
    other way, say it comes first (``constraints`` as :func:`section_constraints` gives them). Empty when ``order``
    keeps them all. What a page reports where moving a name would rename files: the pillars of a map page
    (:func:`secondbrain.moc._plan_moc`)."""
    pos = {n: i for i, n in enumerate(dict.fromkeys(order))}
    early: dict = {}
    for a, b, n in constraints:
        if n >= strong and a in pos and b in pos and pos[b] < pos[a]:
            early.setdefault(b, []).append((a, n))
    return [(name, early[name]) for name in pos if name in early]


def pointed_at(cards) -> Counter:
    """How many relations in ``cards`` (an iterable of cards) name each card as their target."""
    count = Counter()
    for card in cards:
        for rel in _relations(card):
            tgt = rel.get('target')
            if isinstance(tgt, str) and tgt != card.id:
                count[tgt] += 1
    return count


def representatives(ordered_ids, pointed) -> list:
    """The cards that stand for a section on the page's table of contents and its folded block: the most pointed
    at (``pointed``, from :func:`pointed_at`), ties by place in ``ordered_ids`` (learning order). Three of a section
    of four or more, two of two or three, the one of one."""
    ids = list(ordered_ids)
    k = 3 if len(ids) >= 4 else min(len(ids), 2)
    place = {cid: i for i, cid in enumerate(ids)}
    return sorted(ids, key=lambda c: (-pointed.get(c, 0), place[c]))[:k]
