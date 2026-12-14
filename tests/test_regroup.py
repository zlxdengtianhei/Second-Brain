"""Tests for closed-loop `secondbrain.regroup` (pages past their lines) and the `sb regroup` CLI."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from secondbrain import (
    cards as cardfmt,
    cli,
    jobs,
    placement,
    pagelines,
    pointers as pointer_store,
    regroup,
    service,
)
from secondbrain import gates
from secondbrain.executors.fake import FakeExecutor
from secondbrain.schemas import AnswerError
from secondbrain.vault import read_snapshot


def _build_regroup_vault(tmp_path: Path, monkeypatch, *, home_cards: int = 8, ptr_cards: int = 2) -> Path:
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    root = (tmp_path / 'v').resolve()
    (root / '10_Knowledge/rag').mkdir(parents=True)
    (root / '10_Knowledge/databases').mkdir(parents=True)
    (root / '20_MOCs/_pillars').mkdir(parents=True)
    (root / '_data/secondbrain').mkdir(parents=True)

    notes = []
    # Home cards in rag / 大支柱
    for i in range(1, home_cards + 1):
        cid = f'kc_rag_{i:02d}'
        title = f'检索索引卡{i:02d}'
        rel_target = f'kc_rag_{i - 1:02d}' if i > 1 and i != (home_cards // 2 + 1) else None
        rel_block = f'relations:\n  - type: depends_on\n    target: {rel_target}\n' if rel_target else 'relations: []\n'
        raw = (
            f'---\nid: {cid}\ntitle: {title}\nkind: mechanism\ndomain: rag\n'
            f'pillar: 大支柱\ntags: [review, flashcards/rag]\n{rel_block}'
            f'status: confirmed\ncreated: 2026-11-01\n---\n'
            f'## 本质\n{title} 的核心机制说明。\n\n## 命题\n- P1. 命题 {i}。\n\n## 复习卡\n问 {i}？::答 {i}。\n'
        )
        rel_path = f'10_Knowledge/rag/{title}.md'
        (root / rel_path).write_text(raw, encoding='utf-8')
        notes.append({'id': cid, 'path': rel_path, 'title': title, 'domain': 'rag', 'pillar': '大支柱'})

    # External cards in databases mounted via pointers into rag / 大支柱
    ptr_rows = []
    for j in range(1, ptr_cards + 1):
        cid = f'kc_db_{j:02d}'
        title = f'数据库索引卡{j:02d}'
        raw = (
            f'---\nid: {cid}\ntitle: {title}\nkind: mechanism\ndomain: databases\n'
            f'pillar: 存储索引\ntags: [review, flashcards/databases]\nrelations: []\n'
            f'status: confirmed\ncreated: 2026-11-01\n---\n'
            f'## 本质\n{title} 的存储索引说明。\n\n## 命题\n- P1. 存储命题 {j}。\n\n## 复习卡\n存问 {j}？::存答 {j}。\n'
        )
        rel_path = f'10_Knowledge/databases/{title}.md'
        (root / rel_path).write_text(raw, encoding='utf-8')
        notes.append({'id': cid, 'path': rel_path, 'title': title, 'domain': 'databases', 'pillar': '存储索引'})
        ptr_rows.append(pointer_store.make_row('rag', '大支柱', cid, at='2026-12-04T12:00:00Z', job_id='seed'))

    catalog = {
        'schema': 'secondbrain-catalog/1',
        'language': 'zh',
        'tracks': [{'id': 't1', 'title': '核心', 'domains': ['rag', 'databases']}],
        'domains': {
            'rag': {'moc': 'RAG 图谱', 'question': '如何构建检索增强生成？'},
            'databases': {'moc': '数据库图谱', 'question': '如何高效索引数据？'},
        },
        'relation_types': ['depends_on', 'required_by', 'similar_to', 'part_of'],
        'inverse_relations': {'depends_on': 'required_by', 'required_by': 'depends_on',
                              'similar_to': 'similar_to', 'part_of': 'part_of'},
        'domain_relations': {},
    }
    (root / '_data/secondbrain/catalog.json').write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    (root / '20_MOCs/_pillars/RAG 图谱.yaml').write_text(
        json.dumps({
            'title': 'RAG 图谱', 'narrative': 'RAG 叙事。',
            'pillars': [
                {'name': '大支柱', 'order': 1, 'why': '覆盖检索与索引。'},
                {'name': '评估', 'order': 2, 'why': '如何评估质量。'},
            ],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '20_MOCs/_pillars/数据库图谱.yaml').write_text(
        json.dumps({
            'title': '数据库图谱', 'narrative': '数据库叙事。',
            'pillars': [{'name': '存储索引', 'order': 1, 'why': '底层索引结构。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '_data/notes_registry.json').write_text(json.dumps({'notes': notes}, ensure_ascii=False), encoding='utf-8')
    (root / '_data/secondbrain/pointers.jsonl').write_bytes(pointer_store.dump(ptr_rows))
    return root


@pytest.fixture(autouse=True)
def small_lines(monkeypatch):
    """Lines small enough for a vault of ten cards: unheaded pages up to 4 items, 2 headings of 3 (capacity 6)."""
    monkeypatch.setattr(pagelines, 'UNGROUPED_ITEMS', 4)
    monkeypatch.setattr(pagelines, 'HEADINGS', 2)
    monkeypatch.setattr(pagelines, 'GROUP_ITEMS', 3)
    monkeypatch.setattr(pagelines, 'GROUP_FILL', 1.0)
    monkeypatch.setattr(pagelines, 'PILLAR_MIN', 1)  # a new pillar of a ten-card vault holds a few cards
    monkeypatch.setattr(pagelines, 'SPLIT_COHESION_RATIO', 0.0)  # the cohesion check has its own tests


def reasoned(plan):
    """``plan`` (a split) with the reasons a split gives for each new pillar: why its cards belong together
    (``together``) and how it differs from a sibling it names (``apart``)."""
    pillars = plan['pillars']
    for p in pillars:
        sib = next(q for q in pillars if q is not p)
        p.setdefault('together', f'这几张卡都回答同一个问题：{p["why"]}')
        p.setdefault('apart', f'{sib["name"]} 讲的是{sib["why"].rstrip("。")}；本柱讲{p["why"]}')
    return plan


def sorter(groups):
    """A smell-check model that files each card under the name ``groups`` gives it (``{card id: name}``)."""
    def respond(task):
        return {'items': [{'id': c['id'], 'name': groups.get(c['id'], task.packet['names'][0]['name'])}
                          for c in task.packet['cards']]}
    return FakeExecutor('glm-4', responder=respond)


def split_plan(ids):
    return reasoned({
        'decision': 'split_pillars',
        'argument': '前半部分是向量近似索引，后半部分是稀疏检索与混合排重，各自独立成支柱。',
        'pillars': [
            {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': ids[:5]},
            {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': ids[5:]},
        ],
    })


def test_scan_lists_pages_past_their_lines_worst_first(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=8, ptr_cards=2)
    rows = regroup.scan(read_snapshot(root))
    pillar_rows = [r for r in rows if r['kind'] == 'pillar']
    assert [(r['domain'], r['pillar'], r['items'], r['headings']) for r in pillar_rows] == [('rag', '大支柱', 10, 2)]
    assert pillar_rows[0]['lines'] == [{'line': 'group_items', 'group': None, 'value': 8, 'limit': 3}]
    assert pillar_rows[0]['sections_can_fit'] is False


def test_validate_rejects_catchall_missing_pointers_skipped_steps_and_pages_still_past_a_line(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=2)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    all_ids = [m['id'] for m in pkt['members']]
    assert len(all_ids) == 8 and not pkt['page']['sections_can_fit']

    bad_other = reasoned({**split_plan(all_ids), 'pillars': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': all_ids[:4]},
        {'name': '其他概念', 'why': '其余内容。', 'card_ids': all_ids[4:]}]})
    with pytest.raises(AnswerError, match='catch-all'):
        regroup.validate(pkt, bad_other)
    home_only = [m['id'] for m in pkt['members'] if m['via'] == 'home']
    with pytest.raises(AnswerError, match='missing'):
        regroup.validate(pkt, split_plan(home_only))
    with pytest.raises(AnswerError, match='revisit_when'):
        regroup.validate(pkt, {'decision': 'keep', 'argument': '概念紧密耦合，暂不拆分。'})
    # a split whose new pillar holds more than sections can hold is refused (7 > 2 x 3); one past a line is not
    with pytest.raises(AnswerError, match='more than sections can hold'):
        regroup.validate(pkt, reasoned({**split_plan(all_ids), 'pillars': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': home_only + all_ids[:1]},
            {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': all_ids[1:2]}]}))
    regroup.validate(pkt, reasoned({**split_plan(all_ids), 'pillars': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': home_only[:5]},
        {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': home_only[5:] + all_ids[:2]}]}))

    small = _build_regroup_vault(tmp_path / 'small', monkeypatch, home_cards=5, ptr_cards=0)
    pkt = regroup.packet_of(read_snapshot(small), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    assert pkt['page']['sections_can_fit'] and pkt['page']['over_line']
    with pytest.raises(AnswerError, match='sections can hold this page'):
        regroup.validate(pkt, reasoned({**split_plan(ids), 'pillars': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
            {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[3:]}]}))
    with pytest.raises(AnswerError, match='sectioned page would still be past its lines'):
        regroup.validate(pkt, {'decision': 'section', 'argument': '按检索方法分成小节。', 'sections': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:4]}]})
    regroup.validate(pkt, {'decision': 'section', 'argument': '按检索方法分成小节。', 'sections': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
        {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[3:]}]})


def test_a_section_decision_changes_only_the_taxonomy_and_logs_the_structure(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=0)
    cards_before = {p.name: p.read_bytes() for p in (root / '10_Knowledge').rglob('*.md')}
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    plan = {'decision': 'section', 'argument': '按检索方法分成两节，先学向量索引。', 'sections': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
        {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[3:]}]}
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'section' and res['moves'] == 0
    assert {p.name: p.read_bytes() for p in (root / '10_Knowledge').rglob('*.md')} == cards_before
    tax = read_snapshot(root).taxonomies['RAG 图谱']
    big = next(p for p in tax['pillars'] if p['name'] == '大支柱')
    assert [(s['name'], len(s['cards'])) for s in big['sections']] == [('向量索引', 3), ('稀疏检索', 2)]
    page = next((root / '20_MOCs' / 'RAG 图谱').glob('01*--01.md')).read_text(encoding='utf-8')
    assert '## 向量索引' in page and '## 稀疏检索' in page
    [row] = placement.load_log(root)
    assert row['structure'][0]['change'] == 'sections' and row['structure'][0]['pillar'] == '大支柱'
    assert not [r for r in regroup.scan(read_snapshot(root)) if r['kind'] == 'pillar']


def test_regroup_closed_loop_split_passes_the_smell_check_and_moves_pointers(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=2)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}
    ids = [m['id'] for m in regroup.packet_of(snap0, 'rag', '大支柱')['members']]
    plan = reasoned({**split_plan(ids), 'pillars': [
        {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': ids[:3]},
        {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': ids[3:]}]})
    truth = {cid: p['name'] for p in plan['pillars'] for cid in p['card_ids']}

    def producer(task):
        return plan

    def reviewer(task):
        return {'items': [{'id': 'regroup', 'decision': 'accept', 'reason': '分组语义清晰，覆盖全部正本与指针成员。'}]}

    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    preview = regroup.run(root, domain='rag', pillar='大支柱', producer=FakeExecutor('deepseek-chat', responder=producer),
                          reviewer=FakeExecutor('glm-4', responder=reviewer), smell=sorter(truth), apply_changes=False)
    assert preview['status'] in ('reviewed', 'planned')
    assert {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()} == before

    res = regroup.run(root, domain='rag', pillar='大支柱', producer=FakeExecutor('deepseek-chat', responder=producer),
                      reviewer=FakeExecutor('glm-4', responder=reviewer), smell=sorter(truth), apply_changes=True)
    assert res['status'] == 'applied'
    assert res['regroup']['decision'] == 'split_pillars' and res['regroup']['smell']['passed']
    assert res['regroup']['moves'] == 5 and res['regroup']['pointer_moves'] == 2
    snap1 = read_snapshot(root)
    ptrs1 = pointer_store.load(root)
    assert len(ptrs1) == 2 and all(r['pillar'] in {'向量近似索引', '稀疏与混合检索'} for r in ptrs1)
    assert placement.verify_invariants(snap1, ptrs1, before_digests=digests0, expected_card_ids=snap0.cards) == []
    assert placement.resolve_pillar(root, 'rag', '大支柱', card_id='kc_db_01') in {'向量近似索引', '稀疏与混合检索'}


def test_names_that_fail_the_smell_check_become_sections_or_keep(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=2)
    ids = [m['id'] for m in regroup.packet_of(read_snapshot(root), 'rag', '大支柱')['members']]
    plan = reasoned({**split_plan(ids), 'pillars': [
        {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': ids[:3]},
        {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': ids[3:]}]})
    swapped = {cid: ('稀疏与混合检索' if cid in ids[:3] else '向量近似索引') for cid in ids}
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=sorter(swapped), apply_changes=True)
    # 7 members cannot fit as sections of 3 and 4: keep, with the smell check recorded
    assert res['proposed'] == 'split_pillars' and res['decision'] == 'keep'
    assert res['smell']['score'] == 0.0 and not res['smell']['passed']
    assert res['smell']['usage'] == {'input_tokens': 0, 'output_tokens': 0}  # the smell call's tokens are counted
    [row] = placement.load_log(root)
    assert row['keep_records'][0]['smell']['score'] == 0.0
    assert {p['name'] for p in read_snapshot(root).taxonomies['RAG 图谱']['pillars']} == {'大支柱', '评估'}


def test_a_failed_smell_check_keeps_the_groups_as_sections_when_they_fit(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=0)
    monkeypatch.setattr(pagelines, 'HEADINGS', 3)   # capacity 9: sections could hold 6 ...
    monkeypatch.setattr(pagelines, 'GROUP_ITEMS', 3)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    plan = reasoned({**split_plan(ids), 'pillars': [
        {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': ids[:3]},
        {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': ids[3:]}]})
    smell = {'score': 0.5, 'threshold': 0.8, 'passed': False, 'sampled': 6, 'correct': 3, 'model': 'glm-4'}
    out = regroup.fallback(pkt, plan, smell)
    assert out['decision'] == 'section' and [s['name'] for s in out['sections']] == ['向量近似索引', '稀疏与混合检索']
    assert 'smell check' in out['argument']


def test_regroup_keep_decision_and_cli_scan_and_plan(tmp_path, monkeypatch, capsys):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=2)
    assert cli.main(['--vault', str(root), 'regroup', '--scan']) == 0
    scanned = json.loads(capsys.readouterr().out)
    assert scanned['count'] >= 1 and scanned['over_line'][0]['items'] == 8
    keep_plan = {
        'decision': 'keep',
        'argument': '该支柱下 8 个成员同属同一检索闭环，拆分会割裂先修关系。',
        'revisit_when': '当成员总数达到 65 或引入独立分布式集群章节时重看。',
    }
    plan_file = tmp_path / 'keep.json'
    plan_file.write_text(json.dumps(keep_plan, ensure_ascii=False), encoding='utf-8')
    assert cli.main(['--vault', str(root), 'regroup', '--domain', 'rag', '--pillar', '大支柱',
                     '--plan', str(plan_file), '--apply']) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'applied' and out['decision'] == 'keep'
    log_rows = placement.load_log(root)
    assert len(log_rows) == 1 and log_rows[0]['keep_records'][0]['pillar'] == '大支柱'


def test_regroup_new_domain_decision_creates_domain_in_the_source_track(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=1)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}
    moved = ['kc_rag_01', 'kc_rag_02', 'kc_db_01']
    nd_plan = {
        'decision': 'new_domain',
        'argument': '向量索引与底层数据结构已形成独立领域，拆出 vector-index 领域。',
        'new_domain': {
            'slug': 'vector-index', 'moc': '向量索引图谱', 'question': '向量索引数据结构如何权衡召回与延迟？',
            'pillars': [{'name': '图与量化索引', 'why': '向量近似检索核心结构。', 'card_ids': moved}],
        },
    }
    truth = {cid: ('图与量化索引' if cid in moved else '大支柱') for cid in [c for c in snap0.cards]}
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=nd_plan, smell=sorter(truth),
                      apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'new_domain' and res['smell']['passed']
    snap1 = read_snapshot(root)
    ptrs1 = pointer_store.load(root)
    assert 'vector-index' in snap1.catalog['domains']
    assert any('vector-index' in t['domains'] and 'rag' in t['domains'] for t in snap1.catalog['tracks'])
    assert snap1.cards['kc_rag_01'].domain == 'vector-index'
    assert any(r['domain'] == 'vector-index' and r['into'] == 'kc_db_01' for r in ptrs1)
    assert placement.verify_invariants(snap1, ptrs1, before_digests=digests0, expected_card_ids=snap0.cards) == []


def test_a_map_page_is_grouped_and_empty_entries_retire(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=3, ptr_cards=0)
    monkeypatch.setattr(pagelines, 'MAP_UNGROUPED_ITEMS', 1)  # two pillars on the map page: past the line
    pkt = regroup.packet_of(read_snapshot(root), 'rag', None)
    assert pkt['page']['kind'] == 'map' and pkt['page']['over_line']
    with pytest.raises(AnswerError, match='decision must be one of'):
        regroup.validate(pkt, {'decision': 'split_pillars', 'argument': '地图页不能拆卡。', 'pillars': []})
    plan = {'decision': 'section', 'argument': '先学检索，再学评估。', 'groups': [
        {'name': '检索链路', 'why': '怎样找到相关内容。', 'pillars': ['大支柱']},
        {'name': '质量评估', 'why': '怎样判断好坏。', 'pillars': ['评估']}]}
    res = regroup.run(root, domain='rag', map_page=True, plan_spec=plan, apply_changes=True)
    assert res['status'] == 'applied'
    tax = read_snapshot(root).taxonomies['RAG 图谱']
    assert [g['name'] for g in tax['groups']] == ['检索链路', '质量评估']
    assert {p['name']: p.get('group') for p in tax['pillars']} == {'大支柱': '检索链路', '评估': '质量评估'}
    text = (root / '20_MOCs' / 'RAG 图谱.md').read_text(encoding='utf-8')
    assert '### 检索链路' in text and '### 质量评估' in text
    # 评估 has no member: it retires, and so does its group
    out = regroup.retire(root, domain='rag', apply_changes=True)
    assert {(r['kind'], r['name']) for r in out['retired']} == {('pillar', '评估')}
    out = regroup.retire(root, domain='rag', apply_changes=True)
    assert {(r['kind'], r['name']) for r in out['retired']} == {('group', '质量评估')}
    tax = read_snapshot(root).taxonomies['RAG 图谱']
    assert [p['name'] for p in tax['pillars']] == ['大支柱'] and [g['name'] for g in tax['groups']] == ['检索链路']


def test_i6_refuses_a_touched_page_only_sections_cannot_hold_unless_kept(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=1)
    snap = read_snapshot(root)
    ptrs = pointer_store.load(root)
    touched = {('rag', '大支柱')}
    codes = [v.code for v in placement.verify_invariants(snap, ptrs, touched_pillars=touched)]
    assert codes == ['I6_touched_page_beyond_sections']  # 7 items > 2 x 3, past its lines
    assert placement.verify_invariants(snap, ptrs, touched_pillars=touched, kept_pillars=touched) == []
    monkeypatch.setattr(pagelines, 'HEADINGS', 3)  # 7 <= 3 x 3: past a line, but sections can still hold it
    assert placement.verify_invariants(snap, ptrs, touched_pillars=touched) == []


def test_a_section_answer_s_copying_slips_are_settled_and_listed(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=0)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    answer = {'decision': 'section', 'argument': '按检索方法分成两节，先学向量索引。', 'sections': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3] + ['kc_made_up']},
        {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[2:]}]}
    out = regroup.validate(pkt, answer)
    assert [s['card_ids'] for s in out['sections']] == [ids[:3], ids[3:]]
    assert any('stay in the first' in f for f in out['program_fixes'])
    assert any('kc_made_up' in f for f in out['program_fixes'])
    # a split moves card files: the same slip is refused there
    with pytest.raises(AnswerError, match='more than once'):
        regroup.validate(pkt, reasoned({**split_plan(ids), 'pillars': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
            {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[2:]}]}))


def test_the_smell_check_samples_ten_cards_per_name_by_default():
    """At 5 per name the same plan passed or failed by the draw (retest: 0.73-0.93 over 6 draws); 10 is the default."""
    from secondbrain.config import RegroupConfig
    assert RegroupConfig().smell_per_group == 10 and RegroupConfig().smell_pass == 0.8


def test_an_empty_field_of_another_decision_is_dropped_not_refused(tmp_path, monkeypatch):
    """Retest: GLM answered `section` with `"new_domain": {"slug": "", "moc": "", "question": "", "pillars": []}`
    three times and the page was not regrouped; a field that says nothing is dropped, one that says something is
    still refused."""
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=0)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    answer = {'decision': 'section', 'argument': '按检索方法分成两节，先学向量索引。', 'sections': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
        {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': ids[3:]}],
        'pillars': [], 'groups': None, 'new_domain': {'slug': '', 'moc': '', 'question': '', 'pillars': []}}
    out = regroup.validate(pkt, answer)
    assert 'new_domain' not in out and 'pillars' not in out and 'groups' not in out
    with pytest.raises(AnswerError, match='must not include new_domain'):
        regroup.validate(pkt, {**answer, 'new_domain': {'slug': 'x', 'moc': '', 'question': '', 'pillars': []}})


def test_an_existing_section_named_without_cards_is_kept_whole(tmp_path, monkeypatch):
    """Retest: asked to repair, GLM kept an existing section by its name alone (no card_ids, no from_sections) and
    the plan was refused twice; a section named like an existing one, with no cards, takes that section's cards."""
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=0)
    snap = read_snapshot(root)
    pkt = regroup.packet_of(snap, 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    pkt['sections'] = [{'name': '旧节', 'cards': ids[3:]}]
    for m in pkt['members']:
        m['section'] = '旧节' if m['id'] in ids[3:] else None
    answer = {'decision': 'section', 'argument': '前三张单独成节，旧节原样保留。', 'sections': [
        {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': ids[:3]},
        {'name': '旧节', 'why': '原有分节。'}]}
    out = regroup.validate(pkt, answer)
    assert [s['card_ids'] for s in out['sections']] == [ids[:3], ids[3:]]
    assert any('kept whole' in f for f in out['program_fixes'])


def test_a_refusal_for_headings_says_the_unsectioned_cards_count(tmp_path, monkeypatch):
    """Retest: GLM gave 15 sections and left a few cards out, three times; the refusal now says those cards make
    one more heading."""
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=7, ptr_cards=0)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    answer = {'decision': 'section', 'argument': '两张一节，留一张不分节。', 'sections': [
        {'name': '向量索引', 'why': '向量检索。', 'card_ids': ids[:3]},
        {'name': '稀疏检索', 'why': '词法检索。', 'card_ids': ids[3:6]}]}
    monkeypatch.setattr(pagelines, 'HEADINGS', 2)
    with pytest.raises(AnswerError, match='in no section and are listed under one more heading'):
        regroup.validate(pkt, answer)


def test_a_section_with_no_cards_is_dropped(tmp_path, monkeypatch):
    """Retest: GLM named four sections of the attention page without cards; the plan was refused three times. A
    heading with no card is not shown, so it is dropped and listed."""
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=0)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    ids = [m['id'] for m in pkt['members']]
    answer = {'decision': 'section', 'argument': '两节，另一节暂时空着。', 'sections': [
        {'name': '向量索引', 'why': '向量检索。', 'card_ids': ids[:3]},
        {'name': '空节', 'why': '以后再放。', 'card_ids': []},
        {'name': '稀疏检索', 'why': '词法检索。', 'card_ids': ids[3:]}]}
    out = regroup.validate(pkt, answer)
    assert [(s['name'], s['card_ids']) for s in out['sections']] == [('向量索引', ids[:3]), ('稀疏检索', ids[3:])]
    assert any('空节' in f and 'dropped' in f for f in out['program_fixes'])


