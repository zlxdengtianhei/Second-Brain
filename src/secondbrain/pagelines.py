"""The lines a map page is measured against, and what is past them.

A map page is what a reader scans to choose where to go next: a map's root page lists its pillars, a pillar page
lists its cards. How much a reader can scan is a property of the page, not of the number of levels above it, so the
lines are set on the page and on its groups (the headings a page is divided by), never on how deep the tree is.
:func:`secondbrain.moc.page_plan` says what every page lists; this module holds the lines and reads that plan, so
`sb status`, `sb regroup` and the placement check (I6) all measure the same thing in one place.

The numbers are signal lines, not limits: past one, the page is looked at again (``sb regroup``), from the
cheapest remedy up (group the page, then split the pillar, then a new domain). Each line says what it protects and
which reading tunes it; the numbers are the initial values of decision D-05 and move with the tree-test readings,
not to keep a line quiet.
"""
from __future__ import annotations

from dataclasses import dataclass

#: Items a page without headings lists. Protects: a reader scans an unbroken list top to bottom and still finds the
#: item. Past it: give the page headings (sections on a pillar page, pillar groups on a map page). Tuned by: the tree
#: test's success and items read per task on pages of this size (Larson & Czerwinski 1998: 16-32 per level was
#: fastest; arm C in evidence/arms used 40 and did not beat the unpaged arm).
UNGROUPED_ITEMS = 25
#: Headings on one page. Protects: a reader picks the right group from the headings alone. Past it: the page is too
#: wide to group; split the pillar into sibling pillars, or group the pillars on the page above. Tuned by: first
#: wrong click inside grouped pages of the tree test.
HEADINGS = 15
#: Items under one heading. Protects: once inside a group the reader scans it to the end. Past it: section the group
#: again. Tuned by: success on tasks whose target sits in a large group (arm B' lost most in its 286-card section).
GROUP_ITEMS = 40
#: Items past which one page is cut into numbered parts all the same. Protects: a page that can still be opened
#: (Obsidian, a model's context) while the owner has not regrouped yet. Not a reading line: a page past it is
#: reported (``page_over_safety_line``), never cut silently, and the parts name no topic.
SAFETY_ITEMS = 400

#: Share of :data:`GROUP_ITEMS` a real grouping fills on average: groups follow the content, so they are not all
#: full. Protects: a page is sent to be sectioned only when sections can really hold it. From the retest: a 594-card
#: page asked of a model three times came back as 16-17 sections of 35-37 cards each, never within 15 x 40. Tuned by
#: how often a `section` answer is refused for the headings line.
GROUP_FILL = 0.8

#: Pillars a map page lists without groups. Protects: each pillar line also says what the pillar covers, so a map
#: page is scanned more slowly than a list of cards; past it the pillars are grouped under headings (`sb regroup
#: --map`) and the page gets a table of contents. Tuned by: first wrong click on map pages in the tree test (the
#: combined sample grouped 15 pillars in 4 groups). Initial value, to be measured.
MAP_UNGROUPED_ITEMS = 9
#: Items past which a sectioned pillar page folds each section and opens with a table of contents. Protects: Obsidian
#: opens a page at its top when the reader comes back from a card, so the reader finds the section again from a page
#: of a few dozen lines instead of scrolling a long list. A page of at most this many items, or of one section, is
#: rendered as before. Initial value: :data:`UNGROUPED_ITEMS`; tuned by the lines a reader scrolls back to a section.
FOLD_FROM = UNGROUPED_ITEMS
#: Cards on one pillar page past which the pillar may be split into sibling pillars by content (members, pointers
#: included). Protects: a pillar holds few enough cards that a reader learns it as one subject. Past it: a page with
#: sections may be split (:func:`split_allowed`), and only by content: each new pillar says why its sections belong
#: together and how it differs from its siblings, and the cut passes the cohesion check
#: (:data:`SPLIT_COHESION_RATIO`); a page without sections is sectioned first. A pillar whose content is one piece
#: stays whole (``keep``). Not a line sections answer: a sectioned page past it is listed, never refused for it.
#: Tuned by: finding and drilling down in the tree test after a vault-wide regroup, and how often a split is split
#: again. Initial value (the combined sample's pillars ran 45-155 cards), to be measured.
PILLAR_SPLIT_FROM = 150
#: Balance (reported only): a pillar of fewer cards than this is a candidate to join its closest sibling. `sb
#: status` lists it, and each pillar past :data:`PILLAR_SPLIT_FROM`, under ``pages.balance``. Initial value.
PILLAR_SMALL = 8
#: The fewest cards a new pillar of a split holds. Protects: sibling pillars are not cut into fragments. A smaller
#: one is refused unless it is whole sections with no relation to the rest of the page. Initial value: the combined
#: sample's smallest pillar held 45; a cut by relations alone gave single sections of 3-13 cards.
PILLAR_MIN = 30
#: The most cards a new pillar of a split holds. Protects: a pillar whose content is one piece is not cut only to stay
#: under :data:`PILLAR_SPLIT_FROM`; between the two the answer says why it is not split further. Initial value (the
#: combined sample kept one pillar of 155 cards whole).
PILLAR_OVERSHOOT = 180
#: The cohesion check of a split: each new pillar's relation density inside, over its highest density towards a
#: sibling (:func:`secondbrain.cohesion.ratio`), at least this. Protects: a split cuts where the cards link little,
#: not through a subject. Below it the split is refused, or only reported when the page's relations are too sparse
#: to measure (:func:`secondbrain.cohesion.sparse`). Initial value: the combined sample's cuts were 4.9 and up, the
#: program's own candidates 3.4 and up.
SPLIT_COHESION_RATIO = 3.0

