"""`sb guide`: the texts on the map pages and HOME a model writes, their fingerprints and when they are out of date,
the program's check, the review, what the pages show, the organisation page and `sb status`.

The writer and the reviewer are fakes (no model). Most tests run on a copy of the Chinese example vault (three maps,
one domain each); the split tests use the small vault of ``tests/test_regroup_split.py``."""
from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from secondbrain import cli, config, guide, labels, moc, projections, regroup
from secondbrain.executors.fake import FakeExecutor
from secondbrain.schemas import AnswerError
from secondbrain.vault import read_snapshot
from tests import moc_fixture
from tests.test_regroup_split import _sorter_for, build_vault as split_vault, lines, split  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'vault-zh'
LEARN, STATS, COMP = '我们如何学习', '用数据推理', '计算基础'


@pytest.fixture
def vault(tmp_path):
    return shutil.copytree(EXAMPLE, tmp_path / 'v')


def writer(calls=None, *, name_none=False, card_id_in_summary=False):
    """A writer that answers every item it is asked for; ``calls`` collects ``(target, map, pillar, write)``."""
    def answer(task):
        p = task.packet.get('input', task.packet)
        if calls is not None:
            calls.append((p['target'], p.get('map'), (p.get('pillar') or {}).get('name'), tuple(p['write'])))
        zh = p['language'] == 'zh'
        out = {}
        if p['target'] == 'pillar':
            sibs = [s['name'] for s in p['siblings']]
            if 'scope' in p['write']:
                out['not'] = '兄弟支柱里讲的那些内容' if zh else 'what the sibling pillars hold'
                to = [] if name_none else sibs[:1]
                out['not_to'] = to + [m for m in p.get('must_name') or [] if m not in to]
            if 'summary' in p['write']:
                out['summary'] = ('本支柱先讲基础概念，再讲它们怎样组合，最后讲常见的用法与局限。' if zh else
                                  'The pillar starts from the basic ideas, then how they combine, then uses and limits.')
                if card_id_in_summary and p['cards']:
                    out['summary'] += p['cards'][0]['id']
                out['order'] = list(p['order_ids'])
            if 'levels' in p['write']:
                out['levels'] = [{'id': c, 'level': 1 + i % 5} for i, c in enumerate(p['level_ids'])]
        elif p['target'] == 'map':
            out['org'] = ('这一域按问题分支柱：先读讲基础的支柱，再读建立在它上面的支柱；拿不准时先看每个支柱那一行。' if zh else
                          'This map divides its pillars by question: the basics first, then what builds on them; '
                          'when unsure, read the line of each pillar first.')
        else:
            out['scopes'] = [{'map': t, 'scope': f'讲{t}里的基本问题，区别于相近的领域。' if zh else
                              f'What {t} covers, unlike the maps near it.'} for t in p['write']]
        return out
    return FakeExecutor('deepseek-chat', responder=answer)


def reviewer(revise=(), always=False):
    """A reviewer that accepts every item but those in ``revise`` (the first time; every time with ``always``)."""
    seen = {'n': 0}

    def answer(task):
        seen['n'] += 1
        items = guide.items_of(task.packet['input'])
        bad = set(revise) if (always or seen['n'] == 1) else set()
        return {'items': [{'id': i, 'decision': 'revise' if i in bad else 'accept',
                           'reason': '说法没有依据' if i in bad else '与材料一致'} for i in items]}
    return FakeExecutor('glm-4', responder=answer)


def run_guide(root, **kw):
    return guide.run(root, producer=kw.pop('producer', None) or writer(), reviewer=kw.pop('reviewer', None) or reviewer(),
                     apply_changes=True, **kw)


def page(root, rel):
    return (root / rel).read_text(encoding='utf-8')


def set_why(root, title, pillar, why):
    path = root / '20_MOCs/_pillars' / f'{title}.yaml'
    import yaml
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    for p in tax['pillars']:
        if p['name'] == pillar:
            p['why'] = why
    path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')


# ---------------------------------------------------------------------------
# fingerprints and what is out of date
# ---------------------------------------------------------------------------
def _shape(members, sections=None, siblings=(('乙', '讲乙。'),)):
    sections = sections if sections is not None else [{'name': '一节', 'why': '', 'cards': list(members)}]
    pillars = [{'name': '甲', 'why': '讲甲。', 'group': None, 'sections': sections, 'members': list(members)}]
    pillars += [{'name': n, 'why': w, 'group': None, 'sections': [], 'members': ['x']} for n, w in siblings]
    return {'map': '图', 'domains': ['d'], 'questions': ['?'], 'groups': [], 'pillars': pillars}


def _entry(shape):
    loose, full, members = guide.pillar_basis(shape, shape['pillars'][0])
    return {'not': '乙的内容', 'not_to': ['乙'], 'summary': '总述。' * 8, 'order': list(members), 'basis': full,
            'basis_loose': loose, 'members': members}


def test_basis_changes_when_a_sibling_is_renamed():
    base = _shape([f'c{i}' for i in range(20)])
    loose, full, _ = guide.pillar_basis(base, base['pillars'][0])
    renamed = _shape([f'c{i}' for i in range(20)], siblings=(('丙', '讲乙。'),))
    rewhy = _shape([f'c{i}' for i in range(20)], siblings=(('乙', '讲别的。'),))
    for other in (renamed, rewhy):
        assert guide.pillar_basis(other, other['pillars'][0])[0] != loose
    doc = {'pillars': {'甲': _entry(base)}}
    assert guide.map_view(doc, base, {}, 'zh')['pillars']['甲']['not_to'] == ['乙']
    assert '甲' not in guide.map_view(doc, rewhy, {}, 'zh')['pillars']  # out of date: not on the page


def test_a_few_new_cards_do_not_make_a_pillar_stale():
    base = _shape([f'c{i}' for i in range(20)])
    doc = {'pillars': {'甲': _entry(base)}}
    few = _shape([f'c{i}' for i in range(22)])            # Jaccard 20/22 = 0.91
    many = _shape([f'c{i}' for i in range(26)])           # 20/26 = 0.77
    moved = _shape([f'c{i}' for i in range(20)], sections=[{'name': '一节', 'why': '', 'cards': ['c0']},
                                                           {'name': '二节', 'why': '', 'cards': ['c1']}])
    assert '甲' in guide.map_view(doc, few, {}, 'zh')['pillars']
    assert '甲' not in guide.map_view(doc, many, {}, 'zh')['pillars']
    assert '甲' not in guide.map_view(doc, moved, {}, 'zh')['pillars']  # a section more: the summary no longer fits
    assert guide.jaccard(range(20), range(22)) >= guide.JACCARD > guide.jaccard(range(20), range(26))


