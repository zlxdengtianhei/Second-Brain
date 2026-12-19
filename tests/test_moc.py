"""Tests for secondbrain.moc (MOC projection).

Covered here, per the moc-impl task:

* no-card-lost / full reachability on a synthetic 1781-card pile-up;
* the shared-MOC case (``attention``/``transformer`` share one MOC) including
  ``affected_domains`` expansion;
* a real, valid taxonomy fragment used read-only for classification;
* the four prerequisite edges decide learning order and other relation types
  do **not** affect it; cycles are reported but never drop a card;
* page size / topic size / visual-line budgets;
* pagination navigation is reachable for every generated page and card;
* stable (deterministic) bytes across repeated builds.

Only vault.Card/Snapshot + standard library are used (no vault writes).
"""
from __future__ import annotations

import re

from secondbrain.vault import Card, Snapshot
from secondbrain import labels, moc, pagelines


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def make_card(i, domain, pillar=None, topic=None, rels=None, path=None):
    fm = {"id": "c%d" % i, "title": "卡%d" % i, "domain": domain}
    if pillar is not None:
        fm["pillar"] = pillar
    if topic is not None:
        fm["topic"] = topic
    if rels:
        fm["relations"] = rels
    p = path or "10_Knowledge/%s/c%d.md" % (domain, i)
    return Card(id="c%d" % i, title="卡%d" % i, domain=domain, path=p,
                raw=b"", fm=fm, body="", sha256="s%05d" % i)


def catalog(domain_mocs):
    domains = {d: {"moc": m, "question": "?"} for d, m in domain_mocs.items()}
    return {
        "schema": "secondbrain-catalog/1",
        "tracks": [{"id": "t1", "title": "所有", "domains": list(domains)}],
        "domains": domains,
        "relation_types": ["depends_on", "follows", "required_by", "precedes",
                           "similar_to", "contrasts_with", "part_of",
                           "generalizes", "specializes"],
        "inverse_relations": {
            "depends_on": "required_by", "required_by": "depends_on",
            "follows": "precedes", "precedes": "follows",
            "similar_to": "similar_to", "contrasts_with": "contrasts_with",
            "part_of": "generalizes", "generalizes": "part_of",
            "specializes": "specializes",
        },
        "domain_relations": {},
    }


def snapshot(cards, taxonomies, cat):
    return Snapshot(root=None, cards=cards, registry={}, catalog=cat,
                    taxonomies=taxonomies, issues=[], fingerprint="fp")


def page_texts(proj):
    return {k: v.decode("utf-8") for k, v in proj.files.items()}


def placements_in(texts, path):
    """Count list-entry occurrences ``- [[path|...`` across all pages."""
    count = 0
    for t in texts.values():
        count += len(re.findall(re.escape("\n- [[" + path + "|"), t))
    return count


# Real, valid taxonomy fragment (names taken from 20_MOCs/_pillars/<title>.yaml).
REAL_FRAG = {
    "title": "Example Attention Map",
    "narrative": "从最小单位 token 出发，自注意力做信息路由，前馈网络做知识加工。",
    "pillars": [
        {"name": "示例支柱：位置之间的信息流", "order": 2,
         "why": "承接 QKV 与打分。",
         "topics": ["示例主题：自注意力", "示例主题：投影矩阵"]},
        {"name": "示例支柱：信息路由", "order": 1,
         "why": "承接输入表示与层堆叠。",
         "topics": ["示例主题：总览", "示例主题：残差连接"]},
    ],
}
REAL_PILLARS = [p["name"] for p in REAL_FRAG["pillars"]]
REAL_TOPICS = {p["name"]: list(p["topics"]) for p in REAL_FRAG["pillars"]}


# --------------------------------------------------------------------------
# learning_order
# --------------------------------------------------------------------------
def _cards_with_edges(edges, domains=("d",)):
    """edges is list of (src_id, dst_id, type); src learned before dst."""
    rels = {}
    for i, (src, dst, typ) in enumerate(edges):
        rels.setdefault(src, []).append({"target": dst, "type": typ})
    return [make_card(n, domains[0], rels=rels.get("c%d" % n))
            for n in range(1, max((int(a[1:]) for a, _, _ in edges), default=1) + 1)]


def test_learning_order_four_prerequisite_edges():
    # depends_on: c2 depends on c1 -> c1 first
    # follows:    c4 follows c3 -> c3 first
    # required_by:c6 is required by c5 -> c6 before c5
    # precedes:   c8 precedes c7 -> c8 before c7
    cards = _cards_with_edges([
        ("c2", "c1", "depends_on"),
        ("c4", "c3", "follows"),
        ("c6", "c5", "required_by"),
        ("c8", "c7", "precedes"),
    ])
    order, issues = moc.learning_order(cards)
    assert issues == []
    pos = {c.id: i for i, c in enumerate(order)}
    assert {c.id for c in order} == {"c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8"}
    assert pos["c1"] < pos["c2"]
    assert pos["c3"] < pos["c4"]
    assert pos["c6"] < pos["c5"]
    assert pos["c8"] < pos["c7"]


def test_learning_order_other_relations_do_not_change_order():
    base = _cards_with_edges([("c2", "c1", "depends_on"), ("c4", "c3", "follows")])
    noisy = _cards_with_edges([
        ("c2", "c1", "depends_on"),
        ("c4", "c3", "follows"),
        ("c9", "c1", "similar_to"),   # unrelated target c9 (no prereq chain)
    ])
    order_base, _ = moc.learning_order(base)
    order_noisy, _ = moc.learning_order(noisy)
    # The relative order of the prerequisite-affected cards is identical despite
    # the added non-prerequisite (similar_to) edge.
    base_ids = [c.id for c in order_base]
    noisy_ids = [c.id for c in order_noisy]
    assert sorted(noisy_ids) == ["c%d" % i for i in range(1, 10)]
    for x in ("c1", "c2", "c3", "c4"):
        assert base_ids.index(x) == noisy_ids.index(x)


def test_learning_order_cycle_keeps_every_card():
    cards = _cards_with_edges([
        ("c1", "c2", "depends_on"),   # c2 before c1
        ("c2", "c1", "depends_on"),   # c1 before c2  -> 2-cycle
        ("c3", "c2", "follows"),      # c2 before c3
    ])
    order, issues = moc.learning_order(cards)
    assert sorted(c.id for c in order) == ["c1", "c2", "c3"]
    codes = [i["code"] for i in issues]
    assert "learning_order_cycle" in codes
    # cycle members retained
    cyc = [i for i in issues if i["code"] == "learning_order_cycle"][0]
    assert set(cyc["card_ids"]) == {"c1", "c2"}


def test_a_cycle_is_only_the_cards_that_lead_back_to_themselves():
    # drill 3: status said 14, the daily queue 186 and a Tarjan count 51 for the same vault
    cards = _cards_with_edges([
        ("c1", "c2", "depends_on"), ("c2", "c1", "depends_on"),   # c1 <-> c2
        ("c3", "c2", "follows"),                                  # c3 after the cycle: not in it
        ("c4", "c3", "depends_on"), ("c5", "c4", "depends_on"),   # c3 -> c4 -> c5
        ("c6", "c5", "depends_on"), ("c5", "c6", "depends_on"),   # c5 <-> c6, downstream of c3 and c4
        ("c7", "c8", "required_by"), ("c8", "c7", "precedes"),    # c7 before c8 and c8 before c7
    ])
    assert moc.prerequisite_cycles(cards) == [["c1", "c2"], ["c5", "c6"], ["c7", "c8"]]
    _, issues = moc.learning_order(cards)
    assert [i["card_ids"] for i in issues if i["code"] == "learning_order_cycle"] == [
        ["c1", "c2"], ["c5", "c6"], ["c7", "c8"]]  # c3 and c4 sit between two cycles; the old count took them in


