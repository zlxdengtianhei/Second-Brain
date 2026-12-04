"""Topic sizes for the owner: which topics are past one map page, which are empty, and how a large one could split.

The limit is the map page's own (:data:`secondbrain.moc.MAX_TOPIC`, 25 cards), defined once. A split proposal
groups a large topic's cards by the relations among them (Louvain communities, networkx, fixed seed: the method
the H12 experiment judged reasonable for 9 of the old vault's 10 largest topics) and is shaped as decision D-08
asks: a group of fewer than :data:`MIN_GROUP` cards, or a card linked to no other card of the topic, goes to the
large group it has most links to, else it is listed as scattered; a group still past the limit says it needs a
second round. The proposal is a hint for `sb curate`; nothing here changes a card or the taxonomy.
"""
from __future__ import annotations

from collections import Counter

from .moc import MAX_TOPIC

#: Groups smaller than this are not proposed as topics of their own.
MIN_GROUP = 5
#: A pillar without topics of its own (three levels, :mod:`secondbrain.levels`) is looked at again from this many
#: cards: its split is proposed the same way as a topic's. The number is the owner's reference line (40 cards are
#: kept together; at 50 the owner looks again), not a limit of the program.
PILLAR_REVIEW_AT = 50


def _flat_pillars(snapshot) -> set:
    """``{(domain, pillar)}`` of the pillars that file their cards directly."""
    from .levels import is_flat
    out = set()
    for domain, meta in ((snapshot.catalog or {}).get('domains') or {}).items():
        tax = snapshot.taxonomies.get(meta.get('moc') if isinstance(meta, dict) else None) or {}
        for pillar in tax.get('pillars') or []:
            if isinstance(pillar, dict) and is_flat(pillar):
                out.add((domain, pillar.get('name')))
    return out
#: The seed of the Louvain run (the H12 experiment's first seed); the same vault gives the same proposal.
SEED = 20261108


def sizes(snapshot, pointer_rows=None) -> Counter:
    """``{(domain, pillar, topic): members}`` over classified home cards and cross-domain pointers."""
    from . import membership
    flat = _flat_pillars(snapshot)
    counts: Counter = Counter()
    for m in membership.members(snapshot, pointer_rows):
        topic = m.topic or (m.pillar if m.pillar and (m.domain, m.pillar) in flat else None)
        if m.pillar and topic:
            counts[(m.domain, m.pillar, topic)] += 1
    return counts


def _curated(snapshot) -> dict:
    """``{(domain, pillar, topic): moc}`` of every topic the taxonomies list."""
    out = {}
    for domain, meta in ((snapshot.catalog or {}).get('domains') or {}).items():
        moc = meta.get('moc') if isinstance(meta, dict) else None
        tax = snapshot.taxonomies.get(moc) or {}
        for pillar in tax.get('pillars') or []:
            if isinstance(pillar, dict):
                for topic in pillar.get('topics') or []:
                    if isinstance(topic, str):
                        out[(domain, pillar.get('name'), topic)] = moc
    return out


def hints(snapshot, pointer_rows=None) -> dict:
    """What `sb status` says about topic sizes: topics past :data:`MAX_TOPIC` cards (largest first, with the
    command that curates their domain), flat pillars at :data:`PILLAR_REVIEW_AT` members (home + pointers),
    curated topics no member uses, and how many members are filed under a topic their taxonomy does not list."""
    counts = sizes(snapshot, pointer_rows)
    curated = _curated(snapshot)
    flat = _flat_pillars(snapshot)
    oversize = []
    for (d, p, t), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if (d, p) in flat and t == p:
            if n >= PILLAR_REVIEW_AT:
                proposal = split_proposal(snapshot, d, p, t, pointer_rows=pointer_rows)
                oversize.append({'domain': d, 'pillar': p, 'level': 'pillar', 'cards': n, 'limit': PILLAR_REVIEW_AT,
                                 'command': f'sb regroup --domain {d} --pillar {p}',
                                 'proposal': _brief(proposal)})
        elif n > MAX_TOPIC:
            oversize.append({'domain': d, 'pillar': p, 'topic': t, 'cards': n, 'limit': MAX_TOPIC,
                             'command': f'sb curate --domain {d}'})
    empty = [{'domain': d, 'pillar': p, 'topic': t} for (d, p, t) in sorted(curated) if not counts.get((d, p, t))]
    outside = sum(n for key, n in counts.items() if key not in curated)
    return {'oversize': oversize, 'empty': empty, 'outside_taxonomy': outside}


def _brief(proposal: dict) -> dict:
    """A split proposal as `sb status` shows it: each group's size and first titles."""
    if 'unavailable' in proposal:
        return proposal
    return {'groups': [{'size': g['size'], 'first': [c['title'] for c in g['cards'][:3]]} for g in proposal['groups']],
            'scattered': len(proposal['scattered']), 'seed': proposal['seed']}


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


def split_proposal(snapshot, domain: str, pillar: str, topic: str, *, seed: int = SEED,
                   pointer_rows=None) -> dict:
    """How the members (home cards + pointers) of one topic/pillar could split, by their relations.

    ``{"domain", "pillar", "topic", "cards", "seed", "groups": [{"size", "cards": [{id, title}],
    "needs_second_round"}], "scattered": [{id, title}]}``; ``groups`` is empty when no group reaches
    :data:`MIN_GROUP` cards. Without networkx: ``{"unavailable": ...}`` with the install hint.
    """
    try:
        from networkx.algorithms.community import louvain_communities
    except ImportError:
        from .labels import install_hint
        return {'domain': domain, 'pillar': pillar, 'topic': topic,
                'unavailable': f'split proposals need networkx ({install_hint("curate", "en")})'}
    from . import membership
    flat = _flat_pillars(snapshot)
    mems = membership.members(snapshot, pointer_rows, domain=domain, pillar=pillar)
    ids = {m.card_id for m in mems
           if (m.topic or (m.pillar if (domain, pillar) in flat else None)) == topic}
    members, scattered = partition(snapshot, ids, seed=seed)

    def shown(cid):
        return {'id': cid, 'title': snapshot.cards[cid].title}
    groups = [[shown(c) for c in m] for m in members]
    return {'domain': domain, 'pillar': pillar, 'topic': topic, 'cards': len(ids), 'seed': seed,
            'groups': [{'size': len(g), 'cards': g,
                        'needs_second_round': len(g) > (PILLAR_REVIEW_AT if topic == pillar else MAX_TOPIC)}
                       for g in groups],
            'scattered': [shown(c) for c in sorted(scattered)]}


def proposals(snapshot, domains, pointer_rows=None) -> list[dict]:
    """A split proposal for every topic of ``domains`` past :data:`MAX_TOPIC` cards, largest first."""
    wanted = set(domains)
    return [split_proposal(snapshot, h['domain'], h['pillar'], h.get('topic', h['pillar']),
                           pointer_rows=pointer_rows)
            for h in hints(snapshot, pointer_rows)['oversize'] if h['domain'] in wanted]