def test_without_guide_files_everything_is_listed_and_the_pages_are_as_before(vault):
    snapshot = read_snapshot(vault)
    rows = guide.scan(snapshot)
    pillars = [r for r in rows if r['target'] == 'pillar']
    assert {r['map'] for r in pillars} == {LEARN, STATS, COMP}
    assert all(r['reasons']['scope'] == 'missing' for r in pillars)
    assert [r['map'] for r in rows if r['target'] == 'map'] == [LEARN, STATS, COMP]
    assert [r['write'] for r in rows if r['target'] == 'home'] == [[LEARN, STATS, COMP]]
    empty = [p['name'] for s in guide.shapes(snapshot) for p in s['pillars'] if not p['members']]
    assert empty and not any(r.get('pillar') in empty for r in pillars)  # an empty pillar has nothing to guide to
    assert guide.view(snapshot)['home'] == {} and not any(v['pillars'] for v in guide.view(snapshot)['maps'].values())
    root_page = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert '· 讲：' not in root_page and '**不讲：**' not in root_page


# ---------------------------------------------------------------------------
# a run, and only what is out of date written again
# ---------------------------------------------------------------------------
def test_a_run_writes_every_text_and_the_pages_show_them(vault, capsys):
    calls = []
    pillars = sum(1 for s in guide.shapes(read_snapshot(vault)) for p in s['pillars'] if p['members'])
    done = run_guide(vault, producer=writer(calls))
    assert done['status'] == 'applied' and done['stale'] == 0 and done['unresolved'] == 0
    assert [c[0] for c in calls] == ['pillar'] * pillars + ['map'] * 3 + ['home']
    root_page = page(vault, f'20_MOCs/{COMP}.md')
    # the sibling by its number on the page, not its name (every line of the page carries it)
    assert '- [[20_MOCs/计算基础/01算法--01.md|01·算法]]（9 卡）· 讲：一种方法的代价怎样随输入增长；别于兄弟支柱里讲的那些内容（02）' \
        in root_page
    pillar_page = page(vault, '20_MOCs/计算基础/01算法--01.md')
    assert ('**讲：**一种方法的代价怎样随输入增长。　**不讲：**兄弟支柱里讲的那些内容'
            '（去 [[20_MOCs/计算基础/02数据结构--01.md|02·数据结构]]）') in pillar_page
    assert '本支柱先讲基础概念' in pillar_page
    home = page(vault, 'HOME.md')
    assert '- [[20_MOCs/计算基础|计算基础]] · 22 张 · 讲计算基础里的基本问题，区别于相近的领域。' in home
    guide_dir = vault / '_data/secondbrain/guide'
    assert sorted(p.name for p in guide_dir.iterdir()) == ['home.json', 'maps']
    assert sorted(p.name for p in (guide_dir / 'maps').iterdir()) == sorted([f'{LEARN}.json', f'{STATS}.json',
                                                                            f'{COMP}.json'])
    doc = json.loads(page(vault, f'_data/secondbrain/guide/maps/{COMP}.json'))
    assert doc['schema'] == 'sb.guide/1' and set(doc['pillars']) == {'算法', '数据结构', '系统'}
    assert all(row['level'] in range(1, 6) for row in doc['levels'].values()) and len(doc['levels']) == 22
    assert cli.main(['--vault', str(vault), 'refresh']) == 0
    assert json.loads(capsys.readouterr().out)['changed_files'] == 0  # the pages the jobs wrote are the maps' own
    again = []
    assert run_guide(vault, producer=writer(again))['runs'] == [] and again == []


def test_only_the_texts_out_of_date_are_written_again(vault):
    run_guide(vault)
    set_why(vault, COMP, '数据结构', '数据怎样组织，哪些操作因此便宜。')
    rows = guide.scan(read_snapshot(vault))
    stale = {(r['target'], r.get('map'), r.get('pillar')) for r in rows}
    # the pillar, its siblings (their "not" may point at it) and the map's paragraph; not its HOME line (the pillar
    # names did not change), nothing of the other maps
    assert stale == {('pillar', COMP, '算法'), ('pillar', COMP, '数据结构'), ('pillar', COMP, '系统'),
                     ('map', COMP, None)}
    assert all(r['write'] == ['scope', 'summary'] for r in rows if r['target'] == 'pillar')  # levels still match
    calls = []
    run_guide(vault, producer=writer(calls))
    assert sorted(c[2] for c in calls if c[0] == 'pillar') == sorted(['算法', '数据结构', '系统'])
    assert [c[1] for c in calls if c[0] != 'pillar'] == [COMP]
    assert guide.scan(read_snapshot(vault)) == []


def test_a_card_whose_title_changed_gets_only_its_level_again(vault):
    run_guide(vault)
    snapshot = read_snapshot(vault)
    cid = sorted(c for c, card in snapshot.cards.items() if card.domain == 'computing')[0]
    card = snapshot.cards[cid]
    changed = replace(snapshot, cards={**snapshot.cards, cid: replace(card, title=card.title + '（改）')})
    rows = guide.scan(changed)
    assert len(rows) == 1 and rows[0]['write'] == ['levels'] and rows[0]['level_ids'] == [cid]
    assert cid not in guide.view(changed)['maps'][COMP]['levels']  # its old level is not used: ordered as level 3


# ---------------------------------------------------------------------------
# the program's check
# ---------------------------------------------------------------------------
def _pillar_packet(vault, pillar='数据结构', title=COMP):
    snapshot = read_snapshot(vault)
    row = next(r for r in guide.scan(snapshot) if r.get('pillar') == pillar and r['map'] == title)
    return guide.packet_of(vault, snapshot, row)[0]


def _good(packet):
    task = type('T', (), {'packet': packet})
    return writer().responder(task)


def test_the_check_refuses_lengths_names_levels_ids_and_links(vault):
    packet = _pillar_packet(vault)
    good = _good(packet)
    assert guide.validate(packet, good) is good
    cid = packet['cards'][0]['id']
    bad = [
        ({**good, 'not': '短'}, 'not: must be 4-25'),
        ({**good, 'not': '长' * 26}, 'not: must be 4-25'),
        ({**good, 'summary': '长' * 151}, 'summary: must be 20-150'),
        ({**good, 'not_to': ['别的领域的支柱']}, 'are not pillars of this map'),
        ({**good, 'not_to': ['数据结构']}, 'does not point at itself'),
        ({**good, 'not_to': []}, 'name the sibling pillars'),
        ({**good, 'not_to': ['算法', '算法']}, 'listed twice'),
        ({**good, 'levels': good['levels'][1:]}, 'not levelled'),
        ({**good, 'levels': good['levels'] + good['levels'][:1]}, 'levelled twice'),
        ({**good, 'levels': [{**good['levels'][0], 'level': 6}] + good['levels'][1:]}, 'whole number 1-5'),
        ({**good, 'levels': [{'id': 'kc_nowhere', 'level': 2}] + good['levels'][1:]}, 'not a card to level'),
        ({**good, 'summary': good['summary'] + cid}, 'names card ids'),
        ({**good, 'not': '见 [[别处]] 的内容'}, 'no [[links]]'),
        ({**good, 'org': '多写的一段'}, 'write only'),
        ({k: v for k, v in good.items() if k != 'summary'}, "missing ['summary']"),
        ({k: v for k, v in good.items() if k != 'order'}, "missing ['order']"),
        ({**good, 'order': good['order'][1:]}, 'order: not placed'),
        ({**good, 'order': good['order'] + good['order'][:1]}, 'listed twice'),
        ({**good, 'order': ['kc_nowhere'] + good['order'][1:]}, 'are not cards of this pillar'),
        ({**good, 'order': 'c1, c2'}, 'order: a list of the card ids'),
    ]
    for answer, words in bad:
        with pytest.raises(AnswerError, match=__import__('re').escape(words)):
            guide.validate(packet, answer)
    home_row = next(r for r in guide.scan(read_snapshot(vault)) if r['target'] == 'home')
    home = guide.packet_of(vault, read_snapshot(vault), home_row)[0]
    ok = _good(home)
    guide.validate(home, ok)
    with pytest.raises(AnswerError, match='one line per map; missing'):
        guide.validate(home, {'scopes': ok['scopes'][1:]})
    with pytest.raises(AnswerError, match='written twice'):
        guide.validate(home, {'scopes': ok['scopes'] + ok['scopes'][:1]})
    with pytest.raises(AnswerError, match='is not a map to write'):
        guide.validate(home, {'scopes': ok['scopes'] + [{'map': '没有这张图', 'scope': '讲没有的东西，区别于别处。'}]})


