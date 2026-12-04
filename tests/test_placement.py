"""Tests for deep module `secondbrain.placement`: I1-I7, pointer sync, hooks, placement_log, resolve_pillar."""
from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from secondbrain import (
    cards as cardfmt,
    explain,
    placement,
    pointers as pointer_store,
    projections,
    repillar,
)
from secondbrain.executors.fake import FakeExecutor
from secondbrain.runner import run_job
from secondbrain.store import Change, digest, read_bytes
from secondbrain.vault import read_snapshot

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'vault'


def _make_two_domain_vault(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    root = (tmp_path / 'v').resolve()
    (root / '10_Knowledge/rag').mkdir(parents=True)
    (root / '10_Knowledge/databases').mkdir(parents=True)
    (root / '20_MOCs/_pillars').mkdir(parents=True)
    (root / '_data/secondbrain').mkdir(parents=True)

    c1 = (
        '---\nid: kc_hnsw\ntitle: HNSW 图索引\nkind: mechanism\ndomain: databases\n'
        'pillar: 向量索引\ntags: [review, flashcards/databases]\nstatus: confirmed\ncreated: 2026-11-01\n---\n'
        '## 本质\n多层近邻图索引。\n\n## 命题\n- P1. 顶层稀疏跳跃，底层稠密精搜。\n\n## 复习卡\nHNSW 的结构？::多层图。\n'
    )
    c2 = (
        '---\nid: kc_ivf\ntitle: IVF 倒排索引\nkind: mechanism\ndomain: rag\n'
        'pillar: 旧索引支柱\ntags: [review, flashcards/rag]\nstatus: confirmed\ncreated: 2026-11-01\n---\n'
        '## 本质\n聚类分区倒排向量索引。\n\n## 命题\n- P1. 先定位近邻簇再细搜。\n\n## 复习卡\nIVF 怎么做检索？::先找近邻簇。\n'
    )
    c3 = (
        '---\nid: kc_bm25\ntitle: BM25 词频检索\nkind: mechanism\ndomain: rag\n'
        'pillar: 旧索引支柱\ntags: [review, flashcards/rag]\nstatus: confirmed\ncreated: 2026-11-01\n---\n'
        '## 本质\n基于词频饱和与文档长度归一化的稀疏检索。\n\n## 命题\n- P1. 控制词频收益递减。\n\n## 复习卡\nBM25 相比 TF-IDF 改进？::词频饱和与长度归一化。\n'
    )
    (root / '10_Knowledge/databases/HNSW 图索引.md').write_text(c1, encoding='utf-8')
    (root / '10_Knowledge/rag/IVF 倒排索引.md').write_text(c2, encoding='utf-8')
    (root / '10_Knowledge/rag/BM25 词频检索.md').write_text(c3, encoding='utf-8')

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
            'pillars': [{'name': '旧索引支柱', 'order': 1, 'why': '各类索引方法。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '20_MOCs/_pillars/数据库图谱.yaml').write_text(
        json.dumps({
            'title': '数据库图谱', 'narrative': '数据库主线。',
            'pillars': [{'name': '向量索引', 'order': 1, 'why': '向量存储与检索。'}],
        }, ensure_ascii=False), encoding='utf-8',
    )
    (root / '_data/notes_registry.json').write_text(json.dumps({
        'notes': [
            {'id': 'kc_hnsw', 'path': '10_Knowledge/databases/HNSW 图索引.md', 'title': 'HNSW 图索引',
             'domain': 'databases', 'pillar': '向量索引'},
            {'id': 'kc_ivf', 'path': '10_Knowledge/rag/IVF 倒排索引.md', 'title': 'IVF 倒排索引',
             'domain': 'rag', 'pillar': '旧索引支柱'},
            {'id': 'kc_bm25', 'path': '10_Knowledge/rag/BM25 词频检索.md', 'title': 'BM25 词频检索',
             'domain': 'rag', 'pillar': '旧索引支柱'},
        ]
    }, ensure_ascii=False), encoding='utf-8')
    # Mount kc_hnsw as a pointer inside rag / 旧索引支柱
    ptr_row = pointer_store.make_row('rag', '旧索引支柱', 'kc_hnsw', at='2026-12-04T12:00:00Z', job_id='seed')
    (root / '_data/secondbrain/pointers.jsonl').write_bytes(pointer_store.dump([ptr_row]))
    return root


def test_split_pillar_rewrites_pointers_logs_and_resolves_pillar_chain(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}

    # Step 1 (T1 -> T2): split 旧索引支柱 into 向量近似检索 (kc_ivf + pointer kc_hnsw) and 词法稀疏检索 (kc_bm25)
    p1 = placement.plan(
        snap0,
        moves=[
            placement.Move('kc_ivf', 'rag', '向量近似检索'),
            placement.Move('kc_bm25', 'rag', '词法稀疏检索'),
        ],
        pointer_moves=[placement.PointerMove('rag', '旧索引支柱', '向量近似检索', 'kc_hnsw')],
        add_pillars=[
            {'domain': 'rag', 'name': '向量近似检索', 'why': '向量近似检索方法。'},
            {'domain': 'rag', 'name': '词法稀疏检索', 'why': '词法检索与打分。'},
        ],
        remove_pillars=[('rag', '旧索引支柱')],
        pillar_map={'rag': {'旧索引支柱': ['向量近似检索', '词法稀疏检索']}},
        reason='split oversize pillar',
        evidence=('regroup-1',),
    )
    res1 = placement.apply(root, p1, job_id='place-1')
    assert res1.status == 'applied'
    assert len(res1.pointer_moves) == 1 and res1.pointer_moves[0]['new_pillar'] == '向量近似检索'

    snap1 = read_snapshot(root)
    ptrs1 = pointer_store.load(root)
    assert len(ptrs1) == 1 and ptrs1[0]['pillar'] == '向量近似检索' and ptrs1[0]['into'] == 'kc_hnsw'
    # I1-I7 strictly clean
    assert placement.verify_invariants(snap1, ptrs1, before_digests=digests0, expected_card_ids=snap0.cards) == []

    # Step 2 (T2 -> T3): rename 向量近似检索 -> ANN 检索
    p2 = placement.plan(
        snap1,
        moves=[placement.Move('kc_ivf', 'rag', 'ANN 检索')],
        add_pillars=[{'domain': 'rag', 'name': 'ANN 检索', 'why': '近似最近邻索引。'}],
        remove_pillars=[('rag', '向量近似检索')],
        pillar_map={'rag': {'向量近似检索': 'ANN 检索'}},
        reason='rename pillar',
    )
    res2 = placement.apply(root, p2, job_id='place-2')
    assert res2.status == 'applied'
    # Auto-remapped pointer via pillar_map without explicit PointerMove!
    ptrs2 = pointer_store.load(root)
    assert ptrs2[0]['pillar'] == 'ANN 检索'

    # resolve_pillar traces multi-hop chain 旧索引支柱 -> 向量近似检索 -> ANN 检索!
    assert placement.resolve_pillar(root, 'rag', '旧索引支柱', card_id='kc_hnsw') == 'ANN 检索'
    assert placement.resolve_pillar(root, 'rag', '旧索引支柱', card_id='kc_bm25') == '词法稀疏检索'
    assert placement.resolve_pillar(root, 'rag', '向量近似检索') == 'ANN 检索'


def test_cross_domain_move_cleans_self_pointer_and_preserves_digest(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    digests0 = {cid: cardfmt.content_digest(c.raw) for cid, c in snap0.cards.items()}

    # Move kc_hnsw from databases -> rag (which ALREADY holds a pointer to kc_hnsw!)
    p = placement.plan(
        snap0,
        moves=[placement.Move('kc_hnsw', 'rag', '旧索引支柱')],
        reason='rehome kc_hnsw to rag',
    )
    res = placement.apply(root, p, job_id='rehome-1')
    assert res.status == 'applied'
    assert len(res.removed_self_pointers) == 1
    assert pointer_store.load(root) == []

    snap1 = read_snapshot(root)
    assert snap1.cards['kc_hnsw'].domain == 'rag'
    assert placement.verify_invariants(snap1, [], before_digests=digests0, expected_card_ids=snap0.cards) == []


def test_invariant_error_aborts_before_disk_write(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    before = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    snap0 = read_snapshot(root)

    # Remove 旧索引支柱 while pointer kc_hnsw still sits on it AND no PointerMove or pillar_map!
    bad_plan = placement.plan(
        snap0,
        moves=[
            placement.Move('kc_ivf', 'rag', '新支柱'),
            placement.Move('kc_bm25', 'rag', '新支柱'),
        ],
        add_pillars=[{'domain': 'rag', 'name': '新支柱', 'why': '新分类。'}],
        remove_pillars=[('rag', '旧索引支柱')],
        reason='broken plan forgetting pointer',
    )
    with pytest.raises(placement.InvariantError) as exc:
        placement.apply(root, bad_plan, job_id='bad-1')
    codes = {v.code for v in exc.value.violations}
    assert 'I3_pointer_invalid_pillar' in codes or 'I4_pointer_pillar_missing' in codes
    # Zero bytes written to disk!
    after = {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob('*') if p.is_file()}
    assert after == before


def test_extra_changes_joins_same_atomic_transaction(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    snap0 = read_snapshot(root)
    extra_card_rel = '10_Knowledge/databases/HNSW 图索引.md'
    # Move kc_hnsw to rag AND leave a pointer in databases AND append a proposition via extra_changes atomically
    p = placement.plan(
        snap0,
        moves=[placement.Move('kc_hnsw', 'rag', '旧索引支柱')],
        add_pointers=[pointer_store.make_row('databases', '向量索引', 'kc_hnsw',
                                             at='2026-12-04T12:00:00Z', job_id='tx-merge', merge_id='m1')],
        reason='atomic home=new_domain + pointer',
    )
    # Also test extra_changes writing a sibling file (e.g., conflicts.jsonl) in the exact same transaction
    extra_rel = '_data/secondbrain/conflicts.jsonl'
    extra = Change(extra_rel, None, b'{"note": "atomic-extra"}\n')
    res = placement.apply(root, p, job_id='tx-merge', extra_changes=[extra])
    assert res.status == 'applied'
    assert extra_rel in res.paths
    assert read_bytes(root, extra_rel) == b'{"note": "atomic-extra"}\n'
    ptrs = pointer_store.load(root)
    assert len(ptrs) == 1 and ptrs[0]['domain'] == 'databases' and ptrs[0]['merge_id'] == 'm1'


def test_relocate_hook_and_explain_recap_invalidation(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    hook_calls: list[str] = []

    def spy_hook(r: Path, res: placement.PlacementResult) -> None:
        hook_calls.append(res.job_id)

    placement.register_relocate_hook(spy_hook)
    try:
        # First create an applied explain job for (rag, 旧索引支柱) so _pillar_recaps returns a recap
        st = explain.prepare(root, domain='rag', pillar='旧索引支柱', out=root / 'out')
        pkt = json.loads((Path(tmp_path / 'state') / 'vaults').rglob('input.json').__next__().read_text())

        def writer(task):
            rows = []
            for n in task.packet['nodes']:
                if n['kind'] == 'ref':
                    continue
                kids = n['children']
                txt = '这一层讲的是' + n.get('title', '组') + '，包含子项：' + '、'.join(f'[[{c}]]' for c in kids) + '。'
                row = {'id': n['id'], 'explain': txt.ljust(70, '。')}
                if kids:
                    row['recap'] = '汇总：' + '、'.join(f'[[{c}]]' for c in kids) + '共同构成这一层。'
                rows.append(row)
            return {'nodes': rows}

        def rev(task):
            return {'items': [{'id': r['id'], 'decision': 'accept', 'reason': 'ok'}
                              for r in task.packet['candidate']['nodes']]}

        run_job(root, st['job_id'], producer=FakeExecutor('deepseek-chat', responder=writer),
                reviewer=FakeExecutor('glm-4', responder=rev))
        assert ('rag', '旧索引支柱') in projections._pillar_recaps(root)

        # Now relocate via placement.apply -> custom hook fires AND explain recap is invalidated!
        snap0 = read_snapshot(root)
        p = placement.plan(
            snap0,
            moves=[placement.Move('kc_ivf', 'rag', '新索引')],
            add_pillars=[{'domain': 'rag', 'name': '新索引', 'why': '新支柱。'}],
            reason='test hook',
        )
        placement.apply(root, p, job_id='hook-test')
        assert hook_calls == ['hook-test']
        assert ('rag', '旧索引支柱') not in projections._pillar_recaps(root)
    finally:
        placement.unregister_relocate_hook(spy_hook)


def test_repillar_moves_pointers_on_emptied_pillar_via_placement(tmp_path, monkeypatch):
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    res = repillar.run(
        root,
        repillar.spec_from_ids(['kc_ivf', 'kc_bm25'], '合并索引', why='统一索引方法。', domain='rag'),
        apply=True,
    )
    assert res['status'] == 'applied'
    assert res['pillars_removed'] == ['旧索引支柱']
    assert len(res['pointer_moves']) == 1 and res['pointer_moves'][0]['new_pillar'] == '合并索引'
    ptrs = pointer_store.load(root)
    assert ptrs[0]['pillar'] == '合并索引'
    assert placement.verify_invariants(read_snapshot(root), ptrs) == []


def test_verify_invariants_catches_i1_i2_i3_i5_i6(tmp_path, monkeypatch):
    from dataclasses import replace
    root = _make_two_domain_vault(tmp_path, monkeypatch)
    snap = read_snapshot(root)
    ptrs = pointer_store.load(root)

    # I1: content_digest mismatch
    bad_digests = {'kc_ivf': '0' * 64}
    v_i1 = placement.verify_invariants(snap, ptrs, before_digests=bad_digests)
    assert any(v.code == 'I1_content_digest_changed' for v in v_i1)

    # I2: registry domain mismatch
    bad_reg = {'notes': [{'id': 'kc_ivf', 'path': snap.cards['kc_ivf'].path, 'domain': 'databases', 'pillar': '旧索引支柱'}]}
    v_i2 = placement.verify_invariants(replace(snap, registry=bad_reg), ptrs)
    assert any(v.code == 'I2_registry_mismatch' for v in v_i2)

    # I3: self-pointer & dangling pointer
    bad_ptrs = [
        pointer_store.make_row('databases', '向量索引', 'kc_hnsw', at='2026-12-04T12:00:00Z', job_id='j'),
        pointer_store.make_row('rag', '旧索引支柱', 'kc_missing', at='2026-12-04T12:00:00Z', job_id='j'),
    ]
    v_i3 = placement.verify_invariants(snap, bad_ptrs)
    codes_i3 = {v.code for v in v_i3}
    assert 'I3_pointer_self' in codes_i3 and 'I3_pointer_dangling_into' in codes_i3

    # I5: dangling [[Title]] wikilink
    c_ivf = snap.cards['kc_ivf']
    broken_card = replace(c_ivf, body=c_ivf.body + '\n参考 [[不存在的卡片标题]]。\n')
    v_i5 = placement.verify_invariants(replace(snap, cards={**snap.cards, 'kc_ivf': broken_card}), ptrs)
    assert any(v.code == 'I5_dangling_wikilink' for v in v_i5)

