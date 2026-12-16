"""A small in-memory vault that reaches every piece of generated MOC text.

Used by ``tests/test_page_language.py``. It imports only ``secondbrain.vault``
so the same snapshot can be built against older versions of the package when
the golden Chinese pages are recorded again (``tests/fixtures/pages/``).
"""
from __future__ import annotations

from secondbrain.vault import Card, Snapshot

ZH = {
    "map_a": "示例图谱甲", "map_b": "示例图谱乙", "track": "示例轨",
    "narrative": "从最小的例子出发，先看结构，再看用法。",
    "pillars": [("示例支柱：结构", 1, "先认识部件。", ["示例主题：部件", "示例主题：连接"]),
                ("示例支柱：用法", 2, "再看怎样组合。", ["示例主题：组合", "示例主题：拆分", "示例主题：组合"])],
    "bridge_why": "两张图共享部件。",
    "card": "示例卡%d", "pipe_card": "甲|乙 对照",
    "flat": [("示例支柱：分节", 3, "按分节列卡。"), ("示例支柱：平铺", 4, "直接列卡。")],
    "section": ("示例分节：入门", "先看这几张。"), "group": ("示例组：核心", "最先学的支柱。"),
    "outline": ("示例支柱：大纲", 5, "一个按节折叠的长支柱。",
                [("示例节：进阶", "建立在基础之上。"), ("示例节：基础", "最先学的几张。"), ("示例节：练习", "检验前两节。")]),
}
EN = {
    "map_a": "Example Map A", "map_b": "Example Map B", "track": "Example track",
    "narrative": "Start from the smallest example, look at the structure, then at its use.",
    "pillars": [("Structure", 1, "Know the parts first.", ["Parts", "Connections"]),
                ("Use", 2, "Then see how they combine.", ["Combining", "Splitting", "Combining"])],
    "bridge_why": "Both maps share the parts.",
    "card": "Example card %d", "pipe_card": "A|B compared",
    "flat": [("Sectioned", 3, "Cards by section."), ("Flat", 4, "Cards listed directly.")],
    "section": ("First steps", "Read these first."), "group": ("Core", "The pillars learned first."),
    "outline": ("Outline", 5, "A long pillar, folded by section.",
                [("Advanced", "Builds on the basics."), ("Basics", "Learned first."), ("Practice", "Tests the two before.")]),
}


def _card(n, domain, title, pillar=None, topic=None, rels=None):
    fm = {"id": "c%03d" % n, "title": title, "domain": domain}
    if pillar is not None:
        fm["pillar"] = pillar
    if topic is not None:
        fm["topic"] = topic
    if rels:
        fm["relations"] = rels
    return Card(id="c%03d" % n, title=title, domain=domain,
                path="10_Knowledge/%s/c%03d.md" % (domain, n),
                raw=b"", fm=fm, body="", sha256="s%05d" % n)