def test_split_siblings_point_at_each_other(tmp_path, lines):  # noqa: F811
    root, _ids = split_vault(tmp_path)
    plan = split()
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=_sorter_for(root, plan),
                      apply_changes=True, guide_writer=writer(), guide_reviewer=reviewer())
    assert res['status'] == 'applied' and res['guide']['status'] == 'applied'
    doc = json.loads((root / '_data/secondbrain/guide/maps/RAG 图谱.json').read_text(encoding='utf-8'))
    a, b = (p['name'] for p in plan['pillars'])
    assert doc['pillars'][a]['split']['siblings'] == [b] and doc['pillars'][a]['split']['apart']
    # the writer names one sibling; the second of the split must name the first back (it is told so: must_name)
    assert b in doc['pillars'][a]['not_to'] or a in doc['pillars'][b]['not_to']
    assert (b in doc['pillars'][a]['not_to']) == (a in doc['pillars'][b]['not_to'])
    org = (root / 'ORGANISATION.md').read_text(encoding='utf-8')
    assert doc['pillars'][a]['split']['apart'] in org  # the organisation page says why the new pillars are apart
    # a split sibling that names this pillar, when this pillar does not name it back: this pillar is out of date
    one_way = copy.deepcopy(doc)
    one_way['pillars'][a]['not_to'], one_way['pillars'][b]['not_to'] = [b], ['评估']
    snapshot = read_snapshot(root)
    snapshot = replace(snapshot, guides={**snapshot.guides, 'maps': {'RAG 图谱': one_way}})
    rows = [r for r in guide.scan(snapshot) if r['target'] == 'pillar']
    assert [(r['pillar'], r['write'], r['reasons']) for r in rows] == [(b, ['scope'], {'scope': 'one_way'})]
    packet = guide.packet_of(root, snapshot, rows[0])[0]
    assert packet['must_name'] == [a]
    with pytest.raises(AnswerError, match='came from the same split'):
        guide.validate(packet, {'not': '向量与图索引的内容', 'not_to': ['评估']})
    guide.validate(packet, {'not': '向量与图索引的内容', 'not_to': ['评估', a]})


def test_a_regroup_without_a_writer_says_which_texts_are_now_out_of_date(tmp_path, lines):  # noqa: F811
    root, _ids = split_vault(tmp_path)
    plan = split()
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=_sorter_for(root, plan),
                      apply_changes=True)
    assert res['guide'] == {'status': 'stale', 'jobs': 5, 'hint': 'sb guide --apply --domain rag'}
    assert not (root / '_data/secondbrain/guide').exists()


# ---------------------------------------------------------------------------
# the review
# ---------------------------------------------------------------------------
def test_an_item_the_review_never_passes_is_not_on_the_page(vault, capsys):
    done = run_guide(vault, pillar='算法', reviewer=reviewer(revise=('summary',), always=True))
    [run] = done['runs']
    assert run['unresolved'] == ['summary'] and run['written'] == ['scope', 'levels']
    doc = json.loads(page(vault, f'_data/secondbrain/guide/maps/{COMP}.json'))
    assert 'summary' not in doc['pillars']['算法'] and doc['pillars']['算法']['not']
    assert [u['id'] for u in doc['unresolved']] == ['pillar:算法:summary']
    text = page(vault, '20_MOCs/计算基础/01算法--01.md')
    assert '**不讲：**' in text and '本支柱先讲基础概念' not in text
    assert cli.main(['--vault', str(vault), 'status']) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['guide']['unresolved'] == 1 and 'guide_unresolved_hint' in status
    calls = []
    run_guide(vault, pillar='算法', producer=writer(calls))  # not asked again by itself
    assert calls == []
    run_guide(vault, pillar='算法', producer=writer(calls), force=True)
    assert calls and calls[0][3] == ('scope', 'summary', 'levels')
    assert '本支柱先讲基础概念' in page(vault, '20_MOCs/计算基础/01算法--01.md')


def test_an_item_revised_once_is_repaired_and_written(vault):
    producer = writer()
    done = run_guide(vault, pillar='算法', producer=producer, reviewer=reviewer(revise=('scope',)))
    assert done['runs'][0]['unresolved'] == [] and [t.step for t in producer.calls] == ['produce', 'repair']


def test_a_writer_and_reviewer_of_one_family_are_refused(vault):
    same = FakeExecutor('deepseek-chat', responder=reviewer().responder)
    with pytest.raises(ValueError, match='different model families'):
        guide.run(vault, producer=writer(), reviewer=same, pillar='算法', apply_changes=True)
    assert not (vault / '_data/secondbrain/guide').exists()


# ---------------------------------------------------------------------------
# the pages
# ---------------------------------------------------------------------------
def test_an_out_of_date_text_is_not_on_the_page(vault):
    run_guide(vault)
    set_why(vault, COMP, '系统', '机器怎样用快的存储挡在慢的存储前面。')
    snapshot = read_snapshot(vault)
    shown = guide.view(snapshot)['maps'][COMP]['pillars']
    assert shown == {}  # every pillar of the map: a sibling's why is part of each one's basis
    assert guide.view(snapshot)['maps'][LEARN]['pillars']  # another map keeps its texts
    root_page = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert '- [[20_MOCs/计算基础/03系统--01.md|03·系统]]（' in root_page and '· 讲：' not in root_page
    assert '· 讲：' in moc.build_mocs(snapshot).files[f'20_MOCs/{LEARN}.md'].decode('utf-8')


def test_the_taxonomy_narrative_is_not_on_the_map_page(vault):
    snapshot = read_snapshot(vault)
    narrative = snapshot.taxonomies[COMP]['narrative']
    root_page = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert narrative[:12] not in root_page and '## 叙事' not in root_page
    assert snapshot.taxonomies[COMP]['narrative'] == narrative  # it stays in the taxonomy


