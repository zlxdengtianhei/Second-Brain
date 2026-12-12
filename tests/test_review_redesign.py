"""Dedicated tests for Deep Module 4: Review Redesign (R-42).

Covers:
1. Per-``(scope_domain, card_id)`` independent FSRS curves via ``sb review log --domain``.
2. Single-domain study does NOT bury cards reviewed in another domain today and attaches
   ``reviewed_in_other_domains_today``; multi-domain / vault-wide queues apply Same-Day
   Cross-Domain Sibling Burying (``buried_cross_domain``), controlled by ``ReviewPolicy``.
3. Default-on ``overlap_notice`` across all 3 trigger categories (cross-domain pointer,
   active ``merge_ledger.jsonl`` / multi-source, overlap relation / ``split_from``) in both
   queue JSON and daily review page Markdown/JSON.
4. ``summarize()`` per-domain scoped counts with ``pointer_cards`` and deduplicated global ``totals``.
5. Append-only ``mode="migrate"`` events triggered automatically by ``merge.unmerge`` without
   modifying historical review log lines, plus incremental cache equivalence.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

from secondbrain import cli, merge, pointers, projections, review_registry as rr, reviews, vault
from tests.test_merge_unmerge import _make_vault, _origin_b


def _now(hour: int = 10, day_offset: int = 0) -> datetime:
    tz = timezone(timedelta(hours=1))
    return datetime(2026, 12, 4, hour, 0, 0, tzinfo=tz) + timedelta(days=day_offset)


def _mount_pointer(root: Path, card_id: str, domain: str, pillar: str) -> None:
    p_path = root / '_data' / 'secondbrain' / 'pointers.jsonl'
    p_path.parent.mkdir(parents=True, exist_ok=True)
    row = pointers.make_row(domain, pillar, card_id, at='2026-12-04T09:00:00Z', job_id='j-ptr')
    p_path.write_text(json.dumps(row, ensure_ascii=False) + '\n', encoding='utf-8')


def test_per_domain_independent_fsrs_curves_and_single_domain_no_bury(tmp_path, monkeypatch):
    """Reviewing kc_hnsw in rag keeps its databases FSRS curve independent and unburied in --domain databases."""
    root = _make_vault(tmp_path, monkeypatch)
    _mount_pointer(root, 'kc_hnsw', 'databases', '旧数据库支柱')
    t0 = _now(10)

    # Log a review of kc_hnsw in rag via CLI (--domain rag, rating=4 graduates it out of today's rag queue)
    code = cli.main([
        '--vault', str(root), 'review', 'log',
        '--card', 'kc_hnsw', '--domain', 'rag', '--rating', '4',
        '--now', t0.isoformat(), '--device', 'test-dev',
    ])
    assert code == 0

    # Single-domain queue for rag: kc_hnsw is no longer new (just reviewed)
    q_rag = reviews.queue(root, t0 + timedelta(minutes=5), domains=['rag'])
    assert 'kc_hnsw' not in [c['id'] for c in q_rag['cards']]

    # Single-domain queue for databases: kc_hnsw is STILL scheduled (unlearned in databases, NOT buried!)
    # AND carries reviewed_in_other_domains_today=['rag'] + scope_domain='databases'
    q_db = reviews.queue(root, t0 + timedelta(minutes=5), domains=['databases'])
    assert q_db['buried_cross_domain_count'] == 0
    hnsw_entries = [c for c in q_db['cards'] if c['id'] == 'kc_hnsw']
    assert len(hnsw_entries) == 1
    assert hnsw_entries[0]['kind'] == 'new'
    assert hnsw_entries[0]['scope_domain'] == 'databases'
    assert hnsw_entries[0]['reviewed_in_other_domains_today'] == ['rag']

    # Now review kc_hnsw in databases with rating=1 (again -> stays in learning)
    reviews.log(root, 'kc_hnsw', t0 + timedelta(minutes=10), rating=1, domain='databases', device='test-dev')

    # Verify the two FSRS curves diverged independently!
    res = rr.load(reviews.review_dir(root), cache_dir=reviews.cache_dir(root))
    st_rag = res.scoped_states[('rag', 'kc_hnsw')]
    st_db = res.scoped_states[('databases', 'kc_hnsw')]
    assert st_rag.difficulty != st_db.difficulty
    assert st_rag.stability != st_db.stability
    assert st_rag.reps == 1 and st_db.reps == 1

    # Invalid domain rejected cleanly
    try:
        reviews.log(root, 'kc_hnsw', t0 + timedelta(minutes=15), rating=3, domain='nonexistent', device='test-dev')
    except ValueError as exc:
        assert 'not a member domain' in str(exc)
    else:
        raise AssertionError('Expected ValueError for non-member domain')


def test_same_day_cross_domain_sibling_burying_and_review_policy(tmp_path, monkeypatch):
    """Multi-domain and vault-wide queues bury cross-domain siblings by default; ReviewPolicy toggles it."""
    root = _make_vault(tmp_path, monkeypatch)
    _mount_pointer(root, 'kc_hnsw', 'databases', '旧数据库支柱')
    t0 = _now(10)

    # 1. Before any review: vault-wide queue schedules kc_hnsw ONCE and buries its databases sibling
    q_all = reviews.queue(root, t0)
    hnsw_all = [c for c in q_all['cards'] if c['id'] == 'kc_hnsw']
    assert len(hnsw_all) == 1
    assert q_all['buried_cross_domain_count'] == 1
    assert q_all['buried_cross_domain'][0]['id'] == 'kc_hnsw'
    assert q_all['buried_cross_domain'][0]['domain'] == 'databases'
    assert q_all['buried_cross_domain'][0]['reason'] == 'sibling_domain_scheduled_today'

    # 2. Policy toggle: cross_domain_bury=False schedules both contexts without burying
    q_unburied = reviews.queue(root, t0, policy=rr.ReviewPolicy(cross_domain_bury=False))
    hnsw_unburied = [c for c in q_unburied['cards'] if c['id'] == 'kc_hnsw']
    assert len(hnsw_unburied) == 2
    assert q_unburied['buried_cross_domain_count'] == 0

    # 3. After reviewing kc_hnsw in rag today: multi-domain & vault-wide queues bury databases context
    reviews.log(root, 'kc_hnsw', t0, rating=4, domain='rag', device='test-dev')
    q_after = reviews.queue(root, t0 + timedelta(minutes=5), domains=['rag', 'databases'])
    assert 'kc_hnsw' not in [c['id'] for c in q_after['cards']]
    assert q_after['buried_cross_domain_count'] == 1
    assert q_after['buried_cross_domain'][0]['reason'] == 'reviewed_in_other_domain_today'
    assert q_after['buried_cross_domain'][0]['other_domains'] == ['rag']

    # 4. Policy toggle: bury_in_single_domain=True buries kc_hnsw even in single-domain --domain databases
    q_single_bury = reviews.queue(
        root, t0 + timedelta(minutes=5), domains=['databases'],
        policy=rr.ReviewPolicy(bury_in_single_domain=True),
    )
    assert 'kc_hnsw' not in [c['id'] for c in q_single_bury['cards']]
    assert q_single_bury['buried_cross_domain_count'] == 1


def test_overlap_notice_all_three_categories_in_queue_and_daily_review_page(tmp_path, monkeypatch):
    """Default-on overlap_notice covers pointer, active merge_ledger, and overlap relation/split_from."""
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = vault.read_snapshot(root)
    t0 = _now(12)

    # Category 1 & 2: perform a real cross-domain merge on kc_hnsw (creates pointer + active merge_ledger row!)
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', _origin_b(snap0),
        add_props=['HNSW 在数据库侧提供磁盘页预取优化。'],
        add_flashcards=[{'q': '数据库侧 HNSW 有何优化？', 'a': '磁盘页预取。'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 2'},
        job_id='merge-ov-1',
        title_of={cid: c.title for cid, c in snap0.cards.items()}.get,
    )
    res = merge.apply_merge(root, plan, dry_run=False)
    assert res.status == 'applied'

    # Category 3: stamp split_from on kc_quant so it triggers overlap_notice via lineage
    snap1 = vault.read_snapshot(root)
    q_card = snap1.cards['kc_quant']
    patched_q = vault.patch_frontmatter(q_card.raw, {'split_from': 'kc_hnsw'})
    (root / q_card.path).write_bytes(patched_q)

    # Verify queue JSON carries overlap_notice for kc_hnsw (pointer + merge) and kc_quant (split_from)
    q = reviews.queue(root, t0)
    by_id = {c['id']: c for c in q['cards']}
    assert 'overlap_notice' in by_id['kc_hnsw']
    assert '数据库图谱' in by_id['kc_hnsw']['overlap_notice']
    assert 'overlap_notice' in by_id['kc_quant']
    assert 'split_from' in by_id['kc_quant']['overlap_notice']

    # Verify include_overlap_notice=False suppresses overlap_notice
    q_no_notice = reviews.queue(root, t0, policy=rr.ReviewPolicy(include_overlap_notice=False))
    assert all('overlap_notice' not in c for c in q_no_notice['cards'])

    # Verify daily review page Markdown & JSON render overlap_notice and buried_cross_domain summary
    snap2 = vault.read_snapshot(root)
    proj = projections.review_projection(snap2, date(2026, 12, 4))
    md_files = [v.decode('utf-8') for k, v in proj.files.items() if k.endswith('.md')]
    assert len(md_files) == 1
    md = md_files[0]
    assert by_id['kc_hnsw']['overlap_notice'] in md
    assert by_id['kc_quant']['overlap_notice'] in md
    assert '1' in md  # buried cross-domain count noted on page
    state_raw = next(v for k, v in proj.files.items() if k.endswith('review_state_2026-12-04.json'))
    state_json = json.loads(state_raw)
    assert state_json['counts']['buried_cross_domain'] == 1
    assert any(r.get('overlap_notice') for r in state_json['new'])


def test_summarize_per_domain_scoped_counts_pointer_cards_and_deduplicated_totals(tmp_path, monkeypatch):
    """summarize() tracks per-domain independent counts + pointer_cards while deduplicating global totals."""
    root = _make_vault(tmp_path, monkeypatch)
    _mount_pointer(root, 'kc_hnsw', 'databases', '旧数据库支柱')
    t0 = _now(10)

    # Review kc_hnsw ONLY in rag
    reviews.log(root, 'kc_hnsw', t0, rating=4, domain='rag', device='test-dev')

    st = reviews.status(root, t0 + timedelta(minutes=5))
    # 3 unique cards in vault (kc_hnsw, kc_ivf, kc_quant): totals never double-counts kc_hnsw!
    assert st['totals']['total'] == 3
    assert st['totals']['learned'] == 1
    assert st['totals']['unlearned'] == 2

    # Per-domain: rag has 2 cards (1 learned); databases has 2 cards (1 home + 1 pointer, 0 learned in databases!)
    assert st['domains']['rag']['total'] == 2
    assert st['domains']['rag']['learned'] == 1
    assert 'pointer_cards' not in st['domains']['rag']

    assert st['domains']['databases']['total'] == 2
    assert st['domains']['databases']['pointer_cards'] == 1
    assert st['domains']['databases']['learned'] == 0
    assert st['domains']['databases']['unlearned'] == 2


def test_mode_migrate_triggered_by_unmerge_preserves_history_and_cache_equivalence(tmp_path, monkeypatch):
    """merge.unmerge appends a mode="migrate" event transferring (databases, kc_hnsw) -> (databases, kc_hnsw_db)."""
    root = _make_vault(tmp_path, monkeypatch)
    snap0 = vault.read_snapshot(root)
    t0 = _now(10)

    # T1: merge B (databases/kc_hnsw_db) into A (rag/kc_hnsw) with pointer in databases
    plan = merge.plan_merge(
        snap0, 'kc_hnsw', _origin_b(snap0),
        add_props=['HNSW 在数据库侧支持 WAL 持久恢复。'],
        add_flashcards=[{'q': '数据库侧 HNSW 如何持久恢复？', 'a': '通过 WAL 日志。'}],
        pointer={'domain': 'databases', 'pillar': '旧数据库支柱'},
        source_info={'path': '40_Sources/db.md', 'sha256': 'sha-db', 'locator': 'sec 3'},
        job_id='merge-mig-1',
        title_of={cid: c.title for cid, c in snap0.cards.items()}.get,
    )
    mres = merge.apply_merge(root, plan, dry_run=False)
    assert mres.status == 'applied'

    # Review kc_hnsw in BOTH rag (rating 4) and databases (rating 2) so curves are distinct
    reviews.log(root, 'kc_hnsw', t0, rating=4, domain='rag', device='dev-a')
    reviews.log(root, 'kc_hnsw', t0 + timedelta(minutes=5), rating=2, domain='databases', device='dev-a')

    # Snapshot raw log lines before unmerge to prove append-only (zero mutation of history!)
    rdir = reviews.review_dir(root)
    before_logs = {p.name: p.read_bytes() for p in rr.log_files(rdir)}
    before_res = rr.load(rdir)
    db_state_before = before_res.scoped_states[('databases', 'kc_hnsw')]

    # T3: unmerge restores kc_hnsw_db and triggers mode="migrate" automatically
    ures = merge.unmerge(root, mres.merge_id, apply=True, now=t0 + timedelta(hours=1))
    assert ures.status == 'applied'
    assert ures.review_migrated is True

    # Historical log bytes are an exact prefix of post-unmerge log bytes (strictly append-only)
    for name, raw_before in before_logs.items():
        assert (rdir / name).read_bytes().startswith(raw_before)

    # Verify a mode="migrate" event was written and replayed identically with & without cache
    all_events, issues = rr.read_logs(rdir)
    assert issues == []
    mig_events = [e for e in all_events if e.is_migrate]
    assert len(mig_events) == 1
    assert mig_events[0].migrate_from == 'kc_hnsw'
    assert mig_events[0].card == 'kc_hnsw_db'
    assert mig_events[0].domain == 'databases'

    full_res = rr.load(rdir)
    cached_res = rr.load(rdir, cache_dir=reviews.cache_dir(root))
    cached_res2 = rr.load(rdir, cache_dir=reviews.cache_dir(root))
    assert cached_res2.loaded_from == 'cache'

    for res_obj in (full_res, cached_res, cached_res2):
        migrated_st = res_obj.scoped_states[('databases', 'kc_hnsw_db')]
        assert migrated_st.stability == db_state_before.stability
        assert migrated_st.difficulty == db_state_before.difficulty
        assert migrated_st.due == db_state_before.due
        assert migrated_st.reps == db_state_before.reps


def test_single_domain_new_today_quota_isolated_per_domain(tmp_path, monkeypatch):
    """Non-Blocker #3: hitting new_per_day in domain A does not zero single-domain new_quota in domain B."""
    from zoneinfo import ZoneInfo
    root = _make_vault(tmp_path, monkeypatch)
    tz = ZoneInfo('Europe/Stockholm')
    t0 = datetime(2026, 12, 4, 10, 0, tzinfo=tz)

    # Study 1 new card in rag today (new_per_day=1)
    reviews.log(root, 'kc_hnsw', t0, rating=3, domain='rag', device='dev-q')

    # Single-domain rag: quota exhausted (1/1 used today in rag)
    q_rag = reviews.queue(root, t0 + timedelta(minutes=10), new_per_day=1, domains=['rag'])
    assert q_rag['new_quota'] == 0
    assert q_rag['new_count'] == 0

    # Single-domain databases: independent scoped quota -> still has 1/1 available today!
    q_db = reviews.queue(root, t0 + timedelta(minutes=10), new_per_day=1, domains=['databases'])
    assert q_db['new_quota'] == 1
    assert q_db['new_count'] == 1
    assert [c['id'] for c in q_db['cards'] if c['kind'] == 'new'] == ['kc_quant']

    # Vault-wide mixed queue keeps global new_today cap
    q_global = reviews.queue(root, t0 + timedelta(minutes=10), new_per_day=1)
    assert q_global['new_quota'] == 0