def test_cycles_are_counted_once_for_the_vault_even_across_maps():
    cat = catalog({"attention": "Example Attention Map", "other": "Other Map"})
    cards = {
        "c1": make_card(1, "attention", rels=[{"target": "c2", "type": "depends_on"}]),
        "c2": make_card(2, "other", rels=[{"target": "c1", "type": "depends_on"}]),
        "c3": make_card(3, "attention", rels=[{"target": "c4", "type": "depends_on"}]),
        "c4": make_card(4, "attention", rels=[{"target": "c3", "type": "depends_on"}]),
    }
    proj = moc.build_mocs(snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat))
    cycles = [i for i in proj.issues if i["code"] == "learning_order_cycle"]
    assert [(i["card_ids"], i["mocs"]) for i in cycles] == [
        (["c1", "c2"], ["Example Attention Map", "Other Map"]), (["c3", "c4"], ["Example Attention Map"])]
    scoped = moc.build_mocs(snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat), affected_domains=["other"])
    assert [i["card_ids"] for i in scoped.issues if i["code"] == "learning_order_cycle"] == [["c1", "c2"]]


# --------------------------------------------------------------------------
# build_mocs — shared MOC, real fragment
# --------------------------------------------------------------------------
def test_shared_moc_is_rebuilt_atomically():
    cat = catalog({"attention": "Example Attention Map",
                   "transformer": "Example Attention Map"})
    cards = {}
    cards.update({id(c) if False else "c%d" % i: make_card(
        i, "attention", REAL_PILLARS[0], REAL_TOPICS[REAL_PILLARS[0]][0])
        for i in range(1, 6)})
    for i in range(6, 9):
        cards["c%d" % i] = make_card(i, "transformer",
                                     REAL_PILLARS[1], REAL_TOPICS[REAL_PILLARS[1]][0])
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)

    # Rebuild only the "attention" domain; the shared MOC must come back whole,
    # with both domains' cards covered.
    proj = moc.build_mocs(snap, affected_domains={"attention"})
    mocs = proj.metrics["mocs"]
    assert set(mocs) == {"Example Attention Map"}
    assert set(mocs["Example Attention Map"]["domains"]) == {"attention", "transformer"}
    covered = proj.metrics["covered"]
    assert len(covered) == 8
    assert all(cid in covered for cid in cards)


def test_mixed_domain_moc_covers_both_domains():
    cat = catalog({"attention": "Example Attention Map",
                   "transformer": "Example Attention Map"})
    cards = {}
    for i in range(1, 5):
        cards["c%d" % i] = make_card(i, "attention", REAL_PILLARS[0], "示例主题：自注意力")
    for i in range(5, 8):
        cards["c%d" % i] = make_card(i, "transformer", REAL_PILLARS[1], "示例主题：总览")
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap)
    text = page_texts(proj)
    root = text["20_MOCs/Example Attention Map.md"]
    # Both domains appear on the root page and every card is placed once.
    assert "attention" in root and "transformer" in root
    for cid, c in cards.items():
        assert placements_in(text, c.path) == 1, cid


def test_real_taxonomy_fragment_read_only_classification():
    cat = catalog({"attention": "Example Attention Map",
                   "transformer": "Example Attention Map"})
    cards = {
        "c1": make_card(1, "attention", REAL_PILLARS[0], REAL_TOPICS[REAL_PILLARS[0]][0]),
        "c2": make_card(2, "attention", REAL_PILLARS[1], REAL_TOPICS[REAL_PILLARS[1]][1]),
        "c3": make_card(3, "attention", "不存在的支柱", "某主题"),  # illegal pillar
        "c4": make_card(4, "transformer"),                        # unclassified
    }
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap)
    m = proj.metrics["mocs"]["Example Attention Map"]
    assert m["classified"] == 2
    assert m["invalid"] == 1
    assert m["unclassified"] == 1
    text = page_texts(proj)
    # The illegal card is listed in a residual page (its pillar is unknown).
    residual = labels.moc()["residual"]
    residual_text = "".join(t for k, t in text.items()
                            if k.endswith("/00%s--01.md" % residual) or k.endswith("/00%s--02.md" % residual))
    assert "不存在的支柱" in residual_text
    # Illegal classifications are surfaced as issues (and never dropped).
    codes = [i["code"] for i in proj.issues]
    assert "invalid_classification" in codes
    assert "unclassified" in codes
    # 4 cards all reachable.
    assert sorted(proj.metrics["covered"]) == ["c1", "c2", "c3", "c4"]


# --------------------------------------------------------------------------
# build_mocs — 1781-card pile-up, no card lost, budgets, navigation
# --------------------------------------------------------------------------
def test_1781_card_pileup_no_card_lost_and_pagination():
    N = 1781
    cat = catalog({"big": "大 MOC", "attention": "Example Attention Map"})
    tax = {
        "大 MOC": {
            "title": "大 MOC",
            "narrative": "大堆积叙事。",
            "pillars": [{"name": "支柱A", "order": 1, "why": "w",
                         "topics": ["主题甲", "主题乙"]}]},
        REAL_FRAG["title"]: REAL_FRAG,
    }
    cards = {}
    # ~1500 unclassified, ~281 classified into 大 MOC's 支柱A.
    classified = 281
    for i in range(1, N + 1):
        if i <= classified:
            pillar, topic = "支柱A", "主题甲" if i % 2 else "主题乙"
            cards["c%d" % i] = make_card(i, "big", pillar, topic)
        else:
            cards["c%d" % i] = make_card(i, "big")
    snap = snapshot(cards, tax, cat)
    proj = moc.build_mocs(snap)
    text = page_texts(proj)

    # No card lost: everything covered and each card placed exactly once.
    assert len(proj.metrics["covered"]) == N
    assert len(set(proj.metrics["covered"])) == N
    for cid, c in cards.items():
        assert placements_in(text, c.path) == 1, cid

    big = proj.metrics["mocs"]["大 MOC"]
    assert big["unclassified"] == N - classified
    # Root page must NOT list all 1781 cards individually.
    root = text["20_MOCs/大 MOC.md"]
    for i in range(N - classified):
        cid = "c%d" % (classified + 1 + i)
        assert ("10_Knowledge/big/" + cid + ".md") not in root, "root must not list unclassified cards"

    # A pillar page is one page, however long, up to the safety line: its topics are its headings.
    pillar_pages = [pg for pg in big["pages"] if pg["kind"] == "pillar"]
    assert [(pg["items"], pg["headings"], pg["parts"]) for pg in pillar_pages] == [(281, 2, 1)]
    for pg in big["pages"]:
        assert pg["items"] <= pagelines.SAFETY_ITEMS, pg["path"]

    # Every generated page is reachable from its own root's 分页索引.
    for mname, mm in proj.metrics["mocs"].items():
        root_text = text[mm["root"]]
        for pg in mm["pages"]:
            assert pg["path"] in root_text, "page %s missing from %s root index" % (pg["path"], mname)

    # Unclassified cards past the safety line are cut into parts, each part linked from the root's residual line.
    residual_pages = [pg for pg in big["pages"] if pg["kind"] == "residual"]
    assert len(residual_pages) == -(-(N - classified) // pagelines.SAFETY_ITEMS)
    residual_line = next(line for line in root.splitlines() if line.startswith("- [[") and residual_pages[0]["path"] in line)
    assert all(pg["path"] in residual_line for pg in residual_pages)


def test_no_page_is_cut_by_position_below_the_safety_line_and_past_it_the_cut_is_reported():
    cat = catalog({"attention": "Example Attention Map"})
    pillar = REAL_PILLARS[0]
    topic = REAL_TOPICS[pillar][0]
    n = pagelines.SAFETY_ITEMS + 1
    cards = {"c%d" % i: make_card(i, "attention", pillar, topic) for i in range(1, n + 1)}
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap, pointers=[])
    pages = [p for p in moc.page_plan(snap, pointers=[]) if p.pillar == pillar]
    assert [(pg.items, pg.part, pg.parts) for pg in pages] == [(pagelines.SAFETY_ITEMS, 1, 2), (1, 2, 2)]
    assert all(pg.path in proj.files for pg in pages)
    [issue] = [i for i in proj.issues if i["code"] == "page_over_safety_line"]
    assert (issue["pillar"], issue["items"], issue["parts"]) == (pillar, n, 2)
    smaller = {cid: c for cid, c in cards.items() if cid != "c%d" % n}
    proj = moc.build_mocs(snapshot(smaller, {REAL_FRAG["title"]: REAL_FRAG}, cat), pointers=[])
    assert not [i for i in proj.issues if i["code"] == "page_over_safety_line"]
    assert [pg.parts for pg in moc.page_plan(snapshot(smaller, {REAL_FRAG["title"]: REAL_FRAG}, cat), pointers=[])
            if pg.pillar == pillar] == [1]