def _with_guides(snapshot):
    """The fixture snapshot with a current guide doc for each map (texts for every pillar, levels, org)."""
    lang = guide._language(snapshot)
    maps = {}
    for shape in guide.shapes(snapshot, pointers=[]):
        doc = {'schema': 'sb.guide/1', 'map': shape['map'], 'pillars': {}, 'levels': {}}
        names = [p['name'] for p in shape['pillars']]
        for p in shape['pillars']:
            loose, full, members = guide.pillar_basis(shape, p)
            doc['pillars'][p['name']] = {'not': 'NOT ' + p['name'], 'not_to': [n for n in names if n != p['name']][:1],
                                         'summary': 'SUMMARY of ' + p['name'], 'order': list(members),
                                         'basis': full, 'basis_loose': loose, 'members': members}
            for cid in p['members']:
                if cid in snapshot.cards:
                    doc['levels'][cid] = {'level': 2, 'basis': guide.level_basis(snapshot.cards[cid], lang)}
        doc['org'] = {'text': 'ORG of ' + shape['map'], 'basis': guide.org_basis(shape)}
        maps[shape['map']] = doc
    return replace(snapshot, guides={'maps': maps})


@pytest.mark.parametrize('representatives', [False, True])
@pytest.mark.parametrize('paragraph', [False, True])
def test_the_two_map_switches(representatives, paragraph):
    config.activate(replace(config.Settings(), card_language='en',
                            maps=config.MapsConfig(representatives=representatives,
                                                   organisation_paragraph=paragraph)))
    snapshot = _with_guides(moc_fixture.snapshot(moc_fixture.EN))
    files = {k: v.decode('utf-8') for k, v in moc.build_mocs(snapshot, pointers=[]).files.items()}
    root = files['20_MOCs/Example Map A.md']
    assert ('## How this map is organised' in root and 'ORG of Example Map A' in root) == paragraph
    outline = next(v for k, v in files.items() if 'Outline' in k)
    assert (' · e.g. ' in outline) == representatives
    assert 'SUMMARY of Outline' in outline and '**Not here:** NOT Outline' in outline
    assert ' · covers: ' in root and '; not: NOT ' in root


def test_a_stale_organisation_paragraph_is_not_shown(vault):
    config.activate(replace(config.current(), maps=config.MapsConfig(organisation_paragraph=True)))
    run_guide(vault, domain='computing')
    snapshot = read_snapshot(vault)
    text = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert '## 组织思路\n\n这一域按问题分支柱' in text
    set_why(vault, COMP, '系统', '机器怎样用快的存储挡在慢的存储前面。')
    text = moc.build_mocs(read_snapshot(vault)).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert '这一域按问题分支柱' not in text and labels.guide('zh')['org_stale'] in text


def test_the_organisation_page_is_linked_in_one_line_from_home_and_every_map_page(vault, tmp_path):
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    files = moc.build_mocs(snapshot).files
    org = files['ORGANISATION.md'].decode('utf-8')
    assert org.startswith('# 这个库怎样组织\n') and f'- [[20_MOCs/{COMP}|{COMP}]]' in org
    line = labels.guide('zh')['org_link_after'] % ('ORGANISATION', '这个库怎样组织')  # the default: after the list
    for title in (LEARN, STATS, COMP):
        text = files[f'20_MOCs/{title}.md'].decode('utf-8')
        assert f'\n{line}\n' in text and f'- {line}' not in text  # a line of text with a link, not a list item
    home = projections.entry_projection(snapshot, __import__('datetime').date(2026, 12, 14)).files['HOME.md'].decode()
    assert home.count(line) == 1 and not home.startswith('# HOME — SecondBrain\n\n' + line)
    assert '\n### 学习科学\n' in home and '\n## 学习科学\n' not in home  # a track heading under the domains entry
    from secondbrain.layout import VaultLayout
    renamed = replace(snapshot, layout=VaultLayout(organisation='这个库怎样组织.md'))
    out = moc.build_mocs(renamed).files
    assert '这个库怎样组织.md' in out and 'ORGANISATION.md' not in out
    assert '拿不准从哪走：[[这个库怎样组织|这个库怎样组织]]' in out[f'20_MOCs/{COMP}.md'].decode('utf-8')


def test_english_guide_text_carries_no_chinese_and_reaches_every_guide_label():
    config.activate(replace(config.Settings(), card_language='en',
                            maps=config.MapsConfig(organisation_paragraph=True)))
    snapshot = _with_guides(moc_fixture.snapshot(moc_fixture.EN))
    files = moc.build_mocs(snapshot, pointers=[]).files
    text = '\n'.join(v.decode('utf-8') for v in files.values())
    import re
    assert not re.search(r'[一-鿿]', text)
    used = {k for k in labels.guide('en')
            if not k.startswith('org_') or k in ('org_alias', 'org_link_after', 'org_heading')}  # the default place
    for key in used - {'home_scope', 'org_stale', 'row_not'}:
        value = labels.guide('en')[key]
        for part in re.split(r'%[sd]', value):
            if part.strip():
                assert part in text, (key, part)
    assert set(labels.guide('zh')) == set(labels.guide('en'))


# ---------------------------------------------------------------------------
# sb status and the command
# ---------------------------------------------------------------------------
def test_status_reports_the_texts_out_of_date_and_the_command_scans_without_a_model(vault, capsys):
    def sb(*argv):
        assert cli.main(['--vault', str(vault), *argv]) == 0
        return json.loads(capsys.readouterr().out)
    items = sum(len(r['write']) for r in guide.scan(read_snapshot(vault)))
    before = sb('status')
    assert before['guide']['stale'] == items > 0 and 'guide_hint' in before and before['issues'] == []
    scanned = sb('guide', '--scan')
    assert scanned['stale'] == items and {i['item'] for i in scanned['items']} == {'scope', 'summary', 'levels', 'org',
                                                                                   'scope_home'}
    preview = sb('guide', '--domain', 'computing')
    assert preview['status'] == 'planned' and preview['jobs'] == 5  # 3 pillars, the paragraph, the HOME line
    assert sb('regroup', '--scan')['guide_stale'] == items
    prepared = sb('guide', '--pillar', '算法', '--prepare-only')
    assert prepared['input']['pillar']['name'] == '算法' and 'guide_keep' in prepared
    assert 'basis' not in prepared['input']  # what the program keeps is not shown to a model
    run_guide(vault)
    after = sb('status')
    assert after['guide'] == {'stale': 0, 'items': [], 'unresolved': 0} and 'guide_hint' not in after