def _split_loop(tmp_path, monkeypatch, producer_model, smell_executor):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=5, ptr_cards=2)
    ids = [m['id'] for m in regroup.packet_of(read_snapshot(root), 'rag', '大支柱')['members']]
    plan = reasoned({**split_plan(ids), 'pillars': [
        {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': ids[:3]},
        {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': ids[3:]}]})
    def accept(task):
        return {'items': [{'id': 'regroup', 'decision': 'accept', 'reason': '分组语义清晰，覆盖全部成员。'}]}
    run = lambda: regroup.run(root, domain='rag', pillar='大支柱',  # noqa: E731
                              producer=FakeExecutor(producer_model, responder=lambda t: plan),
                              reviewer=FakeExecutor('glm-4', responder=accept), smell=smell_executor,
                              apply_changes=True)
    return root, run, plan


def test_a_smell_check_by_the_plan_writer_s_family_is_refused_before_it_runs(tmp_path, monkeypatch):
    """Judge, item 5 (probe P1b): the plan by deepseek-chat, the smell check by deepseek-reasoner ran and split."""
    asked = []
    smell = FakeExecutor('deepseek-reasoner', responder=lambda t: asked.append(t) or {'items': []})
    root, run, _plan = _split_loop(tmp_path, monkeypatch, 'deepseek-chat', smell)
    with pytest.raises(gates.IndependenceError, match='another model family than the plan writer'):
        run()
    assert asked == []  # refused before the call
    assert {p['name'] for p in read_snapshot(root).taxonomies['RAG 图谱']['pillars']} == {'大支柱', '评估'}


def test_a_smell_check_answered_by_the_plan_writer_s_family_is_refused_after_it_runs(tmp_path, monkeypatch):
    """Judge, item 5 (probe P1c): the smell model was configured as glm-4 but the gateway reported deepseek-chat,
    the plan writer's family; the split must not run."""
    def respond(task):
        return {'items': [{'id': c['id'], 'name': task.packet['names'][0]['name']} for c in task.packet['cards']]}
    smell = FakeExecutor('glm-4', responder=respond, model_reported='deepseek-chat')
    root, run, _plan = _split_loop(tmp_path, monkeypatch, 'deepseek-chat', smell)
    with pytest.raises(gates.IndependenceError, match='another model family than the plan writer'):
        run()
    assert {p['name'] for p in read_snapshot(root).taxonomies['RAG 图谱']['pillars']} == {'大支柱', '评估'}


def test_sections_never_hold_more_than_the_safety_line():
    """D-10: a 404-card page sectioned within every line was still cut by position at 400; sections can hold a page
    only up to the safety line, so such a page goes to a split."""
    assert pagelines.grouped_capacity() == min(int(pagelines.HEADINGS * pagelines.GROUP_ITEMS * pagelines.GROUP_FILL),
                                               pagelines.SAFETY_ITEMS)


def test_a_page_past_the_safety_line_cannot_be_sectioned(monkeypatch):
    for name, value in (('HEADINGS', 15), ('GROUP_ITEMS', 40), ('GROUP_FILL', 0.8), ('SAFETY_ITEMS', 400)):
        monkeypatch.setattr(pagelines, name, value)
    assert pagelines.grouped_capacity() == 400
    page = pagelines.PageSpec('pillar', 'm', 'p', (), None, (pagelines.Group(None, tuple(f'c{i}' for i in range(404)),
                                                                              'tail'),))
    assert pagelines.beyond_sections(page)


def test_a_split_by_whole_sections_carries_each_section_into_its_new_pillar(tmp_path, monkeypatch):
    """Judge, item 7: no test covered `from_sections` in a split or the sections following their cards (`_carried`).
    A split named by whole sections moves those cards, and each section goes with them; a card named by id takes
    only itself, leaving its section's other cards where the section went. The sentence that leads a section goes
    with it (it was dropped)."""
    import yaml
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=7, ptr_cards=0)
    path = root / '20_MOCs/_pillars/RAG 图谱.yaml'
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    ids = sorted(c.id for c in read_snapshot(root).cards.values() if c.domain == 'rag')
    big = next(p for p in tax['pillars'] if p['name'] == '大支柱')
    big['sections'] = [{'name': '向量节', 'why': '近似最近邻怎样建索引。', 'cards': ids[:3]},
                       {'name': '稀疏节', 'cards': ids[3:]}]
    path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')
    plan = reasoned({'decision': 'split_pillars', 'argument': '两节各成一柱：向量近似索引与稀疏检索是两个可分开学的问题。',
            'pillars': [{'name': '向量近似索引', 'why': '如何构建向量近似索引。', 'from_sections': ['向量节']},
                        {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'from_sections': ['稀疏节']}]})
    truth = {cid: ('向量近似索引' if cid in ids[:3] else '稀疏与混合检索') for cid in ids}
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=sorter(truth), apply_changes=True)
    assert res['decision'] == 'split_pillars'
    after = {p['name']: p for p in read_snapshot(root).taxonomies['RAG 图谱']['pillars']}
    assert after['向量近似索引']['sections'] == [{'name': '向量节', 'why': '近似最近邻怎样建索引。', 'cards': ids[:3]}]
    assert after['稀疏与混合检索']['sections'] == [{'name': '稀疏节', 'cards': ids[3:]}]
    assert sorted(c.id for c in read_snapshot(root).cards.values() if c.fm.get('pillar') == '向量近似索引') == ids[:3]


def test_a_new_domain_keeps_the_why_of_the_sections_it_takes(tmp_path, monkeypatch):
    """A section that moves whole into a new domain's pillar keeps the sentence that leads it."""
    import yaml
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=7, ptr_cards=0)
    path = root / '20_MOCs/_pillars/RAG 图谱.yaml'
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    ids = sorted(c.id for c in read_snapshot(root).cards.values() if c.domain == 'rag')
    big = next(p for p in tax['pillars'] if p['name'] == '大支柱')
    big['sections'] = [{'name': '向量节', 'why': '近似最近邻怎样建索引。', 'cards': ids[:3]},
                       {'name': '稀疏节', 'cards': ids[3:]}]
    path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')
    plan = {'decision': 'new_domain', 'argument': '向量索引是一门独立的学问，拆成一个领域。',
            'new_domain': {'slug': 'vector-index', 'moc': '向量索引图谱', 'question': '向量索引怎样权衡召回与延迟？',
                           'pillars': [{'name': '近似索引结构', 'why': '向量近似检索的核心结构。',
                                        'from_sections': ['向量节']}]}}
    truth = {cid: ('近似索引结构' if cid in ids[:3] else '大支柱') for cid in ids}
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=sorter(truth), apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'new_domain'
    [pillar] = read_snapshot(root).taxonomies['向量索引图谱']['pillars']
    assert pillar['sections'] == [{'name': '向量节', 'why': '近似最近邻怎样建索引。', 'cards': ids[:3]}]


def test_retire_with_only_a_map_s_last_pillar_empty_writes_nothing(tmp_path, monkeypatch):
    """Judge, not blocking (probe P5): when every retirable row is one a map must keep, retire planned an empty
    transaction (`planned`, nothing retired, 2 files)."""
    import yaml
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=3, ptr_cards=0)
    path = root / '20_MOCs/_pillars/数据库图谱.yaml'
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    assert len(tax['pillars']) == 1  # the databases map has one pillar and, with no cards, it is empty
    for c in list((root / '10_Knowledge/databases').glob('*.md')):
        c.unlink()
    res = regroup.retire(root, domain='databases', apply_changes=False)
    assert res == {'status': 'unchanged', 'retired': []}


def test_a_host_executor_is_told_before_any_plan_when_the_page_may_need_a_split(tmp_path, monkeypatch):
    """Judge, not blocking: under `--executor host` the smell check raised `awaiting_submission` half way; now the
    run says before the plan is written that a split needs an API smell model."""
    from secondbrain.executors.host import HostExecutor
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=8, ptr_cards=2)
    host = HostExecutor(command='sb')
    with pytest.raises(ValueError, match='needs the name smell check') as told:
        regroup.run(root, domain='rag', pillar='大支柱', producer=host, reviewer=host, apply_changes=True)
    assert '[executor.reviewer]' in str(told.value)
    state = jobs.load(root, regroup.job_id_of(regroup.packet_of(read_snapshot(root), 'rag', '大支柱')))
    assert not state.get('runs')  # no plan was asked for