def test_sections_head_a_pillar_page_in_learning_order_and_stale_ids_are_reported():
    cat = catalog({"flat": "平铺图"})
    tax = {"平铺图": {"title": "平铺图", "narrative": "n", "groups": [{"name": "核心组", "why": "先学", "order": 1}],
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"], "group": "核心组",
                                  "sections": [{"name": "分节一", "cards": ["c3", "c1", "c9"]},
                                               {"name": "分节二", "cards": ["c2", "c1"]}]},
                                 {"name": "支柱Q", "order": 2, "why": "w", "topics": ["支柱Q"]}]}}
    cards = {"c%d" % i: make_card(i, "flat", "支柱P", "支柱P") for i in range(1, 5)}
    cards["c3"].fm["relations"] = [{"type": "depends_on", "target": "c1"}]  # c1 is learned before c3
    cards["c5"] = make_card(5, "flat", "支柱Q", "支柱Q")
    proj = moc.build_mocs(snapshot(cards, tax, cat), pointers=[])
    text = page_texts(proj)
    page = text["20_MOCs/平铺图/01支柱P--01.md"]
    heads = [line for line in page.splitlines() if line.startswith("## ") and line != labels.moc()["navigation"]]
    assert heads == ["## 分节一", "## 分节二", "## " + labels.moc()["unsectioned"]]
    one = page.split("## 分节一", 1)[1].split("## 分节二", 1)[0]
    assert one.index("c1.md") < one.index("c3.md")  # learning order inside a section, not list order
    assert "c1.md" not in page.split("## 分节二", 1)[1].split("## " + labels.moc()["unsectioned"], 1)[0]
    codes = {(i["code"], i.get("card")) for i in proj.issues}
    assert ("section_stale_id", "c9") in codes and ("section_duplicate_id", "c1") in codes
    root = text["20_MOCs/平铺图.md"]
    assert "### 核心组" in root and "### " + labels.moc()["ungrouped"] in root
    assert root.index("01·支柱P") < root.index("### " + labels.moc()["ungrouped"]) < root.index("02·支柱Q")
    [p_page] = [p for p in moc.page_plan(snapshot(cards, tax, cat), pointers=[]) if p.pillar == "支柱P"]
    assert (p_page.items, p_page.headings, p_page.largest_group) == (4, 3, 2)


def _tail_order(cards, tax, cat, pillar):
    """The cards in no section of ``pillar``'s page, in page order, and the issues of the build."""
    snap = snapshot(cards, tax, cat)
    [page] = [p for p in moc.page_plan(snap, pointers=[]) if p.pillar == pillar]
    [tail] = [g for g in page.groups if g.kind == "tail"]
    return list(tail.items), moc.build_mocs(snap, pointers=[]).issues