def test_levels_order_the_cards_no_relation_orders():
    config.activate(replace(config.Settings(), card_language='en'))
    snapshot = moc_fixture.snapshot(moc_fixture.EN)
    shape = next(s for s in guide.shapes(snapshot, pointers=[]) if any(p['name'] == 'Outline' for p in s['pillars']))
    outline = next(p for p in shape['pillars'] if p['name'] == 'Outline')
    section = outline['sections'][0]
    path = next(k for k in moc.build_mocs(snapshot, pointers=[]).files if 'Outline' in k)

    def order(levels):
        doc = {'schema': 'sb.guide/1', 'levels': {
            cid: {'level': levels(i), 'basis': guide.level_basis(snapshot.cards[cid], 'en')}
            for i, cid in enumerate(section['cards'])}}
        text = moc.build_mocs(replace(snapshot, guides={'maps': {shape['map']: doc}}), pointers=[]).files[path]
        block = text.decode('utf-8').split('## ' + section['name'], 1)[1].split('\n## ', 1)[0]
        return sorted(section['cards'], key=lambda c: block.index(f'/{c}.md|'))
    rising, falling = order(lambda i: 1 + i % 5), order(lambda i: 5 - i % 5)
    assert rising != falling  # the levels decide where relations do not
    edges = guide._relations(set(section['cards']), snapshot.cards)
    for first, _type, later in edges:  # a relation still decides over a level
        if _type == 'depends_on':
            for got in (rising, falling):
                assert got.index(later) < got.index(first)


def test_an_unreadable_guide_file_takes_its_texts_off_the_pages_and_stops_no_write(vault, capsys):
    run_guide(vault, domain='computing')
    (vault / f'_data/secondbrain/guide/maps/{COMP}.json').write_text('{not json', encoding='utf-8')
    snapshot = read_snapshot(vault)
    assert [i['code'] for i in snapshot.issues] == ['guide_unreadable']
    assert '· 讲：' not in moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert cli.main(['--vault', str(vault), 'refresh', '--apply']) == 0  # writes go on
    capsys.readouterr()
    run_guide(vault, domain='computing')  # and the next run writes the file again
    assert json.loads(page(vault, f'_data/secondbrain/guide/maps/{COMP}.json'))['schema'] == 'sb.guide/1'


def _to_old_places(vault):
    """Put the guide files where the version before ``maps/`` kept them: ``<map title>.json`` and ``_home.json``
    right under the guide folder."""
    base = vault / '_data/secondbrain/guide'
    for f in sorted((base / 'maps').iterdir()):
        f.rename(base / f.name)
    (base / 'maps').rmdir()
    (base / 'home.json').rename(base / '_home.json')
    return base


def test_guide_files_where_an_earlier_version_kept_them_are_reported_then_moved(vault, capsys):
    run_guide(vault, domain='computing')
    base = vault / '_data/secondbrain/guide'
    kept = {p.name: p.read_bytes() for p in [base / 'home.json', *sorted((base / 'maps').iterdir())]}
    _to_old_places(vault)
    old = sorted(['_data/secondbrain/guide/_home.json', f'_data/secondbrain/guide/{COMP}.json'])
    snapshot = read_snapshot(vault)
    assert sorted(i['path'] for i in snapshot.issues if i['code'] == 'guide_old_location') == old
    assert snapshot.guides == {}  # not read: only reported
    assert cli.main(['--vault', str(vault), 'status']) == 0
    assert sorted(i['path'] for i in json.loads(capsys.readouterr().out)['issues']
                  if i['code'] == 'guide_old_location') == old
    assert cli.main(['--vault', str(vault), 'refresh']) == 0  # the preview names them and moves nothing
    assert sorted(json.loads(capsys.readouterr().out)['guide_old_files']) == old
    assert (base / '_home.json').is_file() and not (base / 'maps').exists()
    assert cli.main(['--vault', str(vault), 'refresh', '--apply']) == 0  # moved first, so the pages keep the texts
    out = json.loads(capsys.readouterr().out)
    assert out['guide_moved']['job_id'].startswith('guide-move-')  # the move's own transaction, to roll back
    assert sorted(out['guide_moved']['moved']) == sorted(['_data/secondbrain/guide/home.json',
                                                          f'_data/secondbrain/guide/maps/{COMP}.json'])
    assert sorted(p.name for p in base.iterdir()) == ['home.json', 'maps']
    assert {p.name: p.read_bytes() for p in [base / 'home.json', *sorted((base / 'maps').iterdir())]} == kept
    assert '· 讲：' in page(vault, f'20_MOCs/{COMP}.md')
    snapshot = read_snapshot(vault)
    assert not [i for i in snapshot.issues if i['code'] == 'guide_old_location'] and snapshot.guides['maps'][COMP]
    # `sb guide --apply` moves them too, before it looks for what is out of date: nothing is written again; an old
    # file whose new place is taken stays, reported (the one there was written later and is read)
    _to_old_places(vault)
    (base / 'maps').mkdir()
    (base / 'maps' / f'{COMP}.json').write_bytes(kept[f'{COMP}.json'])
    calls = []
    done = run_guide(vault, producer=writer(calls), domain='computing')
    assert done['runs'] == [] and calls == []
    assert done['guide_moved']['job_id'].startswith('guide-move-')
    assert {k: v for k, v in done['guide_moved'].items() if k != 'job_id'} == {
        'moved': ['_data/secondbrain/guide/home.json'], 'left': [f'_data/secondbrain/guide/{COMP}.json']}
    assert sorted(p.name for p in base.iterdir()) == sorted([f'{COMP}.json', 'home.json', 'maps'])
    [left] = [i for i in read_snapshot(vault).issues if i['code'] == 'guide_old_location']
    assert left['path'] == f'_data/secondbrain/guide/{COMP}.json' and 'Delete this one' in left['detail']


def _guide_bytes(vault):
    base = vault / '_data/secondbrain/guide'
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob('*')) if p.is_file()}


@pytest.mark.parametrize('case', ['broken_vault', 'language', 'unknown_domain', 'job_bound', 'guide_no_writer',
                                  'guide_broken_vault'])
def test_a_call_refused_moves_no_guide_file(vault, case):
    # every check that refuses `sb refresh --apply` or `sb guide --apply` comes before the move: a refused call
    # leaves the guide files where an earlier version kept them, byte for byte
    from secondbrain import jobs, service
    run_guide(vault, domain='computing')
    if case == 'job_bound':
        service.refresh(vault, job_id='r-used', domains=['computing'], apply=True)
    _to_old_places(vault)
    if case in ('broken_vault', 'guide_broken_vault'):
        (vault / '_data/secondbrain/catalog.json').write_text('{not json', encoding='utf-8')
    if case == 'language':
        config.activate(replace(config.Settings(), card_language='en', card_language_set=True))
    before = _guide_bytes(vault)
    refused = {'broken_vault': (ValueError, 'nothing is written'), 'language': (ValueError, 'nothing was written'),
               'unknown_domain': (ValueError, 'unknown domain'), 'job_bound': (jobs.Conflict, 'other input'),
               'guide_no_writer': (ValueError, 'needs a writer'),
               'guide_broken_vault': (ValueError, 'nothing is written')}[case]
    with pytest.raises(refused[0], match=refused[1]):
        if case == 'guide_no_writer':
            guide.run(vault, apply_changes=True)
        elif case == 'guide_broken_vault':
            run_guide(vault)
        else:
            service.refresh(vault, job_id='r-used' if case == 'job_bound' else 'r-new', apply=True,
                            domains=['no_such_domain'] if case == 'unknown_domain' else None)
    assert _guide_bytes(vault) == before