def snapshot(words=ZH):
    """Two maps: A (domains ``da`` and ``db``, with a taxonomy) and B (``dc``, without one).

    Map A has a pillar whose first topic alone holds more than the safety line when
    it is lowered to 25 (30 cards; the tests that record pages lower it), so the page
    is cut between sections and that topic inside, a pillar that
    lists a topic twice (one heading), a pillar group holding the first pillar (the
    others stand under the ungrouped heading), a three-level pillar with one section
    and a card in no section, a three-level pillar without sections, cards with missing
    and invalid classification, a title with ``|``, relations inside A and across to B,
    and bridges with and without a map name.

    Map A also has a sectioned pillar of more than 25 cards in the group (its page folds:
    table of contents, representatives, previous and next pillar), whose taxonomy lists
    the sections against their relations (the page puts the basics first), with a card
    in no section; it is cut in two parts at the lowered safety line.
    """
    (p1, _, _, (t1, t2)), (p2, _, _, (t3, t4, _)) = words["pillars"]
    cards = []
    n = 0

    def add(domain, pillar=None, topic=None, rels=None, title=None):
        nonlocal n
        n += 1
        cards.append(_card(n, domain, title or words["card"] % n, pillar, topic, rels))

    for _ in range(30):
        add("da", p1, t1)
    add("db", p1, t2, rels=[{"type": "depends_on", "target": "c001"},
                            {"type": "similar_to", "target": "c002"},
                            {"type": "similar_to", "target": "c040"}])
    add("db", p1, t2, title=words["pipe_card"])
    add("da")                                   # pillar and topic missing
    add("da", topic=t1)                         # pillar missing
    add("db", pillar=p1)                        # topic missing
    add("da", "no such pillar", t1)             # invalid pillar
    add("db", p1, t3)                           # topic of another pillar
    add("db", p2, t3)                           # t3 is listed twice: its second
    add("db", p2, t4)                           # heading is marked as continued
    add("dc", rels=[{"type": "part_of", "target": "c031"}])
    add("dc")
    add("dc", title=words["pipe_card"] + " 2")
    (p3, _, _), (p4, _, _) = words["flat"]
    first = n + 1
    for _ in range(3):                          # a pillar with one section and a card in none
        add("da", p3, p3)
    for _ in range(2):                          # a pillar with no sections (pointers land here too)
        add("da", p4, p4)
    p5, _, _, ((s_adv, _), (s_basic, _), (s_practice, _)) = words["outline"]
    basics = ["c%03d" % i for i in range(n + 1, n + 11)]
    for i in range(10):                          # the basics: the third card is a part of the fifth
        add("da", p5, p5, rels=[{"type": "part_of", "target": basics[4]}] if i == 2 else None)
    advanced = ["c%03d" % i for i in range(n + 1, n + 11)]
    for i in range(10):                          # three advanced cards build on basics (the first most of all)
        add("da", p5, p5, rels=[{"type": "depends_on", "target": basics[0 if i < 2 else i]}] if i < 3 else None)
    practice = ["c%03d" % i for i in range(n + 1, n + 7)]
    for i in range(6):                           # two exercises build on advanced cards
        add("da", p5, p5, rels=[{"type": "depends_on", "target": advanced[i]}] if i < 2 else None)
    add("da", p5, p5)                            # in no section
    taxonomy = {
        "title": words["map_a"], "narrative": words["narrative"],
        "groups": [{"name": words["group"][0], "why": words["group"][1], "order": 1}],
        "pillars": [{"name": name, "order": order, "why": why, "topics": topics}
                    for name, order, why, topics in words["pillars"]]
                   + [{"name": name, "order": order, "why": why, "topics": [name]} for name, order, why in words["flat"]],
        "bridges": [{"moc": words["map_b"], "why": words["bridge_why"],
                     "links": ["[[%s/%s]]" % ("20_MOCs", words["map_b"])]},
                    {"why": words["bridge_why"]}],
    }
    taxonomy["pillars"][0]["group"] = words["group"][0]
    taxonomy["pillars"].append({"name": p5, "order": words["outline"][1], "why": words["outline"][2],
                                "topics": [p5], "group": words["group"][0],
                                "sections": [{"name": s_adv, "why": words["outline"][3][0][1], "cards": advanced},
                                             {"name": s_basic, "why": words["outline"][3][1][1], "cards": basics},
                                             {"name": s_practice, "why": words["outline"][3][2][1],
                                              "cards": practice}]})
    taxonomy["pillars"][2]["sections"] = [{"name": words["section"][0], "why": words["section"][1],
                                           "cards": ["c%03d" % first, "c%03d" % (first + 1)]}]
    domains = {"da": {"moc": words["map_a"], "question": "?"},
               "db": {"moc": words["map_a"], "question": "?"},
               "dc": {"moc": words["map_b"], "question": "?"}}
    catalog = {"schema": "secondbrain-catalog/1",
               "tracks": [{"id": "t1", "title": words["track"], "domains": list(domains)}],
               "domains": domains,
               "relation_types": ["depends_on", "similar_to", "part_of", "generalizes"],
               "inverse_relations": {"depends_on": "required_by", "similar_to": "similar_to",
                                     "part_of": "generalizes", "generalizes": "part_of"},
               "domain_relations": {}}
    return Snapshot(root=None, cards={c.id: c for c in cards}, registry={}, catalog=catalog,
                    taxonomies={words["map_a"]: taxonomy}, issues=[], fingerprint="fp")
