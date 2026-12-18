"""Tests for the split of a pillar by content and the grouping of the home page (`sb regroup`): the pillar-cards line
and ``split_allowed`` (:mod:`secondbrain.pagelines`), the reasons and checks a split passes (``together``,
``apart``, sizes, cohesion, section order), a review that finds the content one piece, and ``sb regroup --home``.

The vaults are small, so the lines are set small to match (:func:`lines`): a pillar of 20 cards in four sections of
five is "past the split line" at 16 cards, as a sectioned pillar of more than 150 cards is with the real lines."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from secondbrain import cli, pagelines, placement, regroup, service
from secondbrain.executors.fake import FakeExecutor
from secondbrain.schemas import AnswerError
from secondbrain.vault import read_snapshot

SECTIONS = ('向量节', '图索引节', '词法节', '融合节')


@pytest.fixture
def lines(monkeypatch):
    """Lines for a 20-card pillar: unheaded pages to 4 items, 6 headings of 6 (sections hold 36), a split open past
    16 cards, new pillars of 8 to 18 cards, the cohesion ratio 3."""
    for name, value in (('UNGROUPED_ITEMS', 4), ('HEADINGS', 6), ('GROUP_ITEMS', 6), ('GROUP_FILL', 1.0),
                        ('PILLAR_SPLIT_FROM', 16), ('PILLAR_MIN', 8), ('PILLAR_OVERSHOOT', 18),
                        ('SPLIT_COHESION_RATIO', 3.0)):
        monkeypatch.setattr(pagelines, name, value)


def _card(root, cid, title, domain, pillar, targets):
    rel = ('relations:\n' + ''.join(f'  - type: depends_on\n    target: {t}\n' for t in targets)) if targets \
        else 'relations: []\n'
    raw = (f'---\nid: {cid}\ntitle: {title}\nkind: mechanism\ndomain: {domain}\npillar: {pillar}\n'
           f'tags: [review, flashcards/{domain}]\n{rel}status: confirmed\ncreated: 2026-11-01\n---\n'
           f'## 本质\n{title} 的机制说明。\n\n## 命题\n- P1. {title}。\n\n## 复习卡\n{title}？::答。\n')
    path = f'10_Knowledge/{domain}/{title}.md'
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(raw, encoding='utf-8')
    return {'id': cid, 'path': path, 'title': title, 'domain': domain, 'pillar': pillar}


def build_vault(tmp_path: Path, *, sections: bool = True, dense: bool = True, loose: int = 0,
                island: bool = False) -> tuple[Path, dict]:
    """One domain ``rag`` with a pillar 大支柱 of four sections of five cards (``loose`` more in no section) and a
    pillar 评估 of two. Each section is a chain of relations (``dense``); the first two sections link to each other
    by three relations, the last two by three, the middle two by one: two subjects of two sections each. ``island``
    adds a fifth section of three cards linked only among themselves."""
    root = (tmp_path / 'v').resolve()
    (root / '20_MOCs/_pillars').mkdir(parents=True)
    (root / '_data/secondbrain').mkdir(parents=True)
    ids = {name: [f'kc_{n}_{i}' for i in range(5)] for n, name in enumerate(SECTIONS)}
    links: dict = {}
    for name, sec in ids.items():
        for i in range(1, 5):
            if dense:
                links.setdefault(sec[i], []).append(sec[i - 1])
    a, b, c, d = (ids[n] for n in SECTIONS)
    for x, y in ((a, b), (c, d)):
        for i in range(3):
            links.setdefault(y[i], []).append(x[i])
    links.setdefault(c[4], []).append(b[4])
    notes = []
    for n, name in enumerate(SECTIONS):
        for i, cid in enumerate(ids[name]):
            notes.append(_card(root, cid, f'卡{n}{i}', 'rag', '大支柱', links.get(cid, [])))
    extra = [f'kc_loose_{i}' for i in range(loose)]
    for i, cid in enumerate(extra):
        notes.append(_card(root, cid, f'散卡{i}', 'rag', '大支柱', [ids[SECTIONS[3]][0]] if i == 0 else []))
    if island:
        ids['孤立节'] = [f'kc_island_{i}' for i in range(3)]
        for i, cid in enumerate(ids['孤立节']):
            notes.append(_card(root, cid, f'孤立卡{i}', 'rag', '大支柱', [f'kc_island_{i - 1}'] if i else []))
    for i in range(2):
        notes.append(_card(root, f'kc_eval_{i}', f'评估卡{i}', 'rag', '评估', []))
    catalog = {'schema': 'secondbrain-catalog/1', 'language': 'zh',
               'tracks': [{'id': 't1', 'title': '核心', 'domains': ['rag']}],
               'domains': {'rag': {'moc': 'RAG 图谱', 'question': '如何构建检索增强生成？'}},
               'relation_types': ['depends_on', 'required_by'],
               'inverse_relations': {'depends_on': 'required_by', 'required_by': 'depends_on'},
               'domain_relations': {}}
    (root / '_data/secondbrain/catalog.json').write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    big = {'name': '大支柱', 'order': 1, 'why': '覆盖检索与索引。'}
    if sections:
        big['sections'] = [{'name': name, 'why': f'{name}的总领。', 'cards': ids[name]} for name in ids]
    tax = {'title': 'RAG 图谱', 'narrative': 'RAG 叙事。',
           'pillars': [big, {'name': '评估', 'order': 2, 'why': '如何评估质量。'}]}
    (root / '20_MOCs/_pillars/RAG 图谱.yaml').write_text(json.dumps(tax, ensure_ascii=False), encoding='utf-8')
    (root / '_data/notes_registry.json').write_text(json.dumps({'notes': notes}, ensure_ascii=False), encoding='utf-8')
    return root, ids


def split(*, together=True, apart=None, groups=((0, 1), (2, 3))):
    """A split of 大支柱 along whole sections into two pillars (sections ``groups``), with its reasons."""
    names = ('稠密向量与图索引', '词法检索与融合排序')
    whys = ('如何建向量近似索引与图索引。', '如何做词法检索并把多路结果融合排序。')
    pillars = []
    for k, grp in enumerate(groups):
        other = names[1 - k]
        p = {'name': names[k], 'why': whys[k], 'from_sections': [SECTIONS[i] for i in grp]}
        if together:
            p['together'] = f'这几节都回答同一个问题：{whys[k]}'
        if apart is None:
            p['apart'] = f'{other} 讲的是{whys[1 - k].rstrip("。")}；本柱讲{whys[k]}'
        elif apart is not False:
            p['apart'] = apart.format(other=other)
        pillars.append(p)
    return {'decision': 'split_pillars', 'argument': '前两节讲向量与图结构的索引，后两节讲词法检索与融合，是两类问题。',
            'pillars': pillars}


def _sorter_for(root, plan):
    """A smell-check model that files each card under the new pillar its section went to."""
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    where = {s: p['name'] for p in plan['pillars'] for s in p.get('from_sections') or ()}
    truth = {m['id']: where.get(m.get('section')) for m in pkt['members']}

    def respond(task):
        return {'items': [{'id': c['id'], 'name': truth.get(c['id']) or task.packet['names'][0]['name']}
                          for c in task.packet['cards']]}
    return FakeExecutor('glm-4', responder=respond)


# ---------------------------------------------------------------------------
# the pillar-cards line and split_allowed
# ---------------------------------------------------------------------------
def test_a_sectioned_pillar_past_the_split_line_may_split(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    [row] = [r for r in regroup.scan(read_snapshot(root)) if r['kind'] == 'pillar']
    assert row['pillar'] == '大支柱' and row['sections_can_fit'] and row['split_allowed']
    assert row['lines'] == [{'line': 'pillar_cards', 'value': 20, 'limit': 16}]
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    assert pkt['page']['split_allowed'] and pkt['page']['lines']['pillar_split_from'] == 16
    assert pkt['cohesion']['candidates'][0]['groups'][0]['sections'] == list(SECTIONS[:2])
    assert regroup.validate(pkt, split())['decision'] == 'split_pillars'
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=split(), smell=_sorter_for(root, split()),
                      apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'split_pillars' and res['smell']['passed']
    tax = read_snapshot(root).taxonomies['RAG 图谱']
    after = {p['name']: p for p in tax['pillars']}
    assert [s['name'] for s in after['稠密向量与图索引']['sections']] == list(SECTIONS[:2])
    [log] = placement.load_log(root)
    [structure] = log['structure']
    assert structure['change'] == 'split' and structure['cohesion']['ratio'] >= 3
    assert all(a['together'] and a['apart'] and a['cohesion']['size'] == 10 for a in structure['after'])
    assert '本柱讲' in structure['after'][0]['apart']


def test_a_pillar_within_the_split_line_or_without_sections_may_not_split(tmp_path, monkeypatch, lines):
    """The old rule stands below the line: sections can hold the page, so a split is refused. A page past the line
    without sections is sectioned first. A page past what sections can hold may still split (the route past 400)."""
    root, _ids = build_vault(tmp_path)
    monkeypatch.setattr(pagelines, 'PILLAR_SPLIT_FROM', 20)  # 20 cards: within the line
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    assert pkt['page']['sections_can_fit'] and not pkt['page']['split_allowed'] and 'cohesion' not in pkt
    with pytest.raises(AnswerError, match='sections can hold this page'):
        regroup.validate(pkt, split())
    monkeypatch.setattr(pagelines, 'PILLAR_SPLIT_FROM', 16)

    flat, by_subject = build_vault(tmp_path / 'flat', sections=False)
    pkt = regroup.packet_of(read_snapshot(flat), 'rag', '大支柱')
    assert pkt['page']['sections_can_fit'] and not pkt['page']['split_allowed']
    assert {x['line'] for x in pkt['page']['over_line']} == {'pillar_cards', 'ungrouped_items'}
    ids = [m['id'] for m in pkt['members']]
    # the two subjects of the fixture by card id (the packet lists the members in page order, which is learning
    # order, not one subject after the other)
    halves = [by_subject[SECTIONS[0]] + by_subject[SECTIONS[1]], by_subject[SECTIONS[2]] + by_subject[SECTIONS[3]]]
    as_cards = {**split(), 'pillars': [{**p, 'from_sections': [], 'card_ids': halves[k]}
                                         for k, p in enumerate(split()['pillars'])]}
    with pytest.raises(AnswerError, match='sections can hold this page'):
        regroup.validate(pkt, as_cards)
    # sectioning first is open, and the page past pillar_cards is not refused for that line
    regroup.validate(pkt, {'decision': 'section', 'argument': '先按检索方法分节。', 'sections': [
        {'name': name, 'why': f'{name}。', 'card_ids': ids[k * 5:(k + 1) * 5]} for k, name in enumerate(SECTIONS)]})

    monkeypatch.setattr(pagelines, 'GROUP_ITEMS', 3)  # sections hold 18 < 20 cards: the old route
    pkt = regroup.packet_of(read_snapshot(flat), 'rag', '大支柱')
    assert not pkt['page']['sections_can_fit']
    regroup.validate(pkt, as_cards)


def test_an_unsectioned_pillar_past_the_split_line_is_sectioned_first(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path, sections=False)
    page = regroup._page(read_snapshot(root), None, 'rag', '大支柱')
    assert page.items == 20 and not pagelines.split_allowed(page)
    [row] = [r for r in pagelines.over([page])]
    assert row['split_allowed'] is False


# ---------------------------------------------------------------------------
# the reasons of a split
# ---------------------------------------------------------------------------
def test_a_split_without_together_or_apart_is_refused(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    with pytest.raises(AnswerError, match=r'together is missing'):
        regroup.validate(pkt, split(together=False))
    with pytest.raises(AnswerError, match=r'apart is missing'):
        regroup.validate(pkt, split(apart=False))


def test_a_split_without_apart_naming_a_sibling_is_refused(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    with pytest.raises(AnswerError, match='apart names no sibling pillar'):
        regroup.validate(pkt, split(apart='本柱讲索引结构怎样建、怎样调参，另一柱讲别的方法与排序。'))


def test_an_apart_that_only_speaks_of_size_is_refused(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    with pytest.raises(AnswerError, match='speaks only of size'):
        regroup.validate(pkt, split(apart='{other} 的卡太多，篇幅太长，所以拆开方便阅读。'))
    with pytest.raises(AnswerError, match='speaks only of size'):
        regroup.validate(pkt, split(apart='与{other}分开，因为原来的支柱太大。'))
    regroup.validate(pkt, split(apart='{other} 讲多路结果怎样融合排序；本柱讲近似索引的结构与参数。'))


def test_new_pillars_hold_between_the_minimum_and_the_overshoot(tmp_path, monkeypatch, lines):
    root, ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    # one section of five, linked to the rest: too small to stand alone
    with pytest.raises(AnswerError, match='fewer than 8'):
        regroup.validate(pkt, split(groups=((0,), (1, 2, 3))))
    # past the overshoot: cut it by content too
    monkeypatch.setattr(pagelines, 'PILLAR_OVERSHOOT', 12)
    with pytest.raises(AnswerError, match='more than 12'):
        regroup.validate(pkt, split(groups=((0,), (1, 2, 3))))
    monkeypatch.setattr(pagelines, 'PILLAR_OVERSHOOT', 18)
    # past the split line but within the overshoot: the argument names it and says why it stays whole
    monkeypatch.setattr(pagelines, 'PILLAR_SPLIT_FROM', 9)
    monkeypatch.setattr(pagelines, 'PILLAR_MIN', 4)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    with pytest.raises(AnswerError, match='why it is not split further'):
        regroup.validate(pkt, split())
    plan = split()
    plan['argument'] += '稠密向量与图索引和词法检索与融合排序各是一体的内容，不再拆。'
    regroup.validate(pkt, plan)


def test_a_small_pillar_of_whole_sections_with_no_relation_to_the_rest_may_stand(tmp_path, monkeypatch, lines):
    root, ids = build_vault(tmp_path, island=True)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    plan = split()
    plan['pillars'].append({'name': '孤立的小专题', 'why': '一个和别处都不相连的小专题。', 'from_sections': ['孤立节'],
                            'together': '三张卡讲同一个小专题，彼此相连。',
                            'apart': '稠密向量与图索引讲索引结构，本柱讲一个和索引无关的小专题。'})
    regroup.validate(pkt, copy.deepcopy(plan))  # 3 cards < 8, but the whole section and linked to nothing else
    plan['pillars'][2] = {**plan['pillars'][2], 'from_sections': [], 'card_ids': ids['孤立节'][:2]}
    plan['pillars'][1]['card_ids'] = ids['孤立节'][2:]
    with pytest.raises(AnswerError, match="'孤立的小专题' would hold 2 cards, fewer than 8"):
        regroup.validate(pkt, plan)  # part of a section: not a subject of its own


# ---------------------------------------------------------------------------
# the cohesion check
# ---------------------------------------------------------------------------
def test_a_split_below_the_cohesion_ratio_is_refused(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    through = split(groups=((0, 2), (1, 3)))  # each new pillar takes one section of each subject
    with pytest.raises(AnswerError, match=r'the cut runs through linked cards: cohesion [0-9.]+ < 3'):
        regroup.validate(pkt, through)
    regroup.validate(pkt, split())  # along the subjects: passes


def test_a_split_below_the_cohesion_ratio_is_only_reported_when_relations_are_sparse(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path, dense=False)  # 7 relations among 20 cards
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    assert pkt['cohesion']['sparse']
    out = regroup.validate(pkt, split(groups=((0, 2), (1, 3))))
    assert any('reported only' in f for f in out['program_fixes'])


# ---------------------------------------------------------------------------
# section order (check 6)
# ---------------------------------------------------------------------------
def test_sections_are_put_in_learning_order_and_the_move_is_listed(tmp_path, monkeypatch, lines):
    root, ids = build_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    answer = {'decision': 'section', 'argument': '四节，按检索方法分。', 'sections': [
        {'name': SECTIONS[1], 'why': '图索引。', 'from_sections': [SECTIONS[1]]},
        {'name': SECTIONS[0], 'why': '向量。', 'from_sections': [SECTIONS[0]]},
        {'name': SECTIONS[2], 'why': '词法。', 'from_sections': [SECTIONS[2]]},
        {'name': SECTIONS[3], 'why': '融合。', 'from_sections': [SECTIONS[3]]}]}
    out = regroup.validate(pkt, answer)
    # three relations say the cards of the first section come before those of the second, none the other way
    assert [s['name'] for s in out['sections']] == list(SECTIONS)
    assert any(f"{SECTIONS[1]!r} moved after {SECTIONS[0]!r}" in f for f in out['program_fixes'])


# ---------------------------------------------------------------------------
# a review that finds the content one piece
# ---------------------------------------------------------------------------
def test_a_review_saying_one_piece_falls_back_to_sections_and_records_keep(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    asked = []

    def produce(task):
        asked.append(task.step)
        return split()

    def review(task):
        return {'items': [{'id': 'regroup', 'decision': 'revise',
                           'reason': '两柱讲的是同一个检索流程的前后步，内容一体，改分节。'}]}

    res = regroup.run(root, domain='rag', pillar='大支柱', producer=FakeExecutor('deepseek-chat', responder=produce),
                      reviewer=FakeExecutor('glm-4', responder=review), apply_changes=True)
    assert asked == ['produce']  # no repair round: the program settles it
    assert res['status'] == 'applied'
    assert res['regroup']['decision'] == 'section' and res['regroup']['proposed'] == 'split_pillars'
    tax = read_snapshot(root).taxonomies['RAG 图谱']
    assert {p['name'] for p in tax['pillars']} == {'大支柱', '评估'}
    big = next(p for p in tax['pillars'] if p['name'] == '大支柱')
    assert [s['name'] for s in big['sections']] == list(SECTIONS)  # the page's sections, group by group
    [log] = placement.load_log(root)
    [keep] = log['keep_records']
    assert keep['pillar'] == '大支柱' and keep['revisit_when'] and '内容一体' in keep['reason']


def test_a_review_that_revises_for_another_reason_still_asks_for_a_repair(tmp_path, monkeypatch, lines):
    root, _ids = build_vault(tmp_path)
    plan = split()
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    assert regroup.settles(pkt, plan, {'items': [{'id': 'regroup', 'decision': 'revise', 'reason': 'one piece'}]})
    assert not regroup.settles(pkt, plan, {'items': [{'id': 'regroup', 'decision': 'revise', 'reason': '名字不清'}]})
    assert not regroup.settles(pkt, plan, {'items': [{'id': 'regroup', 'decision': 'accept', 'reason': '内容一体'}]})
    section = {'decision': 'section', 'argument': '分节。', 'sections': []}
    assert not regroup.settles(pkt, section, {'items': [{'id': 'regroup', 'decision': 'revise', 'reason': '内容一体'}]})


# ---------------------------------------------------------------------------
# the home page
# ---------------------------------------------------------------------------
def build_home_vault(tmp_path: Path, n: int = 10) -> Path:
    """A vault of ``n`` domains in one track, each with one pillar of one card."""
    root = (tmp_path / 'h').resolve()
    (root / '20_MOCs/_pillars').mkdir(parents=True)
    (root / '_data/secondbrain').mkdir(parents=True)
    notes, domains = [], {}
    for i in range(1, n + 1):
        d = f'd{i:02d}'
        domains[d] = {'moc': f'图谱{i:02d}', 'question': f'领域{i:02d}问什么？'}
        notes.append(_card(root, f'kc_{d}', f'领域卡{i:02d}', d, '基础', []))
        (root / f'20_MOCs/_pillars/图谱{i:02d}.yaml').write_text(json.dumps(
            {'title': f'图谱{i:02d}', 'narrative': '叙事。', 'pillars': [{'name': '基础', 'order': 1, 'why': '入门。'}]},
            ensure_ascii=False), encoding='utf-8')
    catalog = {'schema': 'secondbrain-catalog/1', 'language': 'zh',
               'tracks': [{'id': 'main', 'title': '全部', 'domains': list(domains)}], 'domains': domains,
               'relation_types': ['depends_on', 'required_by'],
               'inverse_relations': {'depends_on': 'required_by', 'required_by': 'depends_on'}, 'domain_relations': {}}
    (root / '_data/secondbrain/catalog.json').write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    (root / '_data/notes_registry.json').write_text(json.dumps({'notes': notes}, ensure_ascii=False), encoding='utf-8')
    return root


def home_plan(groups):
    return {'decision': 'section', 'argument': '按学科大类分组，先基础后应用。',
            'groups': [{'name': name, 'why': f'{name}相关的领域。', 'domains': list(ds)} for name, ds in groups]}


THREE = (('图像与视觉', ('d01', 'd02', 'd03', 'd04')), ('语言与模型', ('d05', 'd06', 'd07')),
         ('系统与工程', ('d08', 'd09', 'd10')))


def test_a_home_page_past_nine_domains_in_a_track_is_listed(tmp_path):
    root = build_home_vault(tmp_path)
    [row] = regroup.scan_home(read_snapshot(root))
    assert row['kind'] == 'home' and row['lines'] == [{'line': 'track_items', 'group': '全部', 'value': 10, 'limit': 9}]
    status = service.Service(root).status()
    assert [r['command'] for r in status['pages']['over_line'] if r['kind'] == 'home'] == ['sb regroup --home']
    small = build_home_vault(tmp_path / 'small', n=9)
    assert regroup.scan_home(read_snapshot(small)) == []


def test_home_grouping_places_every_domain_exactly_once_in_three_to_nine_groups(tmp_path):
    root = build_home_vault(tmp_path)
    pkt = regroup.packet_of(read_snapshot(root), None, None, home=True)
    assert [d['id'] for d in pkt['domains']] == [f'd{i:02d}' for i in range(1, 11)]
    assert pkt['domains'][0]['pillars'] == ['基础'] and pkt['domains'][0]['members'] == 1
    regroup.validate(pkt, home_plan(THREE))
    missing = (THREE[0], THREE[1], ('系统与工程', ('d08', 'd09')))
    with pytest.raises(AnswerError, match=r"missing 1: \['d10'\]"):
        regroup.validate(pkt, home_plan(missing))
    twice = (THREE[0], THREE[1], ('系统与工程', ('d08', 'd09', 'd10', 'd01')))
    with pytest.raises(AnswerError, match='more than one group'):
        regroup.validate(pkt, home_plan(twice))
    with pytest.raises(AnswerError, match='3-9 groups, not 2'):
        regroup.validate(pkt, home_plan((THREE[0], ('其余', tuple(f'd{i:02d}' for i in range(5, 11))))))
    with pytest.raises(AnswerError, match='3-9 groups, not 10'):
        regroup.validate(pkt, home_plan(tuple((f'组{i}', (f'd{i:02d}',)) for i in range(1, 11))))
    with pytest.raises(AnswerError, match='catch-all'):
        regroup.validate(pkt, home_plan((THREE[0], THREE[1], ('其他', ('d08', 'd09', 'd10')))))
    with pytest.raises(AnswerError, match='decision must be one of'):
        regroup.validate(pkt, split())


def test_home_grouping_rewrites_tracks_only(tmp_path):
    root = build_home_vault(tmp_path)
    before = json.loads((root / '_data/secondbrain/catalog.json').read_text(encoding='utf-8'))
    res = regroup.run(root, home=True, plan_spec=home_plan(THREE), apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'section'
    after = json.loads((root / '_data/secondbrain/catalog.json').read_text(encoding='utf-8'))
    assert {k: v for k, v in after.items() if k != 'tracks'} == {k: v for k, v in before.items() if k != 'tracks'}
    assert [(t['id'], t['title'], t['domains']) for t in after['tracks']] == [
        ('t1', '图像与视觉', ['d01', 'd02', 'd03', 'd04']), ('t2', '语言与模型', ['d05', 'd06', 'd07']),
        ('t3', '系统与工程', ['d08', 'd09', 'd10'])]
    home = (root / 'HOME.md').read_text(encoding='utf-8')
    assert all(f'## {name}' in home for name, _ in THREE) and '## 全部' not in home
    assert regroup.scan_home(read_snapshot(root)) == []
    [log] = placement.load_log(root)
    assert log['structure'][0]['change'] == 'home_groups'


def test_home_keep_and_the_cli_home_scan(tmp_path, capsys):
    root = build_home_vault(tmp_path)
    assert cli.main(['--vault', str(root), 'regroup', '--home', '--scan']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['count'] == 1 and out['over_line'][0]['kind'] == 'home'
    keep = {'decision': 'keep', 'argument': '十个领域还算好扫，先不分组。', 'revisit_when': '领域多于十二个时'}
    res = regroup.run(root, home=True, plan_spec=keep, apply_changes=True)
    assert res['decision'] == 'keep'
    [log] = placement.load_log(root)
    assert log['keep_records'][0]['page'] == 'home'