def test_a_file_under_the_guide_folder_that_is_no_guide_file_is_left_alone(vault, capsys):
    base = vault / '_data/secondbrain/guide'
    base.mkdir(parents=True)
    (base / 'notes.json').write_text('{"mine": true}', encoding='utf-8')
    (base / 'draft.json').write_text('{not json', encoding='utf-8')
    before = _guide_bytes(vault)
    assert not [i for i in read_snapshot(vault).issues if i['code'] == 'guide_old_location']
    assert cli.main(['--vault', str(vault), 'refresh', '--apply']) == 0
    assert 'guide_moved' not in json.loads(capsys.readouterr().out)
    assert _guide_bytes(vault) == before


def test_a_hand_off_says_what_was_moved_and_a_file_gone_meanwhile_is_passed_over(vault, monkeypatch):
    from secondbrain.executors.base import Result

    class Host:
        name = family = model = 'host'
        endpoint_host = 'local'

        def run(self, task):
            return Result(status='awaiting_submission', output=None, error=None, handoff={'prompt': 'x'})

    run_guide(vault, domain='computing')
    base = _to_old_places(vault)
    gone = f'_data/secondbrain/guide/{COMP}.json'
    real = guide.read_bytes
    monkeypatch.setattr(guide, 'read_bytes', lambda root, rel: None if rel == gone else real(root, rel))
    out = guide.run(vault, producer=Host(), reviewer=Host(), force=True, apply_changes=True)
    assert out['status'] == 'awaiting_submission'
    assert out['guide_moved']['moved'] == ['_data/secondbrain/guide/home.json'] and out['guide_moved']['left'] == []
    assert (base / f'{COMP}.json').is_file() and (base / 'home.json').is_file()


# ---------------------------------------------------------------------------
# short scope lines, HOME's largest pillars, where the organisation page is linked
# ---------------------------------------------------------------------------
def test_not_to_names_at_most_two_siblings_ordered_by_links(vault):
    packet = _pillar_packet(vault)
    assert packet['not_to_max'] == guide.NOT_TO_MAX == 2
    links = [s['links'] for s in packet['siblings']]
    assert links == sorted(links, reverse=True) and all(isinstance(n, int) for n in links)
    good = _good(packet)
    many = {**good, 'not_to': [s['name'] for s in packet['siblings']] + ['x']}
    names = [s['name'] for s in packet['siblings']]
    assert len(names) == 2
    guide.validate(packet, {**good, 'not_to': names})  # two: within the cap
    with pytest.raises(AnswerError, match='not_to: at most 2 siblings'):
        guide.validate(packet, {**many, 'not_to': names + names[:1]})
    # more siblings of the same split that name this pillar raise the cap: they are named back
    wide = {**packet, 'siblings': packet['siblings'] + [{'name': n, 'why': '', 'links': 0} for n in '丙丁戊'],
            'must_name': ['丙', '丁', '戊'], 'not_to_max': guide.not_to_cap(['丙', '丁', '戊'])}
    guide.validate(wide, {**good, 'not_to': ['丙', '丁', '戊']})
    with pytest.raises(AnswerError, match='at most 3 siblings'):
        guide.validate(wide, {**good, 'not_to': ['丙', '丁', '戊', names[0]]})


def test_a_scope_written_to_the_old_limits_is_written_again_and_kept_off_the_page():
    shape = _shape(['a', 'b'], siblings=(('乙', '讲乙。'), ('丙', '讲丙。'), ('丁', '讲丁。')))
    long_not = {**_entry(shape), 'not': '长' * 40}
    many_to = {**_entry(shape), 'not_to': ['乙', '丙', '丁']}
    for entry in (long_not, many_to):
        view = guide.map_view({'pillars': {'甲': entry}}, shape, {}, 'zh')
        assert 'not' not in view['pillars'].get('甲', {}) and view['pillars']['甲']['summary']
    ok = guide.map_view({'pillars': {'甲': _entry(shape)}}, shape, {}, 'zh')
    assert ok['pillars']['甲']['not'] == '乙的内容'


def test_the_scan_says_a_scope_is_out_of_date_by_its_limits(vault):
    run_guide(vault, domain='computing')
    path = vault / f'_data/secondbrain/guide/maps/{COMP}.json'
    doc = json.loads(path.read_text(encoding='utf-8'))
    doc['pillars']['算法']['not'] = '长' * 40
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    rows = [r for r in guide.scan(read_snapshot(vault)) if r.get('pillar') == '算法']
    assert [(r['write'], r['reasons']) for r in rows] == [(['scope'], {'scope': 'limits'})]


def test_the_map_page_shows_siblings_by_their_number():
    from secondbrain.moc import _scope_suffix
    config.activate(replace(config.Settings(), card_language='zh'))
    scope = {'not': '工具调用。', 'not_to': ['乙柱', '丙柱']}
    assert _scope_suffix('讲甲。', scope, {'乙柱': 2, '丙柱': 11}) == '· 讲：讲甲；别于工具调用（02、11）'
    assert _scope_suffix('讲甲。', scope, {}) == '· 讲：讲甲；别于工具调用（乙柱、丙柱）'


def test_the_home_job_gives_each_map_its_five_largest_pillars(vault):
    snapshot = read_snapshot(vault)
    row = next(r for r in guide.scan(snapshot) if r['target'] == 'home')
    packet = guide.packet_of(vault, snapshot, row)[0]
    for m in packet['maps']:
        shape = next(s for s in guide.shapes(snapshot) if s['map'] == m['map'])
        counts = sorted((len(p['members']) for p in shape['pillars']), reverse=True)[:5]
        assert [p['cards'] for p in m['largest_pillars']] == counts and m['pillars'] == len(shape['pillars'])
    shape = {'map': '图', 'pillars': [{'name': f'柱{i}', 'members': ['x'] * n} for i, n in enumerate([3, 9, 1, 9, 5, 7,
                                                                                                    2])]}
    assert guide.largest_pillars(shape) == [{'name': '柱1', 'cards': 9}, {'name': '柱3', 'cards': 9},
                                            {'name': '柱5', 'cards': 7}, {'name': '柱4', 'cards': 5},
                                            {'name': '柱0', 'cards': 3}]
    write = runner_prompt('guide_write.md')
    assert 'largest_pillars' in write and 'not only one of them' in write
    assert 'largest_pillars' in runner_prompt('guide_review.md')


def runner_prompt(name):
    from secondbrain import runner
    return runner.prompt(name)


