"""One concept in two domains: one description, one canonical card, and a pointer in the other domain.

SKOS reads a mapping in two strengths (W3C, section 10): `same_concept_as` says one concept (exactMatch) and may
be chained; `similar_to` says close (closeMatch) and never is. The program's side only: no model decides, and
the level a judge gave decides what is written (:func:`secondbrain.bridges.settle`):

- ``same`` across two domains: no second card. The second domain's pillar page carries a pointer to the canonical
  card (the one that had the concept first); the description stays in that one card.
- ``extends`` across two domains: a narrow card of its own in each, joined by a bridge.
- ``same`` inside one domain: the card is not written.
"""
from __future__ import annotations

import json

import pytest

from secondbrain import bridges, cards as cardfmt, cli, decisions, explain, merge, overlap, pointers, reviews, service
from secondbrain.executors import FakeExecutor
from secondbrain.pipelines import ingest, source_check
from secondbrain.store import read_bytes
from secondbrain.vault import read_snapshot
from tests.helpers import DOMAIN, EXISTING, PILLAR, TOPIC
from tests.ingest_helpers import (CARDS, OTHER_DOMAIN, OTHER_MOC, OTHER_PILLAR, OTHER_TOPIC, SOURCE_NAME,
                                  build_ingest_vault, is_source_check_task, keep_all, with_diagrams)
from tests.test_ingest import settings

pytestmark = pytest.mark.usefixtures('old_review_rules')

ORDER_QUOTE = 'a lantern queue keeps every item in arrival order'
FILLER = ' '.join(f'Filler sentence {i} says nothing about queues.' for i in range(14))
SOURCE = ('# Lantern queues\n\n' + CARDS['lantern-queue']['source_quotes'][0] + '\n\n## Notes\n\n' + FILLER + '\n\n'
          + FILLER + '\n\n## Lit markers\n\nA writer lights a marker every eight items. Markers cost one extra '
          'word of memory each, so a queue of 800 items carries 100 markers. Note again that '
          + ORDER_QUOTE + '.\n')
#: The same point said in the second domain, as its own narrow card.
ARRIVAL = {**CARDS['queue-order'], 'slug': 'arrival-order', 'title': 'Lantern queues keep arrival order',
           'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
           'source_quotes': [ORDER_QUOTE],
           'propositions': CARDS['queue-order']['propositions'] + ['The order holds while markers are lit.'],
           'relations': [{'type': 'part_of', 'target': 'lantern-queue', 'note': 'a property of the queue'}]}


def add_strong_bridge_type(root):
    """Declare the strong bridge type in the vault's catalog, as a vault that wants one does."""
    path = root / '_data' / 'secondbrain' / 'catalog.json'
    catalog = json.loads(path.read_text(encoding='utf-8'))
    catalog['relation_types'].append('same_concept_as')
    catalog['inverse_relations']['same_concept_as'] = 'same_concept_as'
    catalog.setdefault('relation_gloss', {})['same_concept_as'] = 'the same concept, named in another domain'
    path.write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    return root


def produce(task):
    """Chunk 1 writes two cards of the first domain; chunk 2 a card of the second domain on the same point."""
    text = task.packet['chunk']['text']
    cards = []
    if CARDS['lantern-queue']['source_quotes'][0] in text:
        cards += [{**CARDS['lantern-queue'], 'relations': []}, {**CARDS['queue-order'], 'relations': []}]
    if ORDER_QUOTE in text:
        cards += [{**CARDS['lit-marker-cost'], 'topic': TOPIC, 'relations': []}, dict(ARRIVAL)]
    rows = [{'source_quote': c['source_quotes'][0], 'disposition': 'card', 'cards': [c['slug']], 'reason': 'r'}
            for c in cards]
    rows.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                 'reason': 'rest'})
    return {'cards': cards, 'new_topics': [], 'coverage': rows}


