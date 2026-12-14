"""Tests for :mod:`secondbrain.cohesion`: relation density between the sections of a pillar page and the cuts along
whole sections it offers as hints for a split."""
from __future__ import annotations

import math

from secondbrain import cohesion


def _chain(name, n, rels):
    ids = [f'{name}{i}' for i in range(n)]
    rels += [(ids[i], ids[i - 1]) for i in range(1, n)]
    return ids


def _two_subjects():
    """Four sections: a1-a2 link much, b1-b2 link much, one relation between the two subjects."""
    rels = []
    secs = [(name, _chain(name, 10, rels)) for name in ('a1', 'a2', 'b1', 'b2')]
    a1, a2, b1, b2 = (ids for _, ids in secs)
    rels += [(a1[i], a2[i]) for i in range(8)] + [(b1[i], b2[i]) for i in range(8)] + [(a2[9], b1[9])]
    return secs, cohesion.pairs_of(rels)


def test_density_counts_a_pair_once_whatever_its_direction():
    pairs = cohesion.pairs_of([('x', 'y'), ('y', 'x'), ('x', 'x'), ('x', 'z')])
    assert pairs == {('x', 'y'), ('x', 'z')}
    assert cohesion.density(['x'], ['y', 'z'], pairs) == 100.0
    assert cohesion.intra(['x', 'y', 'z'], pairs) == 100.0 * 2 / 3
    assert cohesion.intra(['x'], pairs) == 0.0 and cohesion.density([], ['x'], pairs) == 0.0


def test_candidates_cut_along_whole_sections_within_cap():
    secs, pairs = _two_subjects()
    out = cohesion.candidates(secs, [], pairs, cap=25, min_size=5)
    assert [c['k'] for c in out['candidates']][0] == 2  # ceil(40 / 25)
    first = out['candidates'][0]
    assert [g['sections'] for g in first['groups']] == [['a1', 'a2'], ['b1', 'b2']]
    assert all(g['size'] <= 25 for c in out['candidates'] for g in c['groups'])
    for c in out['candidates']:  # sections are units: each candidate holds every section once, none cut
        assert sorted(s for g in c['groups'] for s in g['sections']) == ['a1', 'a2', 'b1', 'b2']
    assert first['ratio'] > 10 and not out['sparse']
    assert round(cohesion.ratio([secs[0][1] + secs[1][1], secs[2][1] + secs[3][1]], pairs), 2) == first['ratio']


def test_a_cut_through_a_subject_has_a_low_ratio():
    secs, pairs = _two_subjects()
    a1, a2, b1, b2 = (ids for _, ids in secs)
    good = cohesion.ratio([a1 + a2, b1 + b2], pairs)
    bad = cohesion.ratio([a1 + b1, a2 + b2], pairs)
    assert good > 10 > 3 > bad
    assert cohesion.ratio([a1 + a2, ['lonely']], pairs) == math.inf  # a group linked to no other: no bound


def test_small_units_join_the_group_they_link_to_most():
    secs, pairs = _two_subjects()
    rels = []
    small = _chain('s', 3, rels)
    rels += [(small[0], secs[2][1][0]), (small[1], secs[3][1][1]), (small[2], secs[0][1][0])]
    pairs = pairs | cohesion.pairs_of(rels)
    out = cohesion.candidates(secs + [('s', small)], [], pairs, cap=25, min_size=5)
    for c in out['candidates']:
        sizes = [g['size'] for g in c['groups']]
        assert min(sizes) >= 5, sizes  # the 3-card section never stands alone
        holder = next(g for g in c['groups'] if 's' in g['sections'])
        assert 'b1' in holder['sections'] or 'b2' in holder['sections']  # two of its three relations go there


def test_a_small_unit_linked_to_nothing_stays_a_group_of_its_own():
    secs, pairs = _two_subjects()
    out = cohesion.candidates(secs + [('alone', ['z1', 'z2'])], [], pairs, cap=25, min_size=5)
    assert any(g['sections'] == ['alone'] for c in out['candidates'] for g in c['groups'])


def test_cards_in_no_section_join_the_section_they_link_to_and_the_rest_form_one_unit():
    secs, pairs = _two_subjects()
    pairs = pairs | cohesion.pairs_of([('loose1', secs[3][1][2]), ('loose1', secs[3][1][3])])
    us = cohesion.units(secs, ['loose1', 'loose2'], pairs)
    assert us[3]['name'] == 'b2' and us[3]['cards'] == ['loose1'] and 'loose1' in us[3]['ids']
    assert us[-1] == {'name': None, 'ids': ['loose2'], 'cards': ['loose2']}
    out = cohesion.candidates(secs, ['loose1', 'loose2'], pairs, cap=25, min_size=1)
    holder = next(g for g in out['candidates'][0]['groups'] if 'b2' in g['sections'])
    assert 'loose1' in holder['cards']


def test_sparse_relations_mark_the_candidate_sparse():
    secs = [(f's{i}', [f's{i}_{j}' for j in range(10)]) for i in range(4)]
    pairs = cohesion.pairs_of([('s0_0', 's0_1'), ('s1_0', 's1_1'), ('s2_0', 's3_0')])
    out = cohesion.candidates(secs, [], pairs, cap=25, min_size=5)
    assert out['sparse'] is True and out['pairs'] == 3
    assert cohesion.sparse([cid for _, ids in secs for cid in ids], pairs)
    _two, dense = _two_subjects()
    assert not cohesion.sparse([cid for _, ids in _two for cid in ids], dense)


def test_one_section_offers_no_cut():
    out = cohesion.candidates([('only', ['a', 'b', 'c'])], [], set(), cap=2, min_size=1)
    assert out['candidates'] == [] and out['units'][0]['size'] == 3