def test_home_lines_written_for_the_old_packet_are_written_again(vault):
    run_guide(vault)
    path = vault / '_data/secondbrain/guide/home.json'
    doc = json.loads(path.read_text(encoding='utf-8'))
    shape = next(s for s in guide.shapes(read_snapshot(vault)) if s['map'] == COMP)
    old = guide._h('scope', shape['map'], shape['questions'], [p['name'] for p in shape['pillars']])
    doc['maps'][COMP]['basis'] = old  # as the first version of `sb guide` stored it
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
    rows = [r for r in guide.scan(read_snapshot(vault)) if r['target'] == 'home']
    assert [(r['write'], r['reasons']) for r in rows] == [([COMP], {COMP: 'basis'})]


@pytest.mark.parametrize('where', ['top', 'after'])
def test_where_the_organisation_page_is_linked(vault, where):
    config.activate(replace(config.Settings(), card_language='zh', maps=config.MapsConfig(organisation_link=where)))
    run_guide(vault)
    snapshot = read_snapshot(vault)
    key = 'org_link' if where == 'top' else 'org_link_after'  # "read first" only where it is first
    line = labels.guide('zh')[key] % ('ORGANISATION', '这个库怎样组织')
    text = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    home = projections.entry_projection(snapshot, __import__('datetime').date(2026, 12, 14)).files['HOME.md'].decode()
    assert text.count(line) == 1 and home.count(line) == 1
    pillars_end = text.index('03·系统')
    domains_end = home.index(f'[[20_MOCs/{COMP}|{COMP}]]')
    if where == 'top':
        assert text.index(line) < text.index('## 支柱') and home.startswith('# HOME — SecondBrain\n\n' + line + '\n')
    else:
        assert text.index(line) > pillars_end and text.index(line) < text.index('## 分页索引')
        assert home.index(line) > domains_end and not home.startswith('# HOME — SecondBrain\n\n' + line)
    with pytest.raises(ValueError, match='organisation_link must be one of'):
        config.MapsConfig(organisation_link='bottom')


def test_the_organisation_link_is_after_the_lists_by_default(vault):
    # the default from the measurement of both places (the 60-question tree test): after the list
    assert config.MapsConfig().organisation_link == config.Settings().maps.organisation_link == 'after'
    import tomllib
    assert tomllib.loads(config.EXAMPLE)['maps']['organisation_link'] == 'after'  # the example config says the same
    config.activate(replace(config.Settings(), card_language='zh'))
    run_guide(vault)
    snapshot = read_snapshot(vault)
    line = labels.guide('zh')['org_link_after'] % ('ORGANISATION', '这个库怎样组织')
    text = moc.build_mocs(snapshot).files[f'20_MOCs/{COMP}.md'].decode('utf-8')
    assert text.index(line) > text.index('03·系统') and labels.guide('zh')['org_link'].split('：')[0] not in text


# ---------------------------------------------------------------------------
# a pillar filed by topics, the guide files, the organisation link before its page exists
# ---------------------------------------------------------------------------
def _levels_doc(snapshot, ids, level):
    return {'schema': 'sb.guide/1', 'levels': {
        cid: {'level': level(i), 'basis': guide.level_basis(snapshot.cards[cid], 'zh')} for i, cid in enumerate(ids)}}


def test_levels_order_the_cards_of_a_topic_on_the_example_vault(vault):
    # the example vault files its cards by topic, no sections: the levels `sb guide` writes order them there too
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    shape = next(s for s in guide.shapes(snapshot) if s['map'] == COMP)
    algo = next(p for p in shape['pillars'] if p['name'] == '算法')
    assert [s['name'] for s in algo['sections']] == ['复杂度', '查找']  # its topics, in the taxonomy's order

    def pages(level):
        doc = _levels_doc(snapshot, algo['members'], level)
        return moc.build_mocs(replace(snapshot, guides={'maps': {COMP: doc}})).files
    rising, falling = pages(lambda i: 1 + i % 5), pages(lambda i: 5 - i % 5)
    assert [k for k in rising if rising[k] != falling[k]] == [f'20_MOCs/{COMP}/01算法--01.md']


def _order_doc(snapshot, shape, pillar, order):
    """A current guide doc for one map whose pillar ``pillar`` has the reading ``order`` (written with its summary)."""
    p = next(q for q in shape['pillars'] if q['name'] == pillar)
    loose, full, members = guide.pillar_basis(shape, p)
    return {'schema': 'sb.guide/1', 'map': shape['map'], 'pillars': {pillar: {
        'summary': '先讲最后一张，再讲其余几张，最后讲第一张。', 'order': list(order),
        'basis': full, 'basis_loose': loose, 'members': members}}}


def _line_of(text, title):
    """Where the page lists the card titled ``title`` (its own line, not a link to it on another card's line)."""
    return re.search(r'^(?:> )?- \[\[[^|\]]*/' + re.escape(title) + r'\.md\|', text, re.M).start()


def test_the_reading_order_written_with_the_summary_orders_the_page_and_relations_still_win(vault):
    # 算法 files its cards by topic (two headings); the reading order `sb guide` wrote with the summary puts each
    # topic's cards in its order, whatever the levels say; a card listed before one it depends on is moved after it
    # and the move is a fix the refresh shows; a part_of relation decides nothing
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    shape = next(s for s in guide.shapes(snapshot) if s['map'] == COMP)
    algo = next(p for p in shape['pillars'] if p['name'] == '算法')
    search = next(s for s in algo['sections'] if s['name'] == '查找')['cards']
    whole = next(c for c in search if snapshot.cards[c].title == '二分查找')
    part = next(c for c in search if snapshot.cards[c].title == '二分查找中点计算的溢出')
    assert any(r.get('type') == 'part_of' and r.get('target') == whole for r in snapshot.cards[part].fm['relations'])

    def page(order):
        doc = _order_doc(snapshot, shape, '算法', order)
        proj = moc.build_mocs(replace(snapshot, guides={'maps': {COMP: doc}}))
        return proj.files[f'20_MOCs/{COMP}/01算法--01.md'].decode('utf-8').split('## 查找', 1)[1], proj
    for order in (list(algo['members']), list(reversed(algo['members']))):
        text, _ = page(order)
        first, second = sorted((whole, part), key=order.index)
        assert _line_of(text, snapshot.cards[first].title) < _line_of(text, snapshot.cards[second].title)
    # a relation of BEFORE still wins: make the whole depend on its part and list the whole first
    cards = dict(snapshot.cards)
    rels = list(cards[whole].fm.get('relations') or []) + [{'type': 'depends_on', 'target': part}]
    cards[whole] = replace(cards[whole], fm={**cards[whole].fm, 'relations': rels})
    snap2 = replace(snapshot, cards=cards)
    order = [whole, part] + [c for c in algo['members'] if c not in (whole, part)]
    proj = moc.build_mocs(replace(snap2, guides={'maps': {COMP: _order_doc(snap2, shape, '算法', order)}}))
    text = proj.files[f'20_MOCs/{COMP}/01算法--01.md'].decode('utf-8').split('## 查找', 1)[1]
    assert _line_of(text, cards[part].title) < _line_of(text, cards[whole].title)
    fixes = proj.metrics['mocs'][COMP]['section_order_fixes']
    assert any(f['pillar'] == '算法' and f.get('section') == '查找' and f'{whole} listed after {part}' in f['fix']
               for f in fixes)


