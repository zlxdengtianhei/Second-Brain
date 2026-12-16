"""How closely the sections of a pillar page link to each other, and where a split along whole sections could cut.

A split into sibling pillars should cut where the cards link little and keep together what links much: two subjects,
not two halves of one. The card relations measure that. The density between two sets of cards is the relations
between them per hundred pairs of cards (a pair of cards counts once, whatever the relation and its direction); the
density inside a set is the same over its own pairs. A cut is good when each new pillar is much denser inside than
towards any sibling (:func:`ratio`).

Relations alone do not find the cut by content: on a 404-card region the cut by density agreed with a cut made by
reading the cards no better than a random cut of the same sizes did. So the candidates here are hints for the model
that decides a split and a check against a cut through a subject (:data:`secondbrain.pagelines.SPLIT_COHESION_RATIO`),
never the decision. Pure functions on card ids and pairs: no file, no model, no packet format.
"""
from __future__ import annotations

import itertools
import math

#: Relations per card among a page's members below which the densities are too few to judge a cut by: the cohesion
#: check then only reports (:func:`sparse`). Initial value.
SPARSE_BELOW = 0.5


def pairs_of(relations) -> set:
    """The unordered pairs of cards ``relations`` link: ``relations`` is an iterable of ``(source, target)`` (a
    relation's type does not matter here); a relation of a card to itself is no pair."""
    out = set()
    for a, b in relations:
        if a != b:
            out.add((a, b) if a < b else (b, a))
    return out


def _between(a, b, pairs) -> int:
    return sum(1 for x, y in pairs if (x in a and y in b) or (x in b and y in a))


def _inside(a, pairs) -> int:
    return sum(1 for x, y in pairs if x in a and y in a)


def density(a_ids, b_ids, pairs) -> float:
    """Relations between the cards of ``a_ids`` and those of ``b_ids`` per hundred pairs of cards (0 when either is
    empty)."""
    a, b = set(a_ids), set(b_ids)
    return 100.0 * _between(a, b, pairs) / (len(a) * len(b)) if a and b else 0.0


def intra(ids, pairs) -> float:
    """Relations among the cards of ``ids`` per hundred pairs of them (0 for fewer than two cards)."""
    a = set(ids)
    k = len(a)
    return 100.0 * _inside(a, pairs) / (k * (k - 1) / 2) if k > 1 else 0.0


def sparse(member_ids, pairs) -> bool:
    """True when the members of a page have fewer than :data:`SPARSE_BELOW` relations per card among themselves:
    densities of so few relations do not say where a subject ends."""
    ids = set(member_ids)
    if not ids:
        return True
    return _inside(ids, pairs) / len(ids) < SPARSE_BELOW


def report(groups, pairs) -> list[dict]:
    """For each group (a set of card ids) of a cut: ``{size, intra, max_inter, ratio}``; ``ratio`` is ``intra`` over
    ``max_inter``, ``None`` (no bound) when the group has no relation to any other."""
    sets = [set(g) for g in groups]
    out = []
    for i, g in enumerate(sets):
        inside = intra(g, pairs)
        inter = max((density(g, h, pairs) for j, h in enumerate(sets) if j != i), default=0.0)
        out.append({'size': len(g), 'intra': round(inside, 2), 'max_inter': round(inter, 2),
                    'ratio': round(inside / inter, 2) if inter > 0 else None})
    return out


def ratio(groups, pairs) -> float:
    """The cohesion of a cut into ``groups``: the lowest, over the groups, of a group's density inside over its
    highest density towards another group (``math.inf`` when no group links to another). A group of one card, or of
    cards with no relation among them, that links to a sibling gives 0."""
    values = []
    for row in report(groups, pairs):
        if row['ratio'] is not None:
            values.append(row['ratio'])
        elif row['max_inter'] == 0:
            values.append(math.inf)
    return min(values, default=math.inf)


def units(sections, loose, pairs) -> list[dict]:
    """The units a split moves whole: one per section (``sections``: ``[(name, card_ids)]``, in page order), each
    card in no section (``loose``) joined to the section it has most relations with (the earlier on a tie), and the
    loose cards linked to no section as one more unit with no name. ``[{name, ids, cards}]``: ``cards`` are the loose
    cards a unit took (an answer names them by id)."""
    out = [{'name': name, 'ids': list(dict.fromkeys(ids)), 'cards': []} for name, ids in sections if ids]
    rest = []
    for cid in loose:
        best, best_n = None, 0
        for u in out:
            n = _between({cid}, set(u['ids']), pairs)
            if n > best_n:
                best, best_n = u, n
        if best is None:
            rest.append(cid)
        else:
            best['cards'].append(cid)
    for u in out:
        u['ids'] = u['ids'] + u['cards']
    if rest:
        out.append({'name': None, 'ids': list(rest), 'cards': list(rest)})
    return out


