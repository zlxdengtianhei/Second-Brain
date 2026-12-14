"""End-to-end regression suite for Wave 2: EXP 1–5, T1->T2->T3 cross-time evolution, and 8 legacy retirements."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re

import pytest

from secondbrain import (
    bridges,
    cards as cardfmt,
    cli,
    explain,
    membership,
    merge,
    moc,
    placement,
    pointers,
    projections,
    review_registry as rr,
    reviews,
    vault,
)
from secondbrain.export import skeleton as export_skeleton
from secondbrain.pipelines import ingest, source_check
from tests.test_merge_unmerge import _make_vault, _origin_b


def _now(hour: int = 10, day_offset: int = 0) -> datetime:
    tz = timezone(timedelta(hours=1))
    return datetime(2026, 12, 4, hour, 0, 0, tzinfo=tz) + timedelta(days=day_offset)


# ---------------------------------------------------------------------------
# EXP 1: Order independence + atomic home == new_domain move + rollback
# ---------------------------------------------------------------------------
def test_exp1_forward_and_reverse_home_selection_and_atomic_move_rollback(tmp_path, monkeypatch):
    """Forward (stay in rag) and reverse (move databases -> rag) both land canonical in rag with pointer in databases;
    a mid-transaction write error rolls back every file cleanly."""
    # --- Forward: canonical already in rag, incoming from databases with home='rag' ---
    root_fwd = _make_vault(tmp_path / 'fwd', monkeypatch)
    snap_fwd = vault.read_snapshot(root_fwd)
    plan_fwd = merge.plan_merge(
        snap_fwd, 'kc_hnsw', _origin_b(snap_fwd),
        add_props=['HNSW 在数据库侧支持 WAL 持久恢复。'],
        add_flashcards=[{'q': '数据库侧如何持久恢复 HNSW？', 'a': '通过 WAL。'}],
        home_domain='rag',
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 1'},
        job_id='exp1-fwd',
        title_of={cid: c.title for cid, c in snap_fwd.cards.items()}.get,
    )
    res_fwd = merge.apply_merge(root_fwd, plan_fwd, dry_run=False)
    assert res_fwd.status == 'applied' and res_fwd.relocated is False
    after_fwd = vault.read_snapshot(root_fwd)
    assert after_fwd.cards['kc_hnsw'].domain == 'rag'
    assert len(pointers.load(root_fwd)) == 1 and pointers.load(root_fwd)[0]['domain'] == 'databases'

    # --- Reverse: canonical in databases, incoming from rag with home='rag' (atomic relocate + merge + reverse ptr) ---
    root_rev = _make_vault(tmp_path / 'rev', monkeypatch)
    # First move kc_hnsw to databases so it starts there
    placement.apply(
        root_rev,
        placement.PlacementPlan(
            moves=(placement.Move('kc_hnsw', to_domain='databases', to_pillar='旧数据库支柱'),),
            reason='setup reverse order',
            rebuild_entries=True,
        ),
        job_id='exp1-setup', dry_run=False,
    )
    snap_rev = vault.read_snapshot(root_rev)
    assert snap_rev.cards['kc_hnsw'].domain == 'databases'

    # Construct an origin card from rag
    origin_rag = merge.build_origin_snapshot(
        {'id': 'kc_hnsw_rag', 'title': 'HNSW RAG 视角', 'kind': 'mechanism',
         'domain': 'rag', 'pillar': '检索索引', 'status': 'confirmed', 'created': '2026-12-04'},
        {'essence': 'RAG 侧的 HNSW 视角。',
         'propositions': ['HNSW 在 RAG 侧通过 efSearch 控制召回。'],
         'flashcards': [{'q': 'RAG 侧用什么控制召回？', 'a': 'efSearch。'}]},
        [], language='zh',
    )
    plan_rev = merge.plan_merge(
        snap_rev, 'kc_hnsw', origin_rag,
        add_props=['HNSW 在 RAG 侧通过 efSearch 控制召回。'],
        add_flashcards=[{'q': 'RAG 侧用什么控制召回？', 'a': 'efSearch。'}],
        home_domain='rag', home_pillar='检索索引',
        source_info={'path': '40_Sources/rag.md', 'sha256': 'sha-rag', 'locator': 'sec 2'},
        job_id='exp1-rev',
        title_of={cid: c.title for cid, c in snap_rev.cards.items()}.get,
    )

    # First inject a mid-transaction write failure to verify atomic rollback!
    before_bytes = {
        p.relative_to(root_rev).as_posix(): p.read_bytes()
        for p in root_rev.rglob('*') if p.is_file() and '.state' not in p.parts
    }
    import secondbrain.store as store_mod
    orig_apply_changes = placement.apply_changes

    def fail_mid_tx(*args, **kwargs):
        raise store_mod.Conflict('injected mid-tx conflict')

    monkeypatch.setattr(placement, 'apply_changes', fail_mid_tx)
    with pytest.raises(store_mod.Conflict, match='injected mid-tx conflict'):
        merge.apply_merge(root_rev, plan_rev, dry_run=False)
    monkeypatch.setattr(placement, 'apply_changes', orig_apply_changes)

    after_fail_bytes = {
        p.relative_to(root_rev).as_posix(): p.read_bytes()
        for p in root_rev.rglob('*') if p.is_file() and '.state' not in p.parts
    }
    assert after_fail_bytes == before_bytes

    # Now apply cleanly: canonical lands in rag, reverse pointer in databases, 1 ledger row
    res_rev = merge.apply_merge(root_rev, plan_rev, dry_run=False)
    assert res_rev.status == 'applied' and res_rev.relocated is True
    after_rev = vault.read_snapshot(root_rev)
    assert after_rev.cards['kc_hnsw'].domain == 'rag'
    assert after_rev.cards['kc_hnsw'].fm['pillar'] == '检索索引'
    assert any(p['into'] == 'kc_hnsw' and p['domain'] == 'databases' for p in pointers.load(root_rev))
    assert len(merge.active_merges(root_rev)) == 1


# ---------------------------------------------------------------------------
# EXP 2: Pillar split preserves pointer invariants (pointer_pillar_missing == 0)
# ---------------------------------------------------------------------------
def test_exp2_pillar_split_remaps_pointers_with_zero_missing_and_no_into_sha(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    # Mount pointer into 旧数据库支柱
    p_path = root / '_data' / 'secondbrain' / 'pointers.jsonl'
    p_path.parent.mkdir(parents=True, exist_ok=True)
    p_row = pointers.make_row('databases', '旧数据库支柱', 'kc_hnsw', at='2026-12-04T09:00:00Z', job_id='exp2-ptr')
    assert 'into_sha' not in p_row and p_row['kind'] == pointers.POINTER
    p_path.write_text(json.dumps(p_row, ensure_ascii=False) + '\n', encoding='utf-8')

    # Split 旧数据库支柱 -> 向量存储引擎 + 压缩存储 via placement.apply
    snap_before = vault.read_snapshot(root)
    pplan_split = placement.plan(
        snap_before,
        moves=[placement.Move('kc_quant', 'databases', '压缩存储')],
        pointer_moves=[placement.PointerMove('databases', '旧数据库支柱', '向量存储引擎', 'kc_hnsw')],
        add_pillars=[
            {'domain': 'databases', 'name': '向量存储引擎', 'order': 1, 'why': '主向量索引存储。'},
            {'domain': 'databases', 'name': '压缩存储', 'order': 2, 'why': '向量压缩与量化。'},
        ],
        remove_pillars=[('databases', '旧数据库支柱')],
        pillar_map={'databases': {'旧数据库支柱': ['向量存储引擎', '压缩存储']}},
        reason='split database pillar',
    )
    res = placement.apply(root, pplan_split, job_id='exp2-split', dry_run=False)
    assert res.status == 'applied'
    snap = vault.read_snapshot(root)
    ptrs = pointers.load(root)
    assert len(ptrs) == 1
    assert ptrs[0]['pillar'] == '向量存储引擎'
    assert 'into_sha' not in ptrs[0]
    violations = placement.verify_invariants(
        snap, ptrs, allowed_dangling_links={('kc_quant', 'HNSW 向量存储引擎')},
    )
    assert violations == []
    assert not any(v.code == 'I2_pointer_pillar_missing' for v in violations)


# ---------------------------------------------------------------------------
# EXP 3: Unlimited merge (11+ props, 10+ flashcards) & wholesale flashcard append
# ---------------------------------------------------------------------------
def test_exp3_unlimited_merge_and_wholesale_flashcards_without_refusal_or_split():
    """11 existing propositions + 3 added (=14) and 10 existing flashcards + 4 added (=14) merge without refusal;
    same-question flashcards with different answers are both kept; only verbatim identical q::a is skipped."""
    existing_props = [f'Existing proposition {i}.' for i in range(1, 12)]
    existing_fcs = [{'q': f'Existing Q{i}?', 'a': f'Existing A{i}.'} for i in range(1, 11)]
    incoming_props = ['New prop 12.', 'New prop 13.', 'New prop 14.']
    incoming_fcs = [
        {'q': 'Existing Q1?', 'a': 'Existing A1.'},                   # exact verbatim duplicate -> skipped
        {'q': 'Existing Q1?', 'a': 'Alternative perspective A1b.'},   # same Q, different A -> KEPT wholesale!
        {'q': 'New Q11?', 'a': 'New A11.'},
        {'q': 'New Q12?', 'a': 'New A12.'},
    ]

    # 1. Check source_check.take() (same-source merge)
    took = source_check.take(existing_props, existing_fcs, {'propositions': incoming_props}, incoming_fcs)
    assert len(took['propositions']) == 14
    assert len(took['flashcards']) == 13  # 10 + 3 (only exact duplicate skipped)
    assert {'q': 'Existing Q1?', 'a': 'Alternative perspective A1b.'} in took['flashcards']

    # 2. Check ingest._patch_fits() (existing-card merge)
    from types import SimpleNamespace
    p_lines = '\n'.join(f'- P{i}. {p}' for i, p in enumerate(existing_props, 1))
    q_lines = '\n'.join(f'{f["q"]}::{f["a"]}' for f in existing_fcs)
    old_card = SimpleNamespace(body=f'## Essence\nE\n\n## Propositions\n{p_lines}\n\n## Related\nNone.\n\n## Review cards\n{q_lines}\n')
    problem, add_p, add_f = ingest._patch_fits(
        old_card, {'propositions': incoming_props}, offered_flashcards=incoming_fcs,
    )
    assert problem is None
    assert add_p == incoming_props
    assert len(add_f) == 3
    assert {'q': 'Existing Q1?', 'a': 'Alternative perspective A1b.'} in add_f


# ---------------------------------------------------------------------------
# EXP 4 + T3: T1 roundtrip gate + T1 -> T2 -> T3 cross-time unmerge + migrate
# ---------------------------------------------------------------------------
def test_exp4_t1_roundtrip_fallback_and_t1_t2_t3_evolution_unmerge_with_review_migrate(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = vault.read_snapshot(root)
    t0 = _now(9)

    # Part A: T1 deliberate tampered plan (missing op) fails verify_roundtrip -> fallback needs-review
    bad_plan = merge.plan_merge(
        snap0, 'kc_hnsw', _origin_b(snap0),
        add_props=['临时测试命题。'],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 0'},
        job_id='exp4-bad',
        title_of={cid: c.title for cid, c in snap0.cards.items()}.get,
    )
    bad_plan.ledger_row['ops'] = []  # corrupt ops so roundtrip cannot invert!
    with pytest.raises(merge.RoundtripFailed):
        merge.verify_roundtrip(bad_plan)
    fb_res = merge.apply_merge(root, bad_plan, dry_run=False, fallback_needs_review=True)
    assert fb_res.status == 'fallback_needs_review'
    assert vault.read_snapshot(root).cards['kc_hnsw'].raw == snap0.cards['kc_hnsw'].raw

    # Part B: Clean T1 merge + per-domain review + T2 evolution + T3 CLI unmerge + mode="migrate"
    root2 = _make_vault(tmp_path / 'evo', monkeypatch)
    snap1 = vault.read_snapshot(root2)
    plan = merge.plan_merge(
        snap1, 'kc_hnsw', _origin_b(snap1),
        add_props=['HNSW 在数据库存储引擎里采用分层持久化页布局。'],
        add_flashcards=[{'q': '数据库侧 HNSW 如何持久化？', 'a': '分层持久化页布局。'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        relinks=[{'card': 'kc_quant', 'from_target': 'kc_hnsw_db', 'to_target': 'kc_hnsw'}],
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 1'},
        job_id='exp4-t1',
        title_of={cid: c.title for cid, c in snap1.cards.items()}.get,
    )
    merge.verify_roundtrip(plan, title_of={cid: c.title for cid, c in snap1.cards.items()}.get)
    mres = merge.apply_merge(root2, plan, dry_run=False)
    assert mres.status == 'applied'

    # Log independent FSRS reviews in rag (rating=4) and databases (rating=2)
    reviews.log(root2, 'kc_hnsw', t0, rating=4, domain='rag', device='dev1')
    reviews.log(root2, 'kc_hnsw', t0 + timedelta(minutes=10), rating=2, domain='databases', device='dev1')
    db_state_t1 = rr.load(reviews.review_dir(root2)).scoped_states[('databases', 'kc_hnsw')]

    # T2a: append post-merge proposition P9 to canonical A
    snap_t1 = vault.read_snapshot(root2)
    hnsw_card = snap_t1.cards['kc_hnsw']
    p9_text = 'P9 后续追加命题：HNSW 并发写入需加细粒度图锁。'
    patched_a = cardfmt.patch(
        hnsw_card.raw, add_props=[p9_text],
        taken={'propositions': [p9_text]},
    )
    (root2 / hnsw_card.path).write_bytes(patched_a)

    # T2b: regroup/repillar deletes 旧数据库支柱 -> 向量存储引擎
    snap_t2a = vault.read_snapshot(root2)
    pplan_t2 = placement.plan(
        snap_t2a,
        moves=[placement.Move('kc_quant', 'databases', '向量存储引擎')],
        pointer_moves=[placement.PointerMove('databases', '旧数据库支柱', '向量存储引擎', 'kc_hnsw')],
        add_pillars=[{'domain': 'databases', 'name': '向量存储引擎', 'order': 1, 'why': '新向量存储支柱。'}],
        remove_pillars=[('databases', '旧数据库支柱')],
        pillar_map={'databases': {'旧数据库支柱': ['向量存储引擎']}},
        reason='T2 pillar rename',
    )
    placement.apply(root2, pplan_t2, job_id='exp4-t2-pillar', dry_run=False)

    # T2c: rename external card kc_quant (file + registry)
    snap_t2 = vault.read_snapshot(root2)
    q_card = snap_t2.cards['kc_quant']
    renamed_q = vault.patch_frontmatter(q_card.raw, {'title': '示例量化压缩（重命名版）'})
    (root2 / q_card.path).write_bytes(renamed_q)
    reg_p = root2 / '_data' / 'notes_registry.json'
    reg_data = json.loads(reg_p.read_text(encoding='utf-8'))
    for n in reg_data['notes']:
        if n['id'] == 'kc_quant':
            n['title'] = '示例量化压缩（重命名版）'
    reg_p.write_text(json.dumps(reg_data, ensure_ascii=False, indent=2), encoding='utf-8')

    # T3: CLI `sb unmerge <merge_id> --apply`
    rc = cli.main(['--vault', str(root2), 'unmerge', mres.merge_id, '--apply'])
    assert rc == 0

    snap_t3 = vault.read_snapshot(root2)
    assert 'kc_hnsw_db' in snap_t3.cards
    # Remapped deleted pillar via placement.resolve_pillar
    assert snap_t3.cards['kc_hnsw_db'].fm['pillar'] == '向量存储引擎'
    # Post-merge P9 preserved on canonical A, merged proposition removed
    a_props = cardfmt.propositions_of(snap_t3.cards['kc_hnsw'].body)
    assert p9_text in a_props
    assert 'HNSW 在数据库存储引擎里采用分层持久化页布局。' not in a_props
    # External relink restored on renamed kc_quant
    assert any(r.get('target') == 'kc_hnsw_db' for r in (snap_t3.cards['kc_quant'].fm.get('relations') or []))
    # Pointer removed & invariants I1-I7 clean
    assert pointers.load(root2) == []
    assert placement.verify_invariants(snap_t3, []) == []
    # Ledger tombstone recorded & active_merges empty
    assert merge.active_merges(root2) == []
    # Review progress migrated via append-only mode="migrate"
    rev_t3 = rr.load(reviews.review_dir(root2))
    assert ('databases', 'kc_hnsw_db') in rev_t3.scoped_states
    assert rev_t3.scoped_states[('databases', 'kc_hnsw_db')].stability == db_state_t1.stability


# ---------------------------------------------------------------------------
# EXP 5: All 7 entrypoints reach pointer members & live merge_ledger overlap_notice
# ---------------------------------------------------------------------------
def test_exp5_all_seven_entrypoints_reach_pointer_and_live_merge_overlap_notice(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = vault.read_snapshot(root)
    t0 = _now(10)

    # Perform real cross-domain merge on kc_hnsw -> mounts pointer in databases + active merge_ledger row
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', _origin_b(snap0),
        add_props=['HNSW 在数据库侧提供磁盘页预取优化。'],
        add_flashcards=[{'q': '数据库侧 HNSW 优化？', 'a': '磁盘页预取。'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 4'},
        job_id='exp5-merge',
        title_of={cid: c.title for cid, c in snap0.cards.items()}.get,
    )
    assert merge.apply_merge(root, plan, dry_run=False).status == 'applied'
    snap = vault.read_snapshot(root)

    # 1. MOC pillar pages include pointer in databases
    mproj = moc.build_mocs(snap)
    db_moc_pages = [v.decode('utf-8') for k, v in mproj.files.items() if '旧数据库支柱' in k or '数据库图谱' in k]
    assert any('kc_hnsw' in txt or snap.cards['kc_hnsw'].title in txt for txt in db_moc_pages)

    # 2. HOME / PillarGraph counts pointer in databases
    eproj = projections.entry_projection(snap, date(2026, 12, 4))
    home_md = eproj.files['HOME.md'].decode('utf-8')
    assert 'databases' in home_md and '1' in home_md

    # 3. learning_order includes pointer when studying databases
    db_metas = [m for m in reviews.card_metas(snap) if 'databases' in (m.domains or (m.domain,))]
    ordered, _ = rr.learning_order(db_metas)
    assert 'kc_hnsw' in [m.id for m in ordered]

    # 4. Review queue --domain databases reaches pointer in BOTH `new` and `due` states + carries overlap_notice
    q_new = reviews.queue(root, t0, domains=['databases'])
    hnsw_new = next(c for c in q_new['cards'] if c['id'] == 'kc_hnsw')
    assert hnsw_new['kind'] == 'new' and 'overlap_notice' in hnsw_new
    # Review in databases with rating=1 (learning step 1m -> due shortly!)
    reviews.log(root, 'kc_hnsw', t0, rating=1, domain='databases', device='dev-exp5')
    q_due = reviews.queue(root, t0 + timedelta(minutes=5), domains=['databases'])
    hnsw_due = next(c for c in q_due['cards'] if c['id'] == 'kc_hnsw')
    assert hnsw_due['kind'] == 'due' and 'overlap_notice' in hnsw_due

    # 5. Review status reports pointer_cards in databases and deduplicated global totals
    st = reviews.status(root, t0 + timedelta(minutes=5))
    assert st['domains']['databases']['pointer_cards'] == 1
    assert st['totals']['total'] == len(snap.cards)

    # 6. Daily review page renders live overlap_notice
    rproj = projections.review_projection(snap, date(2026, 12, 4))
    r_md = next(v.decode('utf-8') for k, v in rproj.files.items() if k.endswith('.md'))
    assert hnsw_due['overlap_notice'] in r_md

    # 7a. Explain reaches pointer members & propagates live merge_ledger overlap_notice
    exp_nodes = explain.build(snap, {'kind': 'pillar', 'domain': 'databases', 'pillar': '旧数据库支柱'})
    exp_hnsw = next(n for n in exp_nodes if n.get('card_id') == 'kc_hnsw')
    assert exp_hnsw.get('overlap_notice')

    # 7b. Export skeleton reaches pointer members & propagates live merge_ledger overlap_notice
    skel = export_skeleton.build(snap, domain='databases')
    skel_hnsw = skel['cards']['kc_hnsw']
    assert skel_hnsw.get('overlap_notice')


# ---------------------------------------------------------------------------
# 8 Legacy Retirements Static Grep-0 Verification on src/secondbrain/
# ---------------------------------------------------------------------------
def test_all_eight_legacy_compatibilities_are_retired_in_src():
    src_root = Path(__file__).resolve().parent.parent / 'src' / 'secondbrain'
    py_files = [p for p in src_root.rglob('*.py') if '__pycache__' not in p.parts]
    md_files = list((src_root / 'prompts').rglob('*.md'))

    # Retired files must not exist
    assert not (src_root / 'advise.py').exists()
    assert not (src_root / 'pipelines' / 'split.py').exists()
    assert not (src_root / 'prompts' / 'advise.md').exists()
    assert not (src_root / 'prompts' / 'review_advise.md').exists()
    assert not (src_root / 'prompts' / 'split_card.md').exists()
    assert not (src_root / 'prompts' / 'review_split.md').exists()

    forbidden_py = [
        (r'\bpointers\.BRIDGE\b', 'legacy #1 pointers.BRIDGE'),
        (r'\breread_count\b', 'legacy #1 reread_count'),
        (r'\bdef waiting\b', 'legacy #1 pointers.waiting()'),
        (r'\bdef keep_apart\b', 'legacy #2 bridges.keep_apart'),
        (r"['\"]apart['\"]", 'legacy #2 apart branch'),
        (r'\bdef changed\b.*into_sha', 'legacy #3 pointers.changed()'),
        (r'\b_split_plan\b|\bsplit_qa_only\b|\b_split_stage\b', 'legacy #4 ingest split slots'),
        (r'\bMAX_PROPOSITIONS\b|\bMAX_FLASHCARDS\b|\bflashcard_replace\b', 'legacy #5 hard caps / flashcard_replace'),
        (r'\bimport advise\b|from \. import advise', 'legacy #6 advise import'),
        (r'first-come-first-served|先有它的领域|had the concept first', 'legacy #8 first-come-first-served wording'),
    ]

    # `apart` is also the field of a split in `sb regroup` (how a new pillar differs from its siblings) and its
    # length limits in labels, which `sb guide` copies from the placement log and the organisation page shows: another
    # thing than the retired cross-domain branch, so those four files are not read for that one pattern; every other
    # file still is.
    elsewhere = {r"['\"]apart['\"]": {'regroup.py', 'labels.py', 'guide.py', 'projections.py'}}
    hits: list[str] = []
    for path in py_files:
        text = path.read_text(encoding='utf-8')
        rel = path.relative_to(src_root).as_posix()
        for pat, label in forbidden_py:
            if rel in elsewhere.get(pat, ()):
                continue
            if re.search(pat, text):
                hits.append(f'{rel}: matched {label} ({pat})')

    # Verify batch xr (legacy #7): REJUDGE_SCHEMA requires top-level 'items'
    assert 'items' in ingest.REJUDGE_SCHEMA['properties']
    assert md_files  # prompts directory intact
    assert hits == [], f'Retired legacy residues found: {hits}'


# ---------------------------------------------------------------------------
# Judge Regression Probes: P3 (self-pointer + hooks), P6A (multi-card extends), P6B (same + home=new)
# ---------------------------------------------------------------------------
def _make_ingest_judge_vault(tmp_path: Path, monkeypatch):
    from tests.ingest_helpers import build_ingest_vault
    from tests.helpers import EXISTING
    from tests.test_cross_domain_bridge import add_strong_bridge_type
    from tests.test_ingest import settings
    monkeypatch.setenv('SECONDBRAIN_STATE_DIR', str(tmp_path / 'state'))
    root = add_strong_bridge_type(build_ingest_vault(tmp_path / 'vault'))
    path = next((root / '10_Knowledge').rglob(f'{EXISTING}.md'))
    head = path.read_bytes().decode('utf-8').split('\n---\n', 1)[0] + '\n---\n'
    body = ('## 本质\n已有卡正文，保持逐字不动。\n\n## 命题\n- P1. 已有卡的第一条命题。\n\n'
            '## 相关\n暂无。\n\n## 复习卡\n已有卡问？::已有卡答。\n')
    path.write_bytes((head + body).encode('utf-8'))
    settings(chunk_chars=1000)
    return root


def test_judge_probe_p3_ingest_home_new_domain_cleans_self_pointer_and_runs_hooks(tmp_path, monkeypatch):
    """Blocker #1 / Probe P3: ingest home==new_domain removes pre-existing pointer, passes I1-I7, runs hooks."""
    from secondbrain import pointers as pointer_store, store
    from secondbrain.executors import FakeExecutor
    from tests.ingest_helpers import SOURCE_NAME, keep_all, with_diagrams, CARDS
    from tests.helpers import EXISTING
    from tests.test_cross_domain_bridge import OTHER_DOMAIN, OTHER_PILLAR, OTHER_TOPIC, ORDER_QUOTE, is_source_check_task
    from tests.test_invariants import SOURCE

    root = _make_ingest_judge_vault(tmp_path, monkeypatch)
    # Pre-seed an existing pointer in OTHER_DOMAIN pointing to EXISTING
    pre_ptr = pointer_store.make_row(OTHER_DOMAIN, OTHER_PILLAR, EXISTING, at='2026-12-01T00:00:00+00:00', job_id='pre-ptr')
    store.apply_changes(root, 'pre-ptr', [pointer_store.change(root, [pre_ptr])])

    hook_calls = []
    def _spy(r, res):
        hook_calls.append((Path(r), res))
    placement._RELOCATE_HOOKS.append(_spy)
    try:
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
                    {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}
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
        final = ingest.advance(root, job['job_id'],
                               producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                               reviewer=FakeExecutor('claude-test', responder=reviewer))
        assert final['status'] == 'applied'

        snap_after = vault.read_snapshot(root)
        ptrs_after = pointer_store.load(root)
        assert snap_after.cards[EXISTING].domain == OTHER_DOMAIN
        assert not any(p['domain'] == OTHER_DOMAIN and p['into'] == EXISTING for p in ptrs_after)
        assert any(p['domain'] == 'attention' and p['into'] == EXISTING for p in ptrs_after)
        assert placement.verify_invariants(snap_after, ptrs_after, root=root) == []
        log_rows = [json.loads(l) for l in (root / '_data/secondbrain/placement_log.jsonl').read_text(encoding='utf-8').splitlines() if l.strip()]
        assert any(r.get('removed_self_pointers') and r.get('moves') for r in log_rows)
        assert len(hook_calls) == 1
        assert hook_calls[0][1].removed_self_pointers
    finally:
        placement._RELOCATE_HOOKS.remove(_spy)


