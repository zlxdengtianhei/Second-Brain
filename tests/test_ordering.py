"""Learning order on map pages (:mod:`secondbrain.ordering`): which card of a section comes first, which section of a
pillar, and which cards stand for a section. The review queue's order (:func:`secondbrain.moc.learning_order`) and
the cycles `sb status` reports are not changed by it."""
from __future__ import annotations

from secondbrain import moc, ordering
from secondbrain.vault import Card


def card(n, rels=()):
    cid = "c%d" % n
    fm = {"id": cid, "title": "card %d" % n, "domain": "d"}
    if rels:
        fm["relations"] = [{"type": t, "target": "c%d" % target} for t, target in rels]
    return Card(id=cid, title="card %d" % n, domain="d", path="10_Knowledge/d/%s.md" % cid, raw=b"", fm=fm, body="",
                sha256="s%d" % n)


def cards(*made):
    return {c.id: c for c in made}


def test_part_of_puts_the_whole_first():
    # c1 is a part of c3, and c2 has c4 as its part: the whole comes first however the map ranked them
    cs = cards(card(1, [("part_of", 3)]), card(2, [("has_part", 4)]), card(3), card(4))
    rank = {"c1": 0, "c4": 1, "c3": 2, "c2": 3}
    order, issues = ordering.order_cards(["c1", "c2", "c3", "c4"], cs, rank=rank)
    assert order.index("c3") < order.index("c1") and order.index("c2") < order.index("c4")
    assert issues == []


def test_a_reading_order_passed_as_levels_places_part_and_whole_and_prerequisites_still_win():
    # `sb guide`'s reading order reaches the page as levels (a card's place) with the relations a reading order cannot
    # override: part and whole follow the order (c3, the whole, read after its part c1), c2 depends on c4 and moves
    # after it
    cs = cards(card(1, [("part_of", 3)]), card(2, [("depends_on", 4)]), card(3), card(4))
    place = {"c1": 0, "c3": 1, "c2": 2, "c4": 3}
    order, issues = ordering.order_cards(["c3", "c2", "c1", "c4"], cs, levels=place,
                                         kinds=ordering.AFTER_READING_ORDER)
    assert order == ["c1", "c3", "c4", "c2"] and issues == []
    assert ordering.edges(["c1", "c3"], cs, ordering.AFTER_READING_ORDER) == {}
    assert ordering.edges(["c1", "c3"], cs) == {"c3": {"c1"}}  # without an order the whole still comes first
    assert set(ordering.AFTER_READING_ORDER) == set(ordering.BEFORE) - ordering.PART


def test_tests_come_after_the_card_they_test():
    cs = cards(card(1, [("tests", 2)]), card(2), card(3, [("tested_by", 4)]), card(4), card(5, [("example_of", 2)]))
    order, _ = ordering.order_cards(["c1", "c2", "c3", "c4", "c5"], cs)
    assert order.index("c2") < order.index("c1") and order.index("c3") < order.index("c4")
    assert order.index("c2") < order.index("c5")  # an example after what it is an example of


def test_relations_out_of_the_set_and_unordered_types_do_not_order():
    cs = cards(card(1, [("depends_on", 9), ("similar_to", 2)]), card(2, [("contrasts_with", 1)]))
    order, _ = ordering.order_cards(["c2", "c1"], cs, rank={"c2": 0, "c1": 1})
    assert order == ["c2", "c1"]  # the map's order: no relation here says otherwise
    assert ordering.order_cards([], cs) == ([], [])


def test_level_breaks_ties_then_more_depended_on_first():
    # no order between c1, c2, c3 themselves; c4 and c5 depend on c2, c6 on c1
    cs = cards(card(1), card(2), card(3), card(4, [("depends_on", 2)]), card(5, [("depends_on", 2)]),
               card(6, [("depends_on", 1)]))
    ids = ["c1", "c2", "c3", "c4", "c5", "c6"]
    rank = {cid: i for i, cid in enumerate(ids)}
    order, _ = ordering.order_cards(ids, cs, levels={"c3": 1}, rank=rank)
    assert order[:3] == ["c3", "c2", "c1"]  # level 1 first; then two cards build on c2, one on c1
    order, _ = ordering.order_cards(ids, cs, rank=rank)
    assert order[:2] == ["c2", "c1"]
    assert set(order) == set(ids)


def test_a_cycle_keeps_every_card_and_is_reported():
    # c1 depends on c2 (c2 first) and is the whole c2 is a part of (c1 first): no order puts both first
    cs = cards(card(1, [("depends_on", 2)]), card(2, [("part_of", 1)]), card(3, [("depends_on", 1)]))
    order, issues = ordering.order_cards(["c1", "c2", "c3"], cs)
    assert sorted(order) == ["c1", "c2", "c3"] and len(order) == 3
    assert order.index("c1") < order.index("c3")  # the rest of the order still holds
    [issue] = issues
    assert issue["code"] == "page_order_cycle" and issue["card_ids"] == ["c1"]


def _cycle_beside_a_chain(rel_3_to_2):
    """c1 depends on c2, c2 on c3, c3 ``rel_3_to_2`` c2 (c2 and c3 make a cycle), c4, c5 and c6 depend on c1; each
    relation is also stored the other way round, as `sb` writes it."""
    back = {"depends_on": "required_by", "part_of": "has_part"}
    return cards(card(1, [("depends_on", 2), ("required_by", 4), ("required_by", 5), ("required_by", 6)]),
                 card(2, [("depends_on", 3), ("required_by", 1), (back[rel_3_to_2], 3)]),
                 card(3, [(rel_3_to_2, 2), ("required_by", 2)]),
                 card(4, [("depends_on", 1)]), card(5, [("depends_on", 1)]), card(6, [("depends_on", 1)]))