def review(task):
    cand = task.packet['candidate']
    return {'cards': [{'slug': c['slug'], 'decision': 'accept', 'overlap': 'distinct', 'reason': 'ok'}
                      for c in cand['cards']],
            'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}


#: The merge check's answer: the second domain's card is the same concept as the first domain's card.
SAME_ACROSS_DOMAINS = {'arrival-order': {'decision': 'same', 'with': 'queue-order',
                                        'reason': 'both say items keep arrival order'}}


def run(tmp_path, check, *, strong=True):
    root = build_ingest_vault(tmp_path / 'vault')
    if strong:
        add_strong_bridge_type(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    seen = []

    def reviewer(task):
        if is_source_check_task(task):
            seen.append(task)
            return check(task.packet)
        return review(task)
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(produce)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    return root, job['job_id'], result, seen


def moc_pages(root, needle):
    """The generated map pages whose text holds ``needle``."""
    from secondbrain import layout as layouts
    found = {}
    for path in sorted((root / layouts.of(root).mocs).rglob('*.md')):
        text = path.read_text(encoding='utf-8')
        if needle in text:
            found[str(path.relative_to(root))] = text
    return found


def test_the_merge_check_judging_same_across_two_domains_writes_one_card_and_a_pointer(tmp_path):
    """The bad sample: the merge check says ``same``, and the card it repeats is of another domain."""
    root, job_id, result, seen = run(tmp_path, lambda packet: keep_all(packet, **SAME_ACROSS_DOMAINS))
    assert result['status'] == 'applied'
    ids = {p['slug']: p['id'] for p in result['produced']}
    # no second card, and no bridge: the concept has one description, in the card that had it first
    assert 'arrival-order' not in ids and 'queue-order' in ids
    assert result['source_check']['merged'] == [] and result['source_check']['bridges'] == []
    [pointer] = result['pointers']
    assert pointer['slug'] == 'arrival-order' and pointer['into'] == ids['queue-order']
    assert (pointer['domain'], pointer['pillar']) == (OTHER_DOMAIN, OTHER_PILLAR)
    # the description did not move or double: the canonical card holds it, verbatim, and nothing was added
    snapshot = read_snapshot(root)
    canonical = snapshot.cards[ids['queue-order']]
    assert canonical.domain == DOMAIN
    assert 'The order holds while markers are lit.' not in canonical.body
    assert not any(p.id == 'arrival-order' for p in snapshot.cards.values())
    # the second domain's pillar page carries the pointer, and only the pointer: no description of its own
    [text] = list(moc_pages(root, 'canonical card stands in').values())
    assert 'the canonical card stands in "Example Attention Map"' in text
    assert OTHER_PILLAR in text
    # the record the readers use (one row, pointing by stable card id, no into_sha)
    [row] = pointers.load(root)
    assert row['kind'] == 'pointer' and row['into'] == ids['queue-order'] and row['domain'] == OTHER_DOMAIN
    assert 'into_sha' not in row
    cross = service.Service(root).status()['cross_domain']
    assert cross['pointers'] == 1 and cross['bridges'] == 0 and cross['candidates'] == 0


def _make_existing_sb_format(root):
    """Give EXISTING a valid sb propositions + review cards body so it can accept Scheme 2 merges."""
    path = next((root / '10_Knowledge').rglob(f'{EXISTING}.md'))
    head = path.read_bytes().decode('utf-8').split('\n---\n', 1)[0] + '\n---\n'
    body = ('## 本质\n已有卡正文，保持逐字不动。\n\n## 命题\n- P1. 已有卡的第一条命题。\n\n'
            '## 相关\n暂无。\n\n## 复习卡\n已有卡问？::已有卡答。\n')
    path.write_bytes((head + body).encode('utf-8'))


def test_cross_domain_extends_merges_into_canonical_and_writes_pointer_and_ledger(tmp_path):
    """Scheme 2: cross-domain ``extends`` merges propositions & flashcards into canonical, writes a pointer
    in the non-home domain, and appends a reversible ``merge_ledger.jsonl`` record (no narrow duplicate card)."""
    root = add_strong_bridge_type(build_ingest_vault(tmp_path / 'vault'))
    _make_existing_sb_format(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    pebble = {**CARDS['queue-order'], 'slug': 'pebble-order', 'title': 'Pebble order in a pebble queue',
              'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
              'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'extends existing'}],
              'source_quotes': [ORDER_QUOTE], 'propositions': ['Pebbles keep arrival order.']}

    def producer(task):
        text = task.packet['chunk']['text']
        if ORDER_QUOTE in text:
            return {'cards': [pebble], 'new_topics': [], 'coverage': [
                {'source_quote': ORDER_QUOTE, 'disposition': 'card', 'cards': [pebble['slug']], 'reason': 'r'},
                {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                 'reason': 'rest'}]}
        return {'cards': [], 'new_topics': [], 'coverage': [
            {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        return {'cards': [{'slug': 'pebble-order', 'decision': 'accept', 'overlap': 'extends',
                           'with': [EXISTING], 'home': DOMAIN, 'home_reason': 'canonical stays in attention',
                           'reason': 'it extends the existing card from another domain'}],
                'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    assert result['status'] == 'applied'
    assert result['produced'] == []
    assert result['bridges'] == []
    [pointer] = result['pointers']
    assert pointer['into'] == EXISTING and (pointer['domain'], pointer['pillar']) == (OTHER_DOMAIN, OTHER_PILLAR)
    cards = read_snapshot(root).cards
    assert EXISTING in cards and cards[EXISTING].domain == DOMAIN
    assert 'Pebbles keep arrival order.' in cardfmt.propositions_of(cards[EXISTING].body)
    [row] = pointers.load(root)
    assert row['kind'] == pointers.POINTER and row['into'] == EXISTING and row['domain'] == OTHER_DOMAIN
    active = merge.active_merges(root)
    assert len(active) == 1 and active[0]['canonical']['id'] == EXISTING


def test_cross_domain_extends_with_home_in_new_domain_atomically_relocates_canonical(tmp_path):
    """Scheme 2 with ``home == new_domain``: canonical card moves to OTHER_DOMAIN, merges content, leaves a
    reverse pointer in DOMAIN, and records one active merge_ledger entry."""
    root = add_strong_bridge_type(build_ingest_vault(tmp_path / 'vault'))
    _make_existing_sb_format(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    pebble = {**CARDS['queue-order'], 'slug': 'pebble-order', 'title': 'Pebble order in a pebble queue',
              'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
              'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'extends existing'}],
              'source_quotes': [ORDER_QUOTE], 'propositions': ['Pebbles keep arrival order.']}

    def producer(task):
        text = task.packet['chunk']['text']
        if ORDER_QUOTE in text:
            return {'cards': [pebble], 'new_topics': [], 'coverage': [
                {'source_quote': ORDER_QUOTE, 'disposition': 'card', 'cards': [pebble['slug']], 'reason': 'r'},
                {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                 'reason': 'rest'}]}
        return {'cards': [], 'new_topics': [], 'coverage': [
            {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        return {'cards': [{'slug': 'pebble-order', 'decision': 'accept', 'overlap': 'extends',
                           'with': [EXISTING], 'home': OTHER_DOMAIN, 'home_reason': 'new domain is true home',
                           'reason': 'new domain owns the concept'}],
                'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    assert result['status'] == 'applied'
    cards = read_snapshot(root).cards
    assert cards[EXISTING].domain == OTHER_DOMAIN
    assert 'Pebbles keep arrival order.' in cardfmt.propositions_of(cards[EXISTING].body)
    [row] = pointers.load(root)
    assert row['kind'] == pointers.POINTER and row['into'] == EXISTING and row['domain'] == DOMAIN
    active = merge.active_merges(root)
    assert len(active) == 1 and active[0]['canonical']['id'] == EXISTING
    assert active[0]['pointer']['domain'] == DOMAIN


def test_a_chain_of_close_bridges_is_never_one_concept_but_a_chain_of_strong_ones_is():
    edges = [('a', 'same_concept_as', 'b'), ('b', 'same_concept_as', 'c')]
    assert bridges.same_concept(edges, 'a', 'c') is True
    close = [('a', 'same_concept_as', 'b'), ('b', 'similar_to', 'c')]
    assert bridges.same_concept(close, 'a', 'c') is False
    assert bridges.same_concept([('a', 'similar_to', 'b'), ('b', 'similar_to', 'c')], 'a', 'c') is False
    assert bridges.same_concept([('a', 'similar_to', 'b'), ('b', 'same_concept_as', 'c')], 'a', 'c') is False


def second_domain_card(relations=None):
    """A card of the second domain on the same point, with the relation its producer guessed (``similar_to``)."""
    return {**CARDS['queue-order'], 'slug': 'tide-order', 'title': 'Tide order in lantern queues',
            'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
            'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'the same point'}]
            if relations is None else list(relations),
            'propositions': ['A lantern queue keeps every item in arrival order.'],
            'flashcards': [{'q': 'Which order is kept?', 'a': 'Arrival order.'},
                           {'q': 'Does a lantern queue reorder items?', 'a': 'No.'}],
            'source_quotes': [ORDER_QUOTE]}


def one_chunk(tmp_path, level, *, relations=None, strong=True):
    """One chunk writes the second domain's card; the chunk reviewer judges it ``level`` against the existing card."""
    root = build_ingest_vault(tmp_path / 'vault')
    if strong:
        add_strong_bridge_type(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    card = second_domain_card(relations)

    def producer(task):
        text = task.packet['chunk']['text']
        cards = [card] if ORDER_QUOTE in text else []
        rows = [{'source_quote': c['source_quotes'][0], 'disposition': 'card', 'cards': [c['slug']], 'reason': 'r'}
                for c in cards]
        rows.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                     'reason': 'rest'})
        return {'cards': cards, 'new_topics': [], 'coverage': rows}

    def reviewer(task):
        if is_source_check_task(task):  # one chunk only: it never runs, but keeps the answer shape
            return keep_all(task.packet)
        return {'cards': [{'slug': 'tide-order', 'decision': 'accept', 'overlap': level, 'with': [EXISTING],
                           'reason': 'the same point said in the second domain'}],
                'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    return root, result


def test_the_chunk_reviewer_judging_same_across_two_domains_writes_a_pointer_and_no_second_card(tmp_path):
    """The same concept seen one level up: the chunk reviewer says ``same`` against a card of another domain.

    Before the one rule, :func:`secondbrain.overlap.route` turned every ``same`` into a drop whatever the domains,
    so the second domain lost the concept; a version after that wrote a second card and a bridge, which left two
    descriptions to keep in step. Now the second domain's pillar page points at the one card that holds it.
    """
    root, result = one_chunk(tmp_path, 'same')
    assert result['status'] == 'applied'
    assert result['produced'] == [] and result['bridges'] == []
    [pointer] = result['pointers']
    assert pointer['into'] == EXISTING and (pointer['domain'], pointer['pillar']) == (OTHER_DOMAIN, OTHER_PILLAR)
    snapshot = read_snapshot(root)
    assert EXISTING in snapshot.cards and snapshot.cards[EXISTING].domain == DOMAIN
    assert not any(c.domain == OTHER_DOMAIN and c.title.startswith('Tide') for c in snapshot.cards.values())
    [text] = list(moc_pages(root, 'canonical card stands in').values())
    assert OTHER_PILLAR in text and 'the canonical card stands in "Example Attention Map"' in text
    cross = service.Service(root).status()['cross_domain']
    assert cross['pointers'] == 1 and cross['bridges'] == 0


def test_the_same_inside_one_domain_is_still_dropped(tmp_path):
    """The control: one domain keeps the rule it had, and writes no pointer either."""
    root = build_ingest_vault(tmp_path / 'vault')
    add_strong_bridge_type(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    same_domain = {**second_domain_card(), 'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC}

    def producer(task):
        text = task.packet['chunk']['text']
        cards = [same_domain] if ORDER_QUOTE in text else []
        rows = [{'source_quote': c['source_quotes'][0], 'disposition': 'card', 'cards': [c['slug']], 'reason': 'r'}
                for c in cards]
        rows.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                     'reason': 'rest'})
        return {'cards': cards, 'new_topics': [], 'coverage': rows}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        return {'cards': [{'slug': 'tide-order', 'decision': 'accept', 'overlap': 'same', 'with': [EXISTING],
                           'reason': 'it says what the existing card says'}],
                'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    assert result['status'] == 'applied'
    assert result['produced'] == [] and result['pointers'] == []
    [dup] = result['duplicates']
    assert dup['slug'] == 'tide-order' and dup['by'] == 'reviewer' and 'how' not in dup
    assert pointers.load(root) == []


def test_route_keeps_a_same_in_one_domain_a_drop_and_a_same_across_two_domains_a_pointer():
    """The control for the level the chunk reviewer gives: only two domains change ``same`` into a pointer."""
    entries: list = []
    decisions.record(entries, 'overlap.existing', 'card-a', {'overlap': 'same', 'with': ['card-b'], 'reason': 'r'},
                     role='reviewer', slot='c01')
    assert overlap.route(entries, 'card-a')['outcome'] == 'drop'
    assert overlap.route(entries, 'card-a', {'card-a': DOMAIN, 'card-b': DOMAIN}.get)['outcome'] == 'drop'
    pointed = overlap.route(entries, 'card-a', {'card-a': DOMAIN, 'card-b': OTHER_DOMAIN}.get)
    assert pointed['outcome'] == 'drop' and pointed['how'] == 'point' and pointed['with'] == ['card-b']
    assert overlap.outcome(entries, 'card-a', checked=False)['outcome'] == 'drop'
    assert overlap.outcome(entries, 'card-a', checked=False,
                           domain_of={'card-a': DOMAIN, 'card-b': OTHER_DOMAIN}.get)['outcome'] == 'drop'


def test_the_source_levels_read_a_same_across_two_domains_as_nothing_written():
    """The merge check's level, read the way the write reads it: ``merge`` for one domain, nothing for two."""
    entries: list = []
    decisions.step(entries, 'classification', 'card-a', 'propose', role='producer', slot='c01',
                   data={'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC})
    decisions.record(entries, 'overlap.existing', 'card-a', {'overlap': 'distinct', 'with': [], 'reason': 'r'},
                     role='reviewer', slot='c01')
    decisions.record(entries, 'overlap.source', 'card-a', {'overlap': 'same', 'with': ['card-b'], 'reason': 'r'},
                     role='merge_check', slot='xc01')
    same = {'card-a': DOMAIN, 'card-b': DOMAIN}.get
    other = {'card-a': DOMAIN, 'card-b': OTHER_DOMAIN}.get
    assert overlap.outcome(entries, 'card-a', checked=True, domain_of=same)['outcome'] == 'merge'
    assert overlap.outcome(entries, 'card-a', checked=True, domain_of=other)['outcome'] == 'drop'


def test_the_apply_step_reads_the_source_outcomes_with_the_same_domains_as_the_write(tmp_path):
    entries: list = []
    decisions.step(entries, 'classification', 'card-a', 'propose', role='producer', slot='c01',
                   data={'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC})
    decisions.record(entries, 'overlap.existing', 'card-a', {'overlap': 'distinct', 'with': [], 'reason': 'r'},
                     role='reviewer', slot='c01')
    decisions.record(entries, 'overlap.source', 'card-a', {'overlap': 'same', 'with': ['card-b'], 'reason': 'r'},
                     role='merge_check', slot='xc01')
    cards = {'card-a': {'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC}}
    fates = {'card-a': {'how': 'written', 'target': 'card-b'}}
    with_domains = ingest._fate_outcomes(entries, [{'accepted': cards, 'repeats': {}}], fates, True,
                                         {'card-a': DOMAIN, 'card-b': OTHER_DOMAIN})
    assert with_domains == {'card-a': 'drop'}
    assert overlap.outcome(entries, 'card-a', checked=True)['outcome'] == 'merge'


def test_explain_says_in_which_domain_an_explicit_cross_domain_relation_stands(tmp_path):
    """Distinct cards in two domains linked by an explicit ``same_concept_as`` relation show cross-domain info."""
    root, result = one_chunk(tmp_path, 'distinct', relations=[
        {'type': 'same_concept_as', 'target': EXISTING, 'note': 'the same point said in the second domain'}])
    assert result['status'] == 'applied'
    [produced] = result['produced']
    snapshot = read_snapshot(root)
    nodes = explain.build(snapshot, {'kind': 'card', 'ids': [produced['id']]})
    bridged = [n for n in nodes if n['kind'] == 'card' and n.get('bridges')]
    assert bridged and bridged[0]['card_id'] == produced['id']
    [bridge] = bridged[0]['bridges']
    assert bridge['target'] == EXISTING and bridge['strength'] == 'close'
    assert bridge['domain_title'] == 'Example Attention Map'
    page = explain.assemble({'language': 'en', 'anchor': {'kind': 'card', 'ids': [produced['id']]},
                             'nodes': nodes},
                            {'nodes': [{'id': n['id'], 'explain': 'It says what this card holds.',
                                        **({'recap': 'Back up: the two fit.'} if n['children'] else {})}
                                      for n in nodes]},
                            {}, snapshot)
    words = explain.to_markdown(page)
    assert 'this concept is also used in "Example Attention Map"' in words
    assert 'what it says there: ' in words
    assert 'this concept is also used in' in explain.to_html(page)


def test_explain_says_that_the_other_domain_points_here(tmp_path):
    """The canonical card is explained and another domain only points at it: the sentence says so."""
    root, result = one_chunk(tmp_path, 'same')
    assert result['status'] == 'applied'
    snapshot = read_snapshot(root)
    nodes = explain.build(snapshot, {'kind': 'card', 'ids': [EXISTING]})
    [node] = [n for n in nodes if n['kind'] == 'card' and n.get('anchor')]
    assert node['pointers'] == ['Example Pebble Map']
    page = explain.assemble({'language': 'en', 'anchor': {'kind': 'card', 'ids': [EXISTING]}, 'nodes': nodes},
                            {'nodes': [{'id': n['id'], 'explain': 'It says what this card holds.',
                                        **({'recap': 'Back up: the two fit.'} if n['children'] else {})}
                                      for n in nodes]}, {}, snapshot)
    assert 'this concept is also used in "Example Pebble Map", which points here' in explain.to_markdown(page)


def test_status_reads_the_cross_domain_line(tmp_path):
    root, job_id, result, seen = run(tmp_path, lambda packet: keep_all(packet, **SAME_ACROSS_DOMAINS))
    assert result['status'] == 'applied'
    status = service.Service(root).status()
    assert status['cross_domain']['bridges'] == 0
    assert status['cross_domain']['pointers'] == 1
    assert status['cross_domain']['by_domain_pair'] == {}
    assert status['cross_domain']['candidates'] == 0


# --- one description: the pillar page is built again, and a bridge leaves its narrow card to be looked at -------

def test_a_pillar_page_with_a_pointer_is_built_again_when_the_canonical_card_changes(tmp_path):
    """The pointer line is read from the canonical card: changing that card must reach the other domain's page."""
    root, result = one_chunk(tmp_path, 'same')
    assert result['status'] == 'applied'
    [(page_path, page)] = moc_pages(root, 'canonical card stands in').items()
    assert '已有卡正文' in page  # what the canonical card says, read from that one card
    existing = read_snapshot(root).cards[EXISTING]
    raw = (root / existing.path).read_text(encoding='utf-8')
    (root / existing.path).write_text(raw.replace('已有卡正文', '已有卡正文写了新的一句', 1), encoding='utf-8')
    before = read_bytes(root, page_path)
    # only the canonical card's domain is named: the map that holds the pointer has to come with it
    state = service.refresh(root, job_id='moc-test', domains=[DOMAIN], apply=True)
    assert state['status'] == 'applied'
    after = read_bytes(root, page_path).decode('utf-8')
    assert after != before
    assert '已有卡正文写了新的一句' in after and '已有卡正文，保持' not in after
    # pointers track by stable card id only (no into_sha)
    [row] = pointers.load(root)
    assert row['into'] == EXISTING and 'into_sha' not in row


def test_retired_bridge_rows_are_ignored_and_not_queued_as_reread(tmp_path):
    """Retired BRIDGE rows and waiting()/reread queue entries are no longer produced."""
    root, result = one_chunk(tmp_path, 'same')
    assert result['status'] == 'applied'
    now = reviews.now_local()
    assert 'reread_count' not in reviews.queue(root, now)
    existing = read_snapshot(root).cards[EXISTING]
    raw = (root / existing.path).read_text(encoding='utf-8')
    (root / existing.path).write_text(raw.replace('已有卡正文', '已有卡正文改了', 1), encoding='utf-8')
    after = reviews.queue(root, now)
    assert 'reread_count' not in after
    assert 'waiting' not in service.Service(root).status()['cross_domain']


def test_settle_gives_one_answer_for_every_level_and_both_domains():
    strong = lambda domain: ('similar_to', 'same_concept_as')  # noqa: E731
    assert bridges.settle('existing', 'distinct', 'other', DOMAIN, OTHER_DOMAIN, strong)['how'] == 'distinct'
    same_dom = bridges.settle('existing', 'same', 'other', DOMAIN, DOMAIN, strong)
    assert same_dom['how'] == 'drop' and same_dom['type'] is None and same_dom['home'] == DOMAIN
    assert bridges.settle('existing', 'extends', 'other', DOMAIN, DOMAIN, strong)['how'] == 'merge'
    assert bridges.settle('source', 'same', 'other', DOMAIN, DOMAIN, strong)['how'] == 'merge'
    # one concept across two domains: no second description, a pointer
    for side, level in (('existing', 'same'), ('source', 'same')):
        point = bridges.settle(side, level, 'other', DOMAIN, OTHER_DOMAIN, strong)
        assert point['how'] == 'point' and point['type'] is None and 'pointer' in point['reason']
        assert point['home'] == OTHER_DOMAIN
    # Scheme 2: cross-domain extends merges into one canonical card + pointer in the non-home domain
    mp = bridges.settle('existing', 'extends', 'other', DOMAIN, OTHER_DOMAIN, strong)
    assert mp['how'] == 'merge_pointer' and mp['type'] is None and mp['home'] == OTHER_DOMAIN
    mp_moved = bridges.settle('existing', 'extends', 'other', DOMAIN, OTHER_DOMAIN, strong, home=DOMAIN)
    assert mp_moved['how'] == 'merge_pointer' and mp_moved['home'] == DOMAIN
    assert bridges.settle('source', 'extends', 'other', DOMAIN, OTHER_DOMAIN, strong)['how'] == 'merge_pointer'
    # no domain known: the level's own outcome holds
    assert bridges.settle('existing', 'same', 'other', None, OTHER_DOMAIN, strong)['how'] == 'drop'
    assert bridges.settle('existing', 'same', None, DOMAIN, OTHER_DOMAIN, strong)['how'] == 'drop'


def test_a_bridge_type_whose_back_link_the_other_domain_forbids_is_not_chosen():
    """``choose`` asks what :func:`secondbrain.pipelines.ingest._closed_relation` asks: both ends must be open."""
    pair = {'same_concept_as': 'similar_to', 'similar_to': 'same_concept_as'}
    assert bridges.choose(('same_concept_as',), ('same_concept_as',)) == 'same_concept_as'
    assert bridges.choose(('same_concept_as',), ('same_concept_as',), pair) is None
    assert bridges.choose(('similar_to', 'same_concept_as'), ('similar_to', 'same_concept_as'), pair) == \
        'same_concept_as'  # strong first, and its back link is open to both
    # a weak type whose back link is the strong one, open to neither domain: no bridge this catalog allows
    assert bridges.choose(('similar_to',), ('similar_to',), pair) is None


def covered_by_the_existing_card(tmp_path, placement):
    """The producer writes no card: it finds the second domain's passage held already by the existing card."""
    root = build_ingest_vault(tmp_path / 'vault')
    add_strong_bridge_type(root)
    settings(chunk_chars=1000)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')

    def producer(task):
        text = task.packet['chunk']['text']
        rows = ([{'source_quote': ORDER_QUOTE, 'disposition': 'same', 'with': [EXISTING],
                  'reason': 'the existing card says it, in its own setting'}] if ORDER_QUOTE in text else [])
        rows.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope',
                     'reason': 'rest'})
        return {'cards': [], 'new_topics': [], 'coverage': rows}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        return {'cards': [], 'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}
    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME, placement=placement)
    result = ingest.advance(root, job['job_id'], producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                            reviewer=FakeExecutor('claude-test', responder=reviewer))
    return root, result


def test_a_passage_the_producer_finds_held_by_a_card_of_another_domain_gets_a_pointer(tmp_path):
    """The probe S3 case: no card is written, so no judge's level reaches the one rule; the owner's placement names
    the pillar, and the pillar page points at the card that holds the description."""
    root, result = covered_by_the_existing_card(tmp_path, {'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR})
    assert result['status'] == 'applied' and result['produced'] == []
    [pointer] = result['pointers']
    assert (pointer['into'], pointer['domain'], pointer['pillar'], pointer['by']) == (
        EXISTING, OTHER_DOMAIN, OTHER_PILLAR, 'producer')
    [row] = pointers.load(root)
    assert row['kind'] == pointers.POINTER and row['into'] == EXISTING
    assert list(moc_pages(root, 'canonical card stands in'))
    assert service.Service(root).status()['cross_domain']['pointers'] == 1


@pytest.mark.parametrize('placement', [None, {'domain': DOMAIN, 'pillar': PILLAR}, {'domain': OTHER_DOMAIN}])
def test_a_covered_passage_gets_no_pointer_without_a_pillar_of_another_domain(tmp_path, placement):
    """Controls: no placement (no pillar to point from), the card's own domain (a repeat, as before), or a
    placement without a pillar."""
    root, result = covered_by_the_existing_card(tmp_path, placement)
    assert result['status'] == 'applied' and result['pointers'] == []
    assert pointers.load(root) == []