def test_judge_probe_p6a_multi_card_extends_same_target_unmerge_zero_loss(tmp_path, monkeypatch):
    """Blocker #3 / Probe P6A: 2 cards from same source both extend EXISTING -> 2 ledger rows -> unmerge loses 0."""
    from secondbrain import pointers as pointer_store
    from secondbrain.executors import FakeExecutor
    from tests.ingest_helpers import SOURCE_NAME, keep_all, with_diagrams, CARDS
    from tests.helpers import DOMAIN, EXISTING, PILLAR, TOPIC
    from tests.test_cross_domain_bridge import ORDER_QUOTE, is_source_check_task
    from tests.test_invariants import SOURCE

    root = _make_ingest_judge_vault(tmp_path, monkeypatch)
    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    q1 = CARDS['lantern-queue']['source_quotes'][0]
    q2 = CARDS['queue-order']['source_quotes'][0]
    c1 = {**CARDS['lantern-queue'], 'slug': 'lantern-queue', 'title': '灯笼有界队列',
          'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC,
          'propositions': ['灯笼队列用有界环形缓冲区施加背压。'],
          'flashcards': [{'q': '灯笼队列如何施加背压？', 'a': '用有界环形缓冲区。'}],
          'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'extends existing'}],
          'source_quotes': [q1]}
    c2 = {**CARDS['queue-order'], 'slug': 'queue-order', 'title': '队列保序公平性',
          'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC,
          'propositions': ['队列保序在多生产者间强制严格 FIFO 公平。'],
          'flashcards': [{'q': '队列保序如何保障公平？', 'a': '强制严格 FIFO 顺序。'}],
          'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'extends existing'}],
          'source_quotes': [q2]}

    def producer(task):
        text = task.packet['chunk']['text']
        cards_out = []
        cov = []
        if q1 in text:
            cards_out.append(c1)
            cov.append({'source_quote': q1, 'disposition': 'card', 'cards': ['lantern-queue'], 'reason': 'r1'})
        if q2 in text:
            cards_out.append(c2)
            cov.append({'source_quote': q2, 'disposition': 'card', 'cards': ['queue-order'], 'reason': 'r2'})
        if not cov:
            cov.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'})
        return {'cards': cards_out, 'new_topics': [], 'coverage': cov}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        cand_slugs = [c['slug'] for c in task.packet['candidate']['cards']]
        return {'cards': [
            {'slug': s, 'decision': 'accept', 'overlap': 'extends', 'with': [EXISTING], 'reason': f'ext {s}'}
            for s in cand_slugs
        ], 'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}

    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    final = ingest.advance(root, job['job_id'],
                           producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                           reviewer=FakeExecutor('claude-test', responder=reviewer))
    assert final['status'] == 'applied'

    active_rows = merge.active_merges(root)
    assert len(active_rows) == 2
    assert {r['origin']['title'] for r in active_rows} == {'灯笼有界队列', '队列保序公平性'}

    # Unmerge BOTH rows sequentially in reverse order -> 100% conservation, ZERO loss!
    for row in reversed(active_rows):
        ures = merge.unmerge(root, row['merge_id'], apply=True)
        assert ures.status == 'applied'

    snap_after = vault.read_snapshot(root)
    assert merge.active_merges(root) == []
    restored_by_title = {c.title: c for c in snap_after.cards.values()}
    assert '灯笼有界队列' in restored_by_title
    assert '队列保序公平性' in restored_by_title
    assert '有界环形缓冲区' in restored_by_title['灯笼有界队列'].body
    assert '灯笼队列如何施加背压' in restored_by_title['灯笼有界队列'].body
    assert '严格 FIFO 公平' in restored_by_title['队列保序公平性'].body
    assert '队列保序如何保障公平' in restored_by_title['队列保序公平性'].body
    assert '有界环形缓冲区' not in snap_after.cards[EXISTING].body
    assert '严格 FIFO 公平' not in snap_after.cards[EXISTING].body
    assert '已有卡的第一条命题' in snap_after.cards[EXISTING].body
    assert placement.verify_invariants(snap_after, pointer_store.load(root), root=root) == []


def test_judge_probe_p6b_cross_domain_same_home_new_domain_relocates_canonical(tmp_path, monkeypatch):
    """Non-Blocker #1 / Probe P6B: cross-domain same with home==new_domain moves canonical cleanly."""
    from secondbrain import pointers as pointer_store, store
    from secondbrain.executors import FakeExecutor
    from tests.ingest_helpers import SOURCE_NAME, with_diagrams, CARDS
    from tests.helpers import EXISTING
    from tests.test_cross_domain_bridge import OTHER_DOMAIN, OTHER_PILLAR, OTHER_TOPIC, ORDER_QUOTE
    from tests.test_invariants import SOURCE

    root = _make_ingest_judge_vault(tmp_path, monkeypatch)
    # Pre-seed a pointer in OTHER_DOMAIN to prove self-pointer cleanup also triggers on same+home relocation
    pre_ptr = pointer_store.make_row(OTHER_DOMAIN, OTHER_PILLAR, EXISTING, at='2026-12-01T00:00:00+00:00', job_id='pre-same')
    store.apply_changes(root, 'pre-same', [pointer_store.change(root, [pre_ptr])])

    hook_calls = []
    def _spy(r, res):
        hook_calls.append((Path(r), res))
    placement._RELOCATE_HOOKS.append(_spy)
    try:
        (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
        pebble = {**CARDS['queue-order'], 'slug': 'same-pebble', 'title': 'Same pebble concept',
                  'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
                  'relations': [], 'source_quotes': [ORDER_QUOTE], 'propositions': ['Pebbles keep arrival order.']}

        def producer(task):
            text = task.packet['chunk']['text']
            if ORDER_QUOTE in text:
                return {'cards': [pebble], 'new_topics': [], 'coverage': [
                    {'source_quote': ORDER_QUOTE, 'disposition': 'card', 'cards': [pebble['slug']], 'reason': 'r'},
                    {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}
            return {'cards': [], 'new_topics': [], 'coverage': [
                {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}

        def reviewer(task):
            return {'cards': [{'slug': 'same-pebble', 'decision': 'accept', 'overlap': 'same',
                               'with': [EXISTING], 'home': OTHER_DOMAIN, 'home_reason': 'new domain is canonical home',
                               'reason': 'same concept across domains with home in new domain'}],
                    'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}

        job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
        final = ingest.advance(root, job['job_id'],
                               producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                               reviewer=FakeExecutor('claude-test', responder=reviewer))
        assert final['status'] == 'applied'

        snap_after = vault.read_snapshot(root)
        ptrs_after = pointer_store.load(root)
        assert snap_after.cards[EXISTING].domain == OTHER_DOMAIN
        assert not any(p['domain'] == OTHER_DOMAIN and p['into'] == EXISTING for p in ptrs_after)
        assert any(p['domain'] == 'attention' and p['into'] == EXISTING for p in ptrs_after)
        assert placement.verify_invariants(snap_after, ptrs_after, root=root) == []
        assert len(hook_calls) == 1
    finally:
        placement._RELOCATE_HOOKS.remove(_spy)


# ---------------------------------------------------------------------------
# Wave 3 Fix 2: Conflict vs Merge Hard Mutual Exclusion + LaTeX Patch Fidelity
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('conflict_by,overlap_verdict', [
    ('producer', 'extends'),
    ('reviewer', 'extends'),
    ('reviewer', 'same'),
])
def test_wave3_conflict_forbids_merge_and_same_drop_with_real_card_id(tmp_path, monkeypatch, conflict_by, overlap_verdict):
    """Any card with a factual conflict against target must NEVER merge or be dropped/pointed into target."""
    from secondbrain import cards as cardfmt, layout as layouts
    from secondbrain.executors import FakeExecutor
    from tests.ingest_helpers import SOURCE_NAME, keep_all, with_diagrams, CARDS
    from tests.helpers import DOMAIN, EXISTING, PILLAR, TOPIC
    from tests.test_cross_domain_bridge import ORDER_QUOTE, is_source_check_task
    from tests.test_invariants import SOURCE

    root = _make_ingest_judge_vault(tmp_path, monkeypatch)
    snap_before = vault.read_snapshot(root)
    knowledge_digest_before = ingest.content_digest(snap_before.cards[EXISTING])
    props_before = cardfmt.propositions_of(snap_before.cards[EXISTING].body)
    fcs_before = cardfmt.flashcards_of(snap_before.cards[EXISTING].body)

    (root / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    conflict_detail = 'Existing card says no persistence; source says .faiss/.pkl files persist.'
    c_new = {
        **CARDS['queue-order'],
        'slug': 'faiss-persist',
        'title': 'FAISS 持久化机制',
        'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC,
        'propositions': ['FAISS 可保存为 .faiss 与 .pkl 文件实现持久化。'],
        'flashcards': [{'q': 'FAISS 如何持久化？', 'a': '保存为 .faiss 与 .pkl 文件。'}],
        'relations': [{'type': 'similar_to', 'target': EXISTING, 'note': 'same tool'}],
        'source_quotes': [ORDER_QUOTE],
        **({'conflicts': [{'with': EXISTING, 'detail': conflict_detail}]} if conflict_by == 'producer' else {}),
    }

    def producer(task):
        text = task.packet['chunk']['text']
        if ORDER_QUOTE in text:
            return {'cards': [c_new], 'new_topics': [], 'coverage': [
                {'source_quote': ORDER_QUOTE, 'disposition': 'card', 'cards': ['faiss-persist'], 'reason': 'r'},
                {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}
        return {'cards': [], 'new_topics': [], 'coverage': [
            {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}

    def reviewer(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        row = {
            'slug': 'faiss-persist', 'decision': 'accept', 'overlap': overlap_verdict,
            'with': [EXISTING], 'reason': 'same tool but conflicts',
        }
        if conflict_by == 'reviewer':
            row['conflicts'] = [{'with': EXISTING, 'detail': conflict_detail}]
        return {'cards': [row], 'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}

    job = ingest.prepare(root, root / '00_Inbox' / SOURCE_NAME)
    final = ingest.advance(root, job['job_id'],
                           producer=FakeExecutor('gpt-test', responder=with_diagrams(producer)),
                           reviewer=FakeExecutor('claude-test', responder=reviewer))
    assert final['status'] == 'applied'

    snap_after = vault.read_snapshot(root)
    # 1. Target card was NOT merged into: knowledge content_digest, propositions & flashcards unchanged, zero merge_ledger entries
    assert ingest.content_digest(snap_after.cards[EXISTING]) == knowledge_digest_before
    assert cardfmt.propositions_of(snap_after.cards[EXISTING].body) == props_before
    assert cardfmt.flashcards_of(snap_after.cards[EXISTING].body) == fcs_before
    assert merge.active_merges(root) == []

    # 2. Conflicting card written as an independent needs-review card with 'conflict' review_reason
    new_cards = [c for cid, c in snap_after.cards.items() if cid not in snap_before.cards]
    assert len(new_cards) == 1
    written_card = new_cards[0]
    assert written_card.fm.get('status') == 'needs-review'
    assert 'conflict' in (written_card.fm.get('review_reason') or [])

    # 3. conflicts.jsonl has a REAL non-null card id matching the newly written independent card & remains open
    lay = layouts.of(root)
    c_rows = [json.loads(line) for line in (root / lay.conflicts).read_text(encoding='utf-8').splitlines() if line.strip()]
    assert len(c_rows) == 1
    assert c_rows[0]['card'] == written_card.id
    assert c_rows[0]['with'] == EXISTING
    open_rows = ingest.open_conflicts(root, snap_after)
    assert len(open_rows) == 1 and open_rows[0]['card'] == written_card.id


def test_wave3_cards_patch_and_merge_preserve_and_normalize_latex(tmp_path):
    """cards.patch and merge._apply_card_ops preserve $...$ delimiters and repair bare math idempotently."""
    from secondbrain import cards as cardfmt
    raw = (
        '---\nid: kc_cls\ntitle: BERT 输出读出\ndomain: rag\npillar: 表示\ntopic: 表示\n'
        'tags:\n  - review\n  - flashcards/rag\n---\n'
        '## 本质\n读取顶层表示。\n\n## 命题\n- P1. 原始命题。\n\n## 复习卡\n旧问？::旧答。\n'
    ).encode('utf-8')

    add_props = [
        '取顶层向量 $h_{CLS}$ 并经线性分类头计算 $y = W h_{CLS} + b$。',
        '裸写 h_CLS 与 w^Tx + b 自动补全公式定界符。',
    ]
    replace_props = {1: '原始命题更新：权重 $w^Tx + b$ 保留定界符。'}
    add_fcs = [{'q': '线性头公式 $y = W h_{CLS} + b$ 中 $h_{CLS}$ 是什么？', 'a': '顶层 [CLS] 向量 $h_{CLS}$。'}]
    taken = {'propositions': add_props, 'replace': [{'proposition': 'P1', 'by': replace_props[1]}], 'flashcards': add_fcs}

    patched = cardfmt.patch(
        raw, taken=taken, add_props=add_props, replace_props=replace_props,
        add_flashcards=add_fcs, language='zh',
    ).decode('utf-8')
    assert '$h_{CLS}$' in patched
    assert '$y = W h_{CLS} + b$' in patched
    assert '$w^Tx + b$' in patched
    assert '裸写 $h_{CLS}$ 与 $w^Tx + b$' in patched

    # Same guarantees in merge._apply_card_ops (used by ingest._apply_job) + T1 roundtrip!
    merged_bytes, ops = merge._apply_card_ops(
        raw, merge_id='m-latex', add_props=add_props, replace_props=replace_props,
        add_flashcards=add_fcs, language='zh',
    )
    merged_text = merged_bytes.decode('utf-8')
    assert '$h_{CLS}$' in merged_text
    assert '$y = W h_{CLS} + b$' in merged_text
    assert '$w^Tx + b$' in merged_text
    assert '裸写 $h_{CLS}$ 与 $w^Tx + b$' in merged_text
    restored, conflicts = merge._invert_card_ops(merged_bytes, ops, merge_id='m-latex')
    assert conflicts == []
    assert cardfmt.content_digest(restored) == cardfmt.content_digest(raw)


# ---------------------------------------------------------------------------
# Wave 3 Fix 3: Cross-domain routed/merged cards auto-mount pointers in --domain source domain
# ---------------------------------------------------------------------------
def test_wave3_source_domain_backpointers_scenarios_a_b_c(tmp_path, monkeypatch):
    """Scenarios A (--domain only), B (--domain + --pillar all routed away), C (no --domain free ingest)."""
    from secondbrain import pointers as pointer_store
    from secondbrain.executors import FakeExecutor
    from tests.ingest_helpers import SOURCE_NAME, keep_all, with_diagrams, CARDS
    from tests.helpers import DOMAIN, EXISTING, PILLAR, TOPIC
    from tests.test_cross_domain_bridge import OTHER_DOMAIN, OTHER_PILLAR, OTHER_TOPIC, ORDER_QUOTE, is_source_check_task
    from tests.test_invariants import SOURCE

    # --- Scenario A: --domain attention (no --pillar): 1 card stays in attention/PILLAR,
    # 1 new card routes to OTHER_DOMAIN, 1 card routes to OTHER_DOMAIN and merges into OTHER_DOMAIN existing card ---
    root_a = _make_ingest_judge_vault(tmp_path / 'scen_a', monkeypatch)
    other_existing = next(cid for cid, c in vault.read_snapshot(root_a).cards.items() if c.domain == OTHER_DOMAIN)
    # Make other_existing sb-format so it can accept an extends merge
    oe_path = root_a / vault.read_snapshot(root_a).cards[other_existing].path
    oe_head = oe_path.read_bytes().decode('utf-8').split('\n---\n', 1)[0] + '\n---\n'
    oe_path.write_bytes((
        oe_head + '## 本质\n他域已有卡。\n\n## 命题\n- P1. 他域已有命题。\n\n## 相关\n暂无。\n\n## 复习卡\n他域问？::他域答。\n'
    ).encode('utf-8'))

    (root_a / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    q1 = CARDS['lantern-queue']['source_quotes'][0]
    q2 = CARDS['queue-order']['source_quotes'][0]
    c_home = {**CARDS['lantern-queue'], 'slug': 'home-stay', 'title': '本域常驻卡',
              'domain': DOMAIN, 'pillar': PILLAR, 'topic': TOPIC,
              'propositions': ['本域常驻命题。'], 'flashcards': [{'q': '本域问？', 'a': '本域答。'}],
              'relations': [], 'source_quotes': [q1]}
    c_other_new = {**CARDS['queue-order'], 'slug': 'other-new', 'title': '他域新建卡',
                   'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
                   'propositions': ['他域新建命题。'], 'flashcards': [{'q': '他域新问？', 'a': '他域新答。'}],
                   'relations': [], 'source_quotes': [q2]}
    c_other_ext = {**CARDS['queue-order'], 'slug': 'other-ext', 'title': '他域补充卡',
                   'domain': OTHER_DOMAIN, 'pillar': OTHER_PILLAR, 'topic': OTHER_TOPIC,
                   'propositions': ['他域补充的第二个命题。'], 'flashcards': [{'q': '他域补问？', 'a': '他域补答。'}],
                   'relations': [{'type': 'similar_to', 'target': other_existing, 'note': 'extends other'}],
                   'source_quotes': [q2]}

    def prod_a(task):
        text = task.packet['chunk']['text']
        cards_out, cov = [], []
        if q1 in text:
            cards_out.append(c_home)
            cov.append({'source_quote': q1, 'disposition': 'card', 'cards': ['home-stay'], 'reason': 'r1'})
        if q2 in text:
            cards_out.extend([c_other_new, c_other_ext])
            cov.append({'source_quote': q2, 'disposition': 'card', 'cards': ['other-new', 'other-ext'], 'reason': 'r2'})
        if not cov:
            cov.append({'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'})
        return {'cards': cards_out, 'new_topics': [], 'coverage': cov}

    def rev_a(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        rows = []
        for c in task.packet['candidate']['cards']:
            if c['slug'] == 'other-ext':
                rows.append({'slug': 'other-ext', 'decision': 'accept', 'overlap': 'extends',
                             'with': [other_existing], 'reason': 'extends other domain card'})
            else:
                rows.append({'slug': c['slug'], 'decision': 'accept', 'overlap': 'distinct', 'with': [], 'reason': 'ok'})
        return {'cards': rows, 'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}

    job_a = ingest.prepare(root_a, root_a / '00_Inbox' / SOURCE_NAME, placement={'domain': DOMAIN})
    res_a = ingest.advance(root_a, job_a['job_id'],
                           producer=FakeExecutor('gpt-test', responder=with_diagrams(prod_a)),
                           reviewer=FakeExecutor('claude-test', responder=rev_a))
    assert res_a['status'] == 'applied'

    snap_a = vault.read_snapshot(root_a)
    ptrs_a = pointer_store.load(root_a)
    new_other_id = next(cid for cid, c in snap_a.cards.items() if c.title == '他域新建卡')
    assert snap_a.cards[new_other_id].domain == OTHER_DOMAIN
    assert any(p['domain'] == DOMAIN and p['pillar'] == PILLAR and p['into'] == new_other_id for p in ptrs_a)
    assert any(p['domain'] == DOMAIN and p['pillar'] == PILLAR and p['into'] == other_existing for p in ptrs_a)
    assert placement.verify_invariants(snap_a, ptrs_a, root=root_a) == []
    # Source domain MOC contains both pointer cards
    moc_a = moc.build_mocs(snap_a, affected_domains={DOMAIN}, pointers=ptrs_a)
    moc_text_a = '\n'.join(v.decode('utf-8') for v in moc_a.files.values())
    assert '他域新建卡' in moc_text_a
    assert snap_a.cards[other_existing].title in moc_text_a

    # --- Scenario B: --domain attention --pillar PILLAR, ALL cards route away to OTHER_DOMAIN ---
    root_b = _make_ingest_judge_vault(tmp_path / 'scen_b', monkeypatch)
    (root_b / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')

    def prod_b(task):
        text = task.packet['chunk']['text']
        if q2 in text:
            return {'cards': [c_other_new], 'new_topics': [], 'coverage': [
                {'source_quote': q2, 'disposition': 'card', 'cards': ['other-new'], 'reason': 'r'},
                {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}
        return {'cards': [], 'new_topics': [], 'coverage': [
            {'source_quote': text.strip().splitlines()[-1].strip(), 'disposition': 'out_of_scope', 'reason': 'rest'}]}

    def rev_b(task):
        if is_source_check_task(task):
            return keep_all(task.packet)
        return {'cards': [{'slug': 'other-new', 'decision': 'accept', 'overlap': 'distinct', 'with': [], 'reason': 'ok'}],
                'new_topics': [], 'coverage': {'decision': 'accept', 'reason': 'ok'}}

    job_b = ingest.prepare(root_b, root_b / '00_Inbox' / SOURCE_NAME, placement={'domain': DOMAIN, 'pillar': PILLAR})
    res_b = ingest.advance(root_b, job_b['job_id'],
                           producer=FakeExecutor('gpt-test', responder=with_diagrams(prod_b)),
                           reviewer=FakeExecutor('claude-test', responder=rev_b))
    assert res_b['status'] == 'applied'
    snap_b = vault.read_snapshot(root_b)
    ptrs_b = pointer_store.load(root_b)
    new_other_b = next(cid for cid, c in snap_b.cards.items() if c.title == '他域新建卡')
    assert any(p['domain'] == DOMAIN and p['pillar'] == PILLAR and p['into'] == new_other_b for p in ptrs_b)
    assert placement.verify_invariants(snap_b, ptrs_b, root=root_b) == []

    # --- Scenario C: free ingest (NO --domain) -> NO extra source-domain backpointers ---
    root_c = _make_ingest_judge_vault(tmp_path / 'scen_c', monkeypatch)
    (root_c / '00_Inbox' / SOURCE_NAME).write_text(SOURCE, encoding='utf-8')
    job_c = ingest.prepare(root_c, root_c / '00_Inbox' / SOURCE_NAME)
    res_c = ingest.advance(root_c, job_c['job_id'],
                           producer=FakeExecutor('gpt-test', responder=with_diagrams(prod_b)),
                           reviewer=FakeExecutor('claude-test', responder=rev_b))
    assert res_c['status'] == 'applied'
    assert pointer_store.load(root_c) == []
