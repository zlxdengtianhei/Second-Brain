"""Tests for closed-loop `secondbrain.regroup` and `sb regroup` CLI."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from secondbrain import (
    cards as cardfmt,
    cli,
    jobs,
    placement,
    pointers as pointer_store,
    regroup,
    service,
)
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


def test_scan_oversize_counts_home_plus_pointers(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=8, ptr_cards=2)
    snap = read_snapshot(root)
    assert regroup.scan_oversize(snap, threshold=11) == []
    found = regroup.scan_oversize(snap, threshold=10)
    assert len(found) == 1
    assert found[0]['domain'] == 'rag' and found[0]['pillar'] == '大支柱'
    assert (found[0]['home_count'], found[0]['pointer_count'], found[0]['total_members']) == (8, 2, 10)


def test_validate_rejects_catchall_other_and_missing_pointers(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=2)
    pkt = regroup.packet_of(read_snapshot(root), 'rag', '大支柱')
    all_ids = [m['id'] for m in pkt['members']]
    assert len(all_ids) == 8

    # Rejects catch-all "其他"
    bad_other = {
        'decision': 'split_pillars',
        'argument': '拆成两组，其中一组放其他杂项。',
        'pillars': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': all_ids[:4]},
            {'name': '其他概念', 'why': '其余内容。', 'card_ids': all_ids[4:]},
        ],
    }
    with pytest.raises(AnswerError, match='catch-all'):
        regroup.validate(pkt, bad_other)

    # Rejects missing pointer members
    home_only = [m['id'] for m in pkt['members'] if m['via'] == 'home']
    bad_missing_ptr = {
        'decision': 'split_pillars',
        'argument': '只分了正本卡，漏掉了指针卡。',
        'pillars': [
            {'name': '向量索引', 'why': '向量检索方法。', 'card_ids': home_only[:3]},
            {'name': '稀疏检索', 'why': '词法检索方法。', 'card_ids': home_only[3:]},
        ],
    }
    with pytest.raises(AnswerError, match='missing'):
        regroup.validate(pkt, bad_missing_ptr)

    # Rejects keep without revisit_when
    with pytest.raises(AnswerError, match='revisit_when'):
        regroup.validate(pkt, {'decision': 'keep', 'argument': '概念紧密耦合，暂不拆分。'})


def test_regroup_closed_loop_split_with_model_and_pointers(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=8, ptr_cards=2)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}

    def producer(task):
        mems = task.packet['members']
        group_a = [m['id'] for m in mems[:5]]
        group_b = [m['id'] for m in mems[5:]]
        return {
            'decision': 'split_pillars',
            'argument': '前半部分是向量近似索引，后半部分是稀疏检索与混合排重，各自独立成支柱。',
            'pillars': [
                {'name': '向量近似索引', 'why': '如何构建高效的向量近似索引。', 'card_ids': group_a},
                {'name': '稀疏与混合检索', 'why': '如何结合词法与多路检索。', 'card_ids': group_b},
            ],
        }

    def reviewer(task):
        return {'items': [{'id': 'regroup', 'decision': 'accept', 'reason': '分组语义清晰，覆盖全部正本与指针成员。'}]}

    # 1. Dry-run first writes nothing to vault
    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    preview = regroup.run(
        root, domain='rag', pillar='大支柱',
        producer=FakeExecutor('deepseek-chat', responder=producer),
        reviewer=FakeExecutor('glm-4', responder=reviewer),
        apply_changes=False,
    )
    assert preview['status'] in ('reviewed', 'planned')
    after_preview = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    assert after_preview == before

    # 2. Apply via closed-loop regroup -> executes placement.apply atomically!
    res = regroup.run(
        root, domain='rag', pillar='大支柱',
        producer=FakeExecutor('deepseek-chat', responder=producer),
        reviewer=FakeExecutor('glm-4', responder=reviewer),
        apply_changes=True,
    )
    assert res['status'] == 'applied'
    assert res['regroup']['moves'] == 8 and res['regroup']['pointer_moves'] == 2

    snap1 = read_snapshot(root)
    ptrs1 = pointer_store.load(root)
    # Old pillar removed, both pointers moved cleanly to new pillars, I1-I7 all pass!
    assert len(ptrs1) == 2
    assert all(r['pillar'] in {'向量近似索引', '稀疏与混合检索'} for r in ptrs1)
    assert placement.verify_invariants(snap1, ptrs1, before_digests=digests0, expected_card_ids=snap0.cards) == []
    # placement_log recorded the split and resolve_pillar works!
    assert placement.resolve_pillar(root, 'rag', '大支柱', card_id='kc_db_01') in {'向量近似索引', '稀疏与混合检索'}


def test_regroup_keep_decision_and_cli_scan_and_plan(tmp_path, monkeypatch, capsys):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=2)

    # CLI --scan
    assert cli.main(['--vault', str(root), 'regroup', '--scan', '--threshold', '8']) == 0
    scanned = json.loads(capsys.readouterr().out)
    assert scanned['count'] == 1 and scanned['oversize'][0]['total_members'] == 8

    # CLI --plan with decision="keep" + --apply records keep in placement_log.jsonl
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


def test_regroup_new_domain_decision_creates_domain_via_placement(tmp_path, monkeypatch):
    root = _build_regroup_vault(tmp_path, monkeypatch, home_cards=6, ptr_cards=1)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}

    nd_plan = {
        'decision': 'new_domain',
        'argument': '向量索引与底层数据结构已形成独立领域，拆出 vector-index 领域。',
        'new_domain': {
            'slug': 'vector-index',
            'moc': '向量索引图谱',
            'question': '向量索引数据结构如何权衡召回与延迟？',
            'pillars': [
                {'name': '图与量化索引', 'why': '向量近似检索核心结构。',
                 'card_ids': ['kc_rag_01', 'kc_rag_02', 'kc_rag_03', 'kc_db_01']},
            ],
        },
    }
    res = regroup.run(root, domain='rag', pillar='大支柱', plan_spec=nd_plan, apply_changes=True)
    assert res['status'] == 'applied' and res['decision'] == 'new_domain'

    snap1 = read_snapshot(root)
    ptrs1 = pointer_store.load(root)
    assert 'vector-index' in snap1.catalog['domains']
    assert snap1.cards['kc_rag_01'].domain == 'vector-index'
    assert any(r['domain'] == 'vector-index' and r['into'] == 'kc_db_01' for r in ptrs1)
    assert placement.verify_invariants(snap1, ptrs1, before_digests=digests0, expected_card_ids=snap0.cards) == []
