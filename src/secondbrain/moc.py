"""Deterministic MOC projection for the SecondBrain vault.

Owned by the "moc-impl" work slice (see INTERFACES.md). ``build_mocs`` turns a
read-only :class:`~secondbrain.vault.Snapshot` into a purely byte-level
*change set* (``Projection.files``) of generated MOC pages under ``20_MOCs``.
It never writes to disk, never calls a model and never edits the curation YAML.

The pages mirror the curation taxonomy (``20_MOCs/_pillars/<MOC title>.yaml``)
read-only: the root page carries the pillar/topic entries with card counts and
the cross-MOC bridges (the taxonomy's narrative stays in the taxonomy for
`sb curate`, `sb explain` and `sb export`; it is not on the page); pillar pages list cards
per topic; a residual section holds every card that is not yet classified into
a valid (pillar, topic) pair, so no input card ever disappears. The texts
`sb guide` wrote (:mod:`secondbrain.guide`) join the pages when they are
current: what each pillar leaves to its siblings, its summary, the levels that
order its cards, the map's organisation paragraph (``[maps]
organisation_paragraph``); without them a page is as it was.

Design notes relevant to consumers:

* ``Projection.files`` contains generated markdown under ``20_MOCs``
  (root ``20_MOCs/<title>.md`` plus ``20_MOCs/<title>/NN<stem>--NN.md`` pages)
  and the organisation page (``[layout] organisation``, from a template:
  :func:`secondbrain.projections.org_page`), which every map page links after
  its pillars or in its first lines (``[maps] organisation_link``). Store writes these; nothing else (old pages, HOME) is
  touched here.
* A MOC is rebuilt atomically: an ``affected_domains`` entry expands to every
  domain that shares that MOC (so editing a card of ``attention`` rebuilds the
  MOC also used by ``transformer``).
* :func:`learning_order` (the review queue's order, and the map's order every
  group of a page starts from) reads only ``depends_on`` / ``follows`` /
  ``required_by`` / ``precedes``. On a pillar page the cards of each group (a
  section, a topic, the cards in no section) and the sections themselves are
  then in :mod:`secondbrain.ordering`'s order, which also reads part, example,
  step, test and derivation relations.
* A sectioned pillar page of more than ``pagelines.FOLD_FROM`` items is an
  outline: breadcrumb, table of contents in learning order (representative
  cards with ``[maps] representatives``), each section's cards in a folded
  callout, previous and next pillar.

Only Python standard library + PyYAML is used.
"""
from __future__ import annotations

import heapq
import re
from dataclasses import dataclass

from . import bridges, labels, ordering
from .pagelines import SAFETY_ITEMS, Group, PageSpec, folds

_PREREQ_TYPES = frozenset(("depends_on", "follows", "required_by", "precedes"))

MOC_ROOT = "20_MOCs"

#: Frontmatter on domain and pillar pages: Breadcrumbs reads their list
#: items as "down" links, so MOC pages form the hierarchy above the cards.
BC_FRONTMATTER = "---\nBC-list-note-field: down\n---\n"
_FALLBACK = "pillar"


class MocError(ValueError):
    """Structural errors produced by this module (never a semantic judgement)."""


@dataclass(frozen=True)
class Projection:
    """Byte change set produced by :func:`build_mocs`.

    ``files`` maps vault-relative path -> bytes (only ``20_MOCs`` markdown).
    ``metrics`` carries card coverage IDs, page counts and per-page line/card
    limits; ``issues`` records cycles, illegal classifications, unknown targets
    and other conditions without ever dropping a card.
    """

    files: dict
    metrics: dict
    issues: list


# --------------------------------------------------------------------------
# Safe file naming
# --------------------------------------------------------------------------
_UNSAFE_SEG_RE = re.compile(r"[/\\:*?\"<>|\x00-\x1f\x7f]")
_WS_RE = re.compile(r"\s+")


def _safe_segment(value, fallback):
    """One safe path element from an arbitrary title / pillar name."""
    text = str(value)
    text = _UNSAFE_SEG_RE.sub("_", text)
    text = _WS_RE.sub(" ", text).strip(" .")
    if not text or text in (".", ".."):
        text = fallback
    return text


def _essence_line(body) -> str:
    """The card's one sentence, as a map page shows it (single line, clipped): read from the card, never stored."""
    from .cards import essence_of
    text = ' '.join((essence_of(body) or '').split())
    return text if len(text) <= 200 else text[:199] + '…'


def _pillar_stem(name):
    return _safe_segment(_WS_RE.sub("", name), _FALLBACK)


def _pillar_filename(order, stem, page):
    return "%02d%s--%02d.md" % (order, stem, page)


# --------------------------------------------------------------------------
# Wiki links (vault-root relative path + alias to avoid name collisions)
# --------------------------------------------------------------------------
def _alias(title):
    t = str(title).replace("|", labels.moc()["alias_pipe"]).replace("[", "").replace("]", "")
    return t


def _link(relpath, alias):
    return "[[%s|%s]]" % (relpath, _alias(alias))


# --------------------------------------------------------------------------
# Learning order (only the four prerequisite edges)
# --------------------------------------------------------------------------
def _prereq_edges(cards):
    """``{src: {dst}}``: ``src`` must be learned before ``dst``, from the four prerequisite edges among ``cards``."""
    by_id = {c.id for c in cards}
    adj = {}
    for c in cards:
        for rel in c.fm.get("relations") or ():
            if not isinstance(rel, dict):
                continue
            typ = rel.get("type")
            tgt = rel.get("target")
            if typ not in _PREREQ_TYPES:
                continue
            if not isinstance(tgt, str) or tgt not in by_id or tgt == c.id:
                continue
            # src must be learned before dst.
            if typ in ("required_by", "precedes"):  # c before tgt
                src, dst = c.id, tgt
            else:                                     # depends_on / follows: tgt before c
                src, dst = tgt, c.id
            adj.setdefault(src, set()).add(dst)
    return adj


def prerequisite_cycles(cards):
    """Groups of two or more cards whose prerequisite links lead from each card back to itself.

    The one definition of a learning-order cycle that `sb refresh`, `sb status`,
    `sb daily` and `sb review queue` report: the strongly connected groups of
    the graph of the four prerequisite edges among ``cards`` (as in
    :func:`learning_order`). A card that only depends on a cycle, or that a
    cycle depends on, is not in it. Each group is sorted by id; groups by their
    first id.
    """
    groups = ordering.strongly_connected([c.id for c in cards], _prereq_edges(cards))
    return [group for group in groups if len(group) > 1]


def cycle_issues(cards, moc_of=None):
    """One ``learning_order_cycle`` issue per group of :func:`prerequisite_cycles`."""
    out = []
    for group in prerequisite_cycles(cards):
        issue = {"code": "learning_order_cycle", "card_ids": group,
                 "detail": "These cards' prerequisite links lead back to themselves, so no order puts every "
                           "prerequisite first; every card is kept and the group follows in card id order"}
        if moc_of is not None:
            issue["mocs"] = sorted({moc_of[c] for c in group if c in moc_of})
        out.append(issue)
    return out


def learning_order(cards):
    """Return ``(ordered_cards, issues)`` — a stable prerequisite topo sort.

    Only ``depends_on`` / ``follows`` / ``required_by`` / ``precedes`` create a
    before/after ordering; every other relation type is ignored here. Edges are
    oriented "must be learned first" -> "must be learned later" and ties break
    by card id. Each cycle (:func:`prerequisite_cycles`) is reported as an issue
    but **no card is dropped**: the cards Kahn's sort cannot place are appended
    in stable id order.
    """
    by_id = {c.id: c for c in cards}
    adj = _prereq_edges(cards)
    indeg = {cid: 0 for cid in by_id}
    for outs in adj.values():
        for dst in outs:
            indeg[dst] += 1

    ready = [cid for cid, d in indeg.items() if d == 0]
    heapq.heapify(ready)
    order = []
    while ready:
        nid = heapq.heappop(ready)
        order.append(nid)
        for d in sorted(adj.get(nid, ())):
            indeg[d] -= 1
            if indeg[d] == 0:
                heapq.heappush(ready, d)

    seen = set(order)
    remaining = sorted(cid for cid in by_id if cid not in seen)
    issues = cycle_issues(cards) if remaining else []
    order.extend(remaining)
    return [by_id[cid] for cid in order], issues


# --------------------------------------------------------------------------
# Relations / classification
# --------------------------------------------------------------------------
def _relations(card):
    rels = card.fm.get("relations")
    if isinstance(rels, list):
        return [r for r in rels if isinstance(r, dict)]
    return []


def _classify(card, pillar_topics):
    """Return ``("missing"|"invalid"|"classified", note_or_None)``.

    ``pillar_topics`` maps valid pillar name -> set of valid topic names. A
    missing pillar/topic is *unclassified*; a pillar or topic not in this MOC's
    taxonomy is *illegal* (kept here so the residual lists it, never dropped).
    The note is ``(label key, args)``; :func:`_note` renders it in a language.
    """
    p = card.fm.get("pillar")
    t = card.fm.get("topic")
    if not p and not t:
        return "missing", ("missing_both", ())
    if not p:
        return "missing", ("missing_pillar", ())
    if not t:
        return "missing", ("missing_topic", ())
    if p not in pillar_topics:
        return "invalid", ("bad_pillar", (p,))
    if t not in pillar_topics[p]:
        return "invalid", ("bad_topic", (t, p))
    return "classified", None


