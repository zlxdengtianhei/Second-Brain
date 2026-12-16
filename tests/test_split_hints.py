"""The owner's hints for regroup splits (:mod:`secondbrain.split_hints`): the file is read, what it says about a page
goes into the regroup packet and the prompts, a cut that breaks a hint is refused (naming the hint), terms found
nowhere are reported, and without the file the packet is as it was.

The vault is the one of ``test_regroup_split``: a pillar of four sections, two by two linked (``向量节``,
``图索引节`` | ``词法节``, ``融合节``), where the one cut the relations allow takes the first two sections together."""
from __future__ import annotations

import json

import pytest

from secondbrain import cli, regroup, runner, split_hints
from secondbrain.executors.fake import FakeExecutor
from secondbrain.schemas import AnswerError
from secondbrain.vault import read_snapshot
from tests.test_regroup_split import SECTIONS, _sorter_for, build_vault, lines, split  # noqa: F401

HINTS = '_data/secondbrain/regroup_hints.md'


def write_hints(root, *items):
    text = '# 拆分偏好\n\n这里写我自己的看法。\n\n' + ''.join(f'{x}\n' for x in items)
    (root / HINTS).write_text(text, encoding='utf-8')


def packet(root):
    return regroup.packet_of(read_snapshot(root), 'rag', '大支柱')


def test_the_file_is_read_by_list_items_in_either_language():
    hints, unread = split_hints.parse('# 标题\n\n说明文字，不读。\n- together: 甲, 乙\n- 单拆：丙、丁\n'
                                      '* 放一起：戊，己\n- 随手记的一条\n- together: 只有一个\n- alone:\n')
    assert hints == [{'line': 4, 'kind': 'together', 'terms': ['甲', '乙']},
                     {'line': 5, 'kind': 'alone', 'terms': ['丙', '丁']},
                     {'line': 6, 'kind': 'together', 'terms': ['戊', '己']}]
    assert unread == [7, 8, 9]


def test_without_a_hints_file_the_packet_and_the_checks_are_as_before(tmp_path, lines):  # noqa: F811
    root, _ids = build_vault(tmp_path)
    before = packet(root)
    assert 'owner_hints' not in before
    assert regroup.validate(before, split())['decision'] == 'split_pillars'
    write_hints(root, '- together: 不在这一页的主题, 另一个不在的')
    after = packet(root)
    assert after['owner_hints'] == []  # the file is there, nothing in it is about this page
    assert {k: v for k, v in after.items() if k != 'owner_hints'} == before
    assert regroup.job_id_of(after) != regroup.job_id_of(before)


def test_what_a_hint_names_on_the_page_goes_into_the_packet(tmp_path, lines):  # noqa: F811
    root, ids = build_vault(tmp_path)
    write_hints(root, '- together: 图索引, 词法', '- alone: 卡00')
    hints = packet(root)['owner_hints']
    assert hints[0] == {'line': 5, 'kind': 'together', 'terms': ['图索引', '词法'],
                        'on_page': {'图索引': {'sections': ['图索引节'], 'cards': ids['图索引节']},
                                    '词法': {'sections': ['词法节'], 'cards': ids['词法节']}}}
    # no section name holds it: the cards whose title does
    assert hints[1]['on_page'] == {'卡00': {'cards': [ids['向量节'][0]]}}


def test_a_cut_that_breaks_a_together_hint_is_refused_naming_it(tmp_path, lines):  # noqa: F811
    root, _ids = build_vault(tmp_path)
    write_hints(root, '- 放一起：图索引、词法')
    with pytest.raises(AnswerError, match='together: 图索引, 词法" \\(line 5 of the hints file\\) is broken'):
        regroup.validate(packet(root), split())
    write_hints(root, '- together: 向量, 图索引')
    assert regroup.validate(packet(root), split())['decision'] == 'split_pillars'


def test_a_cut_that_breaks_an_alone_hint_is_refused_naming_it(tmp_path, lines):  # noqa: F811
    root, _ids = build_vault(tmp_path)
    write_hints(root, '- 单拆：向量')
    with pytest.raises(AnswerError, match='alone: 向量" \\(line 5 of the hints file\\) is broken: .* also holds 5 '
                                          'other cards'):
        regroup.validate(packet(root), split())
    write_hints(root, '- alone: 向量, 图索引')
    assert regroup.validate(packet(root), split())['decision'] == 'split_pillars'
    # a section answer cuts no pillar: the hints do not bind it
    section = {'decision': 'section', 'argument': '先分节，内容还不必拆。',
               'sections': [{'name': n, 'why': f'{n}。', 'from_sections': [n]} for n in SECTIONS]}
    write_hints(root, '- 单拆：向量')
    assert regroup.validate(packet(root), section)['decision'] == 'section'


