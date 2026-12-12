"""Tests for offline batch maintenance modules: ``card_digest`` and ``rehome``."""
from __future__ import annotations

import json

from secondbrain import card_digest, cards as cardfmt, cli, merge, placement, pointers, rehome, vault
from tests.test_merge_unmerge import _make_vault


def _bloat_card(root, card_id: str, n_props: int = 14) -> None:
    snap = vault.read_snapshot(root)
    card = snap.cards[card_id]
    head = card.raw.decode('utf-8').split('\n---\n', 1)[0] + '\n---\n'
    props = '\n'.join(f'- P{i}. Proposition number {i}.' for i in range(1, n_props + 1))
    body = f'## Essence\nBloated card.\n\n## Propositions\n{props}\n\n## Related\nNone.\n\n## Review cards\nQ1?::A1.\n'
    (root / card.path).write_bytes((head + body).encode('utf-8'))


def test_card_digest_scan_prepare_and_split_records_split_from_and_ledger(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    _bloat_card(root, 'kc_hnsw', n_props=14)
    snap = vault.read_snapshot(root)

    # Scan detects the card exceeding PROPOSITION_SIGNAL (12)
    summary = card_digest.scan(snap)
    assert summary['oversize_count'] == 1
    assert summary['pillars'][0]['oversize_cards'][0]['id'] == 'kc_hnsw'
    assert summary['pillars'][0]['oversize_cards'][0]['proposition_count'] == 14

    batch = card_digest.prepare_pillar_batch(snap, domain='rag', pillar='检索索引')
    assert batch['domain'] == 'rag' and batch['pillar'] == '检索索引'
    assert any(c['id'] == 'kc_hnsw' for c in batch['cards'])

    # Execute a digest split via placement.apply
    new_cards = [
        {
            'id': 'kc_hnsw_layers', 'title': 'HNSW Graph Layers', 'kind': 'concept',
            'essence': 'Layered skip-list graph structure.',
            'propositions': ['Upper layers provide coarse entry hops.', 'Layer 0 holds all nodes.'],
            'flashcards': [{'q': 'What does layer 0 hold?', 'a': 'All nodes.'}],
            'relations': [{'type': 'part_of', 'target': 'kc_hnsw'}],
        },
        {
            'id': 'kc_hnsw_search', 'title': 'HNSW Greedy Search', 'kind': 'mechanism',
            'essence': 'Beam search controlled by efSearch.',
            'propositions': ['efSearch trades latency for recall.'],
            'flashcards': [{'q': 'What controls HNSW recall?', 'a': 'efSearch.'}],
            'relations': [{'type': 'part_of', 'target': 'kc_hnsw'}],
        },
    ]
    res = card_digest.apply_split(
        root, 'kc_hnsw', new_cards,
        keep_propositions=['HNSW combines hierarchical layers with greedy search.'],
        reason='split oversized card into layers and search',
        job_id='digest-test-1', apply=True,
    )
    assert res['status'] == 'applied'
    assert res['to_cards'] == ['kc_hnsw_layers', 'kc_hnsw_search']

    after = vault.read_snapshot(root)
    assert 'kc_hnsw_layers' in after.cards and 'kc_hnsw_search' in after.cards
    assert after.cards['kc_hnsw_layers'].fm.get('split_from') == 'kc_hnsw'
    assert after.cards['kc_hnsw_search'].fm.get('split_from') == 'kc_hnsw'
    assert len(cardfmt.propositions_of(after.cards['kc_hnsw'].body)) == 1
    assert placement.verify_invariants(after, allowed_dangling_links={('kc_quant', 'HNSW 向量存储引擎')}) == []

    # Ledger has op: "split"
    ledger_rows = merge.load_ledger(root)
    splits = [r for r in ledger_rows if r.get('op') == 'split']
    assert len(splits) == 1 and splits[0]['from_card'] == 'kc_hnsw'
    assert splits[0]['to_cards'] == ['kc_hnsw_layers', 'kc_hnsw_search']

    # CLI `sb digest --domain rag` runs cleanly
    assert cli.main(['--vault', str(root), 'digest', '--domain', 'rag']) == 0


def test_rehome_scan_cooldown_and_auto_lock_after_two_moves_in_30_days(tmp_path, monkeypatch):
    root = _make_vault(tmp_path, monkeypatch)
    # Add a pointer so kc_hnsw is cross-domain (rag canonical, databases pointer)
    p_path = root / '_data' / 'secondbrain' / 'pointers.jsonl'
    p_path.parent.mkdir(parents=True, exist_ok=True)
    p_path.write_text(json.dumps({
        'kind': pointers.POINTER, 'into': 'kc_hnsw',
        'domain': 'databases', 'pillar': '旧数据库支柱',
        'by': 'test', 'reason': 'cross-domain pointer',
    }) + '\n', encoding='utf-8')

    snap = vault.read_snapshot(root)
    scan_res = rehome.scan_domain_pair(snap, 'rag', 'databases')
    assert any(p['card_id'] == 'kc_hnsw' for p in scan_res['pointers'])

    # First rehome move: rag -> databases (succeeds)
    r1 = rehome.apply_rehome(
        root,
        [{'card_id': 'kc_hnsw', 'to_domain': 'databases', 'to_pillar': '旧数据库支柱',
          'evidence': ['sha-src-1'], 'reason': 'databases is primary home'}],
        job_id='rehome-1', apply=True,
    )
    assert r1['status'] == 'applied' and len(r1['approved']) == 1 and r1['blocked'] == []
    after1 = vault.read_snapshot(root)
    assert after1.cards['kc_hnsw'].domain == 'databases'
    assert placement.verify_invariants(after1, allowed_dangling_links={('kc_quant', 'HNSW 向量存储引擎')}) == []

    # Same-day rehome attempt WITHOUT new source SHA is blocked by cooldown!
    allowed_no_src, reason_no_src = rehome.check_cooldown(root, 'kc_hnsw', [])
    assert not allowed_no_src and 'cooldown_no_new_evidence' in reason_no_src
    r_blocked = rehome.apply_rehome(
        root,
        [{'card_id': 'kc_hnsw', 'to_domain': 'rag', 'to_pillar': '检索索引',
          'evidence': ['sha-src-1'], 'reason': 'bounce back with same evidence'}],
        job_id='rehome-blocked', apply=True,
    )
    assert r_blocked['approved'] == [] and len(r_blocked['blocked']) == 1
    assert 'cooldown_no_new_evidence' in r_blocked['blocked'][0]['reason']

    # Second rehome WITH new source SHA succeeds
    r2 = rehome.apply_rehome(
        root,
        [{'card_id': 'kc_hnsw', 'to_domain': 'rag', 'to_pillar': '检索索引',
          'evidence': ['sha-src-2'], 'reason': 'new RAG survey arrived'}],
        job_id='rehome-2', apply=True,
    )
    assert r2['status'] == 'applied' and len(r2['approved']) == 1

    # Third rehome within 30 days triggers auto-lock (>= 2 moves in 30d -> human review required!)
    allowed_locked, reason_locked = rehome.check_cooldown(root, 'kc_hnsw', ['sha-src-3'])
    assert not allowed_locked and 'locked_human_review' in reason_locked
    r3 = rehome.apply_rehome(
        root,
        [{'card_id': 'kc_hnsw', 'to_domain': 'databases', 'to_pillar': '旧数据库支柱',
          'evidence': ['sha-src-3'], 'reason': 'third move in 30 days'}],
        job_id='rehome-3', apply=True,
    )
    assert r3['approved'] == [] and len(r3['locked_for_human']) == 1
    assert 'locked_human_review' in r3['locked_for_human'][0]['reason']

    # CLI `sb rehome --domains rag databases` runs cleanly
    assert cli.main(['--vault', str(root), 'rehome', '--domains', 'rag', 'databases']) == 0