def test_a_pillar_with_no_heading_lists_its_cards_in_learning_order():
    # A three-level pillar with no sections: every card is in no section. part_of and example_of put the whole and
    # the general idea first; the map's own order (by id here) had them after.
    cat = catalog({"flat": "平铺图"})
    tax = {"平铺图": {"title": "平铺图", "narrative": "n",
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"]}]}}
    cards = {"c%d" % i: make_card(i, "flat", "支柱P", "支柱P") for i in range(1, 6)}
    cards["c1"].fm["relations"] = [{"type": "part_of", "target": "c4"}]
    cards["c2"].fm["relations"] = [{"type": "example_of", "target": "c5"}]
    order, issues = _tail_order(cards, tax, cat, "支柱P")
    assert sorted(order) == ["c1", "c2", "c3", "c4", "c5"]
    assert order.index("c4") < order.index("c1") and order.index("c5") < order.index("c2")
    page = page_texts(moc.build_mocs(snapshot(cards, tax, cat), pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
    assert page.index("c4.md") < page.index("c1.md") and page.index("c5.md") < page.index("c2.md")
    assert not [i for i in issues if i["code"] == "page_order_cycle"]


def test_the_cards_in_no_section_of_a_sectioned_pillar_follow_their_relations():
    cat = catalog({"flat": "平铺图"})
    tax = {"平铺图": {"title": "平铺图", "narrative": "n",
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"],
                                  "sections": [{"name": "分节一", "cards": ["c1", "c2"]}]}]}}
    cards = {"c%d" % i: make_card(i, "flat", "支柱P", "支柱P") for i in range(1, 7)}
    cards["c3"].fm["relations"] = [{"type": "part_of", "target": "c6"}]
    cards["c4"].fm["relations"] = [{"type": "example_of", "target": "c5"}]
    order, _ = _tail_order(cards, tax, cat, "支柱P")
    assert sorted(order) == ["c3", "c4", "c5", "c6"]
    assert order.index("c6") < order.index("c3") and order.index("c5") < order.index("c4")


def test_a_cycle_among_the_cards_in_no_section_keeps_every_card_and_is_one_issue():
    # part_of both ways: not one of the four prerequisite edges, so no vault-wide cycle reports it already
    cat = catalog({"flat": "平铺图"})
    tax = {"平铺图": {"title": "平铺图", "narrative": "n",
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"]}]}}
    cards = {"c%d" % i: make_card(i, "flat", "支柱P", "支柱P") for i in range(1, 5)}
    cards["c1"].fm["relations"] = [{"type": "part_of", "target": "c2"}]
    cards["c2"].fm["relations"] = [{"type": "part_of", "target": "c1"}]
    cards["c3"].fm["relations"] = [{"type": "example_of", "target": "c4"}]
    order, issues = _tail_order(cards, tax, cat, "支柱P")
    assert sorted(order) == ["c1", "c2", "c3", "c4"]
    assert order.index("c4") < order.index("c3")
    [issue] = [i for i in issues if i["code"] == "page_order_cycle"]
    assert (issue["moc"], issue["pillar"], issue.get("section")) == ("平铺图", "支柱P", None)
    assert set(issue["card_ids"]) <= {"c1", "c2"}



def _three_pillars(rels, groups=None, orders=None):
    """A map of three pillars (支柱一, 二, 三 in that order) of two cards each, c1-c2, c3-c4, c5-c6, and ``rels``
    (``{card: [(type, target)]}``); ``groups``: ``[(group, [pillar, ...])]`` in their order, else no groups;
    ``orders``: pillar -> its ``order``, for the ones that are not 1, 2, 3."""
    cat = catalog({"three": "三柱图"})
    names = ["支柱一", "支柱二", "支柱三"]
    orders = orders or {}
    tax = {"三柱图": {"title": "三柱图", "narrative": "n",
                    "pillars": [{"name": n, "order": orders.get(n, i), "why": "w", "topics": [n]}
                                for i, n in enumerate(names, 1)]}}
    if groups:
        tax["三柱图"]["groups"] = [{"name": g, "why": "w", "order": i} for i, (g, _) in enumerate(groups, 1)]
        for p in tax["三柱图"]["pillars"]:
            p["group"] = next((g for g, ps in groups if p["name"] in ps), None)
    cards = {"c%d" % i: make_card(i, "three", names[(i - 1) // 2], names[(i - 1) // 2]) for i in range(1, 7)}
    for cid, rs in rels.items():
        cards[cid].fm["relations"] = [{"type": t, "target": tgt} for t, tgt in rs]
    return snapshot(cards, tax, cat)


def test_a_pillar_listed_before_its_prerequisite_pillar_is_reported_and_the_map_keeps_its_order():
    # Both cards of 支柱一 build on 支柱二 (two relations, none back): 支柱一 is listed too early. 支柱二 and 支柱三
    # point at each other, and one 支柱三 card builds on 支柱一 (one relation): neither is reported.
    snap = _three_pillars({"c1": [("depends_on", "c3")], "c2": [("part_of", "c4")],
                           "c3": [("depends_on", "c5")], "c6": [("depends_on", "c4"), ("example_of", "c1")]})
    proj = moc.build_mocs(snap, pointers=[])
    found = [i for i in proj.issues if i["code"] == "pillar_order"]
    assert len(found) == 1
    [issue] = found
    assert (issue["moc"], issue["pillar"], issue["before"]) == ("三柱图", "支柱一", ["支柱二"])
    assert "'支柱二' (2)" in issue["detail"] and "change the pillars' order" in issue["detail"]
    assert "group" not in issue["detail"]
    root = page_texts(proj)["20_MOCs/三柱图.md"]
    assert root.index("01支柱一--01.md") < root.index("02支柱二--01.md") < root.index("03支柱三--01.md")
    assert "20_MOCs/三柱图/01支柱一--01.md" in proj.files



def test_on_a_grouped_map_page_a_pillar_order_issue_says_which_order_to_change():
    # Both cards of 支柱三 build on 支柱二 (two relations, none back). The page lists 乙组 (支柱三) before 甲组 (支柱一,
    # 支柱二): 支柱三 comes too early across groups, and changing the pillars' order would not move it. Inside one group
    # (甲组 holding all three) the pillars' order is what to change.
    rels = {"c5": [("depends_on", "c3")], "c6": [("depends_on", "c4")]}
    across = _three_pillars(rels, groups=[("乙组", ["支柱三"]), ("甲组", ["支柱一", "支柱二"])])
    [issue] = [i for i in moc.build_mocs(across, pointers=[]).issues if i["code"] == "pillar_order"]
    assert (issue["pillar"], issue["before"]) == ("支柱三", ["支柱二"])
    assert "for '支柱二' (another group): change the groups' order or a pillar's group" in issue["detail"]
    assert "the page lists the groups by their order" in issue["detail"]
    assert "change the pillars' order" not in issue["detail"]
    # with the groups the other way round the page lists 支柱二 first: nothing to report
    fixed = _three_pillars(rels, groups=[("甲组", ["支柱一", "支柱二"]), ("乙组", ["支柱三"])])
    assert not [i for i in moc.build_mocs(fixed, pointers=[]).issues if i["code"] == "pillar_order"]
    # inside one group: 支柱一 builds on 支柱二, both in 甲组
    inside = _three_pillars({"c1": [("depends_on", "c3")], "c2": [("depends_on", "c4")]},
                            groups=[("甲组", ["支柱一", "支柱二", "支柱三"])])
    [issue] = [i for i in moc.build_mocs(inside, pointers=[]).issues if i["code"] == "pillar_order"]
    assert (issue["pillar"], issue["before"]) == ("支柱一", ["支柱二"])
    assert "for '支柱二' (same group): change the pillars' order" in issue["detail"]
    assert "another group" not in issue["detail"]


def _pillar_order_issues(snap):
    return [i for i in moc.build_mocs(snap, pointers=[]).issues if i["code"] == "pillar_order"]


def test_a_pillar_order_issue_names_every_step_when_its_prerequisites_stand_in_its_group_and_in_another():
    # 支柱一 builds on 支柱二 (its group, 甲组) and on 支柱三 (乙组), two relations each, none back. Changing only the
    # groups' order leaves 支柱二 after it; changing only the pillars' order leaves 支柱三 after it; both clear it.
    rels = {"c1": [("depends_on", "c3"), ("depends_on", "c5")], "c2": [("depends_on", "c4"), ("depends_on", "c6")]}
    groups = [("甲组", ["支柱一", "支柱二"]), ("乙组", ["支柱三"])]
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=groups))
    assert issue["pillar"] == "支柱一" and sorted(issue["before"]) == ["支柱三", "支柱二"]
    assert "for '支柱二' (same group): change the pillars' order" in issue["detail"]
    assert "for '支柱三' (another group): change the groups' order or a pillar's group" in issue["detail"]
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=groups[::-1]))  # the groups' order only
    assert issue["before"] == ["支柱二"] and "(same group)" in issue["detail"]
    assert "another group" not in issue["detail"]
    swapped = {"支柱一": 2, "支柱二": 1}
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=groups, orders=swapped))  # the pillars' order only
    assert issue["before"] == ["支柱三"] and "(another group)" in issue["detail"]
    assert "same group" not in issue["detail"]
    assert not _pillar_order_issues(_three_pillars(rels, groups=groups[::-1], orders=swapped))  # both


def test_a_pillar_order_issue_for_a_prerequisite_in_no_group_says_to_change_a_pillars_group():
    # 甲组 holds 支柱一 and 支柱三; 支柱二, in no group, is listed after every group, and 支柱一 builds on it. No order of
    # the groups moves it; putting it in 甲组 does, once its order there comes first too.
    rels = {"c1": [("depends_on", "c3")], "c2": [("depends_on", "c4")]}
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=[("甲组", ["支柱一", "支柱三"])]))
    assert (issue["pillar"], issue["before"]) == ("支柱一", ["支柱二"])
    assert "for '支柱二' (in no group): change a pillar's group" in issue["detail"]
    assert "groups' order" not in issue["detail"]
    one = [("甲组", ["支柱一", "支柱二", "支柱三"])]
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=one))  # in the group, still after 支柱一
    assert "for '支柱二' (same group): change the pillars' order" in issue["detail"]
    assert not _pillar_order_issues(_three_pillars(rels, groups=one, orders={"支柱一": 2, "支柱二": 1}))
    # with both in no group on a grouped page, the pillars' order is the step
    [issue] = _pillar_order_issues(_three_pillars(rels, groups=[("乙组", ["支柱三"])]))
    assert "for '支柱二' (both in no group): change the pillars' order" in issue["detail"]