def test_a_sectioned_page_past_the_safety_line_is_past_a_line_and_beyond_sections(monkeypatch):
    """D-10: the 404-card page of the retest had 15 sections of at most 40 and was past no line, so no regroup
    looked at it, yet it was cut by position. Past the safety line is a line of its own."""
    for name, value in (('HEADINGS', 15), ('GROUP_ITEMS', 40), ('GROUP_FILL', 0.8), ('SAFETY_ITEMS', 400)):
        monkeypatch.setattr(pagelines, name, value)
    ids = [f'c{i}' for i in range(404)]
    groups = tuple(pagelines.Group(f's{n}', tuple(ids[n * 27:(n + 1) * 27]), 'section') for n in range(15))
    page = pagelines.PageSpec('pillar', 'm', 'p', (), None, groups)
    assert page.items == 404 and page.headings == 15
    # past the safety line, and (a sectioned page of more than 150 cards) open to a split by content
    assert [x['line'] for x in pagelines.over_line(page)] == ['safety_items', 'pillar_cards']
    assert [x['line'] for x in pagelines.over_line(page, split=False)] == ['safety_items']
    assert pagelines.beyond_sections(page) and pagelines.split_allowed(page)


def test_the_cards_in_no_section_are_a_section_a_split_takes_whole_and_one_it_cannot_forget(tmp_path, monkeypatch):
    """D-11 (1): the 404-card page was split by whole sections in four rounds, and every plan left out the 11 cards
    in no section, which no from_sections reached. The packet now lists them as one more section; a split that takes
    it whole passes, one that leaves it out is refused naming it, and the name is not one an answer may give."""
    import yaml
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=7, ptr_cards=0)
    path = root / '20_MOCs/_pillars/RAG 图谱.yaml'
    tax = yaml.safe_load(path.read_text(encoding='utf-8'))
    ids = sorted(c.id for c in read_snapshot(root).cards.values() if c.domain == 'rag')
    next(p for p in tax['pillars'] if p['name'] == '大支柱')['sections'] = [
        {'name': '向量节', 'cards': ids[:3]}, {'name': '稀疏节', 'cards': ids[3:5]}]
    path.write_text(yaml.safe_dump(tax, allow_unicode=True, sort_keys=False), encoding='utf-8')
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    loose = regroup.UNSECTIONED[pkt['language']]
    assert [(s['name'], s['kind'], s['size']) for s in pkt['sections']] == [
        ('向量节', 'section', 3), ('稀疏节', 'section', 2), (loose, 'unsectioned', 2)]
    assert sorted(m['id'] for m in pkt['members'] if m.get('section') == loose) == ids[5:]
    plan = reasoned({'decision': 'split_pillars', 'argument': '两节各成一柱：向量近似索引与稀疏检索是两个问题。',
            'pillars': [{'name': '向量近似索引', 'why': '向量近似索引。', 'from_sections': ['向量节']},
                        {'name': '稀疏与混合检索', 'why': '词法与多路检索。', 'from_sections': ['稀疏节']}]})
    with pytest.raises(AnswerError, match=r"missing 2: .*2 in section '%s' \(the cards in no section" % re.escape(loose)):
        regroup.validate(pkt, plan)
    plan['pillars'][1]['from_sections'].append(loose)
    regroup.validate(pkt, plan)
    assert regroup._carried(pkt, ids[3:]) == [('稀疏节', ids[3:5])]  # they stay in no section in the new pillar
    named = {'decision': 'split_pillars', 'argument': plan['argument'],
             'pillars': [plan['pillars'][0], {**plan['pillars'][1], 'name': loose}]}
    with pytest.raises(AnswerError, match='stands for the cards in no section'):
        regroup.validate(pkt, named)


