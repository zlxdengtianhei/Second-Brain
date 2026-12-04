"""Tests for deep module `secondbrain.membership` and all 6 wired entrypoints."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from secondbrain import (
    config,
    explain,
    labels,
    membership,
    moc,
    pointers,
    projections,
    review_registry as rr,
    reviews,
    topics,
)
from secondbrain.export import skeleton
from secondbrain.vault import Card, Snapshot


def _card(cid: str, domain: str, title: str, pillar: str, topic: str | None = None, *,
          rels=(), sources=None, props=2, fcs=2, split_from=None) -> Card:
    fm: dict = {
        'id': cid,
        'title': title,
        'kind': 'concept',
        'domain': domain,
        'pillar': pillar,
        'topic': topic or pillar,
        'status': 'confirmed',
        'relations': list(rels),
        'sources': list(sources) if sources is not None else [{'path': '40_Sources/s1.md', 'sha256': 'aaa'}],
    }
    if split_from:
        fm['split_from'] = split_from
    prop_lines = '\n'.join(f'- P{i}. 命题内容 {i}。' for i in range(1, props + 1))
    fc_lines = '\n'.join(f'问题 {i}？::答案 {i}。' for i in range(1, fcs + 1))
    body = f'## 本质\n{title} 的本质说明。\n\n## 命题\n{prop_lines}\n\n## 复习卡\n{fc_lines}\n'
    return Card(
        id=cid, title=title, domain=domain, path=f'10_Knowledge/{domain}/{title}.md',
        raw=b'', fm=fm, body=body, sha256=f'sha-{cid}',
    )


def _two_domain_snapshot(cards_list: list[Card], *, root=None) -> Snapshot:
    catalog = {
        'schema': 'secondbrain-catalog/1',
        'language': 'zh',
        'tracks': [{'id': 't1', 'title': '核心', 'domains': ['rag', 'databases']}],
        'domains': {
            'rag': {'moc': 'RAG Map', 'question': 'How does RAG work?'},
            'databases': {'moc': 'Databases Map', 'question': 'How do databases index?'},
        },
        'relation_types': ['depends_on', 'required_by', 'similar_to', 'same_concept_as', 'contrasts_with', 'part_of'],
        'inverse_relations': {
            'depends_on': 'required_by', 'required_by': 'depends_on',
            'similar_to': 'similar_to', 'same_concept_as': 'same_concept_as',
            'contrasts_with': 'contrasts_with', 'part_of': 'part_of',
        },
        'domain_relations': {},
    }
    taxonomies = {
        'RAG Map': {
            'title': 'RAG Map', 'narrative': 'RAG overview.',
            'pillars': [
                {'name': '检索', 'order': 1, 'why': 'How retrieval works.', 'topics': ['检索']},
                {'name': '索引', 'order': 2, 'why': 'How indexes work.', 'topics': ['索引']},
            ],
        },
        'Databases Map': {
            'title': 'Databases Map', 'narrative': 'DB overview.',
            'pillars': [
                {'name': '向量索引', 'order': 1, 'why': 'Vector indexes.', 'topics': ['向量索引']},
                {'name': '纯指针支柱', 'order': 2, 'why': 'Pointer-only pillar.', 'topics': ['纯指针支柱']},
            ],
        },
    }
    return Snapshot(
        root=root,
        cards={c.id: c for c in cards_list},
        registry={},
        catalog=catalog,
        taxonomies=taxonomies,
        issues=[],
        fingerprint='fp-test',
    )


def test_members_and_domains_of():
    c_hnsw = _card('kc_hnsw', 'databases', 'HNSW 索引', '向量索引')
    c_rag = _card('kc_ragdemo', 'rag', '混合检索', '检索', rels=[{'type': 'depends_on', 'target': 'kc_hnsw'}])
    snap = _two_domain_snapshot([c_hnsw, c_rag])
    ptrs = [pointers.make_row('rag', '索引', 'kc_hnsw', at='2026-12-04T12:00:00Z', job_id='j1')]

    rag_mems = membership.members(snap, ptrs, domain='rag')
    assert [(m.card_id, m.via, m.pillar) for m in rag_mems] == [
        ('kc_ragdemo', 'home', '检索'),
        ('kc_hnsw', 'pointer', '索引'),
    ]
    assert rag_mems[1].home_domain == 'databases'
    assert rag_mems[1].home_pillar == '向量索引'
    assert rag_mems[1].pointer_domains == ('rag',)
    assert membership.domains_of('kc_hnsw', snap, ptrs) == ('databases', 'rag')
    assert membership.domains_of('kc_ragdemo', snap, ptrs) == ('rag',)


def test_overlap_notice_three_categories_and_independent_card():
    c_indep = _card('kc_indep', 'rag', '独立概念', '检索')
    c_shared = _card('kc_shared', 'databases', 'HNSW', '向量索引')
    c_merged = _card(
        'kc_merged', 'rag', '多源融合卡', '检索',
        sources=[{'path': '40_Sources/a.md', 'sha256': '111'}, {'path': '40_Sources/b.md', 'sha256': '222'}],
    )
    c_rel = _card(
        'kc_rel', 'rag', '相似概念', '检索',
        rels=[{'type': 'similar_to', 'target': 'kc_indep'}],
    )
    c_split = _card('kc_split', 'rag', '拆分兄弟', '检索', split_from='kc_merged')
    # Check pure independent card separately (c_rel points to kc_indep, so add a truly isolated card)
    c_pure = _card('kc_pure', 'rag', '纯独立卡', '检索')
    snap = _two_domain_snapshot([c_indep, c_shared, c_merged, c_rel, c_split, c_pure])
    ptrs = [pointers.make_row('rag', '索引', 'kc_shared', at='2026-12-04T12:00:00Z', job_id='j1')]

    assert membership.overlap_notice(c_pure, snap, ptrs, language='zh') is None
    assert membership.overlap_notice(c_pure, snap, ptrs, language='en') is None

    n_shared_zh = membership.overlap_notice(c_shared, snap, ptrs, language='zh')
    assert n_shared_zh and '可能重复' in n_shared_zh and 'databases' in n_shared_zh and 'rag' in n_shared_zh
    n_shared_en = membership.overlap_notice(c_shared, snap, ptrs, language='en')
    assert n_shared_en and 'possible overlap' in n_shared_en and 'databases' in n_shared_en

    n_merged = membership.overlap_notice(c_merged, snap, ptrs, language='zh')
    assert n_merged and '2 份来源' in n_merged

    n_rel = membership.overlap_notice(c_rel, snap, ptrs, language='zh')
    assert n_rel and 'similar_to' in n_rel
    # Incoming overlap relation also triggers on target
    n_indep_incoming = membership.overlap_notice(c_indep, snap, ptrs, language='zh')
    assert n_indep_incoming and 'similar_to' in n_indep_incoming

    n_split = membership.overlap_notice(c_split, snap, ptrs, language='zh')
    assert n_split and 'split_from' in n_split

    # Ledger active merge triggers notice even with 1 source; tombstoned merge does not
    ledger = [{'merge_id': 'm1', 'status': 'active', 'canonical': {'id': 'kc_pure'}}]
    assert membership.overlap_notice(c_pure, snap, ptrs, ledger_rows=ledger, language='zh') is not None
    ledger_unmerged = ledger + [{'merge_id': 'm1', 'status': 'unmerged'}]
    assert membership.overlap_notice(c_pure, snap, ptrs, ledger_rows=ledger_unmerged, language='zh') is None


def test_moc_uses_membership_for_counts_order_cycles_and_notices():
    c_db = _card('kc_db', 'databases', '向量索引基础', '向量索引',
                 rels=[{'type': 'depends_on', 'target': 'kc_ragdemo'}])
    c_rag = _card('kc_ragdemo', 'rag', '检索框架', '检索',
                  rels=[{'type': 'depends_on', 'target': 'kc_db'}])  # cross-domain cycle!
    snap = _two_domain_snapshot([c_db, c_rag])
    ptrs = [pointers.make_row('rag', '索引', 'kc_db', at='2026-12-04T12:00:00Z', job_id='j1')]
    proj = moc.build_mocs(snap, pointers=ptrs)
    # Cross-domain cycle handled safely without infinite loop and reported
    assert any(i['code'] == 'learning_order_cycle' for i in proj.issues)
    # RAG map counts member total including pointer, while vault total stays deduplicated (2)
    rag_metrics = proj.metrics['mocs']['RAG Map']
    assert rag_metrics['card_count'] == 2 and rag_metrics['home_count'] == 1 and rag_metrics['pointer_count'] == 1
    assert proj.metrics['card_count'] == 2
    assert sorted(proj.metrics['covered']) == ['kc_db', 'kc_ragdemo']
    root_text = proj.files['20_MOCs/RAG Map.md'].decode('utf-8')
    assert '1' in root_text and ('经指针' in root_text or 'via pointers' in root_text)
    pillar_text = proj.files['20_MOCs/RAG Map/02索引--01.md'].decode('utf-8')
    assert '向量索引基础' in pillar_text
    assert ('可能重复' in pillar_text or 'possible overlap' in pillar_text)


def test_explain_pure_pointer_pillar_no_silent_truncation_and_domain_view():
    c_big = _card('kc_big', 'rag', '大模型长卡', '检索', props=15, fcs=7)
    c_home1 = _card('kc_h1', 'databases', '本地卡一', '向量索引', rels=[{'type': 'depends_on', 'target': 'kc_h2'}])
    c_home2 = _card('kc_h2', 'databases', '本地卡二', '向量索引', rels=[{'type': 'depends_on', 'target': 'kc_h3'}])
    c_home3 = _card('kc_h3', 'databases', '本地卡三', '向量索引', rels=[{'type': 'depends_on', 'target': 'kc_h4'}])
    c_home4 = _card('kc_h4', 'databases', '本地卡四', '向量索引')
    snap = _two_domain_snapshot([c_big, c_home1, c_home2, c_home3, c_home4])
    ptrs = [
        pointers.make_row('databases', '纯指针支柱', 'kc_big', at='2026-12-04T12:00:00Z', job_id='j1'),
        pointers.make_row('databases', '向量索引', 'kc_big', at='2026-12-04T12:00:00Z', job_id='j1'),
    ]

    # 1. Pure-pointer pillar no longer raises ValueError
    anchor = explain.resolve(snap, domain='databases', pillar='纯指针支柱', pointer_rows=ptrs)
    assert anchor == {'kind': 'pillar', 'domain': 'databases', 'pillar': '纯指针支柱'}
    nodes = explain.build(snap, anchor, pointer_rows=ptrs)
    card_nodes = [n for n in nodes if n['kind'] == 'card']
    assert len(card_nodes) == 1 and card_nodes[0]['card_id'] == 'kc_big'
    # 2. No silent propositions[:10] truncation
    assert len(card_nodes[0]['propositions']) == 15
    assert card_nodes[0].get('overlap_notice')

    # 3. Domain view does NOT drop pointer card with internal degree==0 under [:3], and marks omitted cards
    d_nodes = explain.build(snap, {'kind': 'domain', 'domain': 'databases'}, pointer_rows=ptrs)
    vec_pillar = next(n for n in d_nodes if n['kind'] == 'pillar' and n['title'] == '向量索引')
    vec_children = [n['card_id'] for n in d_nodes if n['parent'] == vec_pillar['id'] and n['kind'] == 'card']
    assert 'kc_big' in vec_children
    assert vec_pillar.get('more') and vec_pillar.get('more_count') == 1

    # 4. Assemble keeps all 7 flashcards (no [:4] truncation) and renders overlap_notice in review path
    cand = {'nodes': [{'id': n['id'], 'explain': '说明文本足够长。' + ''.join(f'[[{c}]]' for c in n['children']),
                       **({'recap': '总结' + ''.join(f'[[{c}]]' for c in n['children'])} if n['children'] else {})}
                      for n in nodes]}
    page = explain.assemble({'language': 'zh', 'anchor': anchor, 'nodes': nodes}, cand, {}, snap)
    cnode = next(n for n in page['nodes'].values() if n['kind'] == 'card')
    assert len(cnode['flashcards']) == 7
    md = explain.to_markdown(page)
    assert '提示：可能重复' in md
    assert '问题 7？' in md


def test_export_skeleton_includes_pointer_with_canonical_note():
    c_db = _card('kc_db', 'databases', '倒排索引', '向量索引')
    c_rag = _card('kc_ragdemo', 'rag', '稀疏检索', '检索')
    snap = _two_domain_snapshot([c_db, c_rag])
    ptrs = [pointers.make_row('rag', '索引', 'kc_db', at='2026-12-04T12:00:00Z', job_id='j1')]

    skel = skeleton.build(snap, domain='rag', language='zh', pointer_rows=ptrs)
    assert 'kc_db' in skel['cards'] and 'kc_ragdemo' in skel['cards']
    assert skel['cards']['kc_db']['via'] == 'pointer'
    assert '正本在 databases 领域' in skel['cards']['kc_db']['canonical_note']


def test_topics_sizes_and_hints_count_pointer_members():
    # 49 home cards + 1 cross-domain pointer reaches PILLAR_REVIEW_AT=50
    home_cards = [_card(f'kc_r{i:02d}', 'rag', f'卡{i}', '索引') for i in range(49)]
    ext = _card('kc_ext', 'databases', '外部向量卡', '向量索引')
    snap = _two_domain_snapshot([*home_cards, ext])
    ptrs = [pointers.make_row('rag', '索引', 'kc_ext', at='2026-12-04T12:00:00Z', job_id='j1')]

    assert topics.sizes(snap, pointer_rows=())['rag', '索引', '索引'] == 49
    assert topics.sizes(snap, pointer_rows=ptrs)['rag', '索引', '索引'] == 50
    h = topics.hints(snap, pointer_rows=ptrs)
    assert any(o['domain'] == 'rag' and o['pillar'] == '索引' and o['cards'] == 50 for o in h['oversize'])


def test_review_registry_due_domain_filter_and_multi_domain_membership():
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    past = now - timedelta(days=2)
    m_rag = rr.CardMeta(id='kc_ragdemo', title='RAG 卡', domain='rag', domains=('rag',))
    m_db_only = rr.CardMeta(id='kc_db', title='DB 卡', domain='databases', domains=('databases',))
    m_shared = rr.CardMeta(
        id='kc_shared', title='共享卡', domain='databases', domains=('databases', 'rag'),
        overlap_notice='提示：可能重复——此卡跨领域共享。',
    )
    st_rag = rr.CardState(card='kc_ragdemo', state='review', stability=1.0, difficulty=5.0, due=past, last_review=past)
    st_db = rr.CardState(card='kc_db', state='review', stability=1.0, difficulty=5.0, due=past, last_review=past)
    st_shared = rr.CardState(card='kc_shared', state='review', stability=1.0, difficulty=5.0, due=past, last_review=past)
    res = rr.ReplayResult(states={'kc_ragdemo': st_rag, 'kc_db': st_db, 'kc_shared': st_shared}, issues=[])

    # Filtering by domain='rag' MUST exclude kc_db (fixes due branch bug) and INCLUDE kc_shared!
    q_rag = rr.build_queue([m_rag, m_db_only, m_shared], res, now, domains=('rag',))
    due_ids = [m.id for m in q_rag['due']]
    assert due_ids == ['kc_ragdemo', 'kc_shared']

    # Summarize counts shared card in BOTH domains, but totals stays deduplicated (3)
    summary = rr.summarize([m_rag, m_db_only, m_shared], res, now)
    assert summary['totals']['total'] == 3
    assert summary['domains']['rag']['total'] == 2
    assert summary['domains']['databases']['total'] == 2