def test_pillars_in_order_or_pointing_both_ways_are_not_reported():
    # 支柱二 builds on 支柱一 (in order); 支柱二 and 支柱三 point at each other twice each way
    snap = _three_pillars({"c3": [("depends_on", "c1"), ("depends_on", "c5")],
                           "c4": [("depends_on", "c2"), ("depends_on", "c6")],
                           "c5": [("part_of", "c3")], "c6": [("part_of", "c4")]})
    assert not [i for i in moc.build_mocs(snap, pointers=[]).issues if i["code"] == "pillar_order"]


def test_a_prerequisite_cycle_beside_a_chain_is_reported_once():
    # c2 and c3 depend on each other; c1 depends on c2 and c4..c6 on c1, all cards in no section: the cycle is the
    # vault-wide learning_order_cycle only, the page does not report it again, and c2 still comes before c1
    cat = catalog({"flat": "平铺图"})
    tax = {"平铺图": {"title": "平铺图", "narrative": "n",
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"]}]}}
    cards = {"c%d" % i: make_card(i, "flat", "支柱P", "支柱P") for i in range(1, 7)}
    cards["c1"].fm["relations"] = [{"type": "depends_on", "target": "c2"}]
    cards["c2"].fm["relations"] = [{"type": "depends_on", "target": "c3"}]
    cards["c3"].fm["relations"] = [{"type": "depends_on", "target": "c2"}]
    for i in (4, 5, 6):
        cards["c%d" % i].fm["relations"] = [{"type": "depends_on", "target": "c1"}]
    order, issues = _tail_order(cards, tax, cat, "支柱P")
    assert sorted(order) == ["c%d" % i for i in range(1, 7)] and order.index("c2") < order.index("c1")
    codes = [i["code"] for i in issues]
    assert codes.count("learning_order_cycle") == 1 and "page_order_cycle" not in codes


def test_stable_output_across_runs():
    cat = catalog({"attention": "Example Attention Map"})
    cards = {id(c) if False else "c%d" % i: make_card(
        i, "attention", REAL_PILLARS[0], REAL_TOPICS[REAL_PILLARS[0]][0])
        for i in range(1, 30)}
    for i in range(30, 60):
        cards["c%d" % i] = make_card(i, "attention")
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    a = moc.build_mocs(snap)
    b = moc.build_mocs(snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, catalog(
        {"attention": "Example Attention Map"})))
    assert a.files == b.files
    assert a.metrics == b.metrics


# --------------------------------------------------------------------------
# issues
# --------------------------------------------------------------------------
def test_non_prereq_relation_types_are_rendered_not_omitted():
    cat = catalog({"attention": "Example Attention Map"})
    cards = {
        "c1": make_card(1, "attention", REAL_PILLARS[0], "示例主题：自注意力"),
        "c2": make_card(2, "attention", REAL_PILLARS[0], "示例主题：自注意力",
                        [{"target": "c1", "type": "similar_to"},
                         {"target": "c1", "type": "contrasts_with"},
                         {"target": "c1", "type": "depends_on"}]),
    }
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap)
    text = page_texts(proj)
    pill_page = [t for k, t in text.items()
                 if k.endswith("/02示例支柱：位置之间的信息流--01.md")]
    assert pill_page
    body = pill_page[0]
    for typ in ("similar_to", "contrasts_with", "depends_on"):
        assert ("%s→" % typ) in body, typ


def test_cycle_and_unknown_target_are_issues_without_losing_cards():
    cat = catalog({"attention": "Example Attention Map"})
    cards = {
        "c1": make_card(1, "attention", REAL_PILLARS[0], "示例主题：自注意力",
                        [{"target": "c2", "type": "depends_on"}]),
        "c2": make_card(2, "attention", REAL_PILLARS[0], "示例主题：自注意力",
                        [{"target": "c1", "type": "depends_on"}]),
        "c3": make_card(3, "attention", REAL_PILLARS[0], "示例主题：自注意力",
                        [{"target": "c999", "type": "relates_to"}]),
    }
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap)
    codes = [i["code"] for i in proj.issues]
    assert "learning_order_cycle" in codes
    assert "unknown_relation_target" in codes
    # all three cards still reachable
    assert sorted(proj.metrics["covered"]) == ["c1", "c2", "c3"]


def test_affected_domains_unknown_reports_issue():
    cat = catalog({"attention": "Example Attention Map"})
    cards = {"c1": make_card(1, "attention", REAL_PILLARS[0], "示例主题：自注意力")}
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap, affected_domains={"不存在的域"})
    codes = [i["code"] for i in proj.issues]
    assert "domain_not_in_catalog" in codes


# --------------------------------------------------------------------------
# P0: a map build reads the vault-wide overlap facts once, not once per card
# --------------------------------------------------------------------------
def test_a_map_build_gathers_the_overlap_index_once(monkeypatch):
    from secondbrain import membership
    cat = catalog({"attention": "Example Attention Map"})
    pillar = REAL_PILLARS[0]
    topic = REAL_TOPICS[pillar][0]
    cards = {"c%d" % i: make_card(i, "attention", pillar, topic) for i in range(1, 400)}
    cards["c2"].fm["relations"] = [{"type": "same_concept_as", "target": "c1"}]
    cards["c3"].fm["split_from"] = "c1"
    calls = []
    real = membership.overlap_index

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(membership, "overlap_index", counted)
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    proj = moc.build_mocs(snap, pointers=[])
    assert len(calls) == 1
    # the incoming edges still reach the notice of the card they point at (and nothing else gets one)
    noted = {cid for cid in cards
             if membership.overlap_notice(cards[cid], snap, [], language="zh") is not None}
    assert noted == {"c1", "c2", "c3"}
    text = "".join(page_texts(proj).values())
    assert "same_concept_as" in text and "split_from" in text


def test_review_card_metas_gather_the_overlap_index_once(monkeypatch):
    """`sb status` and the review queue read every card's overlap notice: one index, not one per card (the
    retest vault of 8,738 cards took minutes when each card rebuilt it)."""
    from secondbrain import membership, reviews
    cat = catalog({"attention": "Example Attention Map"})
    pillar = REAL_PILLARS[0]
    topic = REAL_TOPICS[pillar][0]
    cards = {"c%d" % i: make_card(i, "attention", pillar, topic) for i in range(1, 60)}
    cards["c2"].fm["relations"] = [{"type": "same_concept_as", "target": "c1"}]
    calls = []
    real = membership.overlap_index

    def counted(*a, **k):
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(membership, "overlap_index", counted)
    snap = snapshot(cards, {REAL_FRAG["title"]: REAL_FRAG}, cat)
    metas = reviews.card_metas(snap, pointer_rows=[], ledger_rows=[])
    assert len(calls) == 1
    noted = {m.id for m in metas if m.overlap_notice}
    assert noted == {"c1", "c2"}