def test_a_cycle_is_broken_inside_it_and_keeps_the_order_of_the_cards_outside_it():
    # c1 has more cards after it than any card of the cycle, but it waits for c2 and is in no cycle: the cycle is
    # broken first, inside it, and only the card placed before its predecessor is named
    cs = _cycle_beside_a_chain("part_of")
    ids = ["c1", "c2", "c3", "c4", "c5", "c6"]
    order, issues = ordering.order_cards(ids, cs, rank={c: i for i, c in enumerate(ids)})
    assert sorted(order) == ids
    assert order.index("c2") < order.index("c1") < min(order.index(c) for c in ("c4", "c5", "c6"))
    [issue] = issues
    assert issue["code"] == "page_order_cycle" and "c1" not in issue["card_ids"]
    assert set(issue["card_ids"]) <= {"c2", "c3"}


def test_strongly_connected_groups_in_one_place():
    after = {"a": {"b"}, "b": {"a", "c"}, "c": {"d"}, "d": {"c"}, "e": {"a"}}
    assert ordering.strongly_connected(["a", "b", "c", "d", "e"], after) == [["a", "b"], ["c", "d"], ["e"]]
    cs = _cycle_beside_a_chain("depends_on")
    assert moc.prerequisite_cycles(list(cs.values())) == [["c2", "c3"]]


def test_check_order_moves_a_section_behind_its_prerequisite_and_says_so():
    # A holds what two cards of B build on, and nothing of A builds on B: B moves behind A. One relation from C to
    # A is not strong enough to move anything; B and C point at each other, which constrains nothing.
    cs = cards(card(1), card(2), card(3, [("depends_on", 1)]), card(4, [("depends_on", 2)]),
               card(5, [("depends_on", 1)]), card(6, [("depends_on", 3)]), card(3 + 4, [("depends_on", 6)]))
    sections = [("B", ["c3", "c4", "c7"]), ("A", ["c1", "c2"]), ("C", ["c5", "c6"])]
    constraints = ordering.section_constraints(sections, cs)
    assert ("A", "B", 2) in constraints and ("A", "C", 1) in constraints
    assert not [c for c in constraints if {c[0], c[1]} == {"B", "C"}]
    order, fixes = ordering.check_order(["B", "A", "C"], constraints)
    assert order == ["A", "B", "C"]
    assert len(fixes) == 1 and "'B' moved after 'A'" in fixes[0]
    assert ordering.check_order(["A", "C", "B"], constraints) == (["A", "C", "B"], [])  # kept: nothing broken
    assert ordering.check_order(["C", "A", "B"], constraints)[0] == ["C", "A", "B"]  # one relation: weak


def test_broken_names_the_strong_constraints_an_order_breaks_without_moving_anything():
    # The same constraints as above: B listed before A breaks the strong one; C before A breaks only a weak one; B
    # and C constrain nothing; a name that is not in the order is passed over.
    cs = cards(card(1), card(2), card(3, [("depends_on", 1)]), card(4, [("depends_on", 2)]),
               card(5, [("depends_on", 1)]), card(6, [("depends_on", 3)]), card(3 + 4, [("depends_on", 6)]))
    constraints = ordering.section_constraints([("B", ["c3", "c4", "c7"]), ("A", ["c1", "c2"]),
                                                ("C", ["c5", "c6"])], cs)
    assert ordering.broken(["B", "A", "C"], constraints) == [("B", [("A", 2)])]
    assert ordering.broken(["C", "A", "B"], constraints) == []
    assert ordering.broken(["A", "B", "C"], constraints) == []
    assert ordering.broken(["B", "C"], constraints) == []
    assert ordering.broken(["C", "A", "B"], constraints, strong=1) == [("C", [("A", 1)])]
    # one name listed before two of its prerequisites: one entry, both named, in the order of the constraints
    two = [("X", "Z", 3), ("Y", "Z", 2)]
    assert ordering.broken(["Z", "X", "Y"], two) == [("Z", [("X", 3), ("Y", 2)])]


def test_representatives_are_the_most_pointed_at_then_first_in_order():
    cs = cards(card(1), card(2), card(3), card(4), card(5, [("depends_on", 3), ("similar_to", 3)]),
               card(6, [("example_of", 4)]))
    pointed = ordering.pointed_at(cs.values())
    assert pointed == {"c3": 2, "c4": 1}
    assert ordering.representatives(["c1", "c2", "c3", "c4", "c5"], pointed) == ["c3", "c4", "c1"]
    assert ordering.representatives(["c2", "c1", "c3"], pointed) == ["c3", "c2"]
    assert ordering.representatives(["c2"], pointed) == ["c2"]
    assert ordering.representatives([], pointed) == []


def test_learning_order_and_prerequisite_cycles_are_unchanged():
    """The review queue and `sb status` read only the four prerequisite relations, as before."""
    cs = cards(card(1, [("part_of", 2)]), card(2, [("example_of", 1)]), card(3, [("depends_on", 4)]), card(4))
    ordered, issues = moc.learning_order(list(cs.values()))
    assert [c.id for c in ordered] == ["c1", "c2", "c4", "c3"] and issues == []
    assert moc.prerequisite_cycles(list(cs.values())) == []  # part_of / example_of make no learning-order cycle
