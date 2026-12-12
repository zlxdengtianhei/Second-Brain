"""Three levels (domain, pillar, card): a pillar without topics files its cards directly; `sb flatten` moves a map
there and keeps its topics as the pillars' sections; the map shows how its pillars connect; a pillar page without
sections is looked at again past 25 items."""
import json
import shutil
from pathlib import Path

import pytest
import yaml

from secondbrain import cli, levels, topics
from secondbrain.vault import DELETE, parse_note, patch_frontmatter, read_snapshot

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'vault'


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    return shutil.copytree(EXAMPLE, tmp_path / 'v')


def run(capsys, root, *argv):
    code = cli.main(['--vault', str(root), *argv])
    out, err = capsys.readouterr()
    assert code == 0, err
    return json.loads(out)


def frontmatter(path: Path) -> dict:
    return parse_note(path.read_bytes())[0]


def test_the_rule_reads_an_implicit_topic_and_never_stores_it():
    assert levels.pillar_topics({'name': 'P'}) == ['P']
    assert levels.is_flat({'name': 'P'}) and levels.is_flat({'name': 'P', 'topics': ['P']})
    assert not levels.is_flat({'name': 'P', 'topics': ['P', 'Q']})
    tax = {'title': 'M', 'pillars': [{'name': 'P', 'order': 1, 'why': 'w'}, {'name': 'Q', 'topics': ['a']}]}
    normal = levels.normalise_taxonomy(tax)
    assert normal['pillars'][0]['topics'] == ['P'] and 'topics' not in tax['pillars'][0]
    assert levels.stored_taxonomy(normal) == tax
    assert levels.stored_topic('P', 'P') is None and levels.stored_topic('P', 'a') == 'a'
    pillars = {p['name']: p for p in normal['pillars']}
    assert levels.card_topic({'pillar': 'P'}, pillars) == 'P'
    assert levels.card_topic({'pillar': 'Q'}, pillars) is None  # a pillar with topics of its own: still missing


def test_patch_frontmatter_deletes_a_key_and_keeps_every_other_byte():
    raw = b'---\nid: a\npillar: P\ntopic: T\ntags:\n- x\n---\nbody\n'
    out = patch_frontmatter(raw, {'topic': DELETE})
    assert out == b'---\nid: a\npillar: P\ntags:\n- x\n---\nbody\n'
    assert patch_frontmatter(out, {'topic': DELETE}) == out  # absent: nothing happens


def test_flatten_plans_then_writes_three_levels_and_rolls_back(vault, capsys):
    tax_rel = '20_MOCs/_pillars/How We Learn.yaml'
    run(capsys, vault, 'refresh', '--apply')  # the example's pages as this version writes them
    before = {p: p.read_bytes() for p in vault.rglob('*') if p.is_file()}
    planned = run(capsys, vault, 'flatten', '--domain', 'learning')
    assert planned['status'] == 'planned' and planned['cards_changed'] > 0
    assert {p: p.read_bytes() for p in vault.rglob('*') if p.is_file()} == before  # a plan writes nothing

    applied = run(capsys, vault, 'flatten', '--domain', 'learning', '--apply')
    assert applied['status'] == 'applied'
    tax = yaml.safe_load((vault / tax_rel).read_text(encoding='utf-8'))
    assert all('topics' not in p for p in tax['pillars'])
    old_tax = yaml.safe_load(before[vault / tax_rel].decode('utf-8'))
    for old_p, new_p in zip(old_tax['pillars'], tax['pillars']):  # each topic is now a section, by card id
        assert [s['name'] for s in new_p['sections']] == list(dict.fromkeys(old_p['topics']))
    learning = [p for p in (vault / '10_Knowledge' / 'learning').glob('*.md')]
    assert learning and all('topic' not in frontmatter(p) for p in learning)
    for p in learning:  # only the topic line went: the body and every other field stay
        old_fm, old_body = parse_note(before[p])
        new_fm, new_body = parse_note(p.read_bytes())
        assert new_body == old_body and {k: v for k, v in old_fm.items() if k != 'topic'} == new_fm
        assert applied['topics_before'][new_fm['id']] == old_fm['topic']
        pillar = next(x for x in tax['pillars'] if x['name'] == new_fm['pillar'])
        assert [s['name'] for s in pillar['sections'] if new_fm['id'] in s['cards']] == [old_fm['topic']]
    other = vault / '10_Knowledge' / 'statistics'
    assert all(p.read_bytes() == before[p] for p in other.glob('*.md'))  # another map is not touched
    registry = json.loads((vault / '_data' / 'notes_registry.json').read_text(encoding='utf-8'))
    ids = {frontmatter(p)['id'] for p in learning}
    assert all('topic' not in n for n in registry['notes'] if n['id'] in ids)

    status = run(capsys, vault, 'status')
    assert status['issues'] == [] and status['missing_classification'] == 0
    assert run(capsys, vault, 'refresh')['changed_files'] == 0  # the maps it wrote are the maps of the new taxonomy
    snapshot = read_snapshot(vault)
    assert all(c.fm['topic'] == c.fm['pillar'] for c in snapshot.cards.values() if c.domain == 'learning')
    page = (vault / '20_MOCs' / 'How We Learn' / '02Studystrategies--01.md').read_text(encoding='utf-8')
    assert '\n## Spacing' in page and '[[10_Knowledge/learning/' in page  # the topic heading is now a section

    run(capsys, vault, 'recover', applied['job_id'], '--rollback')
    assert {p: p.read_bytes() for p in vault.rglob('*') if p.is_file() and p in before} == before