def _note(note, lang=None):
    key, args = note
    return labels.moc(lang)[key] % args


@dataclass(frozen=True)
class _Pillar:
    name: str
    order: int
    why: str
    topics: tuple
    group: object = None
    sections: tuple = ()

    @property
    def flat(self):
        return list(self.topics) == [self.name]


@dataclass(frozen=True)
class _Taxonomy:
    pillars: list
    pillar_topics: dict
    narrative: str
    bridges: list
    groups: list


def _named(name):
    return isinstance(name, str) and bool(name.strip())


def _taxonomy_structure(taxonomy, moc_title, issues):
    """Normalise a taxonomy dict (read-only) for one MOC into a :class:`_Taxonomy`.

    ``pillars`` are ordered by ``order`` (falling back to list position, so filenames stay stable); each carries its
    four-level ``topics``, its pillar ``group`` and its ``sections`` (``[{name, why, cards}]``, card ids). ``groups``
    are the map's pillar groups (``[{name, why, order}]``) by order. Unknown group names and repeated group or
    section names are issues; the cards are never dropped (a pillar with an unknown group stands ungrouped, a
    repeated section is read once). Catch-all names are not checked here: ``sb regroup`` refuses them when it writes
    a name (:func:`secondbrain.regroup.validate`).
    """
    if not isinstance(taxonomy, dict):
        if taxonomy is None:
            issues.append({"code": "missing_taxonomy", "moc": moc_title,
                           "detail": "No taxonomy file (<taxonomy folder>/<map title>.yaml); "
                                     "the cards are listed as unclassified"})
        return _Taxonomy([], {}, "", [], [])
    narr = taxonomy.get("narrative") or ""
    bridges = taxonomy.get("bridges")
    bridges = bridges if isinstance(bridges, list) else []
    groups = []
    seen_groups = set()
    raw_groups = taxonomy.get("groups")
    for idx, g in enumerate(raw_groups if isinstance(raw_groups, list) else []):
        if not isinstance(g, dict) or not _named(g.get("name")):
            continue
        name = g["name"]
        if name in seen_groups:
            issues.append({"code": "group_duplicate", "moc": moc_title, "group": name,
                           "detail": "a pillar group is named twice; the first is used"})
            continue
        seen_groups.add(name)
        try:
            order = int(g.get("order")) if g.get("order") is not None else idx + 1
        except (TypeError, ValueError):
            order = idx + 1
        groups.append({"name": name, "why": g.get("why") or "", "order": order})
    groups.sort(key=lambda g: (g["order"], g["name"]))
    raw = taxonomy.get("pillars")
    pillars = []
    pillar_topics = {}
    for idx, p in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(p, dict) or not p.get("name"):
            continue
        name = p["name"]
        try:
            order = int(p.get("order")) if p.get("order") is not None else idx + 1
        except (TypeError, ValueError):
            order = idx + 1
        topics = p.get("topics")
        topics = [t for t in (topics if isinstance(topics, list) else []) if isinstance(t, str)]
        why = p.get("why") or ""
        group = p.get("group")
        if group is not None and group not in seen_groups:
            issues.append({"code": "pillar_group_unknown", "moc": moc_title, "pillar": name, "group": group,
                           "detail": "the pillar names a group the map's groups do not list; it stands ungrouped"})
            group = None
        sections = []
        seen_sections = set()
        raw_sections = p.get("sections")
        for s in raw_sections if isinstance(raw_sections, list) else []:
            if not isinstance(s, dict) or not _named(s.get("name")):
                continue
            if s["name"] in seen_sections:
                issues.append({"code": "section_duplicate", "moc": moc_title, "pillar": name, "section": s["name"],
                               "detail": "a section is named twice in one pillar; the first is used"})
                continue
            seen_sections.add(s["name"])
            cards = s.get("cards")
            sections.append({"name": s["name"], "why": s.get("why") or "",
                             "cards": [c for c in (cards if isinstance(cards, list) else []) if isinstance(c, str)]})
        pillars.append(_Pillar(name, order, why, tuple(topics), group, tuple(sections)))
        pillar_topics[name] = set(topics)
    pillars.sort(key=lambda x: (x.order, x.name))
    return _Taxonomy(pillars, pillar_topics, narr, bridges, groups)


# --------------------------------------------------------------------------
# Page plan: what every page lists (the lines in secondbrain.pagelines read it)
# --------------------------------------------------------------------------
def _parts_by_section(groups, cap):
    """``groups`` cut into parts of at most ``cap`` items at group boundaries (D-11): a section never spans two parts
    unless it alone holds more than ``cap`` items; then it is cut inside (the parts after the first marked continued)
    and its name is returned among the sections cut. Returns ``(parts, cut_sections)``; one part unless the page is
    past the safety line."""
    parts, cur, n, cut = [], [], 0, []
    for g in groups:
        size = len(g.items)
        if cur and n + size > cap:
            parts.append(cur)
            cur, n = [], 0
        if size <= cap:
            cur.append(g)
            n += size
            continue
        cut.append(g.name)
        sub = _parts([g], cap)
        for i, piece in enumerate(sub):
            if i < len(sub) - 1:
                parts.append(piece)
            else:
                cur, n = list(piece), sum(len(x.items) for x in piece)
    parts.append(cur)
    return parts, cut


def _part_label(groups):
    """The name of a part: the sections it holds, first to last (a pointer or unsectioned block by its label)."""
    L = labels.moc()
    shown = [g for g in groups if g.items]

    def name(g):
        if g.kind == "pointers":
            label = L["pointers_short"]
        else:
            label = g.name if g.name is not None else L["unsectioned"]
        return label + (L["continued"] if g.continued else "")
    if not shown:
        return ""
    if len(shown) == 1:
        return name(shown[0])
    return L["part_range"] % (name(shown[0]), name(shown[-1]))


def _parts(groups, cap):
    """``groups`` cut into pages of at most ``cap`` items (a group continues onto the next part, marked continued).
    One part unless the page is past the safety line."""
    parts, cur, n = [], [], 0
    for g in groups:
        items = list(g.items)
        if not items:
            cur.append(g)
            continue
        first = True
        while items:
            if n >= cap:
                parts.append(cur)
                cur, n = [], 0
            take = items[:cap - n]
            items = items[len(take):]
            cur.append(Group(g.name, tuple(take), g.kind, g.why, continued=not first))
            n += len(take)
            first = False
    parts.append(cur)
    return parts


def topic_groups(p, home_ids, topic_of):
    """``[(topic, ids)]``: a four-level pillar's topics in the taxonomy's order (a topic listed twice is one heading),
    each with the cards of ``home_ids`` filed under it (``topic_of``: card id -> topic), in ``home_ids`` order. What
    the pillar page heads (:func:`_pillar_groups`) and what `sb guide` writes from (:func:`_shape`)."""
    return [(t, tuple(c for c in home_ids if topic_of.get(c) == t)) for t in dict.fromkeys(p.topics)]