#: Maps one group of the vault's home page lists (one track of the catalog). Protects: a reader scans the domains of a
#: home page in groups, not as one flat list; past it the domains are grouped (`sb regroup --home`). Tuned by: first
#: wrong click on the home page (grouped home pages missed the domain half as often). Initial value, to be measured.
HOME_TRACK_ITEMS = 9
#: How many groups a grouped home page has: fewer is a flat list again, more is a list of headings to scan.
HOME_GROUPS_MIN = 3
HOME_GROUPS_MAX = 9

def grouped_capacity() -> int:
    """How many items grouping alone can hold on one page: :data:`HEADINGS` x :data:`GROUP_ITEMS` x
    :data:`GROUP_FILL`, and never more than :data:`SAFETY_ITEMS` (a page past the safety line is cut by position
    however well it is sectioned, so sections cannot be the remedy there; decision D-10). Past it a split (or a new
    domain) is the cheapest remedy left."""
    return min(int(HEADINGS * GROUP_ITEMS * GROUP_FILL), SAFETY_ITEMS)


@dataclass(frozen=True)
class Group:
    """One run of items on a page. ``name`` is its heading; ``None`` is the page's items under no heading of their
    own. ``kind``: ``section`` (a pillar's section), ``topic`` (a four-level pillar's topic), ``pointers`` (cards of
    another domain shown on this pillar), ``group`` (a group of pillars on a map page), ``tail`` (not grouped),
    ``residual`` (unclassified or invalid cards). ``items`` are card ids, or pillar names on a map page."""

    name: str | None
    items: tuple
    kind: str = 'tail'
    why: str = ''
    continued: bool = False

    @property
    def headed(self) -> bool:
        return self.name is not None or self.kind == 'pointers'


@dataclass(frozen=True)
class PageSpec:
    """What one generated page lists. ``kind``: ``map`` (a map's root page), ``pillar``, ``residual``, ``home``
    (the vault's home page: one group per track, its items the maps it lists). ``part`` and
    ``parts`` number a page cut at :data:`SAFETY_ITEMS`, and ``part_label`` names a part by the sections it holds;
    ``extra_items`` are clickable lines outside the groups (the residual line on a map page). ``folded``: a pillar
    page whose sections are folded under a table of contents (:func:`folds`)."""

    kind: str
    moc: str
    path: str
    domains: tuple
    pillar: str | None
    groups: tuple
    part: int = 1
    parts: int = 1
    extra_items: int = 0
    part_label: str = ''
    folded: bool = False

    @property
    def items(self) -> int:
        return sum(len(g.items) for g in self.groups) + self.extra_items

    @property
    def headings(self) -> int:
        """Headings a reader sees: groups with items and a heading (a tail gets one only beside other headings)."""
        shown = [g for g in self.groups if g.items]
        named = [g for g in shown if g.headed]
        return len(named) + (1 if named and any(not g.headed for g in shown) else 0)

    @property
    def largest_group(self) -> int:
        return max((len(g.items) for g in self.groups), default=0)