def _merge_history(sizes, sets, pairs, cap, k):
    """Average-linkage agglomeration of ``sets`` (lists of unit indexes per group): merge the two groups of highest
    density whose union holds at most ``cap`` cards, while the union stays at least a third as dense inside as the
    sparser of the two; then, to reach ``k`` groups, merge further by density (ties: the smaller union). Returns
    ``{group count: [unit index lists]}`` for every count passed, and the count where the density rule stopped."""
    groups = [list(s) for s in sets]
    ids = [set().union(*(sizes[u] for u in g)) for g in groups]
    history = {len(groups): [list(g) for g in groups]}
    natural = None
    while len(groups) > max(k, 1):
        best = None
        for i, j in itertools.combinations(range(len(groups)), 2):
            if len(ids[i]) + len(ids[j]) > cap:
                continue
            d = density(ids[i], ids[j], pairs)
            key = (d, -(len(ids[i]) + len(ids[j])), -i, -j)
            if best is None or key > best[0]:
                best = (key, i, j)
        if best is None:
            break
        (d, *_), i, j = best
        merged = ids[i] | ids[j]
        if natural is None and (d <= 0 or intra(merged, pairs) < min(intra(ids[i], pairs), intra(ids[j], pairs)) / 3):
            natural = len(groups)
        groups[i] = groups[i] + groups[j]
        ids[i] = merged
        del groups[j], ids[j]
        history[len(groups)] = [list(g) for g in groups]
    return history, natural if natural is not None else len(groups)


def _attach_small(groups, unit_ids, pairs, cap, min_size):
    """Each group of fewer than ``min_size`` cards joins the group it has most relations with, if their union holds
    at most ``cap`` cards; a small group linked to none stays (a section of its own subject)."""
    groups = [list(g) for g in groups]
    changed = True
    while changed:
        changed = False
        sets = [set().union(*(unit_ids[u] for u in g)) for g in groups]
        for i in sorted(range(len(groups)), key=lambda x: len(sets[x])):
            if len(sets[i]) >= min_size:
                continue
            best, best_n = None, 0
            for j in range(len(groups)):
                if j == i or len(sets[i]) + len(sets[j]) > cap:
                    continue
                n = _between(sets[i], sets[j], pairs)
                if n > best_n:
                    best, best_n = j, n
            if best is not None:
                groups[best] = groups[best] + groups[i]
                del groups[i]
                changed = True
                break
    return groups


def candidates(sections, loose, pairs, *, cap: int, min_size: int, k_extra: int = 1) -> dict:
    """Cuts of a sectioned pillar page along whole sections: ``{units, density, sparse, pairs, candidates}``.

    ``units`` (:func:`units`) are listed with their size and inside density, ``density`` between them as
    :func:`matrix` gives it (indexes into ``units``); ``candidates`` holds one cut for k =
    ceil(cards / ``cap``) (at least 2) groups and one for each count up to k + ``k_extra`` that the page's units
    allow, each ``{k, groups: [{sections, cards, size, intra, max_inter, ratio}], ratio, natural}``. ``natural``
    marks the cut where merging by density stopped on its own (it may hold more groups than k + ``k_extra``; it is
    then listed too). Groups smaller than ``min_size`` join the group they link to most. With fewer than two units
    there is nothing to cut: no candidates."""
    us = units(sections, loose, pairs)
    unit_ids = [set(u['ids']) for u in us]
    members = set().union(*unit_ids) if unit_ids else set()
    out = {'units': [{'section': u['name'], 'size': len(u['ids']), 'intra': round(intra(u['ids'], pairs), 2),
                      **({'cards': list(u['cards'])} if u['cards'] else {})} for u in us],
           'density': matrix([(u['name'], u['ids']) for u in us], pairs),
           'sparse': sparse(members, pairs), 'pairs': _inside(members, pairs), 'candidates': []}
    if len(us) < 2:
        return out
    k = max(2, math.ceil(len(members) / cap))
    history, natural = _merge_history(unit_ids, [[i] for i in range(len(us))], pairs, cap, k)
    wanted = [c for c in range(k, k + k_extra + 1) if c in history]
    if natural not in wanted and natural in history and natural > k:
        wanted.append(natural)
    seen = set()
    for count in wanted:
        groups = _attach_small(history[count], unit_ids, pairs, cap, min_size)
        key = tuple(sorted(tuple(sorted(g)) for g in groups))
        if key in seen or len(groups) < 2:
            continue
        seen.add(key)
        groups.sort(key=min)
        sets = [set().union(*(unit_ids[u] for u in g)) for g in groups]
        stats = report(sets, pairs)
        out['candidates'].append({
            'k': len(groups),
            'groups': [{'sections': [us[u]['name'] for u in sorted(g) if us[u]['name'] is not None],
                        **({'cards': [c for u in sorted(g) for c in us[u]['cards']]}
                           if any(us[u]['cards'] for u in g) else {}),
                        **row} for g, row in zip(groups, stats)],
            'ratio': _shown(ratio(sets, pairs)),
            **({'natural': True} if count == natural else {}),
        })
    return out


def _shown(value: float):
    """A ratio as JSON carries it: ``None`` for no bound."""
    return None if math.isinf(value) else round(value, 2)


def matrix(sections, pairs) -> list[list]:
    """``[[i, j, density], ...]`` between the sections ``[(name, ids)]`` (indexes in that order), only pairs of
    sections with a relation between them: the density table a model reads beside the candidates."""
    sets = [set(ids) for _, ids in sections]
    out = []
    for i, j in itertools.combinations(range(len(sets)), 2):
        d = density(sets[i], sets[j], pairs)
        if d > 0:
            out.append([i, j, round(d, 2)])
    return out