def _pillar_groups(p, home_ids, ptr_ids, rank, topic_of, moc_title, issues, cards=None, fixes=None, levels=None,
                   order=None):
    """The groups of pillar ``p``'s page: pointers, then its sections (or a four-level pillar's topics,
    :func:`topic_groups`), then the members in no section. Section ids that are not members, or repeat, are issues and
    are skipped. The cards of a section, of a topic and the members in no section (all the cards of a three-level
    pillar with no sections) are each in learning order (:func:`secondbrain.ordering.order_cards` over ``cards``:
    relations, then level, then how many cards there build on each, then ``rank``); a cycle among the members in no
    section is a ``page_order_cycle`` issue without a ``section`` (dropped later when its cards are all in a
    vault-wide ``learning_order_cycle``, :func:`_drop_known_cycles`). The sections keep the
    taxonomy's order unless relations say strongly otherwise (:func:`secondbrain.ordering.check_order`; each move is
    appended to ``fixes``), the topics keep it. The pointers keep ``ptr_ids``' order. ``order`` is the pillar's
    reading order `sb guide` wrote with its summary (:func:`secondbrain.guide.order_covers`): where it is given, each
    run of cards follows it, moved only where a relation of :data:`secondbrain.ordering.AFTER_READING_ORDER` says a
    card builds on one listed after it (each such move is appended to ``fixes``; part and whole are the order's to
    place), and the levels are not read. Else ``levels`` are the current card levels `sb guide`
    wrote (missing: 3): `sb guide` asks a level only of the cards under a heading, but a card in no section keeps one
    still current from when it stood under a heading, and it counts. :func:`page_plan` passes neither."""
    cards = cards or {}
    place = {cid: i for i, cid in enumerate(order or ())}

    def run_order(ids, where):
        if not place:
            return ordering.order_cards(ids, cards, levels=levels, rank=rank)
        late, kinds = len(place), ordering.AFTER_READING_ORDER
        out, cycles = ordering.order_cards(ids, cards, levels={c: place.get(c, late) for c in ids}, rank=rank,
                                           kinds=kinds)
        if fixes is not None:
            for first, laters in sorted(ordering.edges(ids, cards, kinds).items()):
                for later in sorted(laters):
                    if place.get(later, late) < place.get(first, late):
                        fixes.append({"moc": moc_title, "pillar": p.name, **({"section": where} if where else {}),
                                      "fix": f"{later} listed after {first}, which it builds on (the reading order "
                                             "had it before)"})
        return out, cycles
    valid = set(home_ids) | set(ptr_ids)
    groups, placed = [], set()
    if p.sections:
        if not p.flat:
            issues.append({"code": "sections_and_topics", "moc": moc_title, "pillar": p.name,
                           "detail": "the pillar has both topics and sections; the sections are shown"})
        for s in p.sections:
            ids = []
            for cid in s["cards"]:
                if cid not in valid:
                    issues.append({"code": "section_stale_id", "moc": moc_title, "pillar": p.name,
                                   "section": s["name"], "card": cid,
                                   "detail": "a section lists a card that is not a member of its pillar; ignored"})
                elif cid in placed:
                    issues.append({"code": "section_duplicate_id", "moc": moc_title, "pillar": p.name,
                                   "section": s["name"], "card": cid,
                                   "detail": "a card is listed in two sections of one pillar; the first is used"})
                else:
                    placed.add(cid)
                    ids.append(cid)
            ids, cycles = run_order(ids, s["name"])
            for issue in cycles:
                issues.append({**issue, "moc": moc_title, "pillar": p.name, "section": s["name"]})
            groups.append(Group(s["name"], tuple(ids), "section", s["why"]))
        constraints = ordering.section_constraints([(g.name, g.items) for g in groups], cards)
        names, moved = ordering.check_order([g.name for g in groups], constraints)
        if moved:
            by_name = {g.name: g for g in groups}
            groups = [by_name[n] for n in names]
            if fixes is not None:
                fixes.extend({"moc": moc_title, "pillar": p.name, "fix": line} for line in moved)
    elif not p.flat:
        for t, ids in topic_groups(p, home_ids, topic_of):
            placed.update(ids)
            ids, cycles = run_order(ids, t)
            for issue in cycles:
                issues.append({**issue, "moc": moc_title, "pillar": p.name, "section": t})
            groups.append(Group(t, tuple(ids), "topic"))
    pointers = tuple(c for c in ptr_ids if c not in placed)
    tail, cycles = run_order([c for c in home_ids if c not in placed], None)
    for issue in cycles:
        issues.append({**issue, "moc": moc_title, "pillar": p.name})
    out = ([Group(None, pointers, "pointers")] if pointers else []) + groups
    if tail:
        out.append(Group(None, tuple(tail), "tail"))
    return out


def _map_groups(tax, residual_total):
    """The groups of a map's root page: its pillar groups in order, then the pillars in no group."""
    by_group = {}
    for p in tax.pillars:
        by_group.setdefault(p.group, []).append(p.name)
    groups = [Group(g["name"], tuple(by_group.get(g["name"], ())), "group", g["why"]) for g in tax.groups]
    tail = tuple(by_group.get(None, ()))
    if tail:
        groups.append(Group(None, tail, "tail"))
    return groups


#: The fields of an issue that say where it is, for telling two issues apart.
_ISSUE_WHERE = ("moc", "domain", "pillar", "group", "section", "card")


def _plan_moc(snapshot, moc_title, moc_domains, pointers, issues, levels=None, orders=None):
    """What the pages of one map list, before any of it is rendered: the cards in learning order, the taxonomy, the
    pointers by pillar, the unclassified and invalid cards, and the :class:`~secondbrain.pagelines.PageSpec` of every
    page (root page first, then pillar pages by order, then residual pages). The pillars keep the taxonomy's order;
    one that the relations between the pillars' cards say strongly comes after a pillar listed later (the rule
    the sections of a pillar page follow, :func:`secondbrain.ordering.broken`) is a ``pillar_order`` issue, not a
    move: a pillar page's file name carries its number. ``levels`` and ``orders`` are the card levels and the pillars'
    reading orders `sb guide` wrote (:func:`_pillar_groups`)."""
    from . import membership
    domain_set = set(moc_domains)
    all_members = [m for d in moc_domains for m in membership.members(snapshot, pointers, domain=d)]
    home_ids = {m.card_id for m in all_members if m.via == 'home'}
    pointer_member_ids = {m.card_id for m in all_members if m.via == 'pointer' and m.card_id not in home_ids}
    member_cards_by_id = {m.card_id: snapshot.cards[m.card_id] for m in all_members if m.card_id in snapshot.cards}
    ordered_all, _ = learning_order(list(member_cards_by_id.values()))
    order_rank = {c.id: idx for idx, c in enumerate(ordered_all)}
    cards = [c for c in ordered_all if c.id in home_ids]
    tax = _taxonomy_structure(snapshot.taxonomies.get(moc_title), moc_title, issues)
    pillars_here = {p.name for p in tax.pillars}
    here_pointers: dict = {}
    for row in pointers or ():
        if row.get('domain') not in domain_set:
            continue
        if row.get('pillar') not in pillars_here:
            issues.append({"code": "pointer_pillar_missing", "card": row.get('into'),
                           "domain": row.get('domain'), "pillar": row.get('pillar'),
                           "detail": "a pointer names a pillar the map's taxonomy does not hold"})
            continue
        here_pointers.setdefault(row.get('pillar'), []).append(row)
    for plist in here_pointers.values():
        plist.sort(key=lambda r: (order_rank.get(r.get('into'), 10 ** 6), r.get('into') or ''))

    buckets, missing, invalid = {}, [], []
    for card in cards:
        state, note = _classify(card, tax.pillar_topics)
        if state == "classified":
            buckets.setdefault(card.fm["pillar"], []).append(card)
        elif state == "missing":
            missing.append((card, note))
        else:
            invalid.append((card, note))
            issues.append({"code": "invalid_classification", "card": card.id,
                           "detail": _note(note, "en"), "moc": moc_title, "domain": card.domain})
    if missing:
        issues.append({"code": "unclassified", "moc": moc_title, "count": len(missing),
                       "detail": "pillar or topic missing; listed on the unclassified pages and counted under no pillar"})

    seg = _safe_segment(moc_title, "moc")
    moc_root = snapshot.layout.mocs if getattr(snapshot, "layout", None) else MOC_ROOT
    prefix = "%s/%s/" % (moc_root, seg)
    root_rel = "%s/%s.md" % (moc_root, seg)
    doms = tuple(moc_domains)
    residual_total = len(missing) + len(invalid)
    order_fixes = []
    pages = [PageSpec("map", moc_title, root_rel, doms, None, tuple(_map_groups(tax, residual_total)),
                      extra_items=1 if residual_total else 0)]
    for p in tax.pillars:
        home = [c.id for c in buckets.get(p.name, ())]
        topic_of = {c.id: c.fm.get("topic") for c in buckets.get(p.name, ())}
        ptr_ids = [r.get('into') for r in here_pointers.get(p.name, ())]
        groups = _pillar_groups(p, home, ptr_ids, order_rank, topic_of, moc_title, issues,
                                cards=member_cards_by_id, fixes=order_fixes, levels=levels,
                                order=(orders or {}).get(p.name))
        folded = folds(groups)
        parts, cut_sections = _parts_by_section(groups, SAFETY_ITEMS)
        if len(parts) > 1:
            issues.append({"code": "page_over_safety_line", "moc": moc_title, "pillar": p.name,
                           "items": sum(len(g.items) for g in groups), "limit": SAFETY_ITEMS, "parts": len(parts),
                           "detail": "a pillar page lists more items than the safety line and is cut into parts "
                                     "at its section boundaries; sb regroup splits it"})
        for name in cut_sections:
            issues.append({"code": "section_over_safety_line", "moc": moc_title, "pillar": p.name,
                           "section": name, "limit": SAFETY_ITEMS,
                           "detail": "one section alone holds more items than the safety line and is cut inside; "
                                     "sb regroup splits the pillar"})
        stem = _pillar_stem(p.name)
        for i, part in enumerate(parts, 1):
            pages.append(PageSpec("pillar", moc_title, prefix + _pillar_filename(p.order, stem, i), doms, p.name,
                                  tuple(part), i, len(parts),
                                  part_label=_part_label(part) if len(parts) > 1 else "", folded=folded))
    if residual_total:
        L = labels.moc()
        groups = [g for g in (Group(L["missing_header"], tuple(c.id for c, _ in missing), "residual"),
                              Group(L["invalid_header"], tuple(c.id for c, _ in invalid), "residual")) if g.items]
        parts = _parts(groups, SAFETY_ITEMS)
        for i, part in enumerate(parts, 1):
            pages.append(PageSpec("residual", moc_title, prefix + _pillar_filename(0, L["residual"], i), doms, None,
                                  tuple(part), i, len(parts)))
    _report_pillar_order(tax, buckets, member_cards_by_id, moc_title, issues)
    _drop_known_cycles(issues, member_cards_by_id)
    return {"cards": cards, "order_rank": order_rank, "home_ids": home_ids, "order_fixes": order_fixes,
            "pointer_member_ids": pointer_member_ids, "tax": tax, "here_pointers": here_pointers,
            "buckets": buckets, "missing": missing, "invalid": invalid, "root_rel": root_rel, "pages": pages}