def ungrouped_limit(kind: str) -> int:
    """Items a page of ``kind`` lists without headings: :data:`MAP_UNGROUPED_ITEMS` on a map's root page,
    :data:`UNGROUPED_ITEMS` on a pillar page."""
    return MAP_UNGROUPED_ITEMS if kind == 'map' else UNGROUPED_ITEMS


def folds(groups) -> bool:
    """True when a pillar page of ``groups`` (all its parts) folds its sections: more than :data:`FOLD_FROM` items
    and at least two sections with items. Topics of a four-level pillar do not fold."""
    shown = [g for g in groups if g.items]
    return (sum(len(g.items) for g in shown) > FOLD_FROM
            and sum(1 for g in shown if g.kind == 'section') >= 2)


def over_line(page: PageSpec, *, split: bool = True) -> list[dict]:
    """The lines ``page`` is past: ``[{line, value, limit[, group]}]``, empty when it is within all of them. A
    residual page is not measured: its cards wait for a pillar, not for grouping. ``split=False`` leaves out
    ``pillar_cards`` (:data:`PILLAR_SPLIT_FROM`), the one line only a split answers: what a ``section`` answer is
    held to."""
    if page.kind == 'residual':
        return []
    out = []
    if page.kind == 'home':  # a track lists its maps under one heading
        for g in page.groups:
            if len(g.items) > HOME_TRACK_ITEMS:
                out.append({'line': 'track_items', 'group': g.name, 'value': len(g.items), 'limit': HOME_TRACK_ITEMS})
        return out
    if page.items > SAFETY_ITEMS:  # cut into parts however it is grouped (D-10): a line of its own
        out.append({'line': 'safety_items', 'value': page.items, 'limit': SAFETY_ITEMS})
    if split and page.kind == 'pillar' and page.items > PILLAR_SPLIT_FROM:
        out.append({'line': 'pillar_cards', 'value': page.items, 'limit': PILLAR_SPLIT_FROM})
    if page.headings == 0:
        limit = ungrouped_limit(page.kind)
        if page.items > limit:
            out.append({'line': 'ungrouped_items', 'value': page.items, 'limit': limit})
        return out
    if page.headings > HEADINGS:
        out.append({'line': 'headings', 'value': page.headings, 'limit': HEADINGS})
    for g in page.groups:
        if len(g.items) > GROUP_ITEMS:
            out.append({'line': 'group_items', 'group': g.name, 'value': len(g.items), 'limit': GROUP_ITEMS})
    return out


def split_allowed(page: PageSpec) -> bool:
    """True when ``page`` may be split into sibling pillars by content although sections could hold it: a pillar
    page of more than :data:`PILLAR_SPLIT_FROM` items that has sections (a split cuts along whole sections; a page
    without them is sectioned first). The split still has to give its reasons and pass the cohesion check."""
    return (page.kind == 'pillar' and page.items > PILLAR_SPLIT_FROM
            and any(g.items and g.kind in ('section', 'topic') for g in page.groups))


def beyond_sections(page: PageSpec) -> bool:
    """True when ``page`` is past a line and sections alone could not bring it back (more items than
    :func:`grouped_capacity`): only a split, a new domain or a recorded keep answers it."""
    return bool(over_line(page)) and page.items > grouped_capacity()


def whole(pages) -> list[PageSpec]:
    """``pages`` with the parts of a page cut at the safety line joined back into one: the lines judge what the
    reader would face without the cut."""
    out: list[PageSpec] = []
    for p in pages:
        if p.part > 1 and out and out[-1].kind == p.kind and out[-1].moc == p.moc and out[-1].pillar == p.pillar:
            prev = out[-1]
            groups = list(prev.groups)
            for g in p.groups:
                if g.continued and groups and groups[-1].name == g.name and groups[-1].kind == g.kind:
                    last = groups.pop()
                    groups.append(Group(last.name, last.items + g.items, last.kind, last.why))
                else:
                    groups.append(g)
            out[-1] = PageSpec(prev.kind, prev.moc, prev.path, prev.domains, prev.pillar, tuple(groups),
                               1, 1, prev.extra_items + p.extra_items, folded=prev.folded)
        else:
            out.append(p)
    return out


