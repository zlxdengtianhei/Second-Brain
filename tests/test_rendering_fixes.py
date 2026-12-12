"""Wave 1 foundational fixes: content_digest, rendering formula fixes, bilingual bridges recall, minimal pointers."""
from __future__ import annotations

from dataclasses import replace

import pytest

from secondbrain import bridges, cards, pointers, search
from secondbrain.rendering import normalize_markdown, normalize_math
from secondbrain.vault import Card, patch_frontmatter, placement_updates


# ---------------------------------------------------------------------------
# cards.content_digest
# ---------------------------------------------------------------------------
BASE_CARD = b"""---
id: kc_hnsw
title: HNSW \xe5\x9b\xbe\xe7\xb4\xa2\xe5\xbc\x95
kind: mechanism
domain: rag
pillar: \xe7\xb4\xa2\xe5\xbc\x95\xe4\xb8\x8e\xe5\x90\x91\xe9\x87\x8f\xe6\x95\xb0\xe6\x8d\xae\xe5\xba\x93
topic: \xe5\x90\x91\xe9\x87\x8f\xe7\xb4\xa2\xe5\xbc\x95
tags:
  - review
  - flashcards/rag
aliases:
  - HNSW
sources:
  - path: 40_Sources/ch04.md
    sha256: abc123
relations:
  - type: depends_on
    target: kc_ann
status: confirmed
created: 2026-11-01
---
## \xe6\x9c\xac\xe8\xb4\xa8
\xe5\x88\x86\xe5\xb1\x82\xe5\x8f\xaf\xe5\xaf\xbc\xe8\x88\xaa\xe5\xb0\x8f\xe4\xb8\x96\xe7\x95\x8c\xe5\x9b\xbe\xe3\x80\x82

## \xe5\x91\xbd\xe9\xa2\x98
- P1. \xe9\xab\x98\xe5\xb1\x82\xe7\xa8\x80\xe7\x96\x8f\xe8\xb7\xb3\xe8\xb7\x83\xef\xbc\x8c\xe5\xba\x95\xe5\xb1\x82\xe7\xa8\xa0\xe5\xaf\x86\xe7\xb2\xbe\xe6\x90\x9c\xe3\x80\x82

## \xe5\xa4\x8d\xe4\xb9\xa0\xe5\x8d\xa1
HNSW \xe7\x9a\x84\xe6\xa0\xb8\xe5\xbf\x83\xe7\xbb\x93\xe6\x9e\x84\xe6\x98\xaf\xe4\xbb\x80\xe4\xb9\x88\xef\xbc\x9f::\xe5\xa4\x9a\xe5\xb1\x82\xe8\xbf\x91\xe9\x82\xbb\xe5\x9b\xbe\xe3\x80\x82
"""


def test_content_digest_invariant_under_placement_changes():
    d0 = cards.content_digest(BASE_CARD)
    moved_pillar = patch_frontmatter(BASE_CARD, placement_updates('图索引与检索', '图索引与检索'))
    assert cards.content_digest(moved_pillar) == d0
    moved_domain = patch_frontmatter(
        BASE_CARD,
        {'domain': 'databases', 'pillar': '向量索引', 'tags': ['review', 'flashcards/databases']},
    )
    assert cards.content_digest(moved_domain) == d0


@pytest.mark.parametrize('old,new', [
    (b'HNSW \xe5\x9b\xbe\xe7\xb4\xa2\xe5\xbc\x95', b'HNSW \xe5\xa4\x9a\xe5\xb1\x82\xe5\x9b\xbe\xe7\xb4\xa2\xe5\xbc\x95'),
    (b'\xe5\x88\x86\xe5\xb1\x82\xe5\x8f\xaf\xe5\xaf\xbc\xe8\x88\xaa\xe5\xb0\x8f\xe4\xb8\x96\xe7\x95\x8c\xe5\x9b\xbe\xe3\x80\x82',
     b'\xe5\xa4\x9a\xe5\xb1\x82\xe5\x8f\xaf\xe5\xaf\xbc\xe8\x88\xaa\xe5\x9b\xbe\xe3\x80\x82'),
    (b'- P1. \xe9\xab\x98\xe5\xb1\x82\xe7\xa8\x80\xe7\x96\x8f\xe8\xb7\xb3\xe8\xb7\x83\xef\xbc\x8c\xe5\xba\x95\xe5\xb1\x82\xe7\xa8\xa0\xe5\xaf\x86\xe7\xb2\xbe\xe6\x90\x9c\xe3\x80\x82',
     b'- P1. \xe9\xab\x98\xe5\xb1\x82\xe5\xbf\xab\xe9\x80\x9f\xe5\xae\x9a\xe4\xbd\x8d\xe3\x80\x82'),
    (b'target: kc_ann', b'target: kc_ivf'),
])
def test_content_digest_changes_on_any_content_edit(old, new):
    d0 = cards.content_digest(BASE_CARD)
    edited = BASE_CARD.replace(old, new, 1)
    assert edited != BASE_CARD
    assert cards.content_digest(edited) != d0


