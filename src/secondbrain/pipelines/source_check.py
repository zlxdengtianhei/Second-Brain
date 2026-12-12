"""The merge check of the ingest chain: the cards of one source judged together, before anything is written.

Each chunk is produced and reviewed on its own. In host mode the first-round
producers of a source all run at once and see no other chunk's cards, and a
chunk reviewer judges only its own chunk. So two chunks can each write a card
on the same point, or each propose a new topic for the same subject, and cards
of different chunks that belong together are not linked (drill 3: 14 pairs of
cards that said the same thing, two near-synonymous Python topics in two
domains, 18 cards with no relation at all, about half of their missing links
across chunks).

The chunk reviewer is the final judge of a card against the vault's cards
(:mod:`secondbrain.overlap`): a card it found ``same`` is not written and never
reaches this step. Once every chunk has settled, one reviewer gets the cards the
chunk reviewers found ``distinct`` (the *decision set*) and the source's new
topics side by side, and gives each card its level against the other cards of
the source, on the shared scale:

- ``distinct``, with ``links`` to related cards of the source (or to existing
  cards among its candidates) that it does not link yet;
- ``extends`` one card of the source (``with``): the card is not written; what it
  adds (``carry``: propositions and review cards copied exactly, and
  ``replace`` for a fuller wording of one of that card's propositions) goes to
  that card, and so do its links;
- ``same`` as cards of the source: it is not written and nothing is carried;
  its links go to the first card in ``with``;
- for a new topic, ``distinct``, or ``same`` as another new topic, whose place
  (domain, pillar, topic) its cards then take.

A card with no relation at all must get a link, be linked by another card's
``links``, or say in ``alone`` why it stands alone. The answer's values go to the
job's decision record (``overlap.source``, ``topic.same``, the ``links`` as steps
of ``relations``); :func:`apply` reads them only from there.

The step runs when cards of the decision set come from two or more chunks. Its
input is frozen as the slot's candidate (made by the program, not a producer),
so the answer is bound to exactly the cards it judged.
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable

from .. import decisions
from .. import bridges
from ..overlap import LEVELS, TOPIC_LEVELS, with_problem
from ..schemas import AnswerError, shape_checked
from ..store import Halt
from ..textnorm import near_same, plain, same_text

SLOT = 'xc01'
STEP = 'source_check'
#: The decision record's name for this step's role.
ROLE = 'merge_check'
#: What a carry or a patch carries for knowledge propositions: new propositions and proposition replacements.
#: Review cards are decoupled from overlap checking and appended wholesale (skipping verbatim identical lines).
CARRIED = ('propositions', 'replace')
#: ``[[Title]]``, ``[[Title#heading]]`` and ``[[Title|alias]]`` in card text.
_WIKILINK = re.compile(r'\[\[([^\[\]|#]+)((?:#[^\[\]|]*)?)((?:\|[^\[\]]*)?)\]\]')

_STR = {'type': 'string'}
_NSTR = {'type': ['string', 'null']}
_FLASHCARD = {'type': 'object', 'required': ['q', 'a'], 'properties': {'q': _STR, 'a': _STR}}
#: Carry completeness: a proposition of an ``extends`` card that is not carried (nor used in ``replace``) is named
#: with the proposition of the target that already says it (``{"text": <word for word>, "as": "P3"}``).
_ALREADY = {'type': 'array', 'items': {'type': 'object', 'required': ['text', 'as'],
                                       'properties': {'text': _STR, 'as': _STR}}}
#: A carried proposition that only looks like one of the existing card's (``P3``), and why
#: it is another point (the program sends close wordings back otherwise; the same words always).
_DIFFERS = {'type': 'array', 'items': {'type': 'object', 'required': ['text', 'from', 'reason'],
                                       'properties': {'text': _STR, 'from': _STR, 'reason': _STR}}}

SCHEMA = {
    'type': 'object', 'required': ['cards', 'new_topics'],
    'properties': {
        'cards': {'type': 'array', 'items': {
            'type': 'object', 'required': ['slug', 'overlap'],
            'properties': {
                'slug': _STR, 'overlap': {'type': 'string', 'enum': list(LEVELS)},
                'with': {'type': ['array', 'null'], 'items': _STR}, 'reason': _NSTR,
                'home': _NSTR, 'home_reason': _NSTR,
                'carry': {'type': ['object', 'null'], 'properties': {
                    'propositions': {'type': 'array', 'items': _STR},
                    'flashcards': {'type': 'array', 'items': _FLASHCARD},
                    'replace': {'type': 'array', 'items': {
                        'type': 'object', 'required': ['proposition', 'by'],
                        'properties': {'proposition': _STR, 'by': _STR}}},
                    'already': _ALREADY, 'differs': _DIFFERS}},
                'links': {'type': ['array', 'null'], 'items': {
                    'type': 'object', 'required': ['target', 'type'],
                    'properties': {'target': _STR, 'type': _STR, 'note': _NSTR}}},
                'alone': _NSTR}}},
        'new_topics': {'type': 'array', 'items': {
            'type': 'object', 'required': ['id', 'overlap'],
            'properties': {'id': _STR, 'overlap': {'type': 'string', 'enum': list(TOPIC_LEVELS)},
                           'with': _NSTR, 'reason': _NSTR}}},
        'patches': {'type': 'array', 'items': {
            'type': 'object', 'required': ['target'],
            'properties': {'target': _STR, 'question': _NSTR,
                           'home': _NSTR, 'home_reason': _NSTR,
                           'propositions': {'type': 'array', 'items': _STR},
                           'flashcards': {'type': 'array', 'items': _FLASHCARD},
                           'replace': {'type': 'array', 'items': {
                               'type': 'object', 'required': ['proposition', 'by'],
                               'properties': {'proposition': _STR, 'by': _STR}}},
                           'already': _ALREADY, 'differs': _DIFFERS}}},
        'disputes': {'type': 'array', 'items': {
            'type': 'object', 'required': ['slug', 'reason'], 'properties': {'slug': _STR, 'reason': _STR}}},
    }}


def is_slot(name: str | None) -> bool:
    """True for the slot of any round of the merge check (``xc01``, after a dispute ``xc01.r1`` ...)."""
    return isinstance(name, str) and re.fullmatch(re.escape(SLOT) + r'(?:\.r[1-9]\d*)?', name) is not None


def topic_key(domain, pillar, name) -> str:
    """The decision record's name of a new topic."""
    return json.dumps([domain, pillar, name], ensure_ascii=False)


def needed(settled: list[dict]) -> bool:
    """True when cards of the decision set (the ones still accepted) come from two or more chunks, or a card of the
    patch set (``repeats``: it extends an existing card that can take a patch) waits for its patch."""
    return sum(1 for o in settled if o['accepted']) >= 2 or any(o.get('repeats') for o in settled)