def test_two_pillars_of_one_map_past_the_safety_line_are_two_issues(monkeypatch):
    """Judge, item 1: issues were told apart only by (code, map, card ids), so a second pillar past the safety line
    (and a second unknown pillar group) of the same map was dropped. Each pillar is its own finding."""
    monkeypatch.setattr(moc, "SAFETY_ITEMS", 5)
    monkeypatch.setattr(pagelines, "SAFETY_ITEMS", 5)
    cat = catalog({"attention": "Example Attention Map"})
    frag = {**REAL_FRAG, "pillars": [{**p, "group": "没有这个组%d" % i} for i, p in enumerate(REAL_FRAG["pillars"])]}
    cards = {}
    for i in range(1, 15):
        pillar = REAL_PILLARS[i % 2]
        cards["c%d" % i] = make_card(i, "attention", pillar, REAL_TOPICS[pillar][0])
    snap = snapshot(cards, {REAL_FRAG["title"]: frag}, cat)
    proj = moc.build_mocs(snap, pointers=[])
    over = sorted(i["pillar"] for i in proj.issues if i["code"] == "page_over_safety_line")
    assert over == sorted(REAL_PILLARS)
    unknown = sorted(i["pillar"] for i in proj.issues if i["code"] == "pillar_group_unknown")
    assert unknown == sorted(REAL_PILLARS)


def test_a_pointer_of_a_shared_map_listed_in_a_section_is_shown_as_a_pointer():
    """Judge, not blocking: on a map two domains share, a card of domain A mounted as a pointer under domain B's
    pillar and listed in that pillar's section was rendered as its canonical card line (the map's cards include
    domain A's)."""
    from secondbrain import pointers as pointer_store
    cat = catalog({"attention": "Example Attention Map", "llm": "Example Attention Map"})
    home, other = REAL_PILLARS[0], REAL_PILLARS[1]
    frag = {**REAL_FRAG, "pillars": [
        {**REAL_FRAG["pillars"][0]},
        {**REAL_FRAG["pillars"][1], "sections": [{"name": "借来的节", "cards": ["c1", "c2"]}]}]}
    for p in frag["pillars"]:
        p.pop("topics", None)
    cards = {"c1": make_card(1, "attention", home), "c2": make_card(2, "llm", other)}
    row = pointer_store.make_row("llm", other, "c1", at="2026-12-04T12:00:00Z", job_id="seed")
    snap = snapshot(cards, {REAL_FRAG["title"]: frag}, cat)
    proj = moc.build_mocs(snap, pointers=[row])
    page = next(t for t in page_texts(proj).values() if t.split("\n# ", 1)[-1].startswith(
        "%s · %s" % (REAL_FRAG["title"], other)))
    line = next(l for l in page.splitlines() if "c1.md" in l)
    marker = labels.moc()["pointer_line"].split("%s")[1]  # the words between the link and the domain
    assert marker in line, line


def test_a_page_past_the_safety_line_is_cut_between_sections_and_each_part_is_named_by_its_sections(monkeypatch):
    """D-11 ②: past the safety line a sectioned page is cut at section boundaries (a section never spans two parts),
    each part's title and its link on the map page name the sections it holds, not p1/p2; a section that alone holds
    more than the line is cut inside and reported."""
    monkeypatch.setattr(moc, "SAFETY_ITEMS", 10)
    cat = catalog({"flat": "平铺图"})
    ids = ["c%d" % i for i in range(1, 15)]
    sections = [{"name": "甲节", "cards": ids[0:4]}, {"name": "乙节", "cards": ids[4:8]},
                {"name": "丙节", "cards": ids[8:12]}]  # and c13, c14 in no section
    tax = {"平铺图": {"title": "平铺图", "narrative": "n",
                     "pillars": [{"name": "支柱P", "order": 1, "why": "w", "topics": ["支柱P"], "sections": sections}]}}
    cards = {cid: make_card(i, "flat", "支柱P", "支柱P") for i, cid in enumerate(ids, 1)}
    snap = snapshot(cards, tax, cat)
    pages = [p for p in moc.page_plan(snap, pointers=[]) if p.pillar == "支柱P"]
    held = [[g.name for g in p.groups if g.items] for p in pages]
    assert held == [["甲节", "乙节"], ["丙节", None]]  # 4 + 4 fit in 10; 丙节 (4) would make 12: a new part
    assert not any(g.continued for p in pages for g in p.groups)
    unsectioned = labels.moc()["unsectioned"]
    assert [p.part_label for p in pages] == [labels.moc()["part_range"] % ("甲节", "乙节"),
                                             labels.moc()["part_range"] % ("丙节", unsectioned)]
    proj = moc.build_mocs(snap, pointers=[])
    text = page_texts(proj)
    assert text["20_MOCs/平铺图/01支柱P--02.md"].splitlines()[3] == "# 平铺图 · 支柱P · " + pages[1].part_label
    root = text["20_MOCs/平铺图.md"]
    assert "[[20_MOCs/平铺图/01支柱P--01.md|%s]]" % pages[0].part_label in root
    assert "[[20_MOCs/平铺图/01支柱P--02.md|%s]]" % pages[1].part_label in root
    assert "|p1]]" not in root and "|p2]]" not in root
    assert not [i for i in proj.issues if i["code"] == "section_over_safety_line"]

    # a section alone past the line: cut inside, the later piece marked continued, and reported
    big = [{"name": "大节", "cards": ids[0:12]}]
    tax["平铺图"]["pillars"][0]["sections"] = big
    snap = snapshot(cards, tax, cat)
    pages = [p for p in moc.page_plan(snap, pointers=[]) if p.pillar == "支柱P"]
    assert [[(g.name, len(g.items), g.continued) for g in p.groups if g.items] for p in pages] == [
        [("大节", 10, False)], [("大节", 2, True), (None, 2, False)]]
    proj = moc.build_mocs(snap, pointers=[])
    [issue] = [i for i in proj.issues if i["code"] == "section_over_safety_line"]
    assert (issue["pillar"], issue["section"]) == ("支柱P", "大节")


# --------------------------------------------------------------------------
# Outline pages: folded sections, table of contents, representatives, learning order of sections
# --------------------------------------------------------------------------
def _outline_snapshot(n_first=14, n_second=12, sections_order=("乙节", "甲节"), extra_pillars=1):
    """A map with pillar P of two sections (甲节 holds what two cards of 乙节 build on) and one card in no section,
    listed in ``sections_order``; then ``extra_pillars`` small pillars."""
    cat = catalog({"flat": "平铺图", "other": "他图"})
    first = ["c%d" % i for i in range(1, n_first + 1)]
    second = ["c%d" % i for i in range(n_first + 1, n_first + n_second + 1)]
    loose = "c%d" % (n_first + n_second + 1)
    cards = {cid: make_card(int(cid[1:]), "flat", "支柱P", "支柱P") for cid in first + second + [loose]}
    for cid in second[:2]:
        cards[cid].fm["relations"] = [{"type": "depends_on", "target": first[3]}]
    cards[first[1]].fm["relations"] = [{"type": "part_of", "target": first[5]}]  # c6 is the whole: before c2
    secs = {"甲节": {"name": "甲节", "why": "先学的。", "cards": first},
            "乙节": {"name": "乙节", "why": "建立在甲节上。", "cards": second}}
    pillars = [{"name": "支柱P", "order": 1, "why": "讲 P。", "topics": ["支柱P"], "group": "核心组",
                "sections": [secs[n] for n in sections_order]}]
    for k in range(extra_pillars):
        name = "支柱Q%d" % k
        pillars.append({"name": name, "order": 2 + k, "why": "w", "topics": [name]})
        cards["c%d" % (900 + k)] = make_card(900 + k, "flat", name, name)
    tax = {"平铺图": {"title": "平铺图", "narrative": "n", "groups": [{"name": "核心组", "why": "先学", "order": 1}],
                     "pillars": pillars}}
    cards["c800"] = make_card(800, "other")
    return snapshot(cards, tax, cat), first, second, loose