def _report_pillar_order(tax, buckets, cards, moc_title, issues):
    """A ``pillar_order`` issue for each pillar the map page lists before a pillar that two or more relations between
    their cards, none the other way, say comes first (``buckets``: pillar name -> its cards), in the order the page
    lists them: the groups by their order, the pillars of each group by theirs, then the pillars in no group by theirs
    (:func:`_map_groups`). Pillars with relations both ways constrain nothing. Nothing moves; the detail says how the
    page lists the pillars and, for each pillar that should come first, what to change in the taxonomy file: the
    pillars' ``order`` for one in the same group (or with both in no group), the groups' ``order`` or a pillar's
    ``group`` for one in another group, a pillar's ``group`` for one in no group (listed after every group)."""
    listed = [name for g in _map_groups(tax, 0) for name in g.items]
    group_of = {p.name: p.group for p in tax.pillars}
    grouped = bool(tax.groups)
    how_listed = ("the page lists the groups by their order, the pillars of each group by theirs, then the pillars in "
                  "no group by theirs" if grouped else "the page lists the pillars by their order")
    members = [(name, [c.id for c in buckets.get(name, ())]) for name in listed]
    constraints = ordering.section_constraints(members, cards)
    for name, firsts in ordering.broken(listed, constraints):
        before = [a for a, _ in firsts]
        if not grouped:
            steps = ["change the pillars' order"]
        else:
            same = [a for a in before if group_of.get(a) == group_of.get(name)]
            other = [a for a in before if a not in same and group_of.get(a) is not None]
            loose = [a for a in before if a not in same and group_of.get(a) is None]
            steps = []
            if same:
                steps.append("for %s (%s): change the pillars' order"
                             % (", ".join(map(repr, same)),
                                "same group" if group_of.get(name) is not None else "both in no group"))
            if other:
                steps.append("for %s (another group): change the groups' order or a pillar's group"
                             % ", ".join(map(repr, other)))
            if loose:
                steps.append("for %s (in no group): change a pillar's group" % ", ".join(map(repr, loose)))
        issues.append({"code": "pillar_order", "moc": moc_title, "pillar": name, "before": before,
                       "detail": "listed before %s, which relations between their cards say come first (none the "
                                 "other way). Nothing moves, since the pillar pages are numbered by the taxonomy's "
                                 "order, and %s. In the taxonomy file, %s; then run sb refresh"
                                 % (", ".join("%r (%d)" % (a, n) for a, n in firsts), how_listed, "; ".join(steps))})


def _drop_known_cycles(issues, cards_by_id):
    """Drop the ``page_order_cycle`` issues whose cards are all in a ``learning_order_cycle`` (reported vault-wide
    already): a page cycle is listed only when relations beyond the four prerequisite ones make it."""
    page = [i for i in issues if i.get("code") == "page_order_cycle"]
    if not page:
        return
    known = {cid for group in prerequisite_cycles(list(cards_by_id.values())) for cid in group}
    issues[:] = [i for i in issues if i.get("code") != "page_order_cycle" or not set(i["card_ids"]) <= known]


def page_plan(snapshot, *, pointers=None, domains=None):
    """What every generated map page lists: ``[PageSpec]`` for the maps of ``domains`` (all maps when ``None``), each
    map's root page first. Pure: no file is read beyond the snapshot (pointers from the vault when not given).

    No card levels are read (every card counts as level 3), so where `sb guide` wrote levels the order of a group can
    differ from the written page; the items, headings and lines are the same. Its readers count lines (`sb status`,
    `sb regroup --scan`) or list the members for a regroup writer, who picks cards by content, and the regroup
    packet's id is a hash of that list: reading the guide file here would change the id whenever a level changes."""
    catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    moc_to_domains = {}
    for slug, meta in (catalog.get("domains") or {}).items():
        moc = meta.get("moc") if isinstance(meta, dict) else None
        if isinstance(moc, str) and moc:
            moc_to_domains.setdefault(moc, []).append(slug)
    if pointers is None:
        from . import pointers as pointer_store
        pointers = pointer_store.load(snapshot.root) if getattr(snapshot, 'root', None) else []
    rows = [r for r in pointers if r.get('kind') == 'pointer']
    wanted = None if domains is None else set(domains)
    out = []
    for moc in sorted(moc_to_domains):
        doms = sorted(moc_to_domains[moc])
        if wanted is not None and not wanted.intersection(doms):
            continue
        out.extend(_plan_moc(snapshot, moc, doms, rows, [])["pages"])
    return out


def _shape(snapshot, moc_title, moc_domains, pointers):
    """What :mod:`secondbrain.guide` writes its texts from, for one map: ``{map, domains, questions, groups,
    pillars: [{name, why, order, group, sections: [{name, why, cards}], members}]}``. ``sections`` are the headings
    of the pillar page: its taxonomy sections, or a four-level pillar's topics (:func:`topic_groups`, ``why`` empty);
    none for a three-level pillar with no sections. ``members`` are the pillar's classified home cards and the cards pointers mount
    on it. Pure."""
    tax = _taxonomy_structure(snapshot.taxonomies.get(moc_title), moc_title, [])
    doms = set(moc_domains)
    buckets = {}
    for cid in sorted(snapshot.cards):
        card = snapshot.cards[cid]
        if card.domain in doms and _classify(card, tax.pillar_topics)[0] == "classified":
            buckets.setdefault(card.fm["pillar"], []).append(cid)
    mounted = {}
    for row in pointers or ():
        if row.get("domain") in doms and isinstance(row.get("into"), str):
            mounted.setdefault(row.get("pillar"), []).append(row["into"])
    meta = (snapshot.catalog or {}).get("domains") or {}
    return {
        "map": moc_title, "domains": list(moc_domains),
        "questions": [meta[d].get("question") or "" for d in moc_domains if isinstance(meta.get(d), dict)],
        "groups": [{"name": g["name"], "why": g["why"]} for g in tax.groups],
        "pillars": [{"name": p.name, "why": p.why, "order": p.order, "group": p.group,
                     "sections": _shape_sections(p, buckets.get(p.name, ()), snapshot.cards),
                     "members": sorted(set(buckets.get(p.name, ())) | set(mounted.get(p.name, ())))}
                    for p in tax.pillars],
    }


def _shape_sections(p, home_ids, cards):
    """The headings of pillar ``p``'s page for :func:`_shape`: ``[{name, why, cards}]``."""
    if p.sections:
        return [{"name": sec["name"], "why": sec["why"], "cards": list(sec["cards"])} for sec in p.sections]
    if p.flat:
        return []
    topic_of = {cid: cards[cid].fm.get("topic") for cid in home_ids}
    return [{"name": t, "why": "", "cards": list(ids)} for t, ids in topic_groups(p, home_ids, topic_of)]


def map_shapes(snapshot, *, pointers=None, maps=None):
    """:func:`_shape` of every map (those titled in ``maps`` when given), by title. Pointers from the vault when not
    given."""
    catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    moc_to_domains = {}
    for slug, meta in (catalog.get("domains") or {}).items():
        moc = meta.get("moc") if isinstance(meta, dict) else None
        if isinstance(moc, str) and moc:
            moc_to_domains.setdefault(moc, []).append(slug)
    if pointers is None:
        from . import pointers as pointer_store
        pointers = pointer_store.load(snapshot.root) if getattr(snapshot, 'root', None) else []
    rows = [r for r in pointers if r.get('kind') == 'pointer']
    return [_shape(snapshot, moc, sorted(moc_to_domains[moc]), rows) for moc in sorted(moc_to_domains)
            if maps is None or moc in maps]


def _guide_view(snapshot, moc_title, moc_domains, pointers):
    """The current `sb guide` texts of one map (:func:`secondbrain.guide.map_view`)."""
    from . import guide
    doc = ((getattr(snapshot, "guides", None) or {}).get("maps") or {}).get(moc_title) or {}
    if not doc:
        return {"pillars": {}, "orders": {}, "levels": {}, "org": None, "org_stale": False}
    shape = _shape(snapshot, moc_title, moc_domains, pointers)
    return guide.map_view(doc, shape, snapshot.cards, guide._language(snapshot))


def _layout_of(snapshot):
    from . import layout as layouts
    lay = getattr(snapshot, "layout", None)
    if lay is not None:
        return lay
    return layouts.of(snapshot.root) if getattr(snapshot, "root", None) is not None else layouts.VaultLayout()


def org_link(lay):
    """The line of a map page and HOME that links the organisation page (``[layout] organisation``); where it stands
    is ``[maps] organisation_link`` (:func:`org_link_at_top`), and it reads "read first" only at the top."""
    G = labels.guide()
    return G["org_link" if org_link_at_top() else "org_link_after"] % (lay.organisation[:-3], G["org_alias"])


def org_link_at_top():
    """True when HOME and the map pages link the organisation page under their title, False when after their list of
    domains or pillars (``[maps] organisation_link``)."""
    from . import config
    return config.active().maps.organisation_link == "top"


def _scope_suffix(why, scope, numbers=None):
    """What a pillar line of a map page says after its count when `sb guide` wrote the pillar's scope: what it covers
    (its why) and what it leaves to which siblings, the siblings by their number on the page (``numbers``: name to
    the ``NN`` of its line; a sibling without one keeps its name); nothing without a scope."""
    if not scope or not scope.get("not"):
        return ""
    G = labels.guide()
    numbers = numbers or {}
    names = ["%02d" % numbers[n] if n in numbers else n for n in scope.get("not_to") or []]
    to = G["row_to"] % G["name_sep"].join(names) if names else ""
    why = _without_stop(why or "")
    return (G["row_scope"] % (why, _without_stop(scope["not"])) if why else
            G["row_not"] % _without_stop(scope["not"])) + to