def test_wave3_moc_pointer_domain_name_and_daily_review_page_polish(tmp_path, monkeypatch):
    """Wave 3 Fix 4: MOC pointer readable domain name, daily review scope_domain perspective,
    no duplicate pointer back-up lines, and accurate cross-domain plain similar_to wording."""
    from secondbrain import config, moc
    root = _make_vault(tmp_path, monkeypatch)
    _mount_pointer(root, 'kc_hnsw', 'databases', '旧数据库支柱')

    # Add a plain cross-domain similar_to edge between kc_hnsw (rag) and kc_quant (databases)
    hnsw_card = vault.read_snapshot(root).cards['kc_hnsw']
    hnsw_path = root / hnsw_card.path
    hnsw_path.write_bytes(vault.append_list_items(
        hnsw_card.raw, 'relations', [{'type': 'similar_to', 'target': 'kc_quant'}],
    ))

    snap = vault.read_snapshot(root)
    ptrs = pointers.load(root)

    prev_lang = config.active().card_language
    config.use_language('zh')
    try:
        # 1. MOC pointer_line shows readable Chinese domain name ('RAG 图谱'), not raw slug ('rag')
        mproj = moc.build_mocs(snap, pointers=ptrs)
        db_pillar_md = next(v.decode('utf-8') for k, v in mproj.files.items() if '旧数据库支柱' in k)
        assert '正本在「RAG 图谱」领域' in db_pillar_md
        assert '正本在「rag」领域' not in db_pillar_md

        # 2. Daily review page: scope_domain perspective shown on multi-domain card kc_hnsw
        rproj = projections.review_projection(snap, date(2026, 12, 4))
        md = next(v.decode('utf-8') for k, v in rproj.files.items() if k.endswith('.md'))
        hnsw_lines = [line for line in md.splitlines() if 'HNSW' in line and line.startswith('- [[')]
        assert hnsw_lines
        assert any('［RAG 图谱视角］' in line for line in hnsw_lines)

        # 3. Back-up section: pointer domain pillar ('旧数据库支柱') must NOT repeat back_up_cross_pointer for kc_hnsw!
        backup_part = md.split('## 学完以上的卡，回到高层', 1)[1]
        sections = backup_part.split('\n- **')
        db_section = next(s for s in sections if s.startswith('「旧数据库支柱」'))
        rag_section = next(s for s in sections if s.startswith('「检索索引」'))
        assert '这里只挂指针，正本在那边' in db_section
        assert '那边只挂指针，讲的就是这张卡' not in db_section
        assert '那边只挂指针，讲的就是这张卡' in rag_section

        # 4. Cross-domain plain similar_to uses accurate '跨领域关联' wording (never '也有一张卡，侧重不同')
        assert '跨领域关联：' in backup_part
        assert '侧重不同' not in backup_part
    finally:
        config.use_language(prev_lang)