def test_flatten_removes_a_pillar_page_the_new_map_no_longer_has(vault, capsys):
    folder = vault / '20_MOCs' / 'How We Learn'
    stale = folder / '01Memory--02.md'
    stale.write_bytes((folder / '01Memory--01.md').read_bytes())  # as a long topic's second page would be
    custom = folder / 'notes.md'
    custom.write_text('# my own page\n', encoding='utf-8')
    applied = run(capsys, vault, 'flatten', '--domain', 'learning', '--apply')
    assert applied['pages_removed'] == ['20_MOCs/How We Learn/01Memory--02.md']
    assert not stale.exists() and custom.exists()  # a page the program did not write stays


def test_the_root_page_shows_how_pillars_connect_across_maps(vault, capsys):
    run(capsys, vault, 'refresh', '--apply')
    root = (vault / '20_MOCs' / 'Computing Foundations.md').read_text(encoding='utf-8')
    section = root.split('## How the pillars connect', 1)[1].split('\n## ', 1)[0]
    assert 'Reasoning with Data·Probability' in section  # a pillar of another map
    assert '→' in section and '↔' in section
    page = (vault / '20_MOCs' / 'Computing Foundations' / '02Datastructures--01.md').read_text(encoding='utf-8')
    assert 'Connected pillars: ' in page


def test_a_flat_pillar_page_without_sections_is_looked_at_again_past_25_items(vault):
    from secondbrain import pagelines
    snapshot = read_snapshot(vault)
    pillar = next(iter(snapshot.taxonomies['How We Learn']['pillars']))['name']
    cards = [c for c in snapshot.cards.values() if c.domain == 'learning']
    flat_tax = levels.normalise_taxonomy({**snapshot.taxonomies['How We Learn'], 'pillars': [
        {k: v for k, v in p.items() if k != 'topics'} for p in snapshot.taxonomies['How We Learn']['pillars']]})

    def with_cards(n):
        from dataclasses import replace
        many = {}
        for i in range(n):
            base = cards[i % len(cards)]
            fm = {**base.fm, 'id': f'kc_x{i}', 'pillar': pillar, 'topic': pillar, 'relations': []}
            many[f'kc_x{i}'] = replace(base, id=f'kc_x{i}', fm=fm)
        return replace(snapshot, cards=many, taxonomies={**snapshot.taxonomies, 'How We Learn': flat_tax})
    assert pagelines.hints(with_cards(pagelines.UNGROUPED_ITEMS))['over_line'] == []
    big = pagelines.hints(with_cards(pagelines.UNGROUPED_ITEMS + 1))['over_line']
    assert [(h['pillar'], h['kind'], h['items'], [x['line'] for x in h['lines']]) for h in big] == [
        (pillar, 'pillar', pagelines.UNGROUPED_ITEMS + 1, ['ungrouped_items'])]
    proposal = topics.split_proposal(with_cards(30), 'learning', pillar)
    assert 'groups' in proposal or 'unavailable' in proposal