def test_a_model_that_breaks_a_hint_is_told_which_and_asked_again(tmp_path, lines):  # noqa: F811
    root, _ids = build_vault(tmp_path, dense=False)  # few relations: the cohesion of a cut is only reported
    write_hints(root, '- together: 向量, 词法')
    good = split(groups=((0, 2), (1, 3)))
    asked = []

    def produce(task):
        asked.append((task.packet.get('owner_hints'), task.prompt))
        return split() if len(asked) == 1 else good

    def review(task):
        assert task.packet['input']['owner_hints'][0]['terms'] == ['向量', '词法']
        return {'items': [{'id': 'regroup', 'decision': 'accept', 'reason': '照主人的偏好切。'}]}

    job = regroup.prepare(root, domain='rag', pillar='大支柱')
    runner.run_job(root, job['job_id'], producer=FakeExecutor('deepseek-chat', responder=produce),
                   reviewer=FakeExecutor('glm-4', responder=review), apply=False)
    assert len(asked) == 2 and asked[0][0][0]['kind'] == 'together'
    assert 'together: 向量, 词法" (line 5 of the hints file) is broken' in asked[1][1]
    assert 'is broken' not in asked[0][1]


def test_the_prompts_tell_the_writer_and_the_reviewer_about_the_hints():
    assert 'owner_hints' in runner.prompt('regroup.md') and 'owner_hints' in runner.prompt('review_regroup.md')


def test_the_writer_and_the_reviewer_are_told_the_same_split_condition():
    # the program lets a sectioned pillar past the split line split although sections could hold it
    # (`split_allowed`); a reviewer told "only when sections cannot hold the page" would send that split back
    for name in ('regroup.md', 'review_regroup.md'):
        text = ' '.join(runner.prompt(name).split())
        assert '`split_pillars`' in text and 'split_allowed` is true' in text, name
    review = ' '.join(runner.prompt('review_regroup.md').split())
    assert 'which are only for a page sections cannot hold' not in review


def test_a_topic_of_a_four_level_pillar_is_found_by_its_name(tmp_path):
    # the example vault files its cards by topic, no sections: a hint naming a topic points at its cards
    import shutil
    from pathlib import Path
    root = shutil.copytree(Path(__file__).resolve().parents[1] / 'examples' / 'vault-zh', tmp_path / 'v')
    write_hints(root, '- alone: 练习设计')
    rep = split_hints.report(read_snapshot(root))
    assert rep['not_found'] == []
    [term] = rep['terms']
    assert [(p['pillar'], p['by'], p['sections']) for p in term['pages']] == [('学习策略', 'section', ['练习设计'])]


def test_terms_found_nowhere_are_reported_by_status_and_the_scan(tmp_path, lines, capsys):  # noqa: F811
    root, _ids = build_vault(tmp_path)

    def sb(*argv):
        assert cli.main(['--vault', str(root), *argv]) == 0
        return json.loads(capsys.readouterr().out)
    assert 'regroup_hints' not in sb('status') and 'hints' not in sb('regroup', '--scan')
    write_hints(root, '- together: 向量, 没有这个主题', '- alone: 卡12', '- 一条写错的')
    status = sb('status')
    assert {k: v for k, v in status['regroup_hints'].items() if k != 'terms'} == {
        'path': HINTS, 'hints': 2, 'not_found': [{'line': 5, 'term': '没有这个主题'}], 'unread': [7]}
    assert [t['pages'] for t in status['regroup_hints']['terms'] if t['term'] == '没有这个主题'] == [[]]
    assert 'regroup_hints_hint' in status
    assert sb('regroup', '--scan')['hints'] == status['regroup_hints']


def test_status_and_the_scan_say_where_each_term_points_by_section_or_by_title(tmp_path, lines, capsys):  # noqa: F811
    # a short term that no section name holds names cards by title, on this page and on others: the owner sees where
    root, ids = build_vault(tmp_path)

    def sb(*argv):
        assert cli.main(['--vault', str(root), *argv]) == 0
        return json.loads(capsys.readouterr().out)
    write_hints(root, '- together: 向量, 评估', '- alone: 向量节')
    status = sb('status')
    assert 'regroup_hints_title_hint' in status
    assert status['regroup_hints']['terms'] == [
        {'line': 5, 'term': '向量', 'pages': [{'domain': 'rag', 'pillar': '大支柱', 'by': 'section',
                                              'sections': ['向量节'], 'cards': 5}]},
        {'line': 5, 'term': '评估', 'pages': [{'domain': 'rag', 'pillar': '评估', 'by': 'title', 'cards': 2}]},
        {'line': 6, 'term': '向量节', 'pages': [{'domain': 'rag', 'pillar': '大支柱', 'by': 'section',
                                                'sections': ['向量节'], 'cards': 5}]}]
    assert sb('regroup', '--scan')['hints'] == status['regroup_hints']
    write_hints(root, '- alone: 卡1')  # 卡10-卡14 on the big page, 评估卡1 on the other: both by title
    terms = sb('status')['regroup_hints']['terms']
    assert terms == [{'line': 5, 'term': '卡1', 'pages': [
        {'domain': 'rag', 'pillar': '大支柱', 'by': 'title', 'cards': 5},
        {'domain': 'rag', 'pillar': '评估', 'by': 'title', 'cards': 1}]}]
    # the same reading as the packet of the page (what the writer is held to)
    assert len(packet(root)['owner_hints'][0]['on_page']['卡1']['cards']) == 5
    write_hints(root, '- alone: 向量节')
    assert 'regroup_hints_title_hint' not in sb('status')  # by section only: no hint