def test_a_heading_link_targets_its_heading_byte_for_byte_whatever_the_name():
    # `[ ] | # ^` cannot stand in a [[#heading]] link: the heading is written without them too, so the table of
    # contents of a pillar page and of a grouped map page points at a heading that is there, word for word
    snap, *_ = _outline_snapshot()
    tax = snap.taxonomies["平铺图"]
    tax["pillars"][0]["sections"][0]["name"] = "乙 | 节 #2"
    tax["pillars"][0]["sections"][1]["name"] = "[甲]^节"
    tax["groups"][0]["name"] = tax["pillars"][0]["group"] = "核心|组"
    pages = page_texts(moc.build_mocs(snap, pointers=[]))
    for rel, level in (("20_MOCs/平铺图/01支柱P--01.md", "## "), ("20_MOCs/平铺图.md", "### ")):
        text = pages[rel]
        heads = {line[len(level):] for line in text.splitlines() if line.startswith(level)}
        targets = re.findall(r"\[\[#([^|\]]+)", text)
        assert targets and all(t in heads for t in targets), (rel, targets, heads)
    page = pages["20_MOCs/平铺图/01支柱P--01.md"]
    assert "\n## 乙 节 2\n" in page and "\n## 甲 节\n" in page and "[[#乙 节 2]]" in page
    assert "\n### 核心 组\n" in pages["20_MOCs/平铺图.md"] and "[[#核心 组]]" in pages["20_MOCs/平铺图.md"]


def _headings_and_targets(text, level):
    heads = [line[len(level):] for line in text.splitlines() if line.startswith(level)]
    return heads, re.findall(r"\[\[#([^|\]]+)", text)


def test_two_names_that_give_the_same_heading_get_two_headings_and_two_links():
    # `A | B` and `A # B` both read `A B` once `[ ] | # ^` are gone: the second heading of the page is told apart,
    # so the table of contents has one link per section and each opens its own section
    snap, *_ = _outline_snapshot()
    tax = snap.taxonomies["平铺图"]
    tax["pillars"][0]["sections"][0]["name"] = "A | B"
    tax["pillars"][0]["sections"][1]["name"] = "A # B"
    tax["groups"] = [{"name": "核心|组", "why": "w", "order": 1}, {"name": "核心#组", "why": "w", "order": 2}]
    tax["pillars"][0]["group"], tax["pillars"][1]["group"] = "核心|组", "核心#组"
    pages = page_texts(moc.build_mocs(snap, pointers=[]))
    for rel, level, want in (("20_MOCs/平铺图/01支柱P--01.md", "## ", ["A B", "A B (2)"]),
                             ("20_MOCs/平铺图.md", "### ", ["核心 组", "核心 组 (2)"])):
        heads, targets = _headings_and_targets(pages[rel], level)
        assert all(w in heads for w in want), (rel, heads)
        assert len(set(heads)) == len(heads), (rel, heads)
        assert all(w in targets for w in want) and len(set(targets)) == len(targets), (rel, targets)
        assert all(t in heads for t in targets), (rel, targets, heads)
    # a page not folded (no table of contents) still writes the two headings apart
    snap, *_ = _outline_snapshot(n_first=6, n_second=3)
    tax = snap.taxonomies["平铺图"]
    tax["pillars"][0]["sections"][0]["name"] = "A | B"
    tax["pillars"][0]["sections"][1]["name"] = "A B"
    page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
    heads, _ = _headings_and_targets(page, "## ")
    assert "A B" in heads and "A B (2)" in heads, heads


def test_a_name_made_only_of_link_characters_keeps_them_as_full_width_forms():
    # `###` has no word left once `#` is gone: its heading and link carry the full-width forms, never a bare `#`
    snap, *_ = _outline_snapshot()
    tax = snap.taxonomies["平铺图"]
    tax["pillars"][0]["sections"][0]["name"] = "###"
    tax["pillars"][0]["sections"][1]["name"] = "[^]"
    page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
    heads, targets = _headings_and_targets(page, "## ")
    assert any(h.startswith("\uff03\uff03\uff03") for h in heads), heads
    assert any(h.startswith("\uff3b\uff3e\uff3d") for h in heads), heads
    assert len(set(targets)) == len(targets) and all(t in heads for t in targets), (targets, heads)
    assert not any(set("[]|#^") & set(t) for t in targets), targets
    assert not any(set("[]|#^") & set(h) for h in heads), heads


def test_only_headings_one_link_cannot_tell_apart_get_a_number():
    # two headings are one link target when Obsidian reads them alike (it sets aside !"#$%&()*+,.:;<=>?@^`{|}~/[]\
    # and case): `C++` is `C` to a link and is numbered; `A-B` is not `A/B`, full-width and CJK punctuation count
    for names, want in ((("C", "C++", "A/B", "A-B"), ["C", "C++ (2)", "A/B", "A-B"]),
                        (("###", "[^]", "2"), ["\uff03\uff03\uff03", "\uff3b\uff3e\uff3d", "2"]),
                        (("甲：乙", "甲 乙"), ["甲：乙", "甲 乙"])):
        snap, *_ = _outline_snapshot(extra_pillars=len(names) - 1)
        tax = snap.taxonomies["平铺图"]
        tax["groups"] = [{"name": n, "why": "w", "order": i + 1} for i, n in enumerate(names)]
        for p, n in zip(tax["pillars"], names):
            p["group"] = n
        page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图.md"]
        assert _headings_and_targets(page, "### ") == (want, want), names