def round_slot(n: int) -> str:
    """The slot of the merge check's round ``n`` (0: the first; a later one after a dispute)."""
    return SLOT if n == 0 else f'{SLOT}.r{n}'



def frozen_input(settled: list[dict], source: dict, *, relation_views: dict,
                 candidates: dict | None = None, candidate_cards: dict | None = None,
                 existing: Callable[[str], dict] | None = None) -> dict:
    """What the reviewer judges: every card of the decision set and every new topic, sorted by where they are filed.

    ``candidates`` gives, by slug, the ids of the existing cards a card may link, closest first, and
    ``candidate_cards`` shows each of them once (``{id: view}`` with its domain, packed within the budget by
    :func:`secondbrain.retrieval.fit`); ``relation_views`` the relation types and their meanings.
    """
    candidates = candidates or {}
    accepted = [(o['chunk'], s, c) for o in settled for s, c in o['accepted'].items()]
    slugs = {s for _, s, _ in accepted}
    linked_from: dict = {}
    for _, slug, card in accepted:
        for r in card.get('relations') or []:
            if isinstance(r, dict) and r.get('target') in slugs:
                linked_from.setdefault(r['target'], []).append(slug)
    notes_of: dict = {}
    for o in settled:  # what the chunk reviewers noted without sending a card back, for this check to read
        for n in o.get('notes') or []:
            notes_of.setdefault(n['slug'], []).append(f"[{n['category']}] {n['note']}" if n.get('category') else n['note'])
    cards, counts = [], {}
    for chunk, slug, c in accepted:
        key = (c['domain'], c['pillar'], c['topic'])
        counts[key] = counts.get(key, 0) + 1
        relations = [{'type': r.get('type'), 'target': r.get('target')}
                     for r in c.get('relations') or [] if isinstance(r, dict)]
        cards.append({'slug': slug, 'chunk': chunk, 'title': c['title'], 'domain': c['domain'],
                      'pillar': c['pillar'], 'topic': c['topic'], 'essence': c.get('essence'),
                      'propositions': list(c.get('propositions') or []),
                      'relations': relations, 'linked_from': sorted(linked_from.get(slug, [])),
                      'isolated': not relations and not linked_from.get(slug),
                      'candidates': list(candidates.get(slug) or []),
                      **({'question': c['_question']} if c.get('_question') else {}),
                      **({'amended': c['_amended']} if c.get('_amended') else {}),
                      **({'review_notes': notes_of[slug]} if notes_of.get(slug) else {})})
    cards.sort(key=lambda c: (c['domain'], c['pillar'], c['topic'], c['chunk'], c['slug']))
    topics = []
    for o in settled:
        for key, t in o['topics'].items():
            topics.append({'id': f'T{len(topics) + 1}', 'domain': key[0], 'pillar': key[1], 'name': key[2],
                           'boundary': t.get('boundary'), 'chunk': o['chunk'], 'cards': counts.get(key, 0)})
    patch_set = {}
    for o in settled:  # the cards the chunk reviewers found extend an existing card, by that card
        for slug, c in (o.get('repeats') or {}).items():
            target = c['_with']
            group = patch_set.setdefault(target, {'target': target, 'card': existing(target) if existing else None,
                                                  'from': []})
            group['from'].append({'slug': slug, 'chunk': o['chunk'], 'title': c['title'],
                                  'domain': c.get('domain'), 'pillar': c.get('pillar'),
                                  **({'question': c['_question']} if c.get('_question') else {}),
                                  'essence': c.get('essence'),
                                  'propositions': list(c.get('propositions') or [])})
    return {'source': {'filename': source.get('filename'), 'chunks': len(settled)},
            **relation_views, 'cards': cards, 'candidate_cards': dict(candidate_cards or {}), 'new_topics': topics,
            'patch_set': [patch_set[t] for t in sorted(patch_set)]}