def _without_stop(text):
    """``text`` without the full stops at its end (:data:`secondbrain.labels.FULL_STOPS`), so that a text joined to
    another does not read a full stop and a semicolon in a row."""
    return text.rstrip().rstrip(labels.FULL_STOPS).rstrip()


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
def _card_line(card, ctx, cur_moc, domain_to_moc):
    """One card line: link + compact inline relation annotation.

    Every relation type present is shown (none silently dropped); target links
    use the vault-relative path + alias; a target in a *different* MOC carries the
    ``cross_map`` label (``［跨域→…］`` in zh) so a prerequisite / bridge keeps its
    contextual meaning.
    """
    L = labels.moc()
    parts = [_link(card.path, card.title)]
    per_type = {}
    for rel in _relations(card):
        typ, tgt = rel.get("type"), rel.get("target")
        if isinstance(typ, str) and isinstance(tgt, str) and tgt in ctx:
            per_type.setdefault(typ, []).append(tgt)
    for typ in sorted(per_type):
        toks = []
        for tgt in sorted(per_type[typ]):
            rpath, rtitle, tdom = ctx[tgt]
            tmoc = domain_to_moc.get(tdom)
            # a strong bridge (one concept, another domain's emphasis) reads apart from a weak one (alike)
            label = L["cross_same"] if bridges.strength(typ) == "same" and tdom != card.domain else L["cross_map"]
            suffix = "" if tmoc == cur_moc else label % (tmoc or tdom)
            toks.append(_link(rpath, rtitle) + suffix)
        parts.append("%s→ %s" % (typ, L["target_sep"].join(toks)))
    return "- " + L["card_sep"].join(parts)


def _nav(rel, stem_of, page, parts, root_rel):
    """The navigation block of a page: previous and next part (when cut at the safety line), back to the root."""
    L = labels.moc()
    dirpart = rel.rsplit("/", 1)[0]
    prev = "%s/%s" % (dirpart, stem_of(page - 1)) if page > 1 else None
    nxt = "%s/%s" % (dirpart, stem_of(page + 1)) if page < parts else None
    cols = [L["no_previous"] if prev is None else _link(prev, L["previous"]),
            L["no_next"] if nxt is None else _link(nxt, L["next"]),
            _link(root_rel, L["back_to_root"])]
    return ["---", L["navigation"], "", " · ".join(cols), ""]


def _render_residual(moc_title, spec, notes, root_rel, ctx, domain_to_moc, cards_by_id):
    L = labels.moc()
    text = [L["residual_title"] % moc_title, ""]
    if spec.parts > 1:
        text += [L["pillar_page"] % (spec.part, spec.parts), ""]
    for g in spec.groups:
        if not g.items:
            continue
        text += [g.name + (L["continued"] if g.continued else ""), ""]
        for cid in g.items:
            text.append(_card_line(cards_by_id[cid], ctx, moc_title, domain_to_moc) + L["card_sep"]
                        + "_%s_" % notes[cid])
        text.append("")
    text += _nav(spec.path, lambda i: _pillar_filename(0, L["residual"], i), spec.part, spec.parts, root_rel)
    return "\n".join(text) + "\n"


def _render_root(moc_title, moc_domains, spec, pillar_meta, pillar_counts,
                 pillar_links, residual_links, residual_total, bridges,
                 root_rel, flat_page_links, links_between=(), pillar_pointer_counts=None, part_labels=None,
                 guide=None, org_line=None):
    """A map's root page. The taxonomy's narrative is not shown (it was written for pillars that have changed
    since; it stays in the taxonomy for `sb curate`, `sb explain` and `sb export`). ``guide`` is the map's current
    `sb guide` texts (:func:`_guide_view`); ``org_line`` the link to the organisation page."""
    from . import config
    L = labels.moc()
    G = labels.guide()
    guide = guide or {}
    scopes = guide.get("pillars") or {}
    ptr_counts = pillar_pointer_counts or {}
    text = [BC_FRONTMATTER + "# %s" % moc_title, ""]
    text.append(L["covers"] % (L["domain_sep"].join(moc_domains), len(flat_page_links) + 1))
    text.append("")
    if org_line and org_link_at_top():
        text += [org_line, ""]
    if config.active().maps.organisation_paragraph:
        if guide.get("org"):
            text += [G["org_heading"], "", guide["org"], ""]
        elif guide.get("org_stale"):
            text += [G["org_stale"], ""]
    headed = spec.headings > 0
    shown = [g for g in spec.groups if g.items]
    heads = _unique_headings([_heading(g.name) if g.name is not None else L["ungrouped"] for g in shown])
    if headed:  # a grouped map page opens with its groups, each with its pillars and cards
        text += [L["map_toc"], ""]
        for i, (g, name) in enumerate(zip(shown, heads), 1):
            cards_n = sum(pillar_counts[n] + ptr_counts.get(n, 0) for n in g.items)
            text.append(L["map_toc_line"] % (i, _heading_link(name, name), len(g.items), cards_n))
        text.append("")
    text.append(L["pillars"])
    text.append("")
    numbers = {n: pillar_meta[n].order for g in spec.groups for n in g.items}
    for g, head in zip(shown, heads):
        if headed:
            text.append("### %s" % head)
            if g.why:
                text.append("")
                text.append(g.why)
            text.append("")
        for name in g.items:
            order = pillar_meta[name].order
            count = pillar_counts[name]
            links = pillar_links[name]
            l0 = _link(links[0], "%02d·%s" % (order, name))
            ptr_n = ptr_counts.get(name, 0)
            if ptr_n > 0:
                line = labels.overlap()["pillar_line_with_pointers"] % (l0, count + ptr_n, ptr_n)
            else:
                line = L["pillar_line"] % (l0, count)
            line += _scope_suffix(pillar_meta[name].why, scopes.get(name), numbers)
            if len(links) > 1:
                names = (part_labels or {}).get(name) or ["p%d" % i for i in range(1, len(links) + 1)]
                line += L["pages"] + " · ".join(_link(p, n) for p, n in zip(links, names))
            text.append(line)
        if headed:
            text.append("")
    if residual_total:
        line = L["residual_line"] % (_link(residual_links[0], L["residual"]), residual_total)
        if len(residual_links) > 1:
            line += L["pages"] + " · ".join(_link(p, "p%d" % i) for i, p in enumerate(residual_links, 1))
        text.append(line)
    text.append("")
    if org_line and not org_link_at_top():  # after the pillars: a reader who knows where to go goes there first
        text += [org_line, ""]
    if links_between:
        G = labels.moc_graph()
        text.append(G["pillar_links"])
        text.append("")
        text.append(G["pillar_links_note"])
        text.append("")
        text.extend(links_between)
        text.append("")
    if bridges:
        text.append(L["bridges"])
        text.append("")
        for br in bridges:
            if not isinstance(br, dict):
                continue
            bmoc = br.get("moc")
            bw = br.get("why") or ""
            blinks = br.get("links")
            blinks = [b for b in (blinks if isinstance(blinks, list) else []) if isinstance(b, str)]
            text.append("- **%s**" % (bmoc if bmoc else L["unknown"]))
            if bw:
                text.append("  %s" % bw)
            for b in blinks:
                text.append("  - %s" % b)
            text.append("")
    text.append(L["page_index"])
    text.append("")
    text.append(L["this_page"] % root_rel)
    for label, rel in flat_page_links:
        text.append("- [[%s|%s]]" % (rel, label))
    text.append("")
    return "\n".join(text) + "\n"


