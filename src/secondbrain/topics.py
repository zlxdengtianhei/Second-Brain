"""How the members of a map page could group, by the relations among them (a hint for `sb curate` and `sb regroup`).

Which pages are past their lines is :mod:`secondbrain.pagelines`' question; this module only proposes. A proposal
groups the members of one pillar, or of one of its sections (or four-level topics), by their relations (Louvain
communities, networkx, fixed seed: the method the H12 experiment judged reasonable for 9 of the old vault's 10
largest topics) and is shaped as decision D-08 asks: a group of fewer than :data:`MIN_GROUP` cards, or a card linked
to no other card, goes to the large group it has most links to, else it is listed as scattered; a group still past
:data:`secondbrain.pagelines.GROUP_ITEMS` says it needs a second round. Nothing here changes a card or the taxonomy.
"""
from __future__ import annotations

from .pagelines import GROUP_ITEMS

#: Groups smaller than this are not proposed as groups of their own.
MIN_GROUP = 5
#: The seed of the Louvain run (the H12 experiment's first seed); the same vault gives the same proposal.
SEED = 20261108


def _graph(snapshot, ids: set):
    import networkx as nx
    g = nx.Graph()
    g.add_nodes_from(sorted(ids))
    for cid in sorted(ids):
        for edge in snapshot.cards[cid].fm.get('relations') or []:
            target = edge.get('target') if isinstance(edge, dict) else None
            if target in ids and target != cid:
                g.add_edge(cid, target)
    return g


def partition(snapshot, ids: set, *, seed: int = SEED) -> tuple[list[list[str]], list[str]]:
    """The groups of a split proposal over the cards ``ids`` (see the module text): ``(groups, scattered)``, each
    group a sorted list of card ids, largest first; needs networkx (``ImportError`` without it)."""
    from networkx.algorithms.community import louvain_communities
    g = _graph(snapshot, ids)
    communities = sorted((sorted(c) for c in louvain_communities(g, seed=seed)), key=lambda c: (-len(c), c[0]))
    large = [c for c in communities if len(c) >= MIN_GROUP]
    small = [c for c in communities if len(c) < MIN_GROUP]
    members = [set(c) for c in large]
    scattered = []
    for group in small:  # to the large group it has most links to; ties go to the larger, earlier group
        links = [sum(1 for cid in group for other in g.neighbors(cid) if other in m) for m in members]
        best = max(range(len(members)), key=lambda i: (links[i], -i), default=None)
        if best is None or links[best] == 0:
            scattered += group
        else:
            members[best] |= set(group)
    groups = sorted((sorted(m) for m in members), key=lambda m: (-len(m), m[0]))
    return groups, sorted(scattered)


def split_proposal(snapshot, domain: str, pillar: str, group: str | None = None, *, seed: int = SEED,
                   pointer_rows=None) -> dict:
    """How the members (home cards + pointers) of one pillar page, or of its group ``group`` (a section or a
    four-level topic, by name), could split, by their relations.

    ``{"domain", "pillar", "group", "cards", "seed", "groups": [{"size", "cards": [{id, title}],
    "needs_second_round"}], "scattered": [{id, title}]}``; ``groups`` is empty when no group reaches
    :data:`MIN_GROUP` cards. Without networkx: ``{"unavailable": ...}`` with the install hint.
    """
    try:
        from networkx.algorithms.community import louvain_communities  # noqa: F401
    except ImportError:
        from .labels import install_hint
        return {'domain': domain, 'pillar': pillar, 'group': group,
                'unavailable': f'split proposals need networkx ({install_hint("curate", "en")})'}
    ids = set(page_members(snapshot, domain, pillar, group, pointer_rows=pointer_rows))
    members, scattered = partition(snapshot, ids, seed=seed)

    def shown(cid):
        return {'id': cid, 'title': snapshot.cards[cid].title}
    groups = [[shown(c) for c in m] for m in members]
    return {'domain': domain, 'pillar': pillar, 'group': group, 'cards': len(ids), 'seed': seed,
            'groups': [{'size': len(g), 'cards': g, 'needs_second_round': len(g) > GROUP_ITEMS} for g in groups],
            'scattered': [shown(c) for c in sorted(scattered)]}


def page_members(snapshot, domain: str, pillar: str, group: str | None = None, *, pointer_rows=None) -> list:
    """The card ids a pillar's page lists (all parts), or those under its heading ``group``, in page order."""
    from .moc import page_plan
    from .pagelines import whole
    for page in whole(page_plan(snapshot, pointers=pointer_rows, domains=[domain])):
        if page.kind == 'pillar' and page.pillar == pillar and domain in page.domains:
            return [cid for g in page.groups if group is None or g.name == group for cid in g.items
                    if cid in snapshot.cards]
    return []


def proposals(snapshot, domains, pointer_rows=None) -> list[dict]:
    """A split proposal for every group past :data:`GROUP_ITEMS`, and every unsectioned pillar page past its line,
    of the pillar pages of ``domains``, worst first."""
    from .moc import page_plan
    from .pagelines import over
    out = []
    for row in over(page_plan(snapshot, pointers=pointer_rows, domains=list(domains))):
        if row['kind'] != 'pillar':
            continue
        domain = row['domains'][0]
        for line in row['lines']:
            if line['line'] == 'group_items':
                out.append(split_proposal(snapshot, domain, row['pillar'], line['group'], pointer_rows=pointer_rows))
            elif line['line'] == 'ungrouped_items':
                out.append(split_proposal(snapshot, domain, row['pillar'], pointer_rows=pointer_rows))
    return out