def over(pages) -> list[dict]:
    """Every page past a line, worst first: ``[{path, kind, moc, domains, pillar, items, headings, largest_group,
    lines, sections_can_fit, split_allowed}]``. ``sections_can_fit``: grouping alone could bring the page under the
    lines (:func:`grouped_capacity`), so a split or a new domain would skip the cheaper step; ``split_allowed``: a
    split by content is open all the same (:func:`split_allowed`)."""
    rows = []
    for p in whole(pages):
        lines = over_line(p)
        if not lines:
            continue
        rows.append({'path': p.path, 'kind': p.kind, 'moc': p.moc, 'domains': list(p.domains),
                     'pillar': p.pillar, 'items': p.items, 'headings': p.headings,
                     'largest_group': p.largest_group, 'lines': lines,
                     'sections_can_fit': p.items <= grouped_capacity(), 'split_allowed': split_allowed(p)})
    rows.sort(key=lambda r: (-severity(r), r['path']))
    return rows


def severity(row: dict) -> float:
    """How far past its lines a page is: the largest ratio of value to limit."""
    return max((x['value'] / x['limit'] for x in row['lines']), default=0.0)


def hints(snapshot, pointer_rows=None) -> dict:
    """What `sb status` says about map pages: the pages past a line (worst first, each with the `sb regroup` command;
    the home page too when a track lists more maps than :data:`HOME_TRACK_ITEMS`), what could retire (sections,
    pillar groups and pillars with no member), and the pillars out of balance (:func:`balance`; a small pillar names
    its closest sibling by relations, ``None`` when it has none)."""
    from .moc import page_plan
    from .projections import home_page
    plan = page_plan(snapshot, pointers=pointer_rows)
    rows = over(plan)
    for r in rows:
        domain = r['domains'][0] if r['domains'] else ''
        r['command'] = (f'sb regroup --domain {domain} --pillar {r["pillar"]}' if r['kind'] == 'pillar'
                        else f'sb regroup --domain {domain} --map')
    home = home_page(snapshot)
    if home is not None:
        for r in over([home]):
            rows.append({**r, 'command': 'sb regroup --home'})
    out = {'over_line': rows, 'retire': retirable(plan)}
    report = balance(plan)
    if report['large'] or report['small']:
        from .moc import PillarGraph
        graph = PillarGraph(snapshot, pointers=pointer_rows)
        for row in report['small']:
            row['closest'] = graph.closest_sibling(row['moc'], row['pillar'])
    out['balance'] = report
    return out


def balance(pages) -> dict:
    """Pillars far from the size of their siblings: ``{'large': [...], 'small': [...]}``, each row ``{moc,
    domains, pillar, items}``, largest and smallest first. Large: more than :data:`PILLAR_SPLIT_FROM` items (the page
    is past ``pillar_cards`` too: a split into sibling pillars by content is looked at; a pillar whose content is one
    piece stays whole). Small: fewer than :data:`PILLAR_SMALL` (it may join its closest sibling). Reported only:
    nothing is changed or refused here."""
    large, small = [], []
    for p in whole(pages):
        if p.kind != 'pillar':
            continue
        row = {'moc': p.moc, 'domains': list(p.domains), 'pillar': p.pillar, 'items': p.items}
        if p.items > PILLAR_SPLIT_FROM:
            large.append(row)
        elif 0 < p.items < PILLAR_SMALL:
            small.append(row)
    large.sort(key=lambda r: (-r['items'], r['moc'], r['pillar']))
    small.sort(key=lambda r: (r['items'], r['moc'], r['pillar']))
    return {'large': large, 'small': small}


def retirable(pages) -> list[dict]:
    """Sections (and four-level topics), pillar groups and pillars with no member: ``[{moc, kind, pillar?, name}]``
    (the `retire` decision of `sb regroup` removes them from the taxonomy; no model is asked)."""
    out = []
    for p in whole(pages):
        if p.kind == 'pillar':
            for g in p.groups:
                if g.kind in ('section', 'topic') and not g.items:
                    out.append({'moc': p.moc, 'kind': g.kind, 'pillar': p.pillar, 'name': g.name})
            if p.items == 0:
                out.append({'moc': p.moc, 'kind': 'pillar', 'name': p.pillar})
        elif p.kind == 'map':
            for g in p.groups:
                if g.kind == 'group' and not g.items:
                    out.append({'moc': p.moc, 'kind': 'group', 'name': g.name})
    return out