# --------------------------------------------------------------------------
# Per-MOC build
# --------------------------------------------------------------------------
def _process_moc(snapshot, moc_title, moc_domains, domain_to_moc, issues, graph=None, pointers=(), overlap=None):
    from . import membership
    domain_set = set(moc_domains)
    gview = _guide_view(snapshot, moc_title, moc_domains, pointers)
    plan = _plan_moc(snapshot, moc_title, moc_domains, pointers, issues, levels=gview["levels"],
                     orders=gview["orders"])
    cards, tax, root_rel = plan["cards"], plan["tax"], plan["root_rel"]
    graph = graph or PillarGraph(snapshot, pointers=pointers)
    lang = labels.language()
    ctx = {cid: (c.path, c.title, c.domain) for cid, c in snapshot.cards.items()}
    from . import merge as merge_store
    if overlap is None:
        overlap = membership.overlap_index(snapshot, merge_store.active_merges(getattr(snapshot, 'root', None)))
    # what a pointer shows is read from its canonical card at build time: nothing is stored twice
    pointer_view: dict = {}
    cross_pointer_ids_by_pillar: dict = {}
    for pillar, rows in plan["here_pointers"].items():
        views = pointer_view.setdefault(pillar, {})
        for row in rows:
            target = snapshot.cards.get(row.get('into'))
            notice = (membership.overlap_notice(target, snapshot, pointers, language=lang, index=overlap)
                      if target is not None else None)
            views[row.get('into')] = {
                'into': row.get('into'),
                **({'path': target.path, 'title': target.title, 'domain': target.domain,
                    'domain_display': membership.domain_display_name(snapshot, target.domain),
                    'essence': _essence_line(target.body)} if target is not None else {}),
                **({'overlap_notice': notice} if notice else {})}
            if target is not None and target.domain not in domain_set:
                cross_pointer_ids_by_pillar.setdefault(pillar, set()).add(target.id)
    card_notices = {
        c.id: n for c in cards
        if (n := membership.overlap_notice(c, snapshot, pointers, language=lang, index=overlap))
    }
    cards_by_id = {c.id: c for c in cards}
    pillar_meta = {p.name: p for p in tax.pillars}

    files = {}
    flat = []  # list of _PageLink in page order (non-root)
    pillar_links = {}
    pillar_part_labels = {}
    root_spec = plan["pages"][0]
    first_page = {spec.pillar: spec.path for spec in plan["pages"] if spec.kind == "pillar" and spec.part == 1}
    reading = [name for g in root_spec.groups for name in g.items if name in first_page]
    pointed = titles = None
    for spec in plan["pages"]:
        if spec.kind != "pillar":
            continue
        p = pillar_meta[spec.pillar]
        outline = None
        if spec.folded:
            if pointed is None and representatives_on():
                pointed = ordering.pointed_at(snapshot.cards.values())
                titles = {cid: c.title for cid, c in snapshot.cards.items()}
            at = reading.index(p.name) if p.name in reading else -1
            near = [reading[at - 1] if at > 0 else None, reading[at + 1] if 0 <= at < len(reading) - 1 else None]
            outline = {"pointed": pointed, "titles": titles if pointed is not None else {}, "group": p.group,
                       "siblings": [None if n is None else _link(first_page[n], "%02d·%s" % (pillar_meta[n].order, n))
                                    for n in near]}
        texts = gview["pillars"].get(p.name) or {}
        scope = None
        if texts.get("not"):
            links = [_link(first_page[n], "%02d·%s" % (pillar_meta[n].order, n))
                     for n in texts.get("not_to") or [] if n in first_page]
            scope = {"not": texts["not"], "links": links}
        text = _render_pillar_page(spec, moc_title, p, root_rel, ctx, domain_to_moc, cards_by_id,
                                   neighbours=graph.neighbours(moc_title, p.name),
                                   pointer_view=pointer_view.get(p.name, {}), overlap_notices=card_notices,
                                   outline=outline, scope=scope, summary=texts.get("summary"))
        files[spec.path] = text.encode("utf-8")
        pillar_links.setdefault(p.name, []).append(spec.path)
        pillar_part_labels.setdefault(p.name, []).append(spec.part_label or "p%d" % spec.part)
        flat.append(_PageLink(spec.part_label or labels.moc()["page_label"] % spec.part, spec))
    pillar_counts = {p.name: len(plan["buckets"].get(p.name, ())) for p in tax.pillars}
    pillar_pointer_counts = {name: len(ids) for name, ids in cross_pointer_ids_by_pillar.items()}

    L = labels.moc()
    notes = {c.id: _note(n) for c, n in plan["missing"] + plan["invalid"]}
    residual_links = []
    for spec in plan["pages"]:
        if spec.kind != "residual":
            continue
        text = _render_residual(moc_title, spec, notes, root_rel, ctx, domain_to_moc, cards_by_id)
        files[spec.path] = text.encode("utf-8")
        residual_links.append(spec.path)
        flat.append(_PageLink("%s #%d" % (L["residual"], spec.part), spec))

    residual_total = len(plan["missing"]) + len(plan["invalid"])
    root_text = _render_root(moc_title, moc_domains, root_spec, pillar_meta, pillar_counts,
                             pillar_links, residual_links, residual_total, tax.bridges, root_rel,
                             [(pl.label, pl.spec.path) for pl in flat],
                             links_between=graph.lines(moc_title),
                             pillar_pointer_counts=pillar_pointer_counts, part_labels=pillar_part_labels,
                             guide=gview, org_line=org_link(_layout_of(snapshot)))
    files[root_rel] = root_text.encode("utf-8")

    def page_metrics(spec, label, text):
        return {"path": spec.path, "label": label, "kind": spec.kind, "items": spec.items,
                "headings": spec.headings, "largest_group": spec.largest_group,
                "part": spec.part, "parts": spec.parts, "visual_lines": text.count("\n") + 1}
    pages_metrics = [page_metrics(root_spec, "root", root_text)]
    for pl in flat:
        pages_metrics.append(page_metrics(pl.spec, pl.label, files[pl.spec.path].decode("utf-8")))

    member_ids = sorted(plan["home_ids"] | plan["pointer_member_ids"])
    metrics = {
        "domains": list(moc_domains),
        "card_count": len(member_ids),
        "home_count": len(cards),
        "pointer_count": len(plan["pointer_member_ids"]),
        "classified": sum(len(v) for v in plan["buckets"].values()),
        "unclassified": len(plan["missing"]),
        "invalid": len(plan["invalid"]),
        "page_count": len(files),
        "root": root_rel,
        "card_ids": member_ids,
        "pages": pages_metrics,
        "section_order_fixes": plan["order_fixes"],
    }
    return {"files": files, "metrics": metrics}


def _item_lines(g, p, ctx, moc_title, domain_to_moc, cards_by_id, pointer_view, notices):
    """The lines of group ``g``'s items on pillar ``p``'s page: a card line, or a pointer line read from the canonical
    card (a pointer member, or a card of the map's other domain mounted here as a pointer)."""
    L = labels.moc()

    def pointer_line(cid):
        row = pointer_view.get(cid) or {'into': cid}
        if not row.get("title"):
            return L["pointer_missing"] % ("`%s`" % cid)
        line = L["pointer_line"] % (_link(row["path"], row["title"]), row.get("domain_display") or row["domain"],
                                    row.get("essence") or "")
        if row.get("overlap_notice"):
            line += L["card_sep"] + f"_{row['overlap_notice']}_"
        return line

    out = []
    for cid in g.items:
        card = None if g.kind == "pointers" else cards_by_id.get(cid)
        if card is not None and cid in pointer_view and card.fm.get("pillar") != p.name:
            card = None  # a card of this map's other domain, mounted here as a pointer: a pointer line
        if card is None:  # a pointer member, shown from its canonical card
            out.append(pointer_line(cid))
            continue
        line = _card_line(card, ctx, moc_title, domain_to_moc)
        if cid in notices:
            line += L["card_sep"] + f"_{notices[cid]}_"
        out.append(line)
    return out


_HEADING_UNSAFE = re.compile(r"[\[\]|#^]")
#: A name made only of those characters keeps them as their full-width forms (U+FF01 on; a link carries those).
_HEADING_STANDIN = {ord(c): ord(c) + 0xFEE0 for c in "[]|#^"}
#: The characters Obsidian sets aside when it matches a heading link to a heading (its ``stripHeading``: each becomes a
#: space, runs of spaces one, ends trimmed, lower case). Two headings of a page that give the same text this way are one
#: link target; ``-``, ``'``, full-width and CJK punctuation are not among them.
_HEADING_LINK_IGNORED = re.compile(r"[!\"#$%&()*+,.:;<=>?@^`{|}~/\[\]\\\r\n]")


def _heading(name):
    """The heading text of a section, topic or group ``name``: the characters a ``[[#heading]]`` link cannot carry
    (``[ ] | # ^``) become spaces, runs of spaces one. The page writes its headings and its links to them with this,
    so a link's target is its heading's text byte for byte (Obsidian matches a heading link after setting aside
    some ASCII punctuation on both sides, :data:`_HEADING_LINK_IGNORED`; a reader of the Markdown, person or model,
    finds the heading by the same words). A name made only of those characters (``###``) is written with their
    full-width forms. Two names can give the same heading: a page writes its headings through
    :func:`_unique_headings`."""
    text = _WS_RE.sub(" ", _HEADING_UNSAFE.sub(" ", name)).strip()
    return text or _WS_RE.sub(" ", name.translate(_HEADING_STANDIN)).strip() or name


def _heading_key(text):
    """What Obsidian matches a heading link by (:data:`_HEADING_LINK_IGNORED`): two headings with one key are one
    link target."""
    return _WS_RE.sub(" ", _HEADING_LINK_IGNORED.sub(" ", text)).strip().lower()


def _unique_headings(heads):
    """The headings of one page, in page order, each one of a kind: a heading a link cannot tell from an earlier one
    (the same :func:`_heading_key`) gets `` (2)``, `` (3)``... Sections named ``A | B`` and ``A # B`` are both
    ``A B`` by :func:`_heading`; without this the second table-of-contents line would open the first section.
    ``C`` and ``C++`` are one target in Obsidian too; ``A/B`` and ``A-B`` are not, and stay as they are. The table
    of contents and the headings are written from the one list this returns."""
    seen, out = set(), []
    for head in heads:
        text, n = head, 1
        while _heading_key(text) in seen:
            n += 1
            text = "%s (%d)" % (head, n)
        seen.add(_heading_key(text))
        out.append(text)
    return out


def _heading_link(heading, label):
    """A link to a heading of this page (``[[#heading]]``, the heading written with :func:`_heading`); the label is
    shown when it differs from the link target."""
    target = _heading(heading)
    return "[[#%s]]" % target if target == label else "[[#%s|%s]]" % (target, _alias(label))


