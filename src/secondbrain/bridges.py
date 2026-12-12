"""Bridges and pointers between domains: one concept has one canonical description, placed in its most relevant domain.

A vault keeps three levels (domain, pillar, card), and a card is filed under one home domain while other domains
that also need the concept hold pointers (:mod:`secondbrain.pointers`) to that canonical card id. :func:`settle`
maps a judged overlap level against two domains; cross-domain candidate recall uses the shared bilingual tokenizer
(:func:`secondbrain.search.tokenize`, ASCII words plus CJK bigrams) so Chinese titles and aliases participate on
equal footing with English ones.

A relation type carries the strength of a bridge: ``same_concept_as`` (strong, SKOS ``exactMatch``, transitive)
and ``similar_to`` (weak, SKOS ``relatedMatch``, never transitive). :func:`upgraded` gives the catalog that declares
the strong type and :func:`downgraded` the one that does not (``sb bridges --upgrade`` and ``--undo``,
:mod:`secondbrain.bridgetypes`).
"""
from __future__ import annotations

import json

from .search import tokenize

#: Relation types that say "the same concept as, with the emphasis of another domain" (a judged ``extends``
#: across two domains); transitive: cards joined by them answer one question.
STRONG = ('same_concept_as',)
#: Relation types that say "alike, but another question" (SKOS relatedMatch); never transitive.
WEAK = ('similar_to',)
#: Every type that joins two cards of two domains.
TYPES = STRONG + WEAK

#: Words a title shares with every other title: they say nothing about which concept a card is about.
_STOP = frozenset("""a an the this that these those its it is are was were be been and or of to in on at for by with
from into than then them they their there here what which who how why when where all any can could may might must
not but also more most less least one two three use used uses using same other into about over under between
when while where""".split())


def strength(kind) -> str | None:
    """``'same'`` for a strong bridge, ``'close'`` for a weak one, None for any other relation type."""
    if kind in STRONG:
        return 'same'
    if kind in WEAK:
        return 'close'
    return None


def is_bridge(kind) -> bool:
    """True for a relation type that may join two cards of two domains."""
    return strength(kind) is not None


def choose(open_from, open_into, inverse=None) -> str | None:
    """The bridge type to write between a card of one domain and a card of another, or None.

    ``open_from`` and ``open_into`` are the relation types each domain lets its cards hold. A bridge is
    symmetric (both cards name the other), so the type must be open to both, and the back link the target gets
    (``inverse``: type -> its inverse type) must be open to the other domain too. A strong bridge is preferred; a
    vault that declares no strong type gets a weak one, which claims less.
    """
    both = set(open_from) & set(open_into)
    back_of = inverse or {}
    for kind in TYPES:
        if kind in both and back_of.get(kind, kind) in both:
            return kind
    return None


def settle(side: str, level, into, here, there, open_types=None, inverse=None, *, home: str | None = None) -> dict:
    """What becomes of a card judged ``level`` against ``into`` under the single-canonical + pointer architecture.

    ``side`` is where the level was judged: ``'existing'`` (the chunk reviewer, against the vault's cards) or
    ``'source'`` (the merge check, against the other cards of the source). ``level`` is one of
    :data:`secondbrain.overlap.LEVELS`. ``here`` and ``there`` are the domains of the incoming card and of ``into``.
    ``home``, when supplied by the model, selects which of ``here`` or ``there`` is the more relevant canonical home
    domain (defaults to ``there`` when omitted).

    Returns ``{'how', 'type', 'home', 'reason'}``. ``how`` is:

    - ``'distinct'``: the card stands on its own;
    - ``'merge'``: same-domain merge into ``into``;
    - ``'drop'``: same-domain ``same`` against the vault (not written);
    - ``'point'``: cross-domain ``same`` — one canonical card stands in ``home`` and the other domain's pillar holds
      a pointer to it;
    - ``'merge_pointer'``: cross-domain ``extends`` — merge extra points and review cards into the canonical card
      (relocating canonical to ``home`` atomically when ``home == here``) and mount a pointer in the other domain's
      pillar. No narrow cross-domain card is ever written.
    """
    if level == 'distinct':
        return {'how': 'distinct', 'type': None, 'home': here, 'reason': None}
    if into and here is not None and there is not None and here != there:
        chosen_home = home if home in (here, there) else there
        if level == 'same':
            return {
                'how': 'point', 'type': None, 'home': chosen_home,
                'reason': (f'{into} stands in domain {there!r} and this card in {here!r}: same concept across '
                           f'domains — canonical lives in {chosen_home!r} and the other domain holds a pointer'),
            }
        return {
            'how': 'merge_pointer', 'type': None, 'home': chosen_home,
            'reason': (f'{into} stands in domain {there!r} and this card in {here!r}: cross-domain extends merges '
                       f'into one canonical card in {chosen_home!r} and mounts a pointer in the other domain'),
        }
    if side == 'existing' and level == 'same':
        return {'how': 'drop', 'type': None, 'home': there, 'reason': None}
    return {'how': 'merge', 'type': None, 'home': there, 'reason': None}