def test_a_summary_written_without_a_reading_order_is_written_again(vault):
    # a summary kept from before the reading order, or one whose order misses a card the pillar has now, is out of
    # date (reason `order`) and off the page; with the order covering every card it is current
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    shape = next(s for s in guide.shapes(snapshot) if s['map'] == COMP)
    algo = next(p for p in shape['pillars'] if p['name'] == '算法')
    doc = _order_doc(snapshot, shape, '算法', algo['members'])
    twice = list(algo['members']) + algo['members'][:1]
    for order, current in ((None, False), (algo['members'][1:], False), (twice, False), (algo['members'], True),
                           (list(algo['members']) + ['kc_gone_since'], True)):
        entry = dict(doc['pillars']['算法'])
        if order is None:
            entry.pop('order')
        else:
            entry['order'] = list(order)
        snap = replace(snapshot, guides={'maps': {COMP: {**doc, 'pillars': {'算法': entry}}}})
        view = guide.view(snap)['maps'][COMP]
        assert ('summary' in view['pillars'].get('算法', {})) is current
        assert ('算法' in view['orders']) is current
        [row] = [r for r in guide.scan(snap, maps={COMP}) if r['target'] == 'pillar' and r['pillar'] == '算法']
        assert ('summary' in row['write']) is not current
        if not current:
            assert row['reasons']['summary'] == 'order'


def test_the_writer_is_asked_the_order_with_the_summary_and_sees_part_whole_relations(vault):
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    row = next(r for r in guide.scan(snapshot) if r['target'] == 'pillar' and r['map'] == COMP and r['pillar'] == '算法')
    assert 'summary' in row['write']
    packet, _ = guide.packet_of(vault, snapshot, row)
    assert packet['order_ids'] == [c['id'] for c in packet['cards']]
    assert any(t == 'part_of' for _, t, _ in packet['relations'])
    scope_only = {**row, 'write': ['scope']}
    assert 'order_ids' not in guide.packet_of(vault, snapshot, scope_only)[0]


def test_levels_are_asked_only_for_the_cards_a_page_orders_by_them(tmp_path):
    # the cards in no section and the cards of a three-level pillar with no sections are ordered without being asked
    # a level (relations, then a level they kept, else 3, then how many cards build on them): no level is asked
    root, ids = split_vault(tmp_path, loose=3)
    rows = {r['pillar']: r for r in guide.scan(read_snapshot(root)) if r['target'] == 'pillar'}
    assert sorted(rows['大支柱']['level_ids']) == sorted(c for sec in ids.values() for c in sec)
    assert 'levels' not in rows['评估']['write'] and rows['评估']['level_ids'] == []
    assert not any(c.startswith('kc_loose_') for c in rows['大支柱']['level_ids'])


def test_a_topic_pillar_is_written_from_its_topics_and_a_new_topic_order_makes_it_stale(vault):
    import yaml
    config.activate(replace(config.Settings(), card_language='zh'))
    snapshot = read_snapshot(vault)
    row = next(r for r in guide.scan(snapshot) if r['target'] == 'pillar' and r['map'] == COMP and r['pillar'] == '算法')
    packet, keep = guide.packet_of(vault, snapshot, row)
    sections = packet['pillar']['sections']
    assert [s['name'] for s in sections] == ['复杂度', '查找']
    topic_of = {c: snapshot.cards[c].fm['topic'] for s in sections for c in s['cards']}
    assert all(topic_of[c] == s['name'] for s in sections for c in s['cards'])
    assert sorted(topic_of) == sorted(c['id'] for c in packet['cards'])
    doc = {'schema': 'sb.guide/1', 'map': COMP, 'pillars': {'算法': {
        'not': '数据结构里的内容', 'not_to': ['数据结构'], 'summary': '先讲代价怎样随输入增长，再讲几种查找方法各自的代价。',
        'order': list(keep['members']), 'basis': keep['basis'], 'basis_loose': keep['basis_loose'],
        'members': keep['members']}}}
    assert '算法' in guide.view(replace(snapshot, guides={'maps': {COMP: doc}}))['maps'][COMP]['pillars']
    path = vault / f'20_MOCs/_pillars/{COMP}.yaml'
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    next(p for p in tax['pillars'] if p['name'] == '算法')['topics'] = ['查找', '复杂度']  # the page's headings swap
    path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')
    after = replace(read_snapshot(vault), guides={'maps': {COMP: doc}})
    rows = [r for r in guide.scan(after) if r['target'] == 'pillar' and r['pillar'] == '算法']
    assert rows and rows[0]['reasons']['summary'] == 'basis'  # the summary told the old order
    assert '算法' not in guide.view(after)['maps'][COMP]['pillars']


@pytest.mark.parametrize('title', ['_home', 'home', 'Home'])
def test_a_map_titled_like_the_home_file_keeps_its_own_guide_file(tmp_path, title):
    from secondbrain.layout import VaultLayout
    lay = VaultLayout()
    assert lay.guide_path(title) != lay.guide_home and lay.guide_path(title).lower() != lay.guide_home.lower()
    root, _ids = split_vault(tmp_path)
    cat_path = root / '_data/secondbrain/catalog.json'
    cat = json.loads(cat_path.read_text(encoding='utf-8'))
    cat['domains']['rag']['moc'] = title
    cat_path.write_text(json.dumps(cat, ensure_ascii=False), encoding='utf-8')
    old = root / '20_MOCs/_pillars/RAG 图谱.yaml'
    tax = json.loads(old.read_text(encoding='utf-8'))
    tax['title'] = title
    (root / f'20_MOCs/_pillars/{title}.yaml').write_text(json.dumps(tax, ensure_ascii=False), encoding='utf-8')
    old.unlink()
    res = run_guide(root)
    assert res['status'] == 'applied' and res['stale'] == 0
    snapshot = read_snapshot(root)
    assert snapshot.issues == []
    assert set(snapshot.guides['maps']) == {title} and set(snapshot.guides['maps'][title]['pillars']) == {'大支柱', '评估'}
    assert set(snapshot.guides['home']['maps']) == {title}
    assert guide.report(snapshot)['stale'] == 0


def test_home_links_the_organisation_page_once_it_exists(vault):
    from datetime import date
    config.activate(replace(config.Settings(), card_language='zh'))
    (vault / 'ORGANISATION.md').unlink()  # an older vault, or a new one before its first `sb refresh`
    snapshot = read_snapshot(vault)

    def home(**kw):
        return projections.entry_projection(snapshot, date(2026, 12, 15), **kw).files['HOME.md'].decode('utf-8')
    line = labels.guide('zh')['org_link_after'] % ('ORGANISATION', '这个库怎样组织')
    assert '[[ORGANISATION' not in home()  # no link to a page that is not there
    assert home(final_paths=['ORGANISATION.md']).count(line) == 1  # the same write makes it
    (vault / 'ORGANISATION.md').write_text('# 这个库怎样组织\n', encoding='utf-8')
    assert home().count(line) == 1