def test_ingest_refuses_a_new_topic_under_a_pillar_without_topics(tmp_path):
    import copy as copy_module
    from secondbrain.pipelines import ingest
    from tests import test_owner_items as t
    root = t.build_ingest_vault(tmp_path / 'vault')
    candidate = copy_module.deepcopy(t.first_candidate())
    pillar = candidate['new_topics'][0]['pillar']
    for path in (root / '20_MOCs' / '_pillars').glob('*.yaml'):
        tax = yaml.safe_load(path.read_text(encoding='utf-8'))
        for p in tax['pillars']:
            if p['name'] == pillar:
                p.pop('topics', None)
        path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')
    with pytest.raises(ingest.IngestError, match='files its cards directly'):
        t.check(root, candidate)


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_the_map_pages_reach_every_label_of_how_pillars_connect(vault, capsys, language, monkeypatch):
    from dataclasses import replace as dc_replace
    from secondbrain import config, labels, moc
    config.activate(dc_replace(config.Settings(), card_language=language))
    snapshot = read_snapshot(vault)
    graph = moc.PillarGraph(snapshot)
    monkeypatch.setattr(moc, 'MAX_PILLAR_LINKS', 1)  # so the "more pairs" line shows too
    text = '\n'.join(v.decode('utf-8') for v in moc.build_mocs(snapshot).files.values())
    for key, value in labels.moc_graph(language).items():
        for part in [p for p in __import__('re').split(r'%[sd]', value) if p.strip()]:
            assert part in text, (key, part)
    assert graph.counts


def test_after_flatten_ingest_writes_a_new_card_without_a_topic_and_the_map_reaches_it(tmp_path, monkeypatch, capsys):
    """D-10 (3): after `sb flatten` (pillars without topics; their old topics are sections), a card ingested into a
    pillar stores its domain and pillar and no `topic:`, and its pillar page lists it (in the unsectioned part)."""
    import copy as copy_module
    from secondbrain.pipelines import ingest
    from tests import ingest_helpers as h
    from tests.test_ingest import executors
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    root = h.build_ingest_vault(tmp_path / 'vault')
    run(capsys, root, 'refresh', '--apply')
    run(capsys, root, 'flatten', '--domain', h.DOMAIN, '--apply')
    pillars = {p['name']: p for p in read_snapshot(root).taxonomies[h.CATALOG['domains'][h.DOMAIN]['moc']]['pillars']}
    assert levels.is_flat(pillars[h.PILLAR])
    card = {**copy_module.deepcopy(h.CARDS['lantern-queue']), 'topic': h.PILLAR}
    candidate = {'cards': [card], 'new_topics': [], 'coverage': h.coverage(['lantern-queue'])}
    review = {'cards': [{'slug': 'lantern-queue', 'decision': 'accept', 'reason': 'faithful and atomic',
                         'overlap': 'distinct'}],
              'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'every paragraph is handled'}}
    producer, reviewer, _seen = executors([candidate], [review])
    prepared = ingest.prepare(root, root / '00_Inbox' / h.SOURCE_NAME)
    result = ingest.advance(root, prepared['job_id'], producer=producer, reviewer=reviewer)
    assert result['status'] == 'applied', result
    [made] = result['produced']
    fm = frontmatter(root / made['path'])
    assert fm['pillar'] == h.PILLAR and 'topic' not in fm
    pages = [p.read_text(encoding='utf-8') for p in (root / '20_MOCs').rglob('*.md')]
    assert any(made['path'] in t and ('# %s · %s' % (h.CATALOG['domains'][h.DOMAIN]['moc'], h.PILLAR)) in t
               for t in pages)