def crossing(relations, domain_of, own_domain) -> list[dict]:
    """The bridges among ``relations``: ``[{'type', 'target', 'domain', 'strength'}]`` for every target that stands
    in another domain than ``own_domain``.

    ``domain_of`` maps a card id to its domain (None for a card it does not know, which is not counted).
    """
    out = []
    for rel in relations or []:
        if not isinstance(rel, dict):
            continue
        kind, target = rel.get('type'), rel.get('target')
        if not is_bridge(kind) or not isinstance(target, str):
            continue
        other = domain_of(target)
        if other is None or other == own_domain:
            continue
        out.append({'type': kind, 'target': target, 'domain': other, 'strength': strength(kind),
                    **({'note': rel['note']} if rel.get('note') else {})})
    return out


def same_concept(edges, a: str, b: str) -> bool:
    """Whether ``a`` and ``b`` are one concept by the strong bridges among ``edges`` (``[(from, type, to)]``).

    Only strong bridges carry: a chain of weak (close) bridges never counts, however long it is.
    """
    if a == b:
        return True
    step: dict = {}
    for source, kind, target in edges or []:
        if strength(kind) == 'same':
            step.setdefault(source, set()).add(target)
            step.setdefault(target, set()).add(source)
    seen, queue = {a}, [a]
    while queue:
        for nxt in step.get(queue.pop(), ()):  # noqa: B007 - the popped card
            if nxt == b:
                return True
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return False


def _words(text) -> set[str]:
    """Bilingual title tokens (shared with :func:`secondbrain.search.tokenize`): ASCII words (>=3, non-stop) + CJK bigrams."""
    out: set[str] = set()
    for tok in tokenize(text or '', include_unigrams=False):
        if tok.isascii():
            if len(tok) >= 3 and tok not in _STOP:
                out.add(tok)
        else:
            out.add(tok)
    return out


def _keys(card) -> set[str]:
    """The cheap keys a card is looked up by: its bilingual title tokens and normalized aliases (no model, no index)."""
    keys = {f'w:{w}' for w in _words(card.title)}
    for alias in (card.fm.get('aliases') or []):
        toks = tokenize(str(alias), include_unigrams=False)
        if not toks:
            toks = tokenize(str(alias), include_unigrams=True)
        text = ' '.join(toks)
        if text:
            keys.add(f'a:{text}')
    return keys


def _bridged(cards) -> set:
    """Pairs already joined by a bridge, in either direction (``frozenset`` of two card ids)."""
    out = set()
    for card in cards.values():
        for rel in card.fm.get('relations') or []:
            if isinstance(rel, dict) and is_bridge(rel.get('type')) and isinstance(rel.get('target'), str):
                out.add(frozenset((card.id, rel['target'])))
    return out


