"""Comprehensive tests for deep module `secondbrain.merge`:
- append-only ledger (sb.merge/1) & active_merges
- T1 in-memory roundtrip gate (pass & deliberate missing-op failure -> needs-review fallback)
- home == new_domain single atomic relocate + merge + reverse pointer (including mid-tx rollback)
- T1 -> T2 (regroup/repillar delete old pillar + rename external card + add P9) -> T3 sb unmerge
- CLI exit codes 0 / 2 / 3 (--force-keep) / 4 (dependency chain) / 5 (occupied)
- live merge_ledger feeding membership.overlap_notice across moc / reviews / explain / export
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from secondbrain import (
    cards as cardfmt,
    cli,
    explain,
    membership,
    merge,
    moc,
    placement,
    pointers as pointer_store,
    reviews,
    store,
)
from secondbrain.export import skeleton
from secondbrain.vault import parse_note, read_snapshot


def _make_vault(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    root = (tmp_path / 'vault').resolve()
    (root / '10_Knowledge/rag').mkdir(parents=True)
    (root / '10_Knowledge/databases').mkdir(parents=True)
    (root / '20_MOCs/_pillars').mkdir(parents=True)
    (root / '_data/secondbrain').mkdir(parents=True)

    c_a = (
        '---\n'
        'id: kc_hnsw\n'
        'title: HNSW 图索引\n'
        'kind: mechanism\n'
        'domain: rag\n'
        'pillar: 检索索引\n'
        'tags:\n'
        '  - review\n'
        '  - flashcards/rag\n'
        'sources:\n'
        '  - path: 40_Sources/rag_ch1.md\n'
        '    sha256: aaaa1111\n'
        'relations: []\n'
        'status: confirmed\n'
        'created: 2026-11-01\n'
        '---\n'
        '## 本质\n'
        '基于多层近邻图的近似向量检索结构。\n\n'
        '## 命题\n'
        '- P1. 顶层稀疏跳跃快速缩小搜索半径。\n'
        '- P2. 底层稠密近邻图负责精细召回。\n\n'
        '## 复习卡\n'
        'HNSW 为何分层？::顶层长跳加速，底层精搜保召回。\n'
    )
    c_d = (
        '---\n'
        'id: kc_quant\n'
        'title: 乘积量化 PQ\n'
        'kind: mechanism\n'
        'domain: databases\n'
        'pillar: 旧数据库支柱\n'
        'tags:\n'
        '  - review\n'
        '  - flashcards/databases\n'
        'sources:\n'
        '  - path: 40_Sources/db_ch1.md\n'
        '    sha256: dddd1111\n'
        'relations:\n'
        '  - type: similar_to\n'
        '    target: kc_hnsw_db\n'
        'status: confirmed\n'
        'created: 2026-11-01\n'
        '---\n'
        '## 本质\n'
        '将高维向量切分为子空间做码本压缩。\n\n'
        '## 命题\n'
        '- P1. 显著降低内存占用并支持查表算距离。\n\n'
        '## 相关\n'
        '- similar_to:: [[HNSW 向量存储引擎]]\n\n'
        '## 复习卡\n'
        'PQ 核心思想？::子空间聚类编码压缩。\n'
    )
    c_ext = (
        '---\n'
        'id: kc_bm25\n'
        'title: BM25 稀疏检索\n'
        'kind: mechanism\n'
        'domain: rag\n'
        'pillar: 检索索引\n'
        'tags:\n'
        '  - review\n'
        '  - flashcards/rag\n'
        'sources:\n'
        '  - path: 40_Sources/rag_ch1.md\n'
        '    sha256: aaaa1111\n'
        'relations: []\n'
        'status: confirmed\n'
        'created: 2026-11-01\n'
        '---\n'
        '## 本质\n'
        '基于词频饱和与文档长度归一化的稀疏打分。\n\n'
        '## 命题\n'
        '- P1. 通过 k1 与 b 参数抑制高频词爆炸。\n\n'
        '## 复习卡\n'
        'BM25 相比 TF-IDF 多了什么？::词频饱和与文档长度归一化。\n'
    )
    (root / '10_Knowledge/rag/HNSW 图索引.md').write_text(c_a, encoding='utf-8')
    (root / '10_Knowledge/databases/乘积量化 PQ.md').write_text(c_d, encoding='utf-8')
    (root / '10_Knowledge/rag/BM25 稀疏检索.md').write_text(c_ext, encoding='utf-8')

    catalog = {
        'schema': 'secondbrain-catalog/1',
        'language': 'zh',
        'tracks': [{'id': 't1', 'title': '核心', 'domains': ['rag', 'databases']}],
        'domains': {
            'rag': {'moc': 'RAG 图谱', 'question': '如何构建检索增强生成？'},
            'databases': {'moc': '数据库图谱', 'question': '如何高效存储与索引？'},
        },
        'relation_types': ['depends_on', 'required_by', 'similar_to', 'part_of'],
        'inverse_relations': {'depends_on': 'required_by', 'required_by': 'depends_on',
                              'similar_to': 'similar_to', 'part_of': 'part_of'},
        'domain_relations': {},
    }
    (root / '_data/secondbrain/catalog.json').write_text(json.dumps(catalog, ensure_ascii=False), encoding='utf-8')
    (root / '20_MOCs/_pillars/RAG 图谱.yaml').write_text(
        json.dumps({
            'title': 'RAG 图谱', 'narrative': 'RAG 主线。',
            'pillars': [{'name': '检索索引', 'order': 1, 'why': '向量与词法检索。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '20_MOCs/_pillars/数据库图谱.yaml').write_text(
        json.dumps({
            'title': '数据库图谱', 'narrative': '数据库主线。',
            'pillars': [{'name': '旧数据库支柱', 'order': 1, 'why': '向量存储与压缩。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '_data/notes_registry.json').write_text(json.dumps({
        'notes': [
            {'id': 'kc_hnsw', 'path': '10_Knowledge/rag/HNSW 图索引.md', 'title': 'HNSW 图索引',
             'domain': 'rag', 'pillar': '检索索引', 'kind': 'mechanism', 'status': 'confirmed'},
            {'id': 'kc_quant', 'path': '10_Knowledge/databases/乘积量化 PQ.md', 'title': '乘积量化 PQ',
             'domain': 'databases', 'pillar': '旧数据库支柱', 'kind': 'mechanism', 'status': 'confirmed'},
            {'id': 'kc_bm25', 'path': '10_Knowledge/rag/BM25 稀疏检索.md', 'title': 'BM25 稀疏检索',
             'domain': 'rag', 'pillar': '检索索引', 'kind': 'mechanism', 'status': 'confirmed'},
        ]
    }, ensure_ascii=False), encoding='utf-8')
    return root


def _origin_b(snap) -> dict:
    meta = {
        'id': 'kc_hnsw_db',
        'title': 'HNSW 向量存储引擎',
        'kind': 'mechanism',
        'domain': 'databases',
        'pillar': '旧数据库支柱',
        'tags': ['review', 'flashcards/databases'],
        'aliases': ['HNSW Storage'],
        'sources': [{'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'}],
        'relations': [{'type': 'depends_on', 'target': 'kc_quant'}],
        'status': 'confirmed',
        'created': '2026-12-01',
    }
    fields = {
        'essence': '数据库侧的 HNSW 图索引与内存持久化机制（参见 [[乘积量化 PQ]]）。',
        'propositions': [
            'M 与 efConstruction 控制建图连通度与构建耗时。',
            '常与 [[乘积量化 PQ]] 结合以降低内存占用。',
        ],
        'intuition': None,
        'confusions': [],
        'flashcards': [
            {'q': 'HNSW 为何分层？', 'a': '顶层长跳加速，底层精搜保召回。'},  # exact duplicate -> skipped
            {'q': 'efConstruction 影响什么？', 'a': '建图时的候选池大小与构建质量。'},
            {'q': 'HNSW 如何降内存？', 'a': '可与乘积量化 PQ 组合压缩向量。'},
        ],
    }
    rels = [cardfmt.Relation('depends_on', 'kc_quant', snap.cards['kc_quant'].title)]
    return merge.build_origin_snapshot(meta, fields, rels, language='zh')


def test_t1_roundtrip_gate_pass_and_deliberate_missing_op_fallback(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    snap = read_snapshot(root)
    origin = _origin_b(snap)

    plan = merge.plan_merge(
        snap, 'kc_hnsw', origin,
        add_props=origin['fields']['propositions'],
        replace_props={1: '顶层稀疏跳跃快速缩小搜索半径（对数级跳数）。'},
        add_flashcards=origin['fields']['flashcards'],
        add_relations=[{'type': 'depends_on', 'target': 'kc_quant'}],
        add_source={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222', 'locator': 'ch2'},
        relinks=[{'card': 'kc_quant', 'where': 'relations', 'before': 'kc_hnsw_db', 'after': 'kc_hnsw'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222', 'locator': 'ch2'},
        language='zh',
    )
    # T1 gate passes cleanly
    merge.verify_roundtrip(plan, title_of=lambda cid: snap.cards[cid].title if cid in snap.cards else '')

    # Deliberately drop an op from the ledger -> gate MUST turn red!
    broken = copy.deepcopy(plan)
    broken.ledger_row['ops'] = [op for op in broken.ledger_row['ops'] if op['op'] != 'add_prop']
    with pytest.raises(merge.RoundtripFailed):
        merge.verify_roundtrip(broken, title_of=lambda cid: snap.cards[cid].title if cid in snap.cards else '')

    # With fallback_needs_review=True: do NOT merge, write B as needs-review linked to canonical
    res = merge.apply_merge(root, broken, snapshot=snap, fallback_needs_review=True)
    assert res.status == 'fallback_needs_review'
    assert res.fallback_card_id == 'kc_hnsw_db'
    snap_after = read_snapshot(root)
    assert 'kc_hnsw_db' in snap_after.cards
    assert snap_after.cards['kc_hnsw_db'].fm['status'] == 'needs-review'
    assert any(r.get('target') == 'kc_hnsw' for r in snap_after.cards['kc_hnsw_db'].fm.get('relations') or [])
    # Canonical was NOT mutated
    assert cardfmt.content_digest(snap_after.cards['kc_hnsw'].raw) == cardfmt.content_digest(snap.cards['kc_hnsw'].raw)
    assert merge.active_merges(root) == []


def test_home_new_domain_atomic_relocate_and_merge_plus_rollback_on_error(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    origin = _origin_b(snap0)

    plan = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=origin['fields']['propositions'],
        add_flashcards=origin['fields']['flashcards'],
        add_source={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'},
        relinks=[{'card': 'kc_quant', 'where': 'relations', 'before': 'kc_hnsw_db', 'after': 'kc_hnsw'}],
        home_domain='databases',
        home_pillar='旧数据库支柱',
        source_info={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'},
        language='zh',
    )
    assert plan.relocate_move is not None
    assert plan.pointer_row is not None and plan.pointer_row['domain'] == 'rag'

    # 1. Inject failure mid-transaction -> zero partial state left on disk
    orig_apply_changes = placement.apply_changes

    def boom(*args, **kwargs):
        raise store.Conflict('injected mid-tx conflict')

    monkeypatch.setattr(placement, 'apply_changes', boom)
    with pytest.raises(store.Conflict, match='injected mid-tx conflict'):
        merge.apply_merge(root, plan, snapshot=snap0)
    monkeypatch.setattr(placement, 'apply_changes', orig_apply_changes)

    snap_rolled = read_snapshot(root)
    assert snap_rolled.cards['kc_hnsw'].domain == 'rag'
    assert not (root / '10_Knowledge/databases/HNSW 图索引.md').exists()
    assert pointer_store.load(root) == []
    assert merge.load_ledger(root) == []
    assert placement.load_log(root) == []

    # 2. Clean commit -> single atomic transaction moves A to databases, leaves pointer in rag, merges props+questions, writes ledger
    res = merge.apply_merge(root, plan, snapshot=snap0)
    assert res.status == 'applied'
    assert res.relocated is True
    snap1 = read_snapshot(root)
    assert snap1.cards['kc_hnsw'].domain == 'databases'
    assert snap1.cards['kc_hnsw'].fm['pillar'] == '旧数据库支柱'
    assert not (root / '10_Knowledge/rag/HNSW 图索引.md').exists()
    props = cardfmt.propositions_of(snap1.cards['kc_hnsw'].body)
    assert len(props) == 4
    fcs = cardfmt.flashcards_of(snap1.cards['kc_hnsw'].body)
    assert len(fcs) == 3  # 1 existing + 2 new (exact duplicate skipped)
    ptrs = pointer_store.load(root)
    assert len(ptrs) == 1 and ptrs[0]['domain'] == 'rag' and ptrs[0]['pillar'] == '检索索引'
    assert ptrs[0]['into'] == 'kc_hnsw' and ptrs[0]['merge_id'] == plan.merge_id
    assert len(merge.active_merges(root)) == 1
    assert len(placement.load_log(root)) == 1
    assert placement.verify_invariants(snap1, ptrs) == []


def test_t1_t2_evolution_t3_unmerge_via_cli_and_overlap_notice_wiring(tmp_path, monkeypatch, capsys):
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    origin = _origin_b(snap0)

    # --- T1: merge B (databases/旧数据库支柱) into A (rag/检索索引), leaving pointer in databases/旧数据库支柱 ---
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=origin['fields']['propositions'],
        add_flashcards=origin['fields']['flashcards'],
        add_relations=[{'type': 'depends_on', 'target': 'kc_quant'}],
        add_source={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'},
        relinks=[{'card': 'kc_quant', 'where': 'relations', 'before': 'kc_hnsw_db', 'after': 'kc_hnsw'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'},
        language='zh',
    )
    res_m = merge.apply_merge(root, plan, snapshot=snap0)
    assert res_m.status == 'applied'
    mid = res_m.merge_id

    # Verify live merge_ledger triggers overlap_notice across membership, moc, reviews, explain, export
    snap_t1 = read_snapshot(root)
    ptrs_t1 = pointer_store.load(root)
    notice = membership.overlap_notice(snap_t1.cards['kc_hnsw'], snap_t1, ptrs_t1, language='zh')
    assert notice is not None and '跨领域' in notice
    proj = moc.build_mocs(snap_t1, pointers=ptrs_t1)
    assert any(notice in content.decode('utf-8') for content in proj.files.values())
    skel = skeleton.build(snap_t1, domain='databases', language='zh')
    assert skel['cards']['kc_hnsw'].get('overlap_notice') == notice
    exp_nodes = explain.build(snap_t1, {'kind': 'card', 'ids': ['kc_hnsw']}, pointer_rows=ptrs_t1)
    assert any(n.get('overlap_notice') == notice for n in exp_nodes if n.get('card_id') == 'kc_hnsw')
    if reviews.available():
        metas = {m.id: m for m in reviews.card_metas(snap_t1)}
        assert metas['kc_hnsw'].overlap_notice == notice

    # --- T2: (a) append post-merge P9 to A; (b) regroup/repillar deletes 旧数据库支柱 -> 向量存储引擎; (c) rename kc_quant ---
    a_card = snap_t1.cards['kc_hnsw']
    a_lines = a_card.body.split('\n')
    p_end = next(i for i, ln in enumerate(a_lines) if ln.startswith('- P4.')) + 1
    a_lines.insert(p_end, '- P5. P9_POST_MERGE_FACT: 合并后新增的延迟调优事实。')
    a_raw_t2 = a_card.raw[:len(a_card.raw) - len(a_card.body.encode('utf-8'))] + '\n'.join(a_lines).encode('utf-8')
    (root / a_card.path).write_bytes(a_raw_t2)

    snap_t2a = read_snapshot(root)
    pplan_split = placement.plan(
        snap_t2a,
        moves=[placement.Move('kc_quant', 'databases', '向量压缩存储')],
        pointer_moves=[placement.PointerMove('databases', '旧数据库支柱', '向量压缩存储', 'kc_hnsw')],
        add_pillars=[
            {'domain': 'databases', 'name': '向量压缩存储', 'order': 1, 'why': '向量存储与量化。'},
            {'domain': 'databases', 'name': '向量查询优化', 'order': 2, 'why': '向量检索加速。'},
        ],
        remove_pillars=[('databases', '旧数据库支柱')],
        pillar_map={'databases': {'旧数据库支柱': ['向量压缩存储', '向量查询优化']}},
        reason='T2 split 旧数据库支柱',
    )
    placement.apply(root, pplan_split, job_id='t2-split-db')

    # Rename external card kc_quant title from '乘积量化 PQ' -> 'PQ 乘积量化编码'
    snap_t2b = read_snapshot(root)
    q_card = snap_t2b.cards['kc_quant']
    new_q_raw = q_card.raw.decode('utf-8').replace('title: 乘积量化 PQ', 'title: PQ 乘积量化编码').encode('utf-8')
    new_q_path = root / '10_Knowledge/databases/PQ 乘积量化编码.md'
    new_q_path.write_bytes(new_q_raw)
    (root / q_card.path).unlink()
    reg_data = json.loads((root / '_data/notes_registry.json').read_text(encoding='utf-8'))
    for n in reg_data['notes']:
        if n['id'] == 'kc_quant':
            n['title'] = 'PQ 乘积量化编码'
            n['path'] = '10_Knowledge/databases/PQ 乘积量化编码.md'
    (root / '_data/notes_registry.json').write_text(json.dumps(reg_data, ensure_ascii=False, indent=2), encoding='utf-8')
    # Also update canonical A's related line to the renamed kc_quant so T2 vault starts I5-clean
    snap_t2c = read_snapshot(root)
    a_t2c = snap_t2c.cards['kc_hnsw']
    (root / a_t2c.path).write_bytes(a_t2c.raw.decode('utf-8').replace('[[乘积量化 PQ]]', '[[PQ 乘积量化编码]]').encode('utf-8'))

    # --- T3: sb unmerge <merge_id> --apply via CLI ---
    rc_dry = cli.main(['--vault', str(root), 'unmerge', mid])
    assert rc_dry == 0
    dry_out = json.loads(capsys.readouterr().out)
    assert dry_out['status'] == 'planned'
    assert dry_out['pillar_remapped'] == {'from': '旧数据库支柱', 'to': '向量压缩存储'}

    rc_apply = cli.main(['--vault', str(root), 'unmerge', mid, '--apply', '--reason', 'T3 split back'])
    assert rc_apply == 0
    apply_out = json.loads(capsys.readouterr().out)
    assert apply_out['status'] == 'applied'
    assert apply_out['origin_pillar'] == '向量压缩存储'

    snap_t3 = read_snapshot(root)
    ptrs_t3 = pointer_store.load(root)
    assert 'kc_hnsw_db' in snap_t3.cards
    restored_b = snap_t3.cards['kc_hnsw_db']
    # Re-rendered with remapped surviving pillar, NOT vanished 旧数据库支柱
    assert restored_b.fm['pillar'] == '向量压缩存储'
    assert restored_b.fm['status'] == 'confirmed'
    # External relation/wikilink updated to renamed title 'PQ 乘积量化编码' -> zero I5 broken links!
    assert '[[PQ 乘积量化编码]]' in restored_b.body
    assert '[[乘积量化 PQ]]' not in restored_b.body
    # Canonical A kept post-merge P9 while dropping B's propositions/questions/relations
    a_props_t3 = cardfmt.propositions_of(snap_t3.cards['kc_hnsw'].body)
    assert any('P9_POST_MERGE_FACT' in p for p in a_props_t3)
    assert not any('efConstruction' in p for p in a_props_t3)
    a_fcs_t3 = cardfmt.flashcards_of(snap_t3.cards['kc_hnsw'].body)
    assert len(a_fcs_t3) == 1
    # Pointer removed, tombstone appended without rewriting active row
    assert ptrs_t3 == []
    assert merge.active_merges(root) == []
    ledger_all = merge.load_ledger(root)
    assert len(ledger_all) == 2
    assert ledger_all[0]['status'] == 'active' and ledger_all[1]['status'] == 'unmerged'
    # I1-I7 all pass with 0 violations!
    assert placement.verify_invariants(snap_t3, ptrs_t3) == []


def test_unmerge_exit_codes_2_3_4_5_and_pillar_fallback(tmp_path, monkeypatch, capsys):
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    origin = _origin_b(snap0)

    # Exit 2: unknown merge_id
    assert cli.main(['--vault', str(root), 'unmerge', 'mrg-nonexistent']) == 2
    capsys.readouterr()

    # Merge 1
    p1 = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=['M 与 efConstruction 控制建图连通度。'],
        add_flashcards=[{'q': 'efConstruction？', 'a': '建图候选池大小。'}],
        source_info={'path': '40_Sources/db_ch2.md', 'sha256': 'bbbb2222'},
        language='zh',
    )
    m1 = merge.apply_merge(root, p1, snapshot=snap0).merge_id

    # Merge 2 replaces the proposition introduced by Merge 1 -> Exit 4 (dependency chain)
    snap1 = read_snapshot(root)
    origin2 = copy.deepcopy(origin)
    origin2['id'] = 'kc_hnsw_db_2'
    origin2['title'] = 'HNSW 调优补充'
    origin2['render'] = origin['render'].replace('kc_hnsw_db', 'kc_hnsw_db_2').replace('HNSW 向量存储引擎', 'HNSW 调优补充')
    origin2['render_sha256'] = store.digest(origin2['render'].encode('utf-8'))
    p2 = merge.plan_merge(
        snap1, 'kc_hnsw', origin2,
        replace_props={3: 'M 与 efConstruction 控制建图连通度（二次修订版）。'},
        source_info={'path': '40_Sources/db_ch3.md', 'sha256': 'cccc3333'},
        language='zh',
    )
    m2 = merge.apply_merge(root, p2, snapshot=snap1).merge_id

    assert cli.main(['--vault', str(root), 'unmerge', m1]) == 4
    err4 = json.loads(capsys.readouterr().err)
    assert m2 in err4['dependencies']

    # Unmerge m2 first -> succeeds
    assert cli.main(['--vault', str(root), 'unmerge', m2, '--apply']) == 0
    capsys.readouterr()
    # Re-unmerge m2 -> Exit 2 (already unmerged)
    assert cli.main(['--vault', str(root), 'unmerge', m2]) == 2
    capsys.readouterr()

    # Manually edit the line introduced by m1 -> Exit 3 without --force-keep, Exit 0 with --force-keep
    snap2 = read_snapshot(root)
    a2 = snap2.cards['kc_hnsw']
    edited = a2.raw.decode('utf-8').replace(
        'M 与 efConstruction 控制建图连通度。',
        'M 与 efConstruction 控制建图连通度（人工已修订）。',
    ).encode('utf-8')
    (root / a2.path).write_bytes(edited)

    assert cli.main(['--vault', str(root), 'unmerge', m1]) == 3
    err3 = json.loads(capsys.readouterr().err)
    assert err3['conflicts']

    # Occupy destination path -> Exit 5
    occ_path = root / '10_Knowledge/databases/HNSW 向量存储引擎.md'
    occ_path.write_text('placeholder', encoding='utf-8')
    assert cli.main(['--vault', str(root), 'unmerge', m1, '--force-keep']) == 5
    capsys.readouterr()
    occ_path.unlink()

    # Remove 旧数据库支柱 from taxonomy WITHOUT placement_log entry -> fallback to first surviving pillar + needs-review
    (root / '20_MOCs/_pillars/数据库图谱.yaml').write_text(
        json.dumps({
            'title': '数据库图谱', 'narrative': '数据库主线。',
            'pillars': [{'name': '全新兜底支柱', 'order': 1, 'why': '新支柱。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    # Also move kc_quant to 全新兜底支柱 so snapshot is valid
    snap_fb = read_snapshot(root)
    q_raw = snap_fb.cards['kc_quant'].raw.decode('utf-8').replace('pillar: 旧数据库支柱', 'pillar: 全新兜底支柱')
    (root / snap_fb.cards['kc_quant'].path).write_bytes(q_raw.encode('utf-8'))
    reg = json.loads((root / '_data/notes_registry.json').read_text(encoding='utf-8'))
    for n in reg['notes']:
        if n['id'] == 'kc_quant':
            n['pillar'] = '全新兜底支柱'
    (root / '_data/notes_registry.json').write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding='utf-8')

    assert cli.main(['--vault', str(root), 'unmerge', m1, '--apply', '--force-keep']) == 0
    out_fb = json.loads(capsys.readouterr().out)
    assert out_fb['origin_pillar'] == '全新兜底支柱'
    assert out_fb['origin_status'] == 'needs-review'
    assert out_fb['pillar_fallback'] is not None
    # Post-merge manual edit on A was preserved under --force-keep
    assert '人工已修订' in read_snapshot(root).cards['kc_hnsw'].body


def test_unmerge_home_new_domain_returns_canonical_to_old_domain(tmp_path, monkeypatch):
    """Judge Probe P2c: unmerging a home==new_domain merge returns canonical back to relocated_from."""
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    assert snap0.cards['kc_hnsw'].domain == 'rag'
    assert sorted(m.card_id for m in membership.members(snap0, domain='rag')) == ['kc_bm25', 'kc_hnsw']

    origin = _origin_b(snap0)
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=['HNSW 在数据库引擎中常驻共享缓冲池。'],
        add_flashcards=[{'q': 'HNSW 在数据库常驻何处？', 'a': '共享缓冲池。'}],
        home_domain='databases',
        home_pillar='旧数据库支柱',
        source_info={'path': '40_Sources/db_p2c.md', 'sha256': 'p2c111', 'locator': 'sec 2'},
        language='zh',
    )
    assert plan.ledger_row['canonical']['relocated_from'] == {
        'domain': 'rag', 'pillar': '检索索引', 'topic': None,
    }
    mres = merge.apply_merge(root, plan, snapshot=snap0)
    assert mres.relocated is True
    snap1 = read_snapshot(root)
    assert snap1.cards['kc_hnsw'].domain == 'databases'
    assert 'kc_hnsw' in [m.card_id for m in membership.members(snap1, domain='rag')]

    # Unmerge -> canonical returns to rag, origin restored in databases, zero pointers left
    ures = merge.unmerge(root, mres.merge_id, apply=True)
    assert ures.status == 'applied'
    assert ures.canonical_returned_to is not None
    assert ures.canonical_returned_to['domain'] == 'rag'
    assert ures.canonical_returned_to['pillar'] == '检索索引'

    snap2 = read_snapshot(root)
    ptrs2 = pointer_store.load(root)
    assert snap2.cards['kc_hnsw'].domain == 'rag'
    assert snap2.cards['kc_hnsw_db'].domain == 'databases'
    assert ptrs2 == []
    assert sorted(m.card_id for m in membership.members(snap2, domain='rag')) == ['kc_bm25', 'kc_hnsw']
    assert sorted(m.card_id for m in membership.members(snap2, domain='databases')) == ['kc_hnsw_db', 'kc_quant']
    assert placement.verify_invariants(snap2, ptrs2) == []

    # Return move recorded in placement_log.jsonl
    log_path = root / '_data/secondbrain/placement_log.jsonl'
    log_rows = [json.loads(line) for line in log_path.read_text(encoding='utf-8').splitlines() if line.strip()]
    assert any(
        any(m.get('card_id') == 'kc_hnsw' and m.get('to_domain') == 'rag' for m in r.get('moves') or ())
        for r in log_rows
    )


def test_unmerge_home_new_domain_returns_canonical_after_t2_old_pillar_split(tmp_path, monkeypatch):
    """If the old domain's pillar was split/renamed at T2, unmerge resolves return pillar via placement_log."""
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    origin = _origin_b(snap0)
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=['HNSW 在数据库支持磁盘页缓存。'],
        home_domain='databases',
        home_pillar='旧数据库支柱',
        source_info={'path': '40_Sources/db_t2.md', 'sha256': 't2p2c', 'locator': 'sec 1'},
        language='zh',
    )
    mres = merge.apply_merge(root, plan, snapshot=snap0)

    # T2: rename rag pillar 检索索引 -> 新检索架构 via placement.apply (pillar_map)
    snap1 = read_snapshot(root)
    rag_moc = snap1.catalog['domains']['rag']['moc']
    pplan_t2 = placement.PlacementPlan(
        moves=(placement.Move(card_id='kc_bm25', to_domain='rag', to_pillar='新检索架构'),),
        taxonomy_overrides={
            rag_moc: {
                'title': rag_moc,
                'narrative': 'RAG 主线。',
                'pillars': [{'name': '新检索架构', 'order': 1, 'why': '演进后的检索支柱。'}],
            },
        },
        pillar_map={'rag': {'检索索引': '新检索架构'}},
        reason='T2 rag pillar evolution',
    )
    placement.apply(root, pplan_t2, snapshot=snap1)

    # T3: unmerge resolves relocated_from pillar 向量检索 -> 新检索架构
    ures = merge.unmerge(root, mres.merge_id, apply=True)
    assert ures.status == 'applied'
    assert ures.canonical_returned_to['domain'] == 'rag'
    assert ures.canonical_returned_to['pillar'] == '新检索架构'
    snap2 = read_snapshot(root)
    ptrs2 = pointer_store.load(root)
    assert snap2.cards['kc_hnsw'].domain == 'rag'
    assert snap2.cards['kc_hnsw'].fm['pillar'] == '新检索架构'
    assert ptrs2 == []
    assert placement.verify_invariants(snap2, ptrs2) == []