@shape_checked(SCHEMA, what='merge check answer')
def validate_answer(frozen: dict, payload: Any, closed: Callable[[str, str, str], str | None] | None = None) -> dict:
    """Raise ``ValueError`` listing every problem; return the payload.

    ``closed(type, domain, target_domain)`` says why a link may not be written
    between cards of those domains (the catalog's rule), or None.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get('cards'), list) or \
            not isinstance(payload.get('new_topics'), list):
        raise AnswerError('the answer must be {"cards": [...], "new_topics": [...]}')
    errors = []
    cards = {c['slug']: c for c in frozen['cards']}
    patch_cards = {c['slug']: c for g in frozen.get('patch_set') or [] for c in g['from']}
    rows = _card_rows(payload['cards'], cards, errors, also=patch_cards)
    missing = [s for s in cards if s not in rows]
    if missing:
        errors.append(f'cards: give a level for every card; missing: {", ".join(missing)}')
    topic_ids = [t['id'] for t in frozen['new_topics']]
    topics = _topic_rows(payload['new_topics'], set(topic_ids), errors)
    missing = [t for t in topic_ids if t not in topics]
    if missing:
        errors.append(f'new_topics: give a level for every new topic; missing: {", ".join(missing)}')
    merged = {s: r['with'][0] for s, r in rows.items() if r['overlap'] != 'distinct'}
    for slug, row in rows.items():
        for other in row['with'] if row['overlap'] != 'distinct' else []:
            if other in merged:
                errors.append(f'cards: {slug} names {other}, which is itself "{rows[other]["overlap"]}"; '
                              f'name the card that stays')
    replaced = set()
    for slug, into in merged.items():
        carry = rows[slug].get('carry') or {}
        props = carry.get('propositions') or []
        stray = [p for p in props if p not in cards[slug]['propositions']]
        if stray:
            errors.append(f'cards: {slug}.carry.propositions must be copied exactly from its propositions; '
                          f'not found: {stray[0]!r}')
        for i, swap in enumerate(carry.get('replace') or []):
            at = f'cards: {slug}.carry.replace[{i}]'
            ref, by = (swap.get('proposition'), swap.get('by')) if isinstance(swap, dict) else (None, None)
            number = int(ref[1:]) if isinstance(ref, str) and re.fullmatch(r'P[1-9]\d*', ref) else 0
            target = cards.get(into) or patch_cards.get(into)
            if target and not 1 <= number <= len(target['propositions']):
                errors.append(f'{at}.proposition must name one of the propositions of {into} (P1–P'
                              f'{len(target["propositions"])})')
            elif (into, number) in replaced:
                errors.append(f'{at}: {into} {ref} is replaced twice')
            if by not in cards[slug]['propositions'] or by in props:
                errors.append(f'{at}.by must be one of its propositions, copied exactly, and not also in '
                              'carry.propositions')
            replaced.add((into, number))
        if rows[slug]['overlap'] == 'extends':
            target = cards.get(into) or patch_cards.get(into)
            errors += _incomplete(f'cards: {slug}.carry', cards[slug]['propositions'], props,
                                  carry.get('replace') or [], carry.get('already'),
                                  len(target['propositions']) if target else 0, into)
            if into in cards:
                errors += _said_twice(f'cards: {slug}.carry', into, cards[into], props, carry.get('replace') or [],
                                      carry.get('differs'), exact_ok=True)
    domain = _final_domains(frozen, topics)
    linked = {(s, r['target']) for s, c in cards.items() for r in c['relations']}
    added = set()
    for slug, row in rows.items():
        links = row.get('links') or []
        if links and slug in merged:
            errors.append(f'cards: {slug} is "{row["overlap"]}"; put its links on {merged[slug]}')
            continue
        existing = {e['id']: e.get('domain') for e in link_candidates(cards[slug], frozen)}
        for i, link in enumerate(links):
            at = f'cards: {slug}.links[{i}]'
            target, kind = (link.get('target'), link.get('type')) if isinstance(link, dict) else (None, None)
            if target in merged:
                errors.append(f'{at}: {target} is "{rows[target]["overlap"]}"; link {merged[target]}')
                continue
            if target == slug or (target not in cards and target not in existing):
                errors.append(f'{at}.target must be another card of the packet or one of its candidates')
                continue
            if {(slug, target), (target, slug)} & (linked | added):
                errors.append(f'{at}: {slug} and {target} are linked already; one relation per pair')
                continue
            reason = closed(kind, domain[slug], domain.get(target) or existing.get(target)) if closed else None
            if not isinstance(kind, str) or reason:
                errors.append(f'{at}.type: {reason or "must be a relation type"}')
                continue
            added.add((slug, target))
    # a card is linked when another card's links reach it, or a merged card with relations moves into it
    targeted = {t for _, t in added} | {into for slug, into in merged.items() if cards[slug]['relations']}
    for slug, card in cards.items():
        row = rows.get(slug)
        if card['isolated'] and row and row['overlap'] == 'distinct' and not row.get('links') and \
                slug not in targeted and not (isinstance(row.get('alone'), str) and row['alone'].strip()):
            errors.append(f'cards: {slug} has no relation; link it to the cards it belongs with, or say in '
                          '"alone" why it stands alone')
    _check_patches(frozen, payload, rows, merged, errors)
    if errors:
        raise Refused(errors)
    return payload


class Refused(AnswerError):
    """A merge-check answer the program checks refuse; ``problems`` lists each one."""

    def __init__(self, problems: list[str]):
        self.problems = list(problems)
        super().__init__('; '.join(problems))


def _check_patches(frozen: dict, payload: dict, rows: dict, merged: dict, errors: list) -> None:
    """Each existing card of the patch set gets one patch, from the cards that extend it, or its cards are disputed."""
    groups = {g['target']: g for g in frozen.get('patch_set') or []}
    owner = {c['slug']: t for t, g in groups.items() for c in g['from']}
    disputed = {}
    for i, row in enumerate(payload.get('disputes') or []):
        slug = row.get('slug') if isinstance(row, dict) else None
        if slug not in owner:
            errors.append(f'disputes[{i}].slug must be a card of the patch set (one that extends an existing card)')
        elif not isinstance(row.get('reason'), str) or not row['reason'].strip():
            errors.append(f'disputes[{i}]: say why {slug} cannot go into {owner[slug]}')
        else:
            disputed[slug] = row
    seen = set()
    for i, row in enumerate(payload.get('patches') or []):
        at = f'patches[{i}]'
        target = row.get('target') if isinstance(row, dict) else None
        if target not in groups:
            errors.append(f'{at}.target must be an existing card of the patch set')
            continue
        if target in seen:
            errors.append(f'{at}: {target} gets one patch; put everything for it in one')
            continue
        seen.add(target)
        sources = [c for c in groups[target]['from'] if c['slug'] not in disputed]
        merged_in = [s for s, into in merged.items() if into in {c['slug'] for c in sources}]
        props = {p for c in sources for p in c['propositions']} | {p for s in merged_in
                                                                   for p in _row_items(rows, s, 'propositions')}
        if not sources:
            errors.append(f'{at}: every card that extends {target} is disputed; give it no patch')
            continue
        added = row.get('propositions') or []
        if not any(row.get(k) for k in CARRIED) and not row.get('already'):
            errors.append(f'{at}: an empty patch; when nothing can go into {target}, dispute its cards')
        stray = [x for x in added if x not in props]
        if stray:
            errors.append(f'{at}.propositions must be copied exactly from the cards that extend {target}; not found: '
                          f'{stray[0]!r}')
        total = len((groups[target]['card'] or {}).get('propositions') or [])
        wanted = [p for c in sources for p in c['propositions']] + [p for s in merged_in
                                                                   for p in _row_items(rows, s, 'propositions')]
        errors += _incomplete(at, list(dict.fromkeys(wanted)), added, row.get('replace') or [], row.get('already'),
                              total, target)
        errors += _said_twice(at, target, groups[target]['card'] or {}, added, row.get('replace') or [],
                              row.get('differs'))
        swapped = set()
        for k, swap in enumerate(row.get('replace') or []):
            ref, by = (swap.get('proposition'), swap.get('by')) if isinstance(swap, dict) else (None, None)
            number = int(ref[1:]) if isinstance(ref, str) and re.fullmatch(r'P[1-9]\d*', ref) else 0
            if not 1 <= number <= total:
                errors.append(f'{at}.replace[{k}].proposition must name one of the propositions of {target} '
                              f'(P1–P{total})')
            elif number in swapped:
                errors.append(f'{at}.replace[{k}]: {target} P{number} is replaced twice')
            if by not in props or by in added:
                errors.append(f'{at}.replace[{k}].by must be a proposition of a card that extends {target}, copied '
                              'exactly, and not also in propositions')
            swapped.add(number)
    for target, group in groups.items():
        left = [c['slug'] for c in group['from'] if c['slug'] not in disputed]
        if left and target not in seen:
            errors.append(f'patches: give {target} its patch from {", ".join(left)}, or dispute them')


def _incomplete(at: str, wanted: list, carried: list, replace: list, already, total: int, target: str) -> list[str]:
    """Carry completeness for propositions: every proposition of the cards that go into ``target`` is carried,
    used in ``replace``, or named in ``already`` with the proposition of ``target`` (P1-P``total``) that says it.

    Review cards are decoupled from overlap checking and appended wholesale on merge, so they are never checked here.
    """
    errors, named = [], set()
    for k, row in enumerate(already or []):
        text, ref = (row.get('text'), row.get('as')) if isinstance(row, dict) else (None, None)
        number = _number(ref, 'P')
        if text not in wanted:
            errors.append(f'{at}.already[{k}].text must be one of the propositions it would carry, copied exactly')
        elif not 1 <= number <= total:
            errors.append(f'{at}.already[{k}].as must name the proposition of {target} that says it (P1–P{total})')
        else:
            named.add(text)
    covered = set(carried) | {r.get('by') for r in replace if isinstance(r, dict)} | named
    left = [p for p in wanted if p not in covered]
    if left:
        errors.append(f'{at} leaves out {left[0]!r}' + (f' and {len(left) - 1} more' if len(left) > 1 else '')
                      + f': carry every proposition, use it in replace, or name in already the proposition of '
                        f'{target} that says it ({{"text": ..., "as": "P<n>"}})')
    return errors


def exact(a, b) -> bool:
    """The same words once spaces are put right."""
    return _spaced(a) == _spaced(b)


def _key(item):
    """What :func:`repeat` compares: a proposition's words, spaces put right; a review card's exact line."""
    if isinstance(item, dict):
        return 'flashcard', str(item.get('q') or '').strip(), str(item.get('a') or '').strip()
    return 'proposition', _spaced(item)


def repeat(a, b) -> bool:
    """The one test of a repeat the program leaves out by itself: two propositions that are the same
    words once spaces are put right, or two review cards whose exact question and answer lines match."""
    return _key(a) == _key(b)


def lost(propositions: list, flashcards: list, patch: dict) -> list[str]:
    """What propositions of ``patch`` (``propositions``, the ``by`` of each ``replace``) a card that took it
    does not hold, by the rule of :func:`repeat`; empty when every carried proposition is present.

    Review cards are decoupled from merge refusal checks and appended wholesale (skipping verbatim identical lines).
    """
    from ..rendering import normalize_math
    have = {_key(p) for p in propositions or []}
    out = []
    for text in list(patch.get('propositions') or []) + [r.get('by') for r in patch.get('replace') or []
                                                         if isinstance(r, dict)]:
        if _key(text) not in have and _key(normalize_math(str(text))[0]) not in have:
            out.append(f'proposition {text!r}')
    return out


def _number(ref, kind: str) -> int:
    """The number of ``ref`` when it is ``<kind><n>`` (``P3``), else 0."""
    return int(ref[1:]) if isinstance(ref, str) and re.fullmatch(re.escape(kind) + r'[1-9]\d*', ref) else 0


def _said_twice(at: str, target: str, old: dict, added: list, replace: list, differs,
                exact_ok: bool = False) -> list[str]:
    """A patch (or a carry into a card of the source) must not make ``target`` say a proposition twice:
    each carried proposition (and each replacement, against the card's other propositions) is compared with the
    card and with the other carried propositions. Review cards are decoupled and never checked here.
    """
    props = [str(p) for p in old.get('propositions') or []]
    errors, allowed = [], set()
    bys = [r.get('by') for r in replace if isinstance(r, dict) and isinstance(r.get('by'), str)]
    carried = set(added) | set(bys)
    for k, row in enumerate(differs or []):
        text, ref, why = (row.get('text'), row.get('from'), row.get('reason')) if isinstance(row, dict) else (None,) * 3
        kind, number = (ref[0], int(ref[1:])) if isinstance(ref, str) and re.fullmatch(r'P[1-9]\d*', ref) else ('', 0)
        if text not in carried:
            errors.append(f'{at}.differs[{k}].text must be a proposition or replacement of this patch, '
                          'copied exactly')
        elif not (1 <= number <= len(props) or (ref in carried and ref != text)):
            errors.append(f'{at}.differs[{k}].from must name a proposition (P1–P{len(props)}) '
                          f'of {target}, or another proposition of this patch copied exactly')
        elif not isinstance(why, str) or not why.strip():
            errors.append(f'{at}.differs[{k}]: say why it is another point than {ref}')
        else:
            allowed |= {(text, ref), (ref, text)}

    def against(text, olds, skip=None):
        for how, same in (('exact', exact), ('same', same_text), ('near', near_same)):
            for n, other in enumerate(olds, 1):
                if n != skip and same(text, other):
                    return n, how
        return None, None

    def looks(how, n):
        return f'looks the same as {target} P{n}' if how == 'same' else f'may say again what {target} P{n} says'
    for text in added:
        if exact_ok and any(repeat(text, p) for p in props):
            continue
        n, how = against(text, props)
        if how == 'exact':
            errors.append(f'{at}.propositions: {text!r} says what {target} P{n} says word for word ({props[n - 1]!r}): '
                          f'name it in already as P{n}')
        elif how and (text, f'P{n}') not in allowed:
            errors.append(f'{at}.propositions: {text!r} {looks(how, n)} ({props[n - 1]!r}): when it says '
                          f'more, put it in replace for P{n}; when it says the same, name it in already; when it makes '
                          f'another point (a symbol, a case, a mark that changes what it says), list it in differs '
                          f'({{"text": ..., "from": "P{n}", "reason": ...}})')
    for k, swap in enumerate(replace):
        by, ref = (swap.get('by'), swap.get('proposition')) if isinstance(swap, dict) else (None, None)
        skip = int(ref[1:]) if isinstance(ref, str) and re.fullmatch(r'P[1-9]\d*', ref) else None
        n, how = against(by, props, skip) if isinstance(by, str) else (None, None)
        if how == 'exact' and exact_ok:
            continue
        if how == 'exact' or (how and (by, f'P{n}') not in allowed):
            errors.append(f'{at}.replace[{k}].by {"says" if how == "exact" else "may say"} again what {target} P{n} '
                          f'says ({props[n - 1]!r}): replace P{n} instead, or leave that part out'
                          + ('' if how == 'exact' else ', or list it in differs with "from": "P' + str(n) + '"'))
    group = list(added) + bys
    for i, a in enumerate(group):
        for b in group[:i]:
            if not repeat(a, b) and same_text(a, b) and (a, b) not in allowed:
                errors.append(f'{at}.propositions: {a!r} looks the same as {b!r}, which it carries too: carry one of '
                              f'them, or list it in differs ({{"text": {a!r}, "from": {b!r}, "reason": ...}})')
    return errors


def _row_items(rows: dict, slug: str, key: str) -> list:
    """What a card judged against the source carries (its ``carry``), for a patch that takes it on."""
    return list(((rows.get(slug) or {}).get('carry') or {}).get(key) or [])


def _domain_of(frozen: dict) -> dict:
    """``{card id: domain}`` of the cards the merge check judged, and of the existing cards of its patch set."""
    out = {c['slug']: c['domain'] for c in frozen.get('cards') or []}
    for group in frozen.get('patch_set') or []:
        card = group.get('card') or {}
        if card.get('id') and card.get('domain'):
            out[card['id']] = card['domain']
    return out


def _open_types(frozen: dict):
    """A function giving the relation types a domain lets its cards hold, from the packet's views."""
    general = set(frozen.get('relation_types') or {})
    per_domain = {domain: general | set(types or {})
                  for domain, types in (frozen.get('domain_relation_types') or {}).items()}
    return lambda domain: per_domain.get(domain, general)


def link_candidates(card: dict, frozen: dict | None = None) -> list:
    """The existing cards a card of the frozen input may link, each with its view from ``candidate_cards``
    (inputs frozen before it carry the view in the row; before ``candidates``, the rows are ``near_existing``)."""
    table = (frozen or {}).get('candidate_cards') or {}
    rows = [{'id': e} if isinstance(e, str) else e for e in card.get('candidates', card.get('near_existing')) or []]
    return [{**table.get(e.get('id'), {}), **e} for e in rows if isinstance(e, dict)]


def _final_domains(frozen: dict, topics: dict) -> dict:
    """Each card's domain once the topic decisions are applied."""
    place = {t['id']: t for t in frozen['new_topics']}
    moved = {(place[i]['domain'], place[i]['pillar'], place[i]['name']): place[r['with']]['domain']
             for i, r in topics.items() if r['overlap'] == 'same' and r.get('with') in place}
    return {c['slug']: moved.get((c['domain'], c['pillar'], c['topic']), c['domain']) for c in frozen['cards']}


def _card_rows(items, cards: dict, errors: list, also: dict | None = None) -> dict:
    """The answer's card rows by slug, each with a level against the source and a fitting ``with``.

    ``also``: the patch set's cards, which ``with`` may name (a card of the source that extends or repeats one of
    them goes, with it, into its existing card) but which are not judged here.
    """
    also = also or {}
    out = {}
    for i, row in enumerate(items):
        at = f'cards[{i}]'
        if not isinstance(row, dict):
            errors.append(f'{at} must be an object')
            continue
        slug, level = row.get('slug'), row.get('overlap')
        if slug not in cards:
            errors.append(f'{at}.slug {slug!r} is not in the packet (a card the chunk reviewer found the same as an '
                          'existing card, or one that extends an existing card, is not judged here)')
            continue
        if slug in out:
            errors.append(f'{at}: {slug} has more than one level')
            continue
        ids = row.get('with') or []
        problem = with_problem(level, ids)
        if problem:
            errors.append(f'{at}: {problem}')
            continue
        if level != 'distinct':
            stray = [x for x in ids if (x not in cards and x not in also) or x == slug]
            if stray:
                errors.append(f'{at}.with must name other cards of this packet (slugs), not {", ".join(stray)}')
                continue
            if not isinstance(row.get('reason'), str) or not row['reason'].strip():
                errors.append(f'{at}.reason must say what the two share')
                continue
        carry = row.get('carry') or {}
        carried = any(carry.get(k) for k in CARRIED) or bool(carry.get('already'))
        if level == 'extends' and not carried:
            errors.append(f'{at}: "extends" carries what the card adds: give a non-empty "carry" (or judge it "same")')
            continue
        if level != 'extends' and any(carry.get(k) for k in CARRIED):
            errors.append(f'{at}: only an "extends" card carries; "{level}" takes no "carry"')
            continue
        out[slug] = {**row, 'with': list(ids) if level != 'distinct' else []}
    return out


def _topic_rows(items, known: set, errors: list) -> dict:
    out = {}
    for i, row in enumerate(items):
        at = f'new_topics[{i}]'
        if not isinstance(row, dict):
            errors.append(f'{at} must be an object')
            continue
        tid, level, other = row.get('id'), row.get('overlap'), row.get('with')
        if tid not in known:
            errors.append(f'{at}.id {tid!r} is not in the packet')
        elif tid in out:
            errors.append(f'{at}: {tid} has more than one level')
        elif level not in TOPIC_LEVELS:
            errors.append(f'{at}.overlap must be one of {", ".join(TOPIC_LEVELS)}')
        elif level == 'distinct' and other:
            errors.append(f'{at}: "distinct" takes no "with"')
        elif level == 'same' and (other not in known or other == tid):
            errors.append(f'{at}.with must name another new topic of the packet')
        elif level == 'same' and (not isinstance(row.get('reason'), str) or not row['reason'].strip()):
            errors.append(f'{at}.reason must say why the two are one subject')
        else:
            out[tid] = row
    for tid, row in out.items():
        partner = out.get(row.get('with'))
        if row['overlap'] == 'same' and partner is not None and partner['overlap'] == 'same':
            errors.append(f'new_topics: {tid} names {row["with"]}, which is itself "same"; name the topic that stays')
    return out


def salvage(frozen: dict, payload: Any, closed: Callable[[str, str, str], str | None] | None = None
            ) -> dict | None:
    """The last answer the merge check may give, kept patch by patch (decision D-20), or None.

    When the answer fails the program checks only in some of its patches, or in the carry of some cards into a card
    of the source, those are held back and the rest is checked again, until it passes: a held patch's existing card
    is taken out of the patch set (``held`` names it, its cards and the problems found in its patch: the lines of
    the refusal that name it), and a card whose carry is held is not merged but kept as a card of its own
    (``held_carries``: the card, the card it was to go into, the problems). Nothing of a held patch or carry is
    written into its card; its cards are written for the owner, marked as possible repeats. Any other problem, or
    one the answer without them still has, gives None: the answer is refused as before.
    """
    try:
        validate_answer(frozen, payload, closed)
        return payload
    except Refused:
        pass
    except ValueError:  # the shape, or the answer's frame
        return None
    groups = {g['target']: g for g in frozen.get('patch_set') or []}
    kept, held, held_carries = payload, [], []
    for _ in range(len(groups) + len(payload.get('cards') or []) + 1):  # each pass holds at least one more
        reduced = {**frozen, 'patch_set': [g for t, g in groups.items() if t not in {h['target'] for h in held}]}
        try:
            validate_answer(reduced, kept, closed)
            return {**kept, 'held': held, **({'held_carries': held_carries} if held_carries else {})}
        except Refused as exc:
            lines = exc.problems
        except ValueError:
            return None
        patches = kept.get('patches') if isinstance(kept.get('patches'), list) else []
        bad = {int(n) for line in lines for n in re.findall(r'^patches\[(\d+)\]', line)}
        carries: dict = {}
        for line in lines:
            m = re.match(r'^cards: ([a-z0-9][a-z0-9-]*)\.carry\b', line)
            if m:
                carries.setdefault(m.group(1), []).append(line)
        rows = {r.get('slug'): r for r in kept.get('cards') or [] if isinstance(r, dict)}
        if not (bad or carries) or any(i >= len(patches) or not isinstance(patches[i], dict)
                                       or patches[i].get('target') not in groups for i in bad) \
                or any(not (rows.get(slug) or {}).get('with') for slug in carries):
            return None
        now = [{'target': patches[i]['target'], 'cards': [c['slug'] for c in groups[patches[i]['target']]['from']],
                'problems': [line for line in lines if line.startswith(f'patches[{i}]')]} for i in sorted(bad)]
        held += now
        held_cards = {c['slug'] for h in now for c in groups[h['target']]['from']}
        held_carries += [{'slug': slug, 'into': rows[slug]['with'][0], 'problems': problems}
                         for slug, problems in sorted(carries.items())]
        alone = 'its carry was held back (the merge check\'s last answer did not pass the program checks)'
        # A dispute names a patch-set card, not its existing target. Once that card's patch is held back, its dispute
        # must go too: the card is already waiting for the owner, and the reduced answer no longer has that patch set.
        kept = {**kept, 'patches': [p for i, p in enumerate(patches) if i not in bad],
                'disputes': [row for row in kept.get('disputes') or []
                             if not isinstance(row, dict) or row.get('slug') not in held_cards],
                'cards': [{'slug': r['slug'], 'overlap': 'distinct', 'alone': alone} if r.get('slug') in carries
                          else r for r in kept.get('cards') or []]}
    return None


def record(frozen: dict, answer: dict, entries: list, *, slot: str, run: str | None) -> None:
    """Put the answer's values in the decision record: each card's level against the source, each topic's, the links."""
    topic_of = {t['id']: topic_key(t['domain'], t['pillar'], t['name']) for t in frozen['new_topics']}
    number = int(slot.rsplit('.r', 1)[1]) if '.r' in slot else 0
    if number:  # run again after a dispute: this round replaces all of the one before
        decisions.supersede_round(entries, role=ROLE, slot=slot, earlier_slot=round_slot(number - 1), reason='dispute')
    for row in answer['cards']:
        data = {'overlap': row['overlap'], 'with': list(row.get('with') or []) if row['overlap'] != 'distinct' else [],
                'reason': row.get('reason')}
        if row.get('home'):
            data['home'] = row['home']
        if row.get('home_reason'):
            data['home_reason'] = row['home_reason']
        if row['overlap'] == 'extends':
            data['carry'] = row.get('carry') or {}
        if row.get('alone'):
            data['alone'] = row['alone']
        decisions.record(entries, 'overlap.source', row['slug'], data, role=ROLE, slot=slot, run=run)
        for link in row.get('links') or []:
            relation = {k: v for k, v in (('type', link['type']), ('target', link['target']),
                                          ('note', link.get('note'))) if v}
            decisions.step(entries, 'relations', row['slug'], 'add', role=ROLE, slot=slot, run=run,
                           data={'relation': relation})
    for row in answer['new_topics']:
        decisions.record(entries, 'topic.same', topic_of[row['id']],
                         {'overlap': row['overlap'], 'with': topic_of.get(row.get('with')), 'reason': row.get('reason')},
                         role=ROLE, slot=slot, run=run)
    for row in answer.get('patches') or []:
        decisions.record(entries, 'patch', row['target'],
                         {**{k: row.get(k) or [] for k in ('propositions', 'flashcards', 'replace')},
                          **{k: row[k] for k in ('already', 'differs', 'home', 'home_reason') if row.get(k)}},
                         role=ROLE, slot=slot, run=run)
    for row in answer.get('disputes') or []:
        decisions.record(entries, 'dispute', row['slug'], {'reason': row['reason']}, role=ROLE, slot=slot, run=run)
    for row in answer.get('held') or []:  # D-20: the last answer, kept patch by patch
        decisions.record(entries, 'patch.held', row['target'], {'cards': row['cards'], 'problems': row['problems']},
                         role=ROLE, slot=slot, run=run)
    for row in answer.get('held_carries') or []:  # and card by card for a carry into a card of the source
        decisions.record(entries, 'carry.held', row['slug'], {'into': row['into'], 'problems': row['problems']},
                         role=ROLE, slot=slot, run=run)


def apply(settled: list[dict], frozen: dict, entries: list,
          inverse: dict | None = None) -> tuple[list[dict], dict]:
    """``(settled, report)`` with the merge check's final values applied; nothing in ``settled`` is changed in place.

    The values come only from the decision record (``entries``); the
    relations and taxonomy places the merge changes are recorded there as
    program steps (``move``, ``redirect``, ``filter``, ``topic_merge_refile``), and
    the write step reads them back with :func:`secondbrain.decisions.fold`.

    - ``extends``: the card is not written. Its carried propositions and
      source quotes are added to the card in ``with``, ``replace`` swaps one of
      that card's propositions for this card's fuller one, and all review cards
      are appended wholesale (skipping only exact identical lines).
    - ``same``: the card is not written and nothing is carried.
    - Either way, relations to it point to the card it went to, and its own
      relations move there, except where that card already links the target
      (in either direction) or would link itself.
    - Cross-domain overlap follows Scheme 2 (:func:`secondbrain.bridges.settle`):
      ``same`` mounts a pointer in the non-home domain without a second card;
      ``extends`` merges into the single canonical card (in the chosen ``home``
      domain) and mounts a pointer in the other domain.
    - a topic ``same`` as another: its cards are filed under that topic (domain,
      pillar and topic), and it is not added to the taxonomy.
    """
    judged = {(c['chunk'], c['slug']) for c in frozen['cards']}
    now = {(o['chunk'], s) for o in settled for s in o['accepted']}
    patch_set = {(c['chunk'], c['slug']) for g in frozen.get('patch_set') or [] for c in g['from']}
    if judged != now or patch_set != {(o['chunk'], s) for o in settled for s in o.get('repeats') or {}}:
        raise ValueError('the merge check judged a different set of cards than the chunks now accept')
    levels = decisions.values(entries, 'overlap.source')
    lacking = sorted(s for _, s in judged if s not in levels)
    if lacking:
        raise ValueError(f'the decision record has no level against the source for {", ".join(lacking)}')
    rows = {c['slug']: levels[c['slug']]['data'] for c in frozen['cards']}  # in the frozen order: one result
    # Scheme 2: cross-domain ``same`` writes a pointer only; cross-domain ``extends`` merges into the canonical
    # card (in its chosen ``home`` domain) and mounts a pointer in the other domain. No narrow card is written.
    rows, split_off = bridges.settle_cross_domain(rows, _domain_of(frozen).get, _open_types(frozen), inverse)
    pointed = {k['slug']: k for k in split_off if k['how'] == 'point'}
    cross_merges = {k['slug']: k for k in split_off if k['how'] == 'merge_pointer'}
    retyped: list[dict] = []
    merged = {s: r['with'][0] for s, r in rows.items()
              if r['overlap'] != 'distinct' and s not in pointed}
    topic_rows = decisions.values(entries, 'topic.same')
    place_of = {topic_key(t['domain'], t['pillar'], t['name']): (t['domain'], t['pillar'], t['name'])
                for t in frozen['new_topics']}
    refile = {place_of[k]: place_of[e['data']['with']] for k, e in topic_rows.items()
              if k in place_of and e['data']['overlap'] == 'same'}
    original = {s: c for o in settled for s, c in o['accepted'].items()}
    repeats = {s: c for o in settled for s, c in (o.get('repeats') or {}).items()}  # they go into existing cards
    kept = {s: dict(c) for o in settled for s, c in o['accepted'].items()
            if s not in merged and s not in pointed}
    held_carries = {s: e['data'] for s, e in decisions.values(entries, 'carry.held').items()}
    for slug, row in held_carries.items():  # its carry did not pass the program checks: written as it is, for review
        if slug in kept:
            kept[slug].update(_with=row['into'], _reason='it extends a card of its source',
                              _not_merged=f'the merge check\'s carry of it into {row["into"]} did not pass the '
                                          f'program checks in its last answer: {"; ".join(row["problems"])}')
    for slug in kept:  # the cards of a topic merged into another are filed under that one
        key = tuple(decisions.fold(entries, 'classification', slug).get(k) for k in ('domain', 'pillar', 'topic'))
        if key in refile:
            target = dict(zip(('domain', 'pillar', 'topic'), refile[key]))
            decisions.step(entries, 'classification', slug, 'topic_merge_refile', role='program', slot=SLOT,
                           data={**target, 'from': list(key)})
    carried, skipped_by, replacements, swapped = {}, {}, {}, {}
    for slug, into in merged.items():  # what an extends card adds goes to the card it extends (no hard size cap!)
        carry = rows[slug].get('carry') or {}
        if into not in kept:  # a card of the patch set: what goes into its existing card is that card's patch
            carried[slug], replacements[slug] = (0, 0), 0
            continue
        keep = kept[into]
        props, flashcards = list(keep.get('propositions') or []), list(keep.get('flashcards') or [])
        try:  # merge propositions + wholesale append review cards (skip verbatim identical lines only)
            took = take(props, flashcards, carry, original[slug].get('flashcards') or [])
        except Lost as exc:
            raise ValueError(f'{slug} carries into {into} what {into} would not hold once merged: {exc}; '
                             'nothing was written') from exc
        props, flashcards, new_p, new_f = took['propositions'], took['flashcards'], took['new_p'], took['new_f']
        skipped, swapped[slug] = took['skipped'], took['swapped']
        keep['propositions'], keep['flashcards'] = props, flashcards
        own = (original[slug].get('source_quotes') or [None])[0]
        keep['source_quotes'] = list(dict.fromkeys(list(keep.get('source_quotes') or [])
                                                   + list(original[slug].get('source_quotes') or [])))
        if (new_p or new_f) and own and own != (keep['source_quotes'] or [None])[0]:
            keep['_carried'] = list(keep.get('_carried') or []) + [
                {'locator': own, 'propositions': new_p, 'flashcards': new_f}]
        carried[slug], skipped_by[slug] = (len(new_p), len(new_f)), skipped
        replacements[slug] = len(swapped[slug])
    moved = _merge_relations(entries, kept, merged, repeats)
    added = [{'from': e['object'], 'type': e['data']['relation']['type'], 'target': e['data']['relation']['target']}
             for e in entries if e['kind'] == 'step' and e['value'] == 'relations' and e['role'] == ROLE
             and e['n'] not in decisions.superseded(entries) and e['object'] in kept
             and any(r['target'] == e['data']['relation']['target'] and r['type'] == e['data']['relation']['type']
                     for r in decisions.fold(entries, 'relations', e['object']))]
    retitle = {original[s]['title']: (kept.get(into) or repeats[into])['title']
               for s, into in {**merged, **{s: p['into'] for s, p in pointed.items()}}.items()
               if (kept.get(into) or repeats.get(into)) is not None}
    rewritten = sum(_retitle_card(card, retitle) for card in kept.values()) if retitle else 0
    for slug in kept if retitle else ():
        for r in decisions.fold(entries, 'relations', slug):
            note, count = _retitle(r.get('note'), retitle, kept[slug].get('title'))
            if count:
                rewritten += count
                decisions.step(entries, 'relations', slug, 'renote', role='program', slot=SLOT,
                               data={'target': r['target'], 'type': r['type'], 'note': note})
    out = []
    for o in settled:
        accepted = {s: kept[s] for s in o['accepted'] if s in kept}
        topics = {k: v for k, v in o['topics'].items() if k not in refile}
        pointed_here = [{'slug': s, 'title': pointed[s].get('title') or o['accepted'][s].get('title'),
                         'with': [pointed[s]['into']], 'reason': pointed[s]['reason'], 'chunk': o['chunk'],
                         'by': 'merge_check', 'how': 'point', 'home': pointed[s].get('home')}
                        for s in o['accepted'] if s in pointed]
        cross_here = [{'slug': s, 'title': o['accepted'][s].get('title'),
                       'with': [cross_merges[s]['into']], 'reason': cross_merges[s]['reason'], 'chunk': o['chunk'],
                       'by': 'merge_check', 'how': 'point', 'home': cross_merges[s].get('home')}
                      for s in o['accepted'] if s in cross_merges]
        out.append({**o, 'accepted': accepted, 'topics': topics,
                    'duplicates': list(o.get('duplicates') or []) + pointed_here + cross_here})
    by_key = {(t['domain'], t['pillar'], t['name']): t for t in frozen['new_topics']}
    report = {
        'status': 'checked', 'cards': len(frozen['cards']),
        'merged': [{'slug': s, 'title': original[s]['title'], 'into': into, 'reason': rows[s]['reason'],
                    'carried': {'propositions': carried[s][0], 'flashcards': carried[s][1]},
                    **({'replaced': replacements[s], 'replacements': swapped[s]} if replacements[s] else {}),
                    **({'repeats_skipped': skipped_by[s]} if skipped_by.get(s) else {}),
                    **({'already': list((rows[s].get('carry') or {}).get('already') or [])}
                       if (rows[s].get('carry') or {}).get('already') else {})}
                   for s, into in merged.items()],
        'too_large': {},
        'replacements_not_made': [],
        'rewritten_links': rewritten,
        'added_links': added,
        'alone': [{'slug': s, 'reason': rows[s]['alone']} for s in kept if rows[s].get('alone')],
        'refiled_topics': [{'from': dict(zip(('domain', 'pillar', 'name'), k)),
                            'into': dict(zip(('domain', 'pillar', 'name'), v)),
                            'cards': sum(1 for c in original.values() if (c['domain'], c['pillar'], c['topic']) == k),
                            'reason': topic_rows[topic_key(*k)]['data'].get('reason')}
                           for k, v in refile.items() if k in by_key],
        'moved_relations': moved,
        'merged_into': dict(merged),
        'bridges': [],
        'pointers': [k for k in split_off if k['how'] in ('point', 'merge_pointer')],
        'retyped_relations': retyped,
        'patches': {t: e['data'] for t, e in decisions.values(entries, 'patch').items()},
        'disputes': {s: e['data']['reason'] for s, e in decisions.values(entries, 'dispute').items()},
        'held': {t: e['data'] for t, e in decisions.values(entries, 'patch.held').items()},
        'held_carries': held_carries}
    return out, report


class Lost(ValueError, Halt):
    """A card that took a carry would not hold a carried proposition (``missing``: each named)."""

    def __init__(self, missing: list[str]):
        self.missing = list(missing)
        super().__init__('; '.join(self.missing))


def take(propositions: list, flashcards: list, carry: dict, offered: list) -> dict:
    """Merge ``carry`` propositions into ``propositions`` and append ALL ``offered`` review cards wholesale
    (skipping only verbatim identical ``q::a`` lines). No size cap and no flashcard dedup/replacement checks.
    """
    props, new_p, new_f, skipped, swapped = list(propositions), [], [], 0, []
    for swap in carry.get('replace') or []:
        number = int(swap['proposition'][1:])
        swapped.append({'proposition': f'P{number}', 'before': props[number - 1], 'after': swap['by']})
        props[number - 1] = swap['by']
        new_p.append(number)
    cards = [dict(f) if isinstance(f, dict) else f for f in flashcards]
    for text in carry.get('propositions') or []:
        if any(repeat(text, x) for x in props):
            skipped += 1
            continue
        props.append(text)
        new_p.append(len(props))
    def _norm_qa(f: dict) -> tuple[str, str]:
        return ' '.join(str(f.get('q') or '').split()), ' '.join(str(f.get('a') or '').split())

    existing_lines = {
        f'{q}::{a}' for x in cards if isinstance(x, dict)
        for q, a in [_norm_qa(x)] if q and a
    }
    # Append every offered review card (and any explicitly carried ones) wholesale; skip only exact identical lines.
    # Deduplicate offered vs carry['flashcards'] first so the same incoming card is not counted skipped twice.
    seen_in_pool: set[str] = set()
    pool: list[tuple[str, str, str]] = []
    for f in list(offered or []) + [x for x in (carry.get('flashcards') or []) if isinstance(x, dict)]:
        if not isinstance(f, dict):
            continue
        q, a = _norm_qa(f)
        if not q or not a:
            continue
        line = f'{q}::{a}'
        if line in seen_in_pool:
            continue
        seen_in_pool.add(line)
        pool.append((q, a, line))
    for q, a, line in pool:
        if line in existing_lines:
            skipped += 1
            continue
        existing_lines.add(line)
        cards.append({'q': q, 'a': a})
        new_f.append(len(cards))
    missing = lost(props, cards, carry)
    if missing:
        raise Lost(missing)
    return {'propositions': props, 'flashcards': cards, 'new_p': new_p, 'new_f': new_f, 'skipped': skipped,
            'swapped': swapped}


def _spaced(text) -> str:
    return ' '.join(str(text).split())


def _merge_relations(entries: list, kept: dict, merged: dict, repeats: dict | None = None) -> list:
    """Record the program steps that send the relations of merged cards, and the relations to them, to the card they
    went to; returns the moved ones (``from``, ``type``, ``target``, ``was_on``)."""
    def step(slug, op, data):
        decisions.step(entries, 'relations', slug, op, role='program', slot=SLOT, data=data)
    kept = {**kept, **{s: c for s, c in (repeats or {}).items() if s in set(merged.values())}}
    rels = {s: decisions.fold(entries, 'relations', s) for s in list(kept) + list(merged)}
    for slug in kept:  # links to a merged card go to the card it went to
        own = {r['target'] for r in rels[slug]}
        for r in rels[slug]:
            target = merged.get(r['target'])
            if target is None:
                continue
            if target == slug or target in own:
                step(slug, 'filter', {'target': r['target'], 'type': r['type'], 'why': 'its target was merged'})
                continue
            own.add(target)
            step(slug, 'redirect', {'target': r['target'], 'to': target, 'why': 'its target was merged'})
    moved = []
    for slug, into in merged.items():  # a merged card's own links move to the card it went to
        now = decisions.fold(entries, 'relations', into)
        for r in rels[slug]:
            target = merged.get(r['target'], r['target'])
            if target == into or any(x['target'] == target for x in now):
                continue
            if target in kept and any(x['target'] == into for x in decisions.fold(entries, 'relations', target)):
                continue  # a moved link must not make a pair point both ways
            relation = {**r, 'target': target}
            step(into, 'move', {'relation': relation, 'was_on': slug})
            now.append(relation)
            moved.append({'from': into, 'type': r['type'], 'target': target, 'was_on': slug})
    return moved


def _retitle(text, mapping: dict, own: str):
    """``text`` with its ``[[links]]`` to a key of ``mapping`` pointing at the mapped title; returns (text, count)."""
    if not isinstance(text, str):
        return text, 0
    count = 0

    def sub(m):
        nonlocal count
        title = mapping.get(m.group(1).strip())
        if title is None:
            return m.group(0)
        count += 1
        if title == own:
            return m.group(3)[1:] if m.group(3) else title
        return f'[[{title}{m.group(2)}{m.group(3)}]]'
    return _WIKILINK.sub(sub, text), count


def _retitle_card(card: dict, mapping: dict) -> int:
    """Rewrite the links in every text field of ``card`` in place; returns how many were changed."""
    own, total = card.get('title'), 0

    def fix(text):
        nonlocal total
        new, n = _retitle(text, mapping, own)
        total += n
        return new
    for key in ('essence', 'intuition'):
        if key in card:
            card[key] = fix(card[key])
    for key in ('propositions', 'confusions'):
        if isinstance(card.get(key), list):
            card[key] = [fix(x) for x in card[key]]
    if isinstance(card.get('flashcards'), list):
        card['flashcards'] = [{**f, 'q': fix(f.get('q')), 'a': fix(f.get('a'))} if isinstance(f, dict) else f
                              for f in card['flashcards']]
    return total