def _pairs_sharing_enough(known: dict) -> set:
    """The pairs ``(a, b)``, ``a < b``, that can pass the candidate test: they share an alias, or the card with fewer
    title words shares at least ``t = max(2, ceil(m / 2))`` of its ``m`` words. Found by prefix filtering (Bayardo,
    Ma and Srikant, "Scaling up all pairs similarity search", WWW 2007): order every word by how many cards have it,
    rarest first; a pair sharing ``t`` of the smaller card's ``m`` words shares one of that card's ``m - t + 1``
    rarest words. So each card is looked up only by its rarest words, never against every other card (an 8,738-card
    vault: about 38 million pairs before). The caller still applies the full test to every pair."""
    by_key: dict[str, set] = {}
    for cid, keys in known.items():
        for k in keys:
            by_key.setdefault(k, set()).add(cid)
    pairs: set = set()
    for cid, keys in known.items():
        words = sorted((k for k in keys if k.startswith('w:')), key=lambda k: (len(by_key[k]), k))
        m = len(words)
        t = max(2, -(-m // 2))
        probe = words[:m - t + 1] if m >= t else []
        probe += [k for k in keys if k.startswith('a:')]
        for k in probe:
            for other in by_key[k]:
                if other != cid:
                    pairs.add((cid, other) if cid < other else (other, cid))
    return pairs


def candidate_pairs(cards, *, limit: int = 200) -> list[dict]:
    """Cross-domain pairs that share a cheap key and have no bridge yet: the pairs a merge check should judge.

    The keys are what costs nothing to read: the words of the title (without words every title shares) and the
    aliases. Two cards of two domains are a candidate when they share an alias, or when they share at least two
    title words and half of the words of the shorter title. Cards whose domains are the same are never candidates,
    and neither is a pair a bridge already joins.
    """
    known = {cid: _keys(card) for cid, card in cards.items()}
    bridged = _bridged(cards)
    out = []
    for a, b in _pairs_sharing_enough(known):
        card_a, card_b = cards[a], cards[b]
        if card_a.domain == card_b.domain or frozenset((a, b)) in bridged:
            continue
        shared = known[a] & known[b]
        aliases = {k for k in shared if k.startswith('a:')}
        words = {k for k in shared if k.startswith('w:')}
        smaller = min(len({k for k in known[a] if k.startswith('w:')}),
                      len({k for k in known[b] if k.startswith('w:')})) or 0
        if not aliases and not (len(words) >= 2 and smaller and len(words) * 2 >= smaller):
            continue
        out.append({'a': a, 'b': b, 'domains': [card_a.domain, card_b.domain],
                    'shared': sorted(k.split(':', 1)[1] for k in shared)})
    out.sort(key=lambda p: (-len(p['shared']), p['a'], p['b']))
    return out[:limit]


def report(cards, rows=None) -> dict:
    """The cross-domain reading of a vault: ``bridges``, ``pointers``, ``candidates``.

    ``bridges`` counts *pairs*: a bridge written on both cards (each end names the other, as an inverse relation
    does) is one bridge, and so is one written on a single card. ``pointers`` counts the rows of
    :mod:`secondbrain.pointers` that put a concept of another domain on a pillar page instead of writing a second
    card. ``candidates`` counts the cross-domain pairs that share a cheap bilingual key and no bridge yet.
    """
    domain_of = {cid: card.domain for cid, card in cards.items()}
    pairs: dict = {}
    for card in cards.values():
        for bridge in crossing(card.fm.get('relations'), lambda i: domain_of.get(i), card.domain):
            pairs.setdefault(frozenset((card.id, bridge['target'])), {**bridge, 'own': card.domain})
    strong = sum(1 for b in pairs.values() if b['strength'] == 'same')
    weak = len(pairs) - strong
    by_pair: dict = {}
    for bridge in pairs.values():
        domains = sorted((bridge['own'], bridge['domain']))
        key = '|'.join(domains)
        by_pair[key] = by_pair.get(key, 0) + 1
    rows = list(rows or ())
    return {'bridges': len(pairs), 'strong': strong, 'weak': weak,
            'by_domain_pair': dict(sorted(by_pair.items())),
            'pointers': len([r for r in rows if r.get('kind') == 'pointer']),
            'candidates': len(_all_candidates(cards))}


def _all_candidates(cards) -> list[dict]:
    """Every cross-domain candidate pair, uncapped (``candidate_pairs`` caps its list for reading)."""
    return candidate_pairs(cards, limit=10 ** 6)


def settle_cross_domain(rows: dict, domain_of, open_types=None, inverse=None) -> tuple[dict, list[dict]]:
    """Resolve cross-domain merge-check rows under Scheme 2 (single canonical card + pointer).

    - Cross-domain ``same``: rewrites row to ``pointed`` (no second card; pointer in the non-home domain);
    - Cross-domain ``extends``: keeps the merge (``overlap: 'extends'``) and records a ``merge_pointer``
      entry with the chosen ``home`` domain so the write step merges into the canonical card and mounts a
      pointer in the other domain.
    """
    out, found = dict(rows), []
    for slug, row in rows.items():
        level = row.get('overlap')
        into = (row.get('with') or [None])[0]
        if level == 'distinct' or not into:
            continue
        here, there = domain_of(slug), domain_of(into)
        settled = settle('source', level, into, here, there, open_types, inverse, home=row.get('home'))
        if settled['how'] == 'point':
            out[slug] = {'overlap': 'distinct', 'with': [], 'pointed': into, 'kept_from': level,
                         'home': settled['home'], 'reason': settled['reason']}
            found.append({'slug': slug, 'into': into, 'how': 'point', 'domains': [here, there],
                          'home': settled['home'], 'type': None, 'reason': settled['reason']})
        elif settled['how'] == 'merge_pointer':
            out[slug] = {**row, 'home': settled['home'], 'cross_domain_merge': True}
            found.append({'slug': slug, 'into': into, 'how': 'merge_pointer', 'domains': [here, there],
                          'home': settled['home'], 'type': None, 'reason': settled['reason']})
    return out, found


def strong_gloss(language: str | None = None) -> str:
    """What ``sb bridges --upgrade`` writes into a catalog as the strong type's gloss, in ``language`` (the type is
    its own inverse, so one gloss reads both ways)."""
    from . import labels
    return labels.pages(language if language in ('en', 'zh') else 'en')['strong_bridge_gloss']


def declared(catalog) -> dict:
    """The bridge types a catalog declares (open to every domain or to some): ``{'strong': [...], 'weak': [...]}``."""
    from .catalog import relation_types
    known = set(relation_types(catalog or {}))
    return {'strong': [k for k in STRONG if k in known], 'weak': [k for k in WEAK if k in known]}


def upgraded(catalog: dict, language: str | None = None) -> dict | None:
    """``catalog`` with the strong bridge type open to every domain, or None when it declares one already.

    The type joins ``relation_types`` (open to every domain: a bridge needs it on both sides), is its own inverse
    (a bridge is symmetric) and gets the gloss of ``language`` unless the catalog glosses it already. Nothing else
    changes, so :func:`downgraded` gives the catalog back.
    """
    if declared(catalog)['strong']:
        return None
    kind = STRONG[0]
    out = json.loads(json.dumps(catalog))
    out.setdefault('relation_types', []).append(kind)
    out.setdefault('inverse_relations', {})[kind] = kind
    glosses = out.setdefault('relation_gloss', {})
    if not (isinstance(glosses.get(kind), str) and glosses[kind].strip()):
        glosses[kind] = strong_gloss(language)
    return out


def downgraded(catalog: dict) -> dict | None:
    """``catalog`` with every strong bridge type taken out, or None when it declares none.

    Out of ``relation_types``, every ``domain_relations`` list, ``inverse_relations`` (as a key and as a value) and
    ``relation_gloss``. Cards that still hold the type are the caller's to retype first (:func:`retyped_relations`).
    """
    if not declared(catalog)['strong']:
        return None
    out = json.loads(json.dumps(catalog))
    strong = set(STRONG)
    out['relation_types'] = [t for t in out.get('relation_types') or [] if t not in strong]
    for domain, words in list((out.get('domain_relations') or {}).items()):
        out['domain_relations'][domain] = [w for w in words if w not in strong]
    out['inverse_relations'] = {k: v for k, v in (out.get('inverse_relations') or {}).items()
                                if k not in strong and v not in strong}
    if isinstance(out.get('relation_gloss'), dict):
        out['relation_gloss'] = {k: v for k, v in out['relation_gloss'].items() if k not in strong}
        if not out['relation_gloss']:  # the upgrade wrote the only gloss: the catalog had none
            del out['relation_gloss']
    return out


def retyped_relations(relations) -> tuple[list, int]:
    """``relations`` with each strong bridge written as the weak type: ``(relations, how many changed)``.

    A strong relation to a target the card names already by the weak type is left out (one relation per pair).
    """
    out, changed = [], 0
    weak_targets = {r.get('target') for r in relations or [] if isinstance(r, dict) and r.get('type') in WEAK}
    for rel in relations or []:
        if isinstance(rel, dict) and rel.get('type') in STRONG:
            changed += 1
            if rel.get('target') in weak_targets:
                continue
            weak_targets.add(rel.get('target'))
            rel = {**rel, 'type': WEAK[0]}
        out.append(rel)
    return out, changed


def retype_unjudged(relations, domain: str, domain_of, judged=()) -> tuple[list, list]:
    """Strong bridges no judge gave, written as the weak type: ``(relations, [{'target', 'was', 'now'}])``.

    ``relations`` are a new card's, ``domain`` its domain, ``domain_of`` maps a card id or slug to its domain, and
    ``judged`` names any targets explicitly cleared by a judge. A strong type toward any other card of another domain
    says "one concept" without a judge having said so: it is written as :data:`WEAK`. A strong type inside one domain
    is left as it is (it is not a bridge).
    """
    out, changed = [], []
    judged = set(judged or ())
    for rel in relations or []:
        if isinstance(rel, dict) and rel.get('type') in STRONG and rel.get('target') not in judged:
            other = domain_of(rel.get('target')) if isinstance(rel.get('target'), str) else None
            if other is not None and other != domain:
                changed.append({'target': rel['target'], 'was': rel['type'], 'now': WEAK[0]})
                rel = {**rel, 'type': WEAK[0]}
        out.append(rel)
    return out, changed