def test_the_host_refusal_names_a_config_key_that_exists():
    """D-12 (2): the refusal sent the reader to "[reviewer] in sb.toml", a section config.parse refuses. Every
    [section] it names must be one the config reads, and the reviewer it asks for must land where the smell check
    looks for it."""
    from secondbrain import config
    names = re.findall(r'\[([a-z_.]+)\]', regroup.HOST_SMELL_REFUSAL)
    assert 'executor.reviewer' in names
    for name in names:
        head, _, role = name.partition('.')
        settings = config.parse({head: {role: {'kind': 'openai', 'base_url': 'https://x.invalid', 'model': 'm'}}})
        assert getattr(settings, role).model == 'm'


def test_a_split_plan_given_under_a_host_executor_is_refused_with_the_same_words(tmp_path, monkeypatch):
    """Judge (second reading, not blocking): `sb regroup --plan <split> --executor host` skipped the check before
    the plan and stopped inside the host executor ("needs the packet file path"). It is refused with the same text."""
    from secondbrain.executors.host import HostExecutor
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=8, ptr_cards=0)
    ids = sorted(c.id for c in read_snapshot(root).cards.values() if c.domain == 'rag')
    plan = reasoned({'decision': 'split_pillars', 'argument': '向量与稀疏两类检索分成两柱。',
            'pillars': [{'name': '向量近似索引', 'why': '向量近似索引。', 'card_ids': ids[:4]},
                        {'name': '稀疏与混合检索', 'why': '词法与多路检索。', 'card_ids': ids[4:]}]})
    with pytest.raises(ValueError, match=re.escape('[executor.reviewer]')):
        regroup.run(root, domain='rag', pillar='大支柱', plan_spec=plan, smell=HostExecutor(command='sb'),
                    apply_changes=True)