# ---------------------------------------------------------------------------
# rendering.py: w^Tx / A^Hx / W^TX and \frac{中文}{中文}
# ---------------------------------------------------------------------------
@pytest.mark.parametrize('src,want', [
    ('点积 $w^Tx + b$ 是线性得分', '点积 $w^Tx + b$ 是线性得分'),
    ('裸写 w^Tx + b 也要保单 token', '裸写 $w^Tx + b$ 也要保单 token'),
    ('共轭转置 $A^Hx$ 与 $q^Tk$ 和 $W^TX$', '共轭转置 $A^Hx$ 与 $q^Tk$ 和 $W^TX$'),
    ('注意力 $w^Ty$、$u^Tv$、$h^Tz$、$x^Th$、$a^Tu$、$b^Tw$',
     '注意力 $w^Ty$、$u^Tv$、$h^Tz$、$x^Th$、$a^Tu$、$b^Tw$'),
    # Existing valid bracing rules must still hold (separate from $10000 money-guard)
    ('维度 $R^768$ 与 $e^xy$', '维度 $R^{768}$ 与 $e^{xy}$'),
    ('位置编码 PE(pos,2i)=sin(pos/10000^2i/d_model)',
     '位置编码 $PE(pos,2i)=\\sin(pos/10000^{2i}/d_{model})$'),
])
def test_transpose_and_conjugate_superscripts_not_braced(src, want):
    out, _ = normalize_math(src)
    assert out == want
    assert normalize_math(out) == (want, 0)


@pytest.mark.parametrize('src,want', [
    (r'精确率 $\frac{相关且召回}{总召回}$ 定义', r'精确率 $\frac{相关且召回}{总召回}$ 定义'),
    (r'召回率为 \frac{召回的相关文档数}{全部相关文档数}，越高越好',
     r'召回率为 $\frac{召回的相关文档数}{全部相关文档数}$，越高越好'),
    (r'$\text{Precision} = \frac{命中数}{返回总数}$',
     r'$\text{Precision} = \frac{命中数}{返回总数}$'),
    (r'嵌套 $\frac{\text{分子中文}}{\text{分母中文}}$ 不被切开',
     r'嵌套 $\frac{\text{分子中文}}{\text{分母中文}}$ 不被切开'),
    (r'混合公式 $\frac{d_model}{中文分母}$ 仍修下标',
     r'混合公式 $\frac{d_{model}}{中文分母}$ 仍修下标'),
    (r'紧凑写法\frac{分子}{分母}直接贴中文',
     r'紧凑写法$\frac{分子}{分母}$直接贴中文'),
])
def test_frac_with_cjk_not_split_and_idempotent(src, want):
    out, _ = normalize_math(src)
    assert out == want
    again, changed = normalize_math(out)
    assert again == want and changed == 0
    doc = f'---\nid: kc_1\n---\n- P1. {src}\n'
    norm1, _, _ = normalize_markdown(doc)
    norm2, cnt2, _ = normalize_markdown(norm1)
    assert norm2 == norm1 and cnt2 == 0


# ---------------------------------------------------------------------------
# bridges.py bilingual tokenization & candidate_pairs for Chinese titles
# ---------------------------------------------------------------------------
def _fake_card(cid: str, domain: str, title: str, aliases=()):
    return Card(
        id=cid, title=title, domain=domain, path=f'10_Knowledge/{domain}/{title}.md',
        raw=b'', fm={'id': cid, 'title': title, 'domain': domain, 'aliases': list(aliases), 'relations': []},
        body='', sha256='0' * 64,
    )