def representatives_on():
    """True when outline pages name representative cards (``[maps] representatives``; off by default)."""
    from . import config
    return config.active().maps.representatives


def _representatives(ids, outline):
    """The representative cards of a group as plain text after the table-of-contents line and the fold title (no
    link: a card is linked once per page); nothing when ``[maps] representatives`` is off."""
    if outline.get("pointed") is None:
        return ""
    L = labels.moc()
    picked = ordering.representatives(ids, outline["pointed"])
    return L["toc_reps"] % L["rep_sep"].join(L["rep"] % outline["titles"].get(cid, cid) for cid in picked)


def _scope_lines(p, scope, summary, *, label):
    """The first lines of a pillar page after its title: what it covers (``label`` % why), what it leaves to which
    siblings, linked (``scope`` from `sb guide`), then its summary."""
    G = labels.guide()
    out = []
    covers = label % p.why if p.why else ""
    if scope:
        not_line = G["page_not"] % _without_stop(scope["not"]) + (G["page_to"] % G["name_sep"].join(scope["links"])
                                                   if scope["links"] else "")
        out += [(covers + G["scope_sep"] if covers else "") + not_line, ""]
    elif covers:
        out += [covers, ""]
    if summary:
        out += [summary, ""]
    return out


def _render_outline_page(spec, moc_title, p, root_rel, ctx, domain_to_moc, cards_by_id, *, neighbours,
                         pointer_view, notices, outline, scope=None, summary=None):
    """A folded pillar page (:attr:`~secondbrain.pagelines.PageSpec.folded`): breadcrumb, what the pillar covers and
    the connected pillars, a table of contents in learning order (cards per section, and its representatives when
    ``[maps] representatives`` is on), then each
    section's heading, its why and its cards in a callout folded by default, then the previous and next pillar.

    Obsidian opens a page at its top when the reader comes back from a card; folded, the page is a few dozen lines
    and the reader opens the section again. A model reading the markdown still reads every card line."""
    L = labels.moc()
    first = spec.part == 1
    text = [BC_FRONTMATTER + "# %s · %s" % (moc_title, p.name)
            + (" · %s" % spec.part_label if spec.part_label else ""), ""]
    crumbs = [_link(root_rel, moc_title)] + ([outline["group"]] if outline.get("group") else []) + [p.name]
    text += [L["breadcrumb_sep"].join(crumbs), ""]
    if spec.parts > 1:
        text += [L["pillar_page"] % (spec.part, spec.parts), ""]
    if first:
        text += _scope_lines(p, scope, summary, label=L["covers_what"])
    if neighbours and first:
        G = labels.moc_graph()
        text.append(G["pillar_neighbours"] % G["neighbour_sep"].join(
            G["pillar_neighbour"] % (link, n) for link, n in neighbours))
        text.append("")
    groups = [g for g in spec.groups if g.items]
    unsectioned = L["unsectioned"]
    heads = _unique_headings([L["pointers"][3:] if g.kind == "pointers" else
                              (_heading(g.name) if g.name is not None else unsectioned)
                              + (L["continued"] if g.continued else "") for g in groups])
    text += [L["toc"], ""]
    for i, (g, head) in enumerate(zip(groups, heads), 1):
        label = L["pointers_short"] if g.kind == "pointers" else head
        text.append(L["toc_line"] % (i, _heading_link(head, label), len(g.items)) + _representatives(g.items, outline))
    text.append("")
    for g, head in zip(groups, heads):
        text += ["## " + head, ""]
        if g.why and not g.continued:
            text += ["_%s_" % g.why, ""]
        text.append(L["fold"] % len(g.items) + _representatives(g.items, outline))
        text += ["> " + line for line in _item_lines(g, p, ctx, moc_title, domain_to_moc, cards_by_id,
                                                      pointer_view, notices)]
        text.append("")
    dirpart = spec.path.rsplit("/", 1)[0]
    stem_of = lambda i: _pillar_filename(p.order, _pillar_stem(p.name), i)  # noqa: E731
    cols = []
    if spec.parts > 1:
        cols += [L["no_previous"] if spec.part == 1 else _link("%s/%s" % (dirpart, stem_of(spec.part - 1)),
                                                                L["previous"]),
                 L["no_next"] if spec.part == spec.parts else _link("%s/%s" % (dirpart, stem_of(spec.part + 1)),
                                                                     L["next"])]
    before, after = outline["siblings"]
    if before:
        cols.append(L["previous_pillar"] % before)
    if after:
        cols.append(L["next_pillar"] % after)
    cols.append(_link(root_rel, L["back_to_root"]))
    text += ["---", L["navigation"], "", " · ".join(cols), ""]
    return "\n".join(text) + "\n"


def _render_pillar_page(spec, moc_title, p, root_rel, ctx, domain_to_moc, cards_by_id, *, neighbours=None,
                        pointer_view=None, overlap_notices=None, outline=None, scope=None, summary=None):
    """One pillar page: why, related pillars and pointers on the first part, then the groups of the page plan (a
    heading per section or topic; the members in no section under their own heading only beside other headings).
    A folded page (``outline`` given) is :func:`_render_outline_page`."""
    L = labels.moc()
    notices = overlap_notices or {}
    pointer_view = pointer_view or {}
    if outline is not None:
        return _render_outline_page(spec, moc_title, p, root_rel, ctx, domain_to_moc, cards_by_id,
                                    neighbours=neighbours, pointer_view=pointer_view, notices=notices,
                                    outline=outline, scope=scope, summary=summary)
    first = spec.part == 1
    text = [BC_FRONTMATTER + "# %s · %s" % (moc_title, p.name)
            + (" · %s" % spec.part_label if spec.part_label else ""), ""]
    if spec.parts > 1:
        text.append(L["pillar_page"] % (spec.part, spec.parts))
        text.append("")
    if first and (scope or summary):  # with `sb guide` texts: covers, not here, summary
        text += _scope_lines(p, scope, summary, label=L["covers_what"])
    elif p.why and first:
        text.append(p.why)
        text.append("")

    headed = spec.headings > 0
    tail_label = L["unsectioned"] if any(g.kind in ("section", "topic") for g in spec.groups) else L["own_cards"]
    groups = [g for g in spec.groups if g.items]
    heads = iter(_unique_headings([(_heading(g.name) if g.name is not None else tail_label)
                                   + (L["continued"] if g.continued else "")
                                   for g in groups if g.kind != "pointers"]))
    shown_neighbours = not (neighbours and first)
    for g in groups:
        if g.kind != "pointers" and not shown_neighbours:
            G = labels.moc_graph()
            text.append(G["pillar_neighbours"] % G["neighbour_sep"].join(
                G["pillar_neighbour"] % (link, n) for link, n in neighbours))
            text.append("")
            shown_neighbours = True
        if g.kind == "pointers":
            text.append(L["pointers"])
        else:
            head = next(heads)
            if headed:
                text.append("## " + head)
        if g.kind == "pointers" or headed:
            text.append("")
            if g.why and not g.continued:
                text.append("_%s_" % g.why)
                text.append("")
        text += _item_lines(g, p, ctx, moc_title, domain_to_moc, cards_by_id, pointer_view, notices)
        text.append("")
    if not shown_neighbours:
        G = labels.moc_graph()
        text.append(G["pillar_neighbours"] % G["neighbour_sep"].join(
            G["pillar_neighbour"] % (link, n) for link, n in neighbours))
        text.append("")
    text += _nav(spec.path, lambda i: _pillar_filename(p.order, _pillar_stem(p.name), i), spec.part, spec.parts,
                 root_rel)
    return "\n".join(text) + "\n"


#: Relation types counted from their own side when they have an inverse: the other side is the same edge.
_FORWARD = ("depends_on", "part_of", "example_of", "follows")
#: At most this many pillar pairs on a map's root page, and neighbours on a pillar page.
MAX_PILLAR_LINKS = 30
MAX_NEIGHBOURS = 8


