"""`sb explain`: a drill-down explanation of one concept, and a review path that ends at the top again.

Storage keeps three levels (domain, pillar, card; :mod:`secondbrain.levels`). An explanation may go deeper: from
the domain to the pillar to the card, then down the card's prerequisites and parts (``depends_on``, ``has_part``)
to the basic cards. The tree is a view, computed here from the taxonomy and the relations and never stored; a card
met a second time is a reference to where it already stands, so the tree shows the graph instead of copying it.
A pillar asked for as a whole is cut into groups of related cards (Louvain over their relations, as the split
proposals of :mod:`secondbrain.topics`); the groups are explanation steps only, not stored.

A model writes one text per node, from that node's own content and its children's: ``explain`` says what this
level is and names each child (``[[n3]]``) with what it adds, so the reader can take the next step down;
``recap`` (nodes with children) is one sentence read after the children, tying them back to this node. The
program checks every text (each node once, each child named, lengths); a reviewer of another run (another model
family in API mode) judges each node against the same content; revised nodes go back to the writer while the
review policy's repair rounds last (the maintenance-job driver, :func:`secondbrain.runner.run_job`). A node still
revised after that is written with a marker, never dropped.

The output is a Markdown and an HTML page with two parts: the drill-down (top to bottom) and the review path
(bottom to top): the reviewed flashcards of the cards, prerequisites first, and after each group of children the
step back up to their parent with its recap. Nothing is written into the knowledge folders.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import unicodedata
from pathlib import Path

from . import config, jobs, labels
from . import crossref
from . import layout as layouts
from .cards import essence_of, flashcards_of, propositions_of
from .moc import learning_order
from .schemas import AnswerError
from .store import digest
from .vault import read_snapshot

KIND = 'explain'
METHOD = 'explain/1'
#: Relations that lead down from a card: what it needs first, what it is made of.
DOWN = ('depends_on', 'has_part')
#: Characters of one text, per language: (explain min, explain max, recap max).
LIMITS = {'zh': (20, 420, 200), 'en': (60, 1400, 600)}
#: Cards a pillar of at least this many is cut into groups for; fewer are listed directly.
GROUP_FROM = 9
MAX_GROUPS = 6
MARKER = re.compile(r'\[\[(n\d+)\]\]')

SCHEMA = {
    'type': 'object', 'required': ['nodes'], 'additionalProperties': False,
    'properties': {'nodes': {'type': 'array', 'items': {
        'type': 'object', 'required': ['id', 'explain'], 'additionalProperties': False,
        'properties': {'id': {'type': 'string'}, 'title': {'type': 'string'}, 'explain': {'type': 'string'},
                       'recap': {'type': 'string'}}}}}}
REVIEW_SCHEMA = {
    'type': 'object', 'required': ['items'], 'additionalProperties': False,
    'properties': {'items': {'type': 'array', 'items': {
        'type': 'object', 'required': ['id', 'decision', 'reason'], 'additionalProperties': False,
        'properties': {'id': {'type': 'string'}, 'decision': {'enum': ['accept', 'revise']},
                       'reason': {'type': 'string'}}}}}}

# --------------------------------------------------------------------------
# The tree
# --------------------------------------------------------------------------
def resolve(snapshot, *, query: str | None = None, ids=None, pillar: str | None = None,
            domain: str | None = None, pointer_rows=None) -> dict:
    """What to explain: ``{'kind': 'card'|'pillar'|'domain', ...}``. A query names a card id, a pillar, a domain or
    its map; anything else is searched and its best card is taken. Pure-pointer pillars resolve normally."""
    from . import membership
    domains = snapshot.catalog.get('domains') or {}
    if ids:
        missing = [i for i in ids if i not in snapshot.cards]
        if missing:
            raise ValueError(f'unknown card ids: {missing}')
        return {'kind': 'card', 'ids': list(ids)}
    if pillar:
        doms = [domain] if domain else sorted(domains)
        for d in doms:
            if membership.members(snapshot, pointer_rows, domain=d, pillar=pillar):
                return {'kind': 'pillar', 'domain': d, 'pillar': pillar}
        raise ValueError(f'no cards under pillar {pillar!r}')
    if domain and not query:
        if domain not in domains:
            raise ValueError(f'unknown domain: {domain}')
        return {'kind': 'domain', 'domain': domain}
    if not query or not query.strip():
        raise ValueError('give a concept, --ids, --pillar or --domain')
    q = query.strip()
    if q in snapshot.cards:
        return {'kind': 'card', 'ids': [q]}
    for d, meta in domains.items():
        if q in (d, meta.get('moc')):
            return {'kind': 'domain', 'domain': d}
    pillar_mems = membership.members(snapshot, pointer_rows, pillar=q)
    if pillar_mems:
        return {'kind': 'pillar', 'domain': pillar_mems[0].domain, 'pillar': q}
    from .search import search
    hits = [h for h in search(snapshot, q, 5) if h.get('id') in snapshot.cards]
    if not hits:
        raise ValueError(f'no card matches {q!r}')
    return {'kind': 'card', 'ids': [hits[0]['id']], 'query': q, 'other_hits': [h['id'] for h in hits[1:]]}


def _clip(text: str, n: int) -> str:
    text = ' '.join((text or '').split())
    return text if len(text) <= n else text[:n - 1] + '…'


def _card_content(card, snapshot=None, *, pointer_rows=None, ledger_rows=None, via: str = 'home', language: str | None = None) -> dict:
    from . import membership, merge
    found = crossref.bridged(snapshot, card) if snapshot is not None else []
    pointed = crossref.pointed(snapshot, card, pointer_rows=pointer_rows) if snapshot is not None else []
    cat_lang = (snapshot.catalog or {}).get('language') if snapshot is not None and isinstance(snapshot.catalog, dict) else None
    lang = language or (cat_lang if cat_lang in ('zh', 'en') else None) or config.current().card_language
    if ledger_rows is None and snapshot is not None and getattr(snapshot, 'root', None) is not None:
        ledger_rows = merge.active_merges(snapshot.root)
    notice = (membership.overlap_notice(card, snapshot, pointer_rows, ledger_rows, language=lang)
              if snapshot is not None else None)
    props = list(propositions_of(card.body) or [])
    out = {'card_id': card.id, 'title': card.title, 'domain': card.domain, 'pillar': card.fm.get('pillar'),
           'essence': essence_of(card.body), 'propositions': props,
           **({'via': 'pointer'} if via == 'pointer' else {}),
           **({'overlap_notice': notice} if notice else {}),
           **({'bridges': found} if found else {}), **({'pointers': pointed} if pointed else {})}
    return out


def _down(card) -> list[tuple[str, str]]:
    out = []
    for rel in card.fm.get('relations') or []:
        if isinstance(rel, dict) and rel.get('type') in DOWN and isinstance(rel.get('target'), str):
            out.append((rel['type'], rel['target']))
    return out


def _groups(snapshot, ids: list[str]) -> list[list[str]]:
    """Groups of related cards among ``ids`` (Louvain, the seed of the split proposals); small groups join the group
    they link to most; at most :data:`MAX_GROUPS`, largest first."""
    from .topics import SEED, _graph
    try:
        from networkx.algorithms.community import louvain_communities
    except ImportError:  # without networkx one group
        return [ids]
    g = _graph(snapshot, set(ids))
    comms = sorted((sorted(c) for c in louvain_communities(g, seed=SEED)), key=lambda c: (-len(c), c[0]))
    keep = [set(c) for c in comms[:MAX_GROUPS] if len(c) >= 3] or [set(ids)]
    for c in comms:
        if any(set(c) <= k for k in keep):
            continue
        links = [sum(1 for x in c for y in g.neighbors(x) if y in k) for k in keep]
        keep[max(range(len(keep)), key=lambda i: (links[i], -i))] |= set(c)
    return [sorted(k) for k in sorted(keep, key=lambda k: (-len(k), min(k)))]


def build(snapshot, anchor: dict, *, depth: int = 3, max_children: int = 5, max_nodes: int = 40,
          pointer_rows=None) -> list[dict]:
    """The drill-down tree of ``anchor`` as a list of nodes (``id``, ``kind``, ``parent``, ``children`` and the
    content a writer may use), root first."""
    from . import membership
    domains = snapshot.catalog.get('domains') or {}
    order_index = {}
    nodes, by_id, placed = [], {}, {}

    def add(kind, parent, **content):
        node = {'id': f'n{len(nodes) + 1}', 'kind': kind, 'parent': parent, 'children': [], **content}
        nodes.append(node)
        by_id[node['id']] = node
        if parent:
            by_id[parent]['children'].append(node['id'])
        if kind == 'card':
            placed[content['card_id']] = node['id']
        return node

    def domain_node(d):
        meta = domains.get(d) or {}
        tax = snapshot.taxonomies.get(meta.get('moc')) or {}
        return add('domain', None, title=meta.get('moc') or d, domain=d, question=meta.get('question', ''),
                   narrative=tax.get('narrative', ''))

    def pillar_node(d, name, parent):
        meta = domains.get(d) or {}
        tax = snapshot.taxonomies.get(meta.get('moc')) or {}
        why = next((p.get('why', '') for p in tax.get('pillars') or [] if isinstance(p, dict) and p.get('name') == name), '')
        mems = membership.members(snapshot, pointer_rows, domain=d, pillar=name)
        count = len(mems)
        held = crossref.pointed_from(snapshot, d, name, pointer_rows=pointer_rows)
        return add('pillar', parent, title=name, domain=d, why=why, cards=count, **({'pointed': held} if held else {}))

    def ordered(ids):
        if not order_index:
            seq, _ = learning_order(list(snapshot.cards.values()))
            order_index.update({c.id: i for i, c in enumerate(seq)})
        return sorted(ids, key=lambda i: (order_index.get(i, 10 ** 6), i))

    def expand(start):  # prerequisites and parts, breadth first
        queue = [(start, 0)]
        while queue:
            node, level = queue.pop(0)
            if level >= depth:
                continue
            card = snapshot.cards[node['card_id']]
            targets = [t for _, t in _down(card) if t in snapshot.cards and t != card.id]
            seen_here = []
            for t in ordered(list(dict.fromkeys(targets)))[:max_children]:
                if len(nodes) >= max_nodes:
                    return
                if t in placed:
                    add('ref', node['id'], target=placed[t], title=snapshot.cards[t].title)
                    continue
                child = add('card', node['id'], **_card_content(snapshot.cards[t], snapshot, pointer_rows=pointer_rows))
                seen_here.append(child)
            queue += [(c, level + 1) for c in seen_here]

    kind = anchor['kind']
    if kind == 'card':
        first = snapshot.cards[anchor['ids'][0]]
        root = domain_node(first.domain)
        pillars = {}
        for cid in anchor['ids']:
            card = snapshot.cards[cid]
            key = (card.domain, card.fm.get('pillar'))
            if key not in pillars:
                parent = root['id'] if card.domain == first.domain else domain_node(card.domain)['id']
                pillars[key] = pillar_node(card.domain, key[1], parent)
            node = add('card', pillars[key]['id'], anchor=True,
                       **_card_content(card, snapshot, pointer_rows=pointer_rows))
        for cid in anchor['ids']:
            expand(by_id[placed[cid]])
    elif kind == 'pillar':
        root = domain_node(anchor['domain'])
        pnode = pillar_node(anchor['domain'], anchor['pillar'], root['id'])
        mems = membership.members(snapshot, pointer_rows, domain=anchor['domain'], pillar=anchor['pillar'])
        via_of = {m.card_id: m.via for m in mems}
        ids = ordered([m.card_id for m in mems])
        groups = _groups(snapshot, ids) if len(ids) >= GROUP_FROM else [ids]
        for group in groups:
            members = ordered(group)
            parent = pnode['id']
            if len(groups) > 1:
                parent = add('group', pnode['id'], members=[{'card_id': i, 'title': snapshot.cards[i].title,
                                                              'essence': _clip(essence_of(snapshot.cards[i].body), 160)}
                                                             for i in members])['id']
            shown = members[:max_children]
            for cid in shown:
                add('card', parent, **_card_content(snapshot.cards[cid], snapshot,
                                                    pointer_rows=pointer_rows, via=via_of.get(cid, 'home')))
            if len(members) > len(shown):
                omitted = members[len(shown):]
                by_id[parent]['more'] = [snapshot.cards[i].title for i in omitted]
                by_id[parent]['more_count'] = len(omitted)
    else:
        root = domain_node(anchor['domain'])
        meta = domains[anchor['domain']]
        tax = snapshot.taxonomies.get(meta.get('moc')) or {}
        for p in sorted((p for p in tax.get('pillars') or [] if isinstance(p, dict)), key=lambda p: p.get('order', 0)):
            pnode = pillar_node(anchor['domain'], p['name'], root['id'])
            mems = membership.members(snapshot, pointer_rows, domain=anchor['domain'], pillar=p['name'])
            via_of = {m.card_id: m.via for m in mems}
            ids = [m.card_id for m in mems]
            id_set = set(ids)
            degree = {i: sum(1 for r in snapshot.cards[i].fm.get('relations') or []
                             if isinstance(r, dict) and r.get('target') in id_set) for i in ids}
            # Include top home cards AND pointer members so pointer cards with internal degree==0
            # are never silently hidden by [:3]; any remaining omitted cards are recorded in `more`.
            home_ids = [i for i in ids if via_of.get(i) != 'pointer']
            ptr_ids = [i for i in ids if via_of.get(i) == 'pointer']
            ranked_home = sorted(home_ids, key=lambda i: (-degree[i], i))
            ranked_ptr = sorted(ptr_ids, key=lambda i: (-degree[i], i))
            chosen: list[str] = list(ranked_home[:3])
            for pid in ranked_ptr:
                if pid not in chosen:
                    chosen.append(pid)
            chosen_set = set(chosen)
            omitted = [i for i in ranked_home + ranked_ptr if i not in chosen_set]
            for cid in ordered(chosen):
                add('card', pnode['id'], **_card_content(snapshot.cards[cid], snapshot,
                                                         pointer_rows=pointer_rows, via=via_of.get(cid, 'home')))
            if omitted:
                pnode['more'] = [snapshot.cards[i].title for i in omitted]
                pnode['more_count'] = len(omitted)
    return nodes


# --------------------------------------------------------------------------
# The job
# --------------------------------------------------------------------------
def prepare(root: Path, *, query=None, ids=None, pillar=None, domain=None, depth: int = 3,
            max_children: int = 5, out: Path | None = None) -> dict:
    """Freeze the tree of one explanation as a job; the same tree and options give the same job."""
    if not 1 <= depth <= 5 or not 1 <= max_children <= 8:
        raise ValueError('--depth must be 1-5 and --max-children 1-8')
    snapshot = read_snapshot(root)
    anchor = resolve(snapshot, query=query, ids=ids, pillar=pillar, domain=domain)
    nodes = build(snapshot, anchor, depth=depth, max_children=max_children)
    language = config.current().card_language
    out_dir = Path(out) if out else Path(root) / layouts.of(root).articles / 'explain'
    packet = {'kind': KIND, 'method_version': METHOD, 'language': language, 'anchor': anchor,
              'limits': dict(zip(('explain_min', 'explain_max', 'recap_max'), LIMITS[language])),
              'nodes': nodes, 'snapshot_fingerprint': snapshot.fingerprint}
    job_id = 'explain-' + digest(jobs.encoded(packet))[:16]
    # where the pages go stays out of the input a model is shown (a local path)
    state = jobs.create(root, job_id, KIND, packet, out=str(out_dir.absolute()))
    if out and state.get('out') != str(Path(out).absolute()):
        state = jobs.update(root, job_id, out=str(Path(out).absolute()))
    return state


def _writable(packet) -> list[dict]:
    return [n for n in packet['nodes'] if n['kind'] != 'ref']


def validate(packet: dict, candidate: dict) -> dict:
    """The program's check of a writer's answer (see the module text); raises :class:`AnswerError` with every
    problem found."""
    if not isinstance(candidate, dict) or not isinstance(candidate.get('nodes'), list):
        raise AnswerError('the answer must be {"nodes": [...]}')
    lim = packet['limits']
    want = {n['id']: n for n in _writable(packet)}
    problems, seen = [], set()
    for i, row in enumerate(candidate['nodes']):
        nid = row.get('id') if isinstance(row, dict) else None
        if nid not in want:
            problems.append(f'nodes[{i}]: id {nid!r} is not a node to write (refs take no text)')
            continue
        if nid in seen:
            problems.append(f'{nid}: written twice')
            continue
        seen.add(nid)
        node = want[nid]
        children = node['children']
        explain, recap = row.get('explain'), row.get('recap')
        if not isinstance(explain, str) or not lim['explain_min'] <= len(explain.strip()) <= lim['explain_max']:
            problems.append(f'{nid}: explain must be {lim["explain_min"]}-{lim["explain_max"]} characters')
            explain = explain if isinstance(explain, str) else ''
        named = set(MARKER.findall(explain))
        if named - set(children):
            problems.append(f'{nid}: explain names {sorted(named - set(children))}, which are not its children')
        if set(children) - named:
            problems.append(f'{nid}: explain must name each child as [[id]] with what it adds; missing '
                            f'{sorted(set(children) - named)}')
        if children:
            if not isinstance(recap, str) or not recap.strip() or len(recap) > lim['recap_max']:
                problems.append(f'{nid}: recap must be one sentence of at most {lim["recap_max"]} characters')
            else:
                tied = set(MARKER.findall(recap))
                need = len(children) if len(children) <= 4 else 3
                if tied - set(children) or len(tied & set(children)) < need:
                    problems.append(f'{nid}: recap must tie its children back to this node, naming '
                                    f'{"each of them" if need == len(children) else "at least 3"} as [[id]]')
        elif recap:
            problems.append(f'{nid}: a node without children has no recap')
        if node['kind'] == 'group':
            title = row.get('title')
            if not isinstance(title, str) or not 2 <= len(title.strip()) <= (24 if packet['language'] == 'zh' else 60):
                problems.append(f'{nid}: a group needs a short title naming what its cards answer')
        elif row.get('title'):
            problems.append(f'{nid}: only group nodes take a title')
    missing = sorted(set(want) - seen, key=lambda x: int(x[1:]))
    if missing:
        problems.append(f'nodes not written: {missing}')
    if problems:
        raise AnswerError('The explanation was refused:\n- ' + '\n- '.join(problems))
    return candidate


def check_review(packet: dict, candidate: dict, review: dict) -> dict:
    items = review.get('items') if isinstance(review, dict) else None
    ids = [x.get('id') for x in items or [] if isinstance(x, dict)]
    want = sorted(n['id'] for n in _writable(packet))
    if sorted(ids) != want:
        raise AnswerError(f'the review must judge every written node exactly once: {want}')
    for x in items:
        if x.get('decision') not in {'accept', 'revise'} or not str(x.get('reason', '')).strip():
            raise AnswerError(f'{x.get("id")}: decision accept|revise with a reason')
    return review


def apply(root: Path, job_id: str) -> dict:
    """Write the pages of a reviewed explanation (outside the knowledge folders); nodes the last review still
    revised are marked."""
    state = jobs.load(root, job_id)
    packet = jobs.read_input(root, job_id)
    candidate = validate(packet, jobs.artifact(root, state, 'candidate'))
    review = jobs.artifact(root, state, 'review')
    unresolved = {x['id']: x['reason'] for x in review['items'] if x['decision'] == 'revise'}
    snapshot = read_snapshot(root)
    page = assemble(packet, candidate, unresolved, snapshot)
    out = Path(state.get('out') or Path(root) / layouts.of(root).articles / 'explain')
    out.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r'[\\/:*?"<>|\s]+', '_', page['title'])[:80] + '_' + job_id[-8:]
    files = {'markdown': out / f'{stem}.md', 'html': out / f'{stem}.html', 'report': out / f'{stem}.report.json'}
    files['markdown'].write_text(to_markdown(page), encoding='utf-8')
    files['html'].write_text(to_html(page), encoding='utf-8')
    runs = [jobs.load_run(root, job_id, r) for r in state.get('runs', [])]
    report = {'job_id': job_id, 'anchor': packet['anchor'], 'nodes': len(packet['nodes']),
              'written': len(candidate['nodes']), 'levels': page['levels'], 'review_steps': len(page['path']),
              'unresolved': unresolved, 'repair_rounds': state.get('repair_round', 0),
              'runs': [{k: r.get(k) for k in ('role', 'step', 'status', 'executor', 'model_requested',
                                               'model_reported', 'same_family')} for r in runs]}
    files['report'].write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return jobs.update(root, job_id, status='applied', outputs={k: str(v) for k, v in files.items()},
                       unresolved=sorted(unresolved), applied_paths=[])


# --------------------------------------------------------------------------
# The pages
# --------------------------------------------------------------------------
def assemble(packet: dict, candidate: dict, unresolved: dict, snapshot) -> dict:
    """The page as data: the nodes with their texts and depth, and the review path (bottom up)."""
    words = labels.explain(packet['language'])
    texts = {r['id']: r for r in candidate['nodes']}
    nodes = {n['id']: dict(n) for n in packet['nodes']}
    overlap = None  # built on the first card that needs it, once for the page
    for nid, n in nodes.items():
        t = texts.get(nid) or {}
        n['explain'], n['recap'] = t.get('explain', ''), t.get('recap', '')
        if n['kind'] == 'group':
            n['title'] = t.get('title') or n.get('title') or words['group']
        if n['kind'] == 'card':
            from . import membership
            card = snapshot.cards.get(n['card_id'])
            n['flashcards'] = list(flashcards_of(card.body) or []) if card else []
            if card and not n.get('overlap_notice'):
                if overlap is None:
                    from . import merge
                    overlap = membership.overlap_index(snapshot, merge.active_merges(getattr(snapshot, 'root', None)))
                notice = membership.overlap_notice(card, snapshot, language=packet['language'], index=overlap)
                if notice:
                    n['overlap_notice'] = notice
        n['unresolved'] = unresolved.get(nid)
    root = packet['nodes'][0]['id']

    def depth_of(nid, d=0):
        nodes[nid]['depth'] = d
        for c in nodes[nid]['children']:
            depth_of(c, d + 1)
    depth_of(root)

    def walk(nid):
        steps, node = [], nodes[nid]
        real = [c for c in node['children'] if nodes[c]['kind'] != 'ref']
        for c in real:
            steps += walk(c)
        if node['kind'] == 'card':
            steps.append({'kind': 'card', 'node': nid})
        if real:
            steps.append({'kind': 'back', 'node': nid})
        return steps
    anchor = packet['anchor']
    title = nodes[root]['title'] if anchor['kind'] == 'domain' else next(
        (n['title'] for n in nodes.values() if n.get('anchor')), None) or (
        anchor.get('pillar') or nodes[root]['title'])
    return {'title': title, 'language': packet['language'], 'root': root, 'nodes': nodes, 'path': walk(root),
            'levels': 1 + max(n['depth'] for n in nodes.values()), 'query': anchor.get('query')}


def _label(page, nid) -> str:
    n = page['nodes'][nid]
    return page['nodes'][n['target']]['title'] if n['kind'] == 'ref' else n['title']


def _once(page, text) -> str:
    """The same name twice: a writer that put a child's name just before the marker that shows it gets one.

    A marker becomes the child's title in bold, so a text written "from the index [[n12]]" reads "from the index
    **the index**" once the title is "the index". The name before a marker, in bold or plain and with only spaces
    between them, goes; the marker keeps the bold one.
    """
    text, out, at = text or '', [], 0
    for m in MARKER.finditer(text):
        nid, piece = m.group(1), text[at:m.start()]
        label = _label(page, nid) if nid in page['nodes'] else None
        if label:
            gap = piece[len(piece.rstrip()):]  # the spaces between the name and the marker stay
            head = piece[:len(piece) - len(gap)]
            for mark in ('**', '*', '_'):
                if len(head) >= len(label) + 2 * len(mark) and head.endswith(f'{mark}{label}{mark}'):
                    head = head[:-len(label) - 2 * len(mark)]
                    break
            else:
                if head.endswith(label):
                    head = head[:-len(label)]
            piece = head + gap
        out.extend((piece, m.group(0)))
        at = m.end()
    out.append(text[at:])
    return ''.join(out)


def _without_stop(text: str) -> str:
    """``text`` without the full stops (and spaces) at its end, so that a sentence joined to another by a separator
    does not read ``.;``."""
    while text and (text[-1].isspace() or unicodedata.name(text[-1], '') in ('FULL STOP', 'IDEOGRAPHIC FULL STOP')):
        text = text[:-1]
    return text


def _bridge_words(w, node) -> list[str]:
    """One sentence per bridge or pointer of a node: which domain also uses this concept, and what it says there.

    A bridge says what the narrow card of the other domain says (its essence) and, when the bridge has one, where
    the two differ; a pointer says that the other domain has no description of its own and points here
    (:mod:`secondbrain.pointers`). A pillar that holds a concept of another domain only as a pointer says which
    one and what its card says. The program puts these sentences together from the cards and the pointer rows; the
    writer's text is not asked for them, so they cannot be left out or changed.
    """
    out = []
    for b in node.get('bridges') or []:
        where = b.get('domain_title') or b.get('domain') or ''
        says = b.get('essence') or b.get('title') or ''
        line = (w['bridge_same'] if b.get('strength') == 'same' else w['bridge_close']) % (where, says)
        if b.get('note'):
            line = _without_stop(line) + w['cross_sep'] + w['bridge_diff'] % b['note']
        out.append(line)
    for where in node.get('pointers') or []:
        out.append(w['pointer_note'] % where)
    for p in node.get('pointed') or []:
        out.append(w['pointer_here'] % (p['title'], p.get('domain_title') or p.get('domain') or '', p.get('essence') or ''))
    return out


def _md_text(page, text) -> str:
    text = _once(page, text)
    return MARKER.sub(lambda m: f"**{_label(page, m.group(1))}**" if m.group(1) in page['nodes'] else m.group(0), text)


def to_markdown(page: dict) -> str:
    w = labels.explain(page['language'])
    out = [f"# {w['title'] % page['title']}", '', f"_{w['lead']}_", '', f"## {w['drill']}", '']

    def node(nid, number):
        n = page['nodes'][nid]
        level = n['depth']
        head = '#' * min(3 + level, 6)
        if n['kind'] == 'ref':
            out.extend([f"{'  ' * 0}- {w['seen'] % _label(page, nid)}", ''])
            return
        where = ''
        if n['kind'] == 'card' and n.get('pillar') and n['parent'] and page['nodes'][n['parent']]['kind'] == 'card':
            parent_pillar = page['nodes'][n['parent']].get('pillar')
            if n['pillar'] != parent_pillar:
                where = w['elsewhere'] % n['pillar']
        lines = ''.join(w['wrap'] % line for line in _bridge_words(w, n))
        out.extend([f"{head} {number} {w[n['kind']]} · {n['title']}{where}{lines}", ''])
        if n.get('unresolved'):
            out.extend([f"> {w['unreviewed'] % n['unresolved']}", ''])
        out.extend([_md_text(page, n['explain']), ''])
        if n.get('more'):
            out.extend([f"_{w['more'] % w['more_sep'].join(n['more'])}_", ''])
        for i, c in enumerate(n['children'], 1):
            node(c, f'{number}.{i}')
    node(page['root'], '1')
    out.extend([f"## {w['path']}", '', f"_{w['path_lead']}_", ''])
    for i, step in enumerate(page['path'], 1):
        n = page['nodes'][step['node']]
        if step['kind'] == 'card':
            out.append(f"{i}. **{w['card']} · {n['title']}**")
            if n.get('overlap_notice'):
                out.append(f"   - {n['overlap_notice']}")
            for line in _bridge_words(w, n):  # the cross-domain line of the way back up
                out.append(f"   - {w['cross']}{w['qa_sep']}{line}")
            for fc in n.get('flashcards') or []:
                out.append(f"   - {w['q']}{w['qa_sep']}{fc.get('q', '')}")
                out.append(f"     {w['a']}{w['qa_sep']}{fc.get('a', '')}")
        else:
            out.append(f"{i}. **{w['back'] % n['title']}**")
            out.append(f"   {_md_text(page, n['recap'])}")
            for line in _bridge_words(w, n) if n['kind'] != 'card' else ():  # a card's own line stands at its step
                out.append(f"   - {w['cross']}{w['qa_sep']}{line}")
        out.append('')
    return '\n'.join(out).rstrip() + '\n'


def _html_text(page, text) -> str:
    esc = html_lib.escape(_once(page, text))
    esc = re.sub(r'`([^`]+)`', r'<code>\1</code>', esc)
    esc = re.sub(r'\*\*([^*]+)\*\*', r'<b>\1</b>', esc)
    return MARKER.sub(lambda m: f'<a class="ref" href="#{m.group(1)}">{html_lib.escape(_label(page, m.group(1)))}</a>'
                      if m.group(1) in page['nodes'] else m.group(0), esc)


_CSS = """
:root{--bg:#fbfaf7;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e0d8;--accent:#2f6f5e;--soft:#eef5f2;--warn:#a5442a}
@media (prefers-color-scheme:dark){:root{--bg:#161716;--fg:#e9e7e1;--muted:#a2a09a;--line:#34352f;--accent:#7fc4ad;--soft:#1f2a26;--warn:#e08a6f}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 -apple-system,"PingFang SC","Noto Sans CJK SC",system-ui,sans-serif}
main{max-width:860px;margin:0 auto;padding:24px 16px 64px}h1{font-size:1.6rem;margin:.2em 0}.lead{color:var(--muted)}
.tabs{display:flex;gap:8px;margin:20px 0 12px}.tabs button{border:1px solid var(--line);background:none;color:var(--fg);padding:6px 14px;border-radius:999px;cursor:pointer;font:inherit}
.tabs button[aria-selected=true]{background:var(--accent);color:var(--bg);border-color:var(--accent)}
details{border-left:2px solid var(--line);margin:8px 0 8px 4px;padding:2px 0 2px 14px}details[open]>summary{margin-bottom:6px}
summary{cursor:pointer;list-style:none}summary::-webkit-details-marker{display:none}summary::before{content:"▸ ";color:var(--muted)}details[open]>summary::before{content:"▾ "}
.kind{display:inline-block;font-size:.75rem;color:var(--accent);border:1px solid var(--accent);border-radius:4px;padding:0 5px;margin-right:6px;vertical-align:1px}
.title{font-weight:600}.where{color:var(--muted);font-size:.9rem}.explain{margin:4px 0}.recap{background:var(--soft);padding:6px 10px;border-radius:6px;margin:6px 0}
.cross{color:var(--muted);font-size:.9rem;margin:6px 0}.notice{color:var(--muted);font-size:.9rem;margin:6px 0}.seen{color:var(--muted);margin:6px 0}.warn{color:var(--warn);font-size:.9rem}.more{color:var(--muted);font-size:.9rem}a.ref{color:var(--accent);text-decoration:none;border-bottom:1px dotted}
.step{border:1px solid var(--line);border-radius:10px;padding:16px;min-height:180px}.step.back{background:var(--soft)}.count{color:var(--muted);font-size:.9rem;margin-bottom:6px}
.qa{margin:10px 0}.q{font-weight:600}.a{display:none;margin-top:4px}.a.on{display:block}.nav{display:flex;gap:8px;margin-top:12px;flex-wrap:wrap}
.nav button,.showa{border:1px solid var(--line);background:none;color:var(--fg);padding:6px 14px;border-radius:8px;cursor:pointer;font:inherit}
@media (max-width:520px){details{padding-left:10px}main{padding:16px}}
"""

_JS = """
const steps=[...document.querySelectorAll('.step')];let at=0;
function show(i){at=Math.max(0,Math.min(steps.length-1,i));steps.forEach((s,k)=>s.hidden=k!==at);
document.querySelectorAll('.a').forEach(a=>a.classList.remove('on'));}
document.querySelectorAll('.showa').forEach(b=>b.onclick=()=>b.closest('.step').querySelectorAll('.a').forEach(a=>a.classList.add('on')));
document.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>show(at+Number(b.dataset.go)));
document.querySelectorAll('.tabs button').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tabs button').forEach(x=>x.setAttribute('aria-selected',x===b));
document.querySelectorAll('section[data-tab]').forEach(s=>s.hidden=s.dataset.tab!==b.dataset.tab);});
document.querySelectorAll('a.ref').forEach(a=>a.onclick=()=>{let d=document.querySelector(a.getAttribute('href'));while(d){if(d.tagName==='DETAILS')d.open=true;d=d.parentElement;}});
if(location.hash==='#review')document.querySelector('.tabs button[data-tab=path]').click();
show(0);
"""


def _html_cross(w, node) -> str:
    """The cross-domain lines of a step of the review path, shown with the step (a line of its own, not folded)."""
    return ''.join(f'<div class="cross">{html_lib.escape(w["cross"] + w["qa_sep"] + line)}</div>'
                   for line in _bridge_words(w, node))


def to_html(page: dict) -> str:
    w = labels.explain(page['language'])
    esc = html_lib.escape
    parts = []

    def node(nid):
        n = page['nodes'][nid]
        if n['kind'] == 'ref':
            parts.append(f'<p class="seen">↺ {esc(w["seen"] % _label(page, nid))} '
                         f'(<a class="ref" href="#{n["target"]}">{esc(w["ref"])}</a>)</p>')
            return
        where = ''
        if n['kind'] == 'card' and n['parent'] and page['nodes'][n['parent']]['kind'] == 'card' \
                and n.get('pillar') != page['nodes'][n['parent']].get('pillar'):
            where = f' <span class="where">{esc(w["elsewhere"] % n["pillar"])}</span>'
        opened = ' open' if n['depth'] <= 2 else ''
        parts.append(f'<details id="{nid}"{opened}><summary><span class="kind">{esc(w[n["kind"]])}</span>'
                     f'<span class="title">{esc(n["title"])}</span>{where}'
                     + ''.join(f' <span class="where bridge">{esc(w["wrap"] % line)}</span>' for line in _bridge_words(w, n))
                     + '</summary>')
        if n.get('unresolved'):
            parts.append(f'<p class="warn">{esc(w["unreviewed"] % n["unresolved"])}</p>')
        parts.append(f'<p class="explain">{_html_text(page, n["explain"])}</p>')
        if n.get('more'):
            parts.append(f'<p class="more">{esc(w["more"] % w["more_sep"].join(n["more"]))}</p>')
        for c in n['children']:
            node(c)
        if n.get('recap'):
            parts.append(f'<p class="recap">↑ {_html_text(page, n["recap"])}</p>')
        parts.append('</details>')
    node(page['root'])
    drill = '\n'.join(parts)
    steps = []
    total = len(page['path'])
    for i, step in enumerate(page['path'], 1):
        n = page['nodes'][step['node']]
        nav = (f'<div class="nav"><button data-go="-1">{esc(w["prev"])}</button>'
               f'<button class="showa">{esc(w["show"])}</button><button data-go="1">{esc(w["next"])}</button></div>')
        if step['kind'] == 'card':
            qa = ''.join(f'<div class="qa"><div class="q">{esc(w["q"] + w["qa_sep"])}{_html_text(page, fc.get("q", ""))}</div>'
                         f'<div class="a">{esc(w["a"] + w["qa_sep"])}{_html_text(page, fc.get("a", ""))}</div></div>'
                         for fc in n.get('flashcards') or [])
            if not qa:
                qa = f'<div class="qa"><div class="a">{_html_text(page, n["explain"])}</div></div>'
            notice_html = (f'<div class="notice">{esc(n["overlap_notice"])}</div>'
                           if n.get('overlap_notice') else '')
            steps.append(f'<div class="step" hidden><div class="count">{esc(w["step"] % (i, total))}</div>'
                         f'<div><span class="kind">{esc(w["card"])}</span><b>{esc(n["title"])}</b></div>'
                         f'{notice_html}{_html_cross(w, n)}{qa}{nav}</div>')
        else:
            steps.append(f'<div class="step back" hidden><div class="count">{esc(w["step"] % (i, total))}</div>'
                         f'<div class="q">↑ {esc(w["back"] % n["title"])}</div>'
                         f'<div class="a">{_html_text(page, n["recap"])}</div>'
                         f'{_html_cross(w, n) if n["kind"] != "card" else ""}{nav}</div>')
    lang = 'zh-CN' if page['language'] == 'zh' else 'en'
    return f"""<!doctype html>
<html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(w['title'] % page['title'])}</title><style>{_CSS}</style>
<script>window.MathJax={{tex:{{inlineMath:[['$','$']],displayMath:[['$$','$$']]}}}};</script>
<script defer src="https://cdn.jsdelivr.net/npm/mathjax@3.2.2/es5/tex-chtml-full.js"></script></head>
<body><main><h1>{esc(w['title'] % page['title'])}</h1><p class="lead">{esc(w['lead'])}</p>
<div class="tabs" role="tablist"><button data-tab="drill" aria-selected="true">{esc(w['tab_drill'])}</button>
<button data-tab="path" aria-selected="false">{esc(w['tab_path'])}</button></div>
<section data-tab="drill"><h2>{esc(w['drill'])}</h2>{drill}</section>
<section data-tab="path" hidden><h2>{esc(w['path'])}</h2><p class="lead">{esc(w['path_lead'])}</p>{''.join(steps)}</section>
</main><script>{_JS}</script></body></html>
"""