def test_bridges_words_uses_shared_bilingual_tokenizer():
    assert not hasattr(bridges, '_WORD')
    tokens = bridges._words('倒排索引与向量检索')
    assert {'倒排', '排索', '索引', '向量', '检索'} <= tokens
    # Mixed English + Chinese
    mixed = bridges._words('HNSW 分层图索引')
    assert 'hnsw' in mixed and '分层' in mixed and '索引' in mixed
    # Shared with search.tokenize
    assert set(search.tokenize('倒排索引', include_unigrams=False)) == {'倒排', '排索', '索引'}


def test_chinese_title_cards_enter_cross_domain_candidates():
    c1 = _fake_card('kc_rag_vec', 'rag', '向量数据库与近似最近邻索引')
    c2 = _fake_card('kc_db_vec', 'databases', '向量数据库近似最近邻检索')
    c3 = _fake_card('kc_db_alias', 'databases', '完全不同的标题', aliases=['倒排索引'])
    c4 = _fake_card('kc_rag_alias', 'rag', '另一个标题', aliases=['倒排索引'])
    pairs = bridges.candidate_pairs({c.id: c for c in (c1, c2, c3, c4)})
    got = {(p['a'], p['b']) for p in pairs}
    assert ('kc_db_vec', 'kc_rag_vec') in got
    assert ('kc_db_alias', 'kc_rag_alias') in got


# ---------------------------------------------------------------------------
# pointers.py minimal contract
# ---------------------------------------------------------------------------
def test_pointers_minimal_contract(tmp_path):
    assert not hasattr(pointers, 'BRIDGE')
    assert not hasattr(pointers, 'waiting')
    assert not hasattr(pointers, 'changed')
    row = pointers.make_row('databases', '索引', 'kc_hnsw', at='2026-12-04T12:00:00Z', job_id='j1', merge_id='m1')
    assert 'into_sha' not in row and row['merge_id'] == 'm1'
    merged = pointers.merge([], [row])
    assert len(merged) == 1
    assert pointers.remove_by_merge_id(merged, 'm1') == []
    with pytest.raises(ValueError):
        pointers.merge([], [{'kind': 'bridge', 'narrow': 'a', 'into': 'b'}])


def _all_pairs_reference(cards):
    """The test as it read before prefix filtering: every pair of cards, compared directly."""
    known = {cid: bridges._keys(card) for cid, card in cards.items()}
    bridged = bridges._bridged(cards)
    out = []
    ids = sorted(cards)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if cards[a].domain == cards[b].domain or frozenset((a, b)) in bridged:
                continue
            shared = known[a] & known[b]
            aliases = {k for k in shared if k.startswith('a:')}
            words = {k for k in shared if k.startswith('w:')}
            smaller = min(len({k for k in known[a] if k.startswith('w:')}),
                          len({k for k in known[b] if k.startswith('w:')})) or 0
            if not aliases and not (len(words) >= 2 and smaller and len(words) * 2 >= smaller):
                continue
            out.append({'a': a, 'b': b, 'domains': [cards[a].domain, cards[b].domain],
                        'shared': sorted(k.split(':', 1)[1] for k in shared)})
    out.sort(key=lambda p: (-len(p['shared']), p['a'], p['b']))
    return out


def test_candidate_pairs_by_prefix_filtering_match_the_all_pairs_test():
    """Prefix filtering finds exactly the pairs the all-pairs comparison found (titles drawn from a small word
    pool so that many pairs share words, aliases and bridges included)."""
    import random
    rng = random.Random(11)
    pool = ['向量检索', '倒排索引', '注意力机制', '梯度下降', '近似最近邻', 'transformer', 'embedding', 'ranking',
            '数据库', '知识图谱', 'agent', 'memory', '上下文工程', '分词器', 'loss']
    cards = {}
    for i in range(240):
        title = ' '.join(rng.sample(pool, rng.randint(1, 5)))
        aliases = [rng.choice(pool)] if rng.random() < 0.15 else []
        cards[f'kc_{i:03d}'] = _fake_card(f'kc_{i:03d}', rng.choice(['rag', 'databases', 'llm']), title, aliases)
    some = sorted(cards)[:6]
    cards[some[0]].fm['relations'] = [{'type': 'similar_to', 'target': c} for c in sorted(cards)[1:200]]
    want = _all_pairs_reference(cards)
    assert len(want) > 200
    assert bridges.candidate_pairs(cards, limit=10 ** 6) == want
    assert bridges.candidate_pairs(cards) == want[:200]