class PillarGraph:
    """The graph of pillars: card relations summed per pair of pillars (any maps).

    A card sits under one pillar, so the pillars of a map form a list; the relations of their cards, across
    pillars and across maps, make the list a graph. A relation with an inverse is counted once, from its forward
    side (:data:`_FORWARD`, else the alphabetically first of the pair); a symmetric one once per pair of cards.
    """

    def __init__(self, snapshot, pointers=None):
        from . import membership
        catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
        inverse = catalog.get("inverse_relations") or {}
        moc_of = {s: m.get("moc") for s, m in (catalog.get("domains") or {}).items() if isinstance(m, dict)}
        moc_root = snapshot.layout.mocs if getattr(snapshot, "layout", None) else MOC_ROOT
        self.page = {}
        for moc, tax in (snapshot.taxonomies or {}).items():
            seg = _safe_segment(moc, "moc")
            for p in _taxonomy_structure(tax, moc, []).pillars:
                self.page[(moc, p.name)] = "%s/%s/%s" % (moc_root, seg, _pillar_filename(p.order, _pillar_stem(p.name), 1))
        where: dict[str, list[tuple[str, str]]] = {}
        for m in membership.members(snapshot, pointers):
            key = (moc_of.get(m.domain), m.pillar)
            if key in self.page:
                locs = where.setdefault(m.card_id, [])
                if key not in locs:
                    locs.append(key)
        self.counts = {}  # (a, b, directed) -> {type: n}
        seen_sym = set()
        seen_dir = set()
        for cid, card in snapshot.cards.items():
            locs_a = where.get(cid)
            if not locs_a:
                continue
            for rel in _relations(card):
                typ, tgt = rel.get("type"), rel.get("target")
                locs_b = where.get(tgt)
                if not isinstance(typ, str) or not locs_b:
                    continue
                inv = inverse.get(typ)
                is_sym = inv is None or inv == typ
                if not is_sym:
                    forward = typ in _FORWARD or (inv not in _FORWARD and typ < inv)
                    if not forward:
                        continue
                for a in locs_a:
                    for b in locs_b:
                        if a == b:
                            continue
                        if is_sym:
                            pair = (typ, tuple(sorted((cid, tgt))), tuple(sorted((a, b))))
                            if pair in seen_sym:
                                continue
                            seen_sym.add(pair)
                            key = tuple(sorted((a, b))) + (False,)
                        else:
                            dkey = (typ, cid, tgt, a, b)
                            if dkey in seen_dir:
                                continue
                            seen_dir.add(dkey)
                            key = (a, b, True)
                        self.counts.setdefault(key, {}).setdefault(typ, 0)
                        self.counts[key][typ] += 1

    def _label(self, key, moc_title):
        moc, name = key
        text = name if moc == moc_title else "%s·%s" % (moc, name)
        return _link(self.page[key], text)

    def lines(self, moc_title):
        """The root page's lines: each pair with a pillar of ``moc_title``, most relations first."""
        L = labels.moc_graph()
        rows = [(k, v) for k, v in self.counts.items() if moc_title in (k[0][0], k[1][0])]
        rows.sort(key=lambda kv: (-sum(kv[1].values()), kv[0][0][1], kv[0][1][1]))
        out = []
        for (a, b, directed), types in rows[:MAX_PILLAR_LINKS]:
            arrow = "→" if directed else "↔"
            shown = L["type_count_sep"].join("%s %d" % (t, n) for t, n in sorted(types.items(), key=lambda x: (-x[1], x[0])))
            out.append(L["pillar_link_line"] % (self._label(a, moc_title), arrow, self._label(b, moc_title), shown))
        if len(rows) > MAX_PILLAR_LINKS:
            out.append(L["pillar_links_more"] % (len(rows) - MAX_PILLAR_LINKS))
        return out

    def neighbours(self, moc_title, pillar):
        """``[(link, relations)]`` of the pillars linked to ``(moc_title, pillar)``, most relations first."""
        me = (moc_title, pillar)
        total = {}
        for (a, b, _d), types in self.counts.items():
            if me in (a, b):
                other = b if a == me else a
                total[other] = total.get(other, 0) + sum(types.values())
        ranked = sorted(total.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1]))[:MAX_NEIGHBOURS]
        return [(self._label(k, moc_title), n) for k, n in ranked]

    def closest_sibling(self, moc_title, pillar):
        """The pillar of the same map with the most relations to ``(moc_title, pillar)``, or ``None``."""
        me = (moc_title, pillar)
        total = {}
        for (a, b, _d), types in self.counts.items():
            if me in (a, b):
                other = b if a == me else a
                if other[0] == moc_title:
                    total[other[1]] = total.get(other[1], 0) + sum(types.values())
        return min(total, key=lambda name: (-total[name], name)) if total else None


@dataclass
class _PageLink:
    label: str
    spec: PageSpec


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------
def build_mocs(snapshot, *, affected_domains=None, pointers=None):
    """Deterministically project in-scope MOCs into a byte change set.

    Never writes to disk, never calls a model, never edits taxonomy. Returns a
    :class:`Projection` (files + metrics + issues).

    ``pointers`` are the rows of :mod:`secondbrain.pointers` (read from the vault when not given). A domain that
    points at a card which changed after the pointer was written is built again, whatever ``affected_domains``
    says: the pointer names that card by its title, so its page would otherwise keep the old name.
    """
    catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    cat_domains = catalog.get("domains", {}) if isinstance(catalog, dict) else {}
    domain_to_moc = {}
    no_moc = []
    for slug, meta in (cat_domains.items() if isinstance(cat_domains, dict) else []):
        moc = meta.get("moc") if isinstance(meta, dict) else None
        if isinstance(moc, str) and moc:
            domain_to_moc[slug] = moc
        else:
            no_moc.append(slug)
    moc_to_domains = {}
    for slug, moc in domain_to_moc.items():
        moc_to_domains.setdefault(moc, []).append(slug)
    for d in moc_to_domains.values():
        d.sort()

    issues = []
    if no_moc:
        issues.append({"code": "domain_without_moc",
                       "domains": sorted(no_moc),
                       "detail": "These catalog domains have no usable moc"})

    if affected_domains is None:
        scoped = set(moc_to_domains)
    else:
        scoped = set()
        for dom in affected_domains:
            moc = domain_to_moc.get(dom)
            if moc is None:
                issues.append({"code": "domain_not_in_catalog", "domain": dom,
                               "detail": "domain is not in catalog.domains"})
                continue
            scoped.add(moc)
    # A domain that holds a pointer to a card in an affected domain (or to a missing card) must be
    # rebuilt too, because its pillar page reads the canonical card's title and essence directly.
    if pointers is None:
        from . import pointers as pointer_store
        pointers = pointer_store.load(snapshot.root) if getattr(snapshot, 'root', None) else []
    affected_set = set(affected_domains) if affected_domains is not None else None
    for row in pointers:
        if row.get('kind') != 'pointer':
            continue
        card = snapshot.cards.get(row.get('into'))
        if affected_set is not None and card is not None and card.domain not in affected_set:
            continue
        moc = domain_to_moc.get(row.get('domain'))
        if moc is not None:
            scoped.add(moc)

    files = {}
    metrics_mocs = {}
    covered = set()
    total_pages = 0
    graph = PillarGraph(snapshot, pointers=pointers)
    from . import membership, merge as merge_store
    overlap = membership.overlap_index(snapshot, merge_store.active_merges(getattr(snapshot, 'root', None)))
    for moc in sorted(scoped):
        res = _process_moc(snapshot, moc, moc_to_domains[moc], domain_to_moc, issues, graph,
                           [r for r in pointers if r.get('kind') == 'pointer'], overlap)
        files.update(res["files"])
        metrics_mocs[moc] = res["metrics"]
        covered.update(res["metrics"]["card_ids"])
        total_pages += res["metrics"]["page_count"]

    # Learning-order cycles over the whole vault, the same groups `sb status`, `sb daily` and
    # `sb review queue` count; listed when a card of the group is on a map built here.
    moc_of = {cid: domain_to_moc[c.domain] for cid, c in snapshot.cards.items() if c.domain in domain_to_moc}
    issues.extend(i for i in cycle_issues(list(snapshot.cards.values()), moc_of)
                  if covered.intersection(i["card_ids"]))

    # Unknown relation targets among cards that landed in a scoped MOC.
    known = set(snapshot.cards)
    for cid in covered:
        for rel in _relations(snapshot.cards[cid]):
            tgt = rel.get("target")
            if isinstance(tgt, str) and tgt and tgt not in known:
                issues.append({"code": "unknown_relation_target", "card": cid,
                               "target": tgt, "type": rel.get("type"),
                               "detail": "Relation target is not a card id in this vault"})

    # Cards outside all catalog domains cannot reach any domain entry.
    unknown_domain = sorted(cid for cid, c in snapshot.cards.items()
                            if c.domain not in domain_to_moc)
    if unknown_domain:
        issues.append({"code": "card_without_domain_mapping",
                       "card_ids": unknown_domain,
                       "detail": "These cards have a domain outside the catalog; no map reaches them"})

    # Deterministic dedup: the same finding about the same thing once. The key carries every field that says where
    # (map, domain, pillar, group, section, card), so two pillars of one map past a line are two findings.
    seen = set()
    deduped = []
    for it in issues:
        key = (it.get("code"),) + tuple(str(it.get(k) or "") for k in _ISSUE_WHERE) + (
            str(tuple(it.get("card_ids") or ())),)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(it)
    issues = deduped

    if moc_to_domains:  # the organisation page every map page links in its first lines
        from .projections import org_page
        lay = _layout_of(snapshot)
        files[lay.organisation] = org_page(snapshot, lay).encode("utf-8")

    mocs_out = {}
    for moc in sorted(scoped):
        m = metrics_mocs[moc]
        mocs_out[moc] = {
            "domains": m["domains"],
            "page_count": m["page_count"],
            "root": m["root"],
            "card_count": m["card_count"],
            "home_count": m["home_count"],
            "pointer_count": m["pointer_count"],
            "classified": m["classified"],
            "unclassified": m["unclassified"],
            "invalid": m["invalid"],
            "pages": m["pages"],
            **({"section_order_fixes": m["section_order_fixes"]} if m["section_order_fixes"] else {}),
        }

    metrics = {
        "mocs": mocs_out,
        "total_pages": total_pages,
        "covered_count": len(covered),
        "card_count": len(snapshot.cards),
        "covered": sorted(covered),
        "unknown_domain_cards": unknown_domain,
    }
    return Projection(files=files, metrics=metrics, issues=issues)