def test_a_pillar_page_past_25_items_folds_its_sections_and_has_a_toc():
    from secondbrain import pointers as pointer_store
    snap, first, second, loose = _outline_snapshot()
    row = pointer_store.make_row("flat", "支柱P", "c800", at="2026-12-14T08:00:00Z", job_id="seed")
    proj = moc.build_mocs(snap, pointers=[row])
    L = labels.moc()
    page = page_texts(proj)["20_MOCs/平铺图/01支柱P--01.md"]
    [spec] = [p for p in moc.page_plan(snap, pointers=[row]) if p.pillar == "支柱P"]
    assert spec.folded and spec.items == 28
    lines = page.splitlines()
    assert lines[5] == "[[20_MOCs/平铺图.md|平铺图]] › 核心组 › 支柱P"
    assert L["covers_what"] % "讲 P。" in lines
    toc = page.split(L["toc"], 1)[1].split("\n## ", 1)[0]
    assert [line.split(" ", 1)[0] for line in toc.strip().splitlines()] == ["1.", "2.", "3.", "4."]
    entries = toc.strip().splitlines()
    assert entries[1].startswith(L["toc_line"] % (2, "[[#甲节]]", 14))
    assert entries[2].startswith(L["toc_line"] % (3, "[[#乙节]]", 12))
    assert entries[3].startswith(L["toc_line"] % (4, "[[#%s]]" % L["unsectioned"], 1))
    assert "|%s]]" % L["pointers_short"] in entries[0]  # the pointer block first, by its short name
    # every member is listed once, inside a folded callout; no card line outside one
    for c in list(snap.cards.values()):
        if c.id in first + second + [loose, "c800"]:
            assert page.count("> - [[%s|" % c.path) == 1, c.id
    assert "\n- [[10_Knowledge" not in page
    assert page.count(L["fold"].split("%d")[0]) == 4
    # the sections follow their relations (甲节 first), and the cards inside a section too (the whole c6 before c2)
    assert page.index("## 甲节") < page.index("## 乙节") < page.index("## " + L["unsectioned"])
    one = page.split("## 甲节", 1)[1].split("## 乙节", 1)[0]
    assert one.index("/c6.md|") < one.index("/c2.md|")
    [fix] = proj.metrics["mocs"]["平铺图"]["section_order_fixes"]
    assert fix["pillar"] == "支柱P" and "'乙节' moved after '甲节'" in fix["fix"]
    nav = page.split(L["navigation"], 1)[1]
    assert L["next_pillar"] % "[[20_MOCs/平铺图/02支柱Q0--01.md|02·支柱Q0]]" in nav
    assert L["previous_pillar"].split("%s")[0] not in nav  # the first pillar has none before it
    assert "[[20_MOCs/平铺图.md|%s]]" % L["back_to_root"] in nav


def _with_representatives(on):
    from dataclasses import replace
    from secondbrain import config
    config.activate(replace(config.Settings(), maps=config.MapsConfig(representatives=on)))


def test_representatives_are_the_most_pointed_at():
    _with_representatives(True)
    snap, first, second, _ = _outline_snapshot()
    page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
    L = labels.moc()
    reps = L["toc_reps"] % L["rep_sep"].join(L["rep"] % t for t in ("卡4", "卡6", "卡1"))
    toc_line = next(line for line in page.splitlines() if "[[#甲节]]" in line)
    assert toc_line.endswith(reps)  # c4 is pointed at twice, c6 once; then learning order
    assert "[[10_Knowledge/flat/c4.md|" not in toc_line  # plain text: a card is linked once per page
    fold = next(line for line in page.split("## 甲节", 1)[1].splitlines() if line.startswith("> [!note]"))
    assert fold == L["fold"] % 14 + reps


def test_without_representatives_the_toc_and_folds_name_no_card():
    """Off by default: a table-of-contents line is the section and its count, a fold title its count."""
    L = labels.moc()
    for on in (None, False):
        if on is not None:
            _with_representatives(on)
        snap, *_ = _outline_snapshot()
        page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
        toc = page.split(L["toc"], 1)[1].split("\n## ", 1)[0].strip().splitlines()
        assert toc[0] == L["toc_line"] % (1, "[[#甲节]]", 14) and toc[1] == L["toc_line"] % (2, "[[#乙节]]", 12)
        folds = [line for line in page.splitlines() if line.startswith("> [!note]")]
        assert folds == [L["fold"] % 14, L["fold"] % 12, L["fold"] % 1]
        assert L["toc_reps"].split("%s")[0] not in page


def test_a_small_pillar_page_is_unchanged():
    """At most 25 items, or one section: the page lists its cards as before (no table of contents, no callout)."""
    L = labels.moc()
    for n_first, n_second in ((12, 12), (25, 0)):  # 25 items in two sections; 26 items in one section (and a tail)
        snap, *_ = _outline_snapshot(n_first=n_first, n_second=n_second)
        if n_second == 0:
            snap.taxonomies["平铺图"]["pillars"][0]["sections"] = [
                s for s in snap.taxonomies["平铺图"]["pillars"][0]["sections"] if s["cards"]]
        page = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图/01支柱P--01.md"]
        [spec] = [p for p in moc.page_plan(snap, pointers=[]) if p.pillar == "支柱P"]
        assert not spec.folded, (n_first, n_second)
        assert "[!note]" not in page and L["toc"] not in page and " › " not in page
        assert page.count("\n- [[10_Knowledge/flat/") == spec.items
        assert page.splitlines()[4:7] == ["", "讲 P。", ""]


def test_the_page_index_marker_stays_on_the_map_page():
    """The review plugin reads the page index heading to tell the vault's language; a grouped map page opens with
    its table of contents and keeps that heading and the pillar list."""
    L = labels.moc()
    snap, *_ = _outline_snapshot()
    root = page_texts(moc.build_mocs(snap, pointers=[]))["20_MOCs/平铺图.md"]
    assert L["page_index"] in root and L["pillars"] in root
    toc = root.split(L["map_toc"] + "\n", 1)[1].split("\n## ", 1)[0]
    assert toc.strip().splitlines() == [L["map_toc_line"] % (1, "[[#核心组]]", 1, 27),
                                        L["map_toc_line"] % (2, "[[#%s]]" % L["ungrouped"], 1, 1)]
    assert root.index(L["map_toc"]) < root.index(L["pillars"])


def test_a_map_page_past_nine_pillars_is_grouped():
    snap, *_ = _outline_snapshot(extra_pillars=pagelines.MAP_UNGROUPED_ITEMS - 1)
    tax = snap.taxonomies["平铺图"]
    tax.pop("groups")
    tax["pillars"][0].pop("group")
    root = next(p for p in moc.page_plan(snap, pointers=[]) if p.kind == "map" and p.moc == "平铺图")
    assert root.items == pagelines.MAP_UNGROUPED_ITEMS and pagelines.over_line(root) == []
    more, *_ = _outline_snapshot(extra_pillars=pagelines.MAP_UNGROUPED_ITEMS)
    more.taxonomies["平铺图"].pop("groups")
    more.taxonomies["平铺图"]["pillars"][0].pop("group")
    [row] = [r for r in pagelines.over(moc.page_plan(more, pointers=[])) if r["kind"] == "map"]
    assert row["lines"] == [{"line": "ungrouped_items", "value": pagelines.MAP_UNGROUPED_ITEMS + 1,
                             "limit": pagelines.MAP_UNGROUPED_ITEMS}]
    pillar_row = next(p for p in moc.page_plan(more, pointers=[]) if p.kind == "pillar")
    assert pagelines.ungrouped_limit(pillar_row.kind) == pagelines.UNGROUPED_ITEMS  # a pillar page keeps 25


def test_balance_lists_small_pillars():
    snap, first, *_ = _outline_snapshot(extra_pillars=2)
    snap.cards["c900"].fm["relations"] = [{"type": "depends_on", "target": first[0]}]
    report = pagelines.hints(snap, pointer_rows=[])["balance"]
    assert report["large"] == []
    assert [(r["pillar"], r["items"], r["closest"]) for r in report["small"]] == [
        ("支柱Q0", 1, "支柱P"), ("支柱Q1", 1, None)]
    big = pagelines.balance([pagelines.PageSpec("pillar", "m", "p", ("d",), "大", (
        pagelines.Group("s", tuple(range(pagelines.PILLAR_SPLIT_FROM + 1)), "section"),))])
    assert big == {"large": [{"moc": "m", "domains": ["d"], "pillar": "大", "items": pagelines.PILLAR_SPLIT_FROM + 1}],
                   "small": []}