def test_unmerge_flat_pillar_clears_stale_topic_equal_to_old_pillar(tmp_path, monkeypatch):
    """Real-vault regression: when a 3-level flat pillar records origin.topic == old_pillar
    and T2 regroups/splits that pillar into new flat pillars, T3 unmerge must not emit a
    stale ``topic: <old_pillar>`` line (which triggers I1_unclassified)."""
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    # Build origin explicitly with topic == old flat pillar name (matching real ingest output)
    meta = {
        'id': 'kc_hnsw_db',
        'title': 'HNSW 向量存储引擎',
        'kind': 'mechanism',
        'domain': 'databases',
        'pillar': '旧数据库支柱',
        'topic': '旧数据库支柱',
        'tags': ['review', 'flashcards/databases'],
        'aliases': [],
        'sources': [{'path': '40_Sources/db_flat.md', 'sha256': 'flat1234', 'locator': 'sec 1'}],
        'relations': [],
        'status': 'confirmed',
        'created': '2026-12-04',
    }
    fields = {
        'essence': '验证三层平支柱拆迁后的 unmerge 不会残留旧 topic。',
        'propositions': ['HNSW 建图依赖 M 与 efConstruction。'],
        'intuition': None,
        'confusions': [],
        'flashcards': [{'q': '平支柱拆回检查什么？', 'a': '不残留旧支柱名作为 topic。'}],
    }
    origin = merge.build_origin_snapshot(meta, fields, [], language='zh')
    mplan = merge.plan_merge(
        snap0, 'kc_hnsw', origin,
        add_props=['HNSW 建图依赖 M 与 efConstruction。'],
        add_flashcards=[{'q': '平支柱拆回检查什么？', 'a': '不残留旧支柱名作为 topic。'}],
        source_info={'path': '40_Sources/db_flat.md', 'sha256': 'flat1234', 'locator': 'sec 1'},
        language='zh',
    )
    mres = merge.apply_merge(root, mplan, snapshot=snap0)

    # T2: split flat pillar 旧数据库支柱 -> 向量压缩存储 (also flat, no topics list)
    snap1 = read_snapshot(root)
    db_moc = snap1.catalog['domains']['databases']['moc']
    pplan = placement.PlacementPlan(
        moves=(placement.Move(card_id='kc_quant', to_domain='databases', to_pillar='向量压缩存储'),),
        pointer_moves=(placement.PointerMove(
            domain='databases', old_pillar='旧数据库支柱', new_pillar='向量压缩存储', into='kc_hnsw',
        ),),
        taxonomy_overrides={
            db_moc: {
                'title': db_moc,
                'narrative': '向量存储与索引。',
                'pillars': [{'name': '向量压缩存储', 'order': 1, 'why': '拆出的新平支柱。'}],
            },
        },
        pillar_map={'databases': {'旧数据库支柱': ['向量压缩存储']}},
        reason='T2 flat pillar regroup split',
    )
    placement.apply(root, pplan, snapshot=snap1)

    # T3: unmerge must succeed cleanly with 0 I1-I7 violations and no stale topic line
    ures = merge.unmerge(root, mres.merge_id, apply=True)
    assert ures.status == 'applied'
    assert ures.origin_pillar == '向量压缩存储'
    snap2 = read_snapshot(root)
    ptrs2 = pointer_store.load(root)
    restored = snap2.cards['kc_hnsw_db']
    assert restored.fm['pillar'] == '向量压缩存储'
    assert 'topic:' not in restored.raw.decode('utf-8').split('\n---\n', 1)[0]
    assert placement.verify_invariants(snap2, ptrs2, root=root) == []
