"""`sb guide`: the texts on the map pages and HOME that a model writes, and when they are out of date.

Four kinds of text, each kept with the fingerprint of what it was written from (its *basis*):

- per pillar, what it leaves to its sibling pillars (``not``, and ``not_to``: the siblings it names) and a summary
  of two or three sentences (``summary``) written together with the pillar's reading order (``order``: every card of
  the pillar once, first to read first), so the "first … then … finally …" of the summary and the cards under it come
  from one answer; the page lists each section's cards (and the cards in no section) in that order, moved only where
  a relation of :data:`secondbrain.ordering.AFTER_READING_ORDER` says a card builds on one listed after it
  (:func:`secondbrain.ordering.order_cards`; part and whole are the order's to place). A summary without an order, or with one that misses a card the pillar
  has now, is written again (:func:`order_covers`). The pillar's ``why`` stays the "covers" text, written by
  `sb regroup` or the owner;
- per card under a heading (a section, or a four-level pillar's topic), its level, 1 (first steps) to 5 (advanced)
  (:func:`levelled`): the order of a pillar whose summary has no reading order yet falls back on it;
- per map, a short paragraph on how the map is organised (``org``);
- per map, one line on HOME saying what the map covers and how it differs from the maps near it (``scope``).

They are kept in ``_data/secondbrain/guide/maps/<map title>.json`` and ``home.json``
(:attr:`VaultLayout.guide_dir`), not in the taxonomy: they are derived from the structure and the cards, can be
written again, and change at other times than the structure (`sb curate` replaces a taxonomy's pillars whole).

A text is out of date (:func:`scan`) when its basis no longer matches; a pillar that only gained or lost a few cards,
its sections named as before, stays current while the old and new member sets overlap by :data:`JACCARD` or more, so
an ingest of a few cards does not make the pillar's texts be written again. The pages read only current texts
(:func:`view`): an out-of-date or never written text leaves the page as it was without one.

One job per pillar (its sections, its cards' titles and essences, the relations between them, its siblings), then one
per map (the pillars' texts, the groups, the latest split), then one for HOME. The program checks each answer
(:func:`validate`); a reviewer of another model family judges each item; revised items go back to the writer while the
review policy's repair rounds last (:func:`secondbrain.runner.run_job`), and an item still revised after that is not
put on the pages, only recorded as ``unresolved`` (`sb status`). Each job's texts, the guide file and the pages they
change are written in one transaction (:func:`apply`).
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from . import config, jobs, labels
from . import layout as layouts
from .pipelines import chunking
from .schemas import AnswerError
from .store import Change, digest, read_bytes

KIND = 'guide'
METHOD = 'guide/1'
SCHEMA_ID = 'sb.guide/1'
#: A pillar whose sections keep their names stays current while its old and new members overlap this much (Jaccard).
#: A signal line (a recommended default, not a measured one): too loose and the texts stop matching the pillar, too tight and every ingest rewrites them;
#: tuned by how many items `sb status` lists as stale after real ingests.
JACCARD = 0.8
#: Characters of a text, per language: (min, max). ``not`` is a short phrase on the pillar's line of the map page:
#: an agent reads every line of that page, and at 60 characters with every sibling named in full a map page of 21
#: pillars cost four times the tokens of the hand-made page it replaced (about 25 characters, one or two siblings).
LIMITS = {
    'zh': {'not': (4, 25), 'summary': (20, 150), 'org': (40, 220), 'scope': (8, 45)},
    'en': {'not': (10, 80), 'summary': (60, 500), 'org': (120, 700), 'scope': (20, 140)},
}
#: Sibling pillars a pillar's ``not_to`` names at most: the one or two a reader would most likely take it for (the
#: packet orders the siblings by the relations between their cards and this pillar's). More only when more siblings
#: of the same split name this pillar (they are named back).
NOT_TO_MAX = 2
LEVELS = (1, 2, 3, 4, 5)
#: Characters of a card's essence shown to the writer (its first sentence, clipped).
ESSENCE_CHARS = {'zh': 70, 'en': 200}
#: Pillars of a map shown per map in the HOME job: the largest by cards, with their counts, so the line covers the
#: map's largest parts and not only one of them.
HOME_PILLARS = 5
#: The version of what a HOME line is written to say (part of :func:`scope_basis`): lines written to an earlier
#: version are written again.
HOME_VERSION = 2
PILLAR_ITEMS = ('scope', 'summary', 'levels')

SCHEMA = {
    'type': 'object', 'additionalProperties': False,
    'properties': {
        'not': {'type': 'string'},
        'not_to': {'type': 'array', 'items': {'type': 'string'}},
        'summary': {'type': 'string'},
        'order': {'type': 'array', 'items': {'type': 'string'}},
        'levels': {'type': 'array', 'items': {
            'type': 'object', 'required': ['id', 'level'], 'additionalProperties': False,
            'properties': {'id': {'type': 'string'}, 'level': {'type': 'integer'}}}},
        'org': {'type': 'string'},
        'scopes': {'type': 'array', 'items': {
            'type': 'object', 'required': ['map', 'scope'], 'additionalProperties': False,
            'properties': {'map': {'type': 'string'}, 'scope': {'type': 'string'}}}},
    }}
REVIEW_SCHEMA = {
    'type': 'object', 'required': ['items'], 'additionalProperties': False,
    'properties': {'items': {'type': 'array', 'items': {
        'type': 'object', 'required': ['id', 'decision', 'reason'], 'additionalProperties': False,
        'properties': {'id': {'type': 'string'}, 'decision': {'enum': ['accept', 'revise']},
                       'reason': {'type': 'string'}}}}}}


# --------------------------------------------------------------------------
# Fingerprints
# --------------------------------------------------------------------------
def _h(*parts) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]




def first_sentence(text: str, n: int = 70) -> str:
    """The first sentence of ``text``, at most ``n`` characters (clipped with an ellipsis)."""
    text = ' '.join((text or '').split())
    head = chunking.SENTENCE_END.split(text, maxsplit=1)[0].strip() if text else ''
    return head if len(head) <= n else head[:n - 1] + '…'


def _language(snapshot) -> str:
    cat = (snapshot.catalog or {}).get('language') if isinstance(snapshot.catalog, dict) else None
    return cat if cat in LIMITS else labels.language()


def _essence(card, language: str) -> str:
    from .cards import essence_of
    return first_sentence(essence_of(card.body or ''), ESSENCE_CHARS[language])


def pillar_basis(shape: dict, pillar: dict) -> tuple[str, str, list]:
    """``(loose, full, members)`` of a pillar's texts: ``loose`` is its name, why, section names and the names and
    whys of its siblings (what ``not`` points at); ``full`` adds which cards stand where."""
    siblings = sorted((q['name'], q['why']) for q in shape['pillars'] if q['name'] != pillar['name'])
    loose = _h('pillar', pillar['name'], pillar['why'], [s['name'] for s in pillar['sections']], siblings)
    members = sorted(pillar['members'])
    full = _h(loose, [(s['name'], sorted(s['cards'])) for s in pillar['sections']], members)
    return loose, full, members


def levelled(pillar: dict) -> list[str]:
    """The members of a pillar of :func:`shapes` whose level orders them on its page: those under one of its headings
    (``sections``, a four-level pillar's topics), in member order. The cards in no section (all the cards of a
    three-level pillar with no sections) are not asked a level: the page orders them by their relations, then by a
    level still current from when they stood under a heading (none: 3), then by how many of them build on each, then
    in the map's order. :func:`map_view` keeps such a level, as it keeps every current one."""
    placed = {c for s in pillar['sections'] for c in s['cards']}
    return [cid for cid in pillar['members'] if cid in placed]


def level_basis(card, language: str) -> str:
    return _h('level', card.id, card.title, _essence(card, language))


def org_basis(shape: dict) -> str:
    """A map's organisation paragraph: its pillars (name, why, group, cards to the ten) and groups."""
    rows = [(p['name'], p['why'], p.get('group'), (len(p['members']) + 5) // 10 * 10) for p in shape['pillars']]
    return _h('org', shape['map'], rows, [(g['name'], g['why']) for g in shape['groups']])


def scope_basis(shape: dict) -> str:
    """A map's line on HOME: what the line is to say (:data:`HOME_VERSION`), the map's title, its domains' questions
    and its pillar names."""
    return _h('scope', HOME_VERSION, shape['map'], shape['questions'], [p['name'] for p in shape['pillars']])


def largest_pillars(shape: dict, n: int = HOME_PILLARS) -> list[dict]:
    """``[{name, cards}]``: the ``n`` pillars of a map with the most cards, largest first (ties in page order)."""
    rows = [{'name': p['name'], 'cards': len(p['members'])} for p in shape['pillars']]
    return sorted(rows, key=lambda r: -r['cards'])[:n]


def not_to_cap(must_name=(), split_siblings=()) -> int:
    """How many siblings a pillar's ``not_to`` may name: :data:`NOT_TO_MAX`, or more when more siblings must be named
    back."""
    return max(NOT_TO_MAX, len(must_name), len(split_siblings))


def jaccard(a, b) -> float:
    a, b = set(a), set(b)
    return 1.0 if not a and not b else len(a & b) / len(a | b)


# --------------------------------------------------------------------------
# What is current
# --------------------------------------------------------------------------
def shapes(snapshot, pointers=None, *, maps=None) -> list[dict]:
    """The structure the texts are written from, one dict per map (:func:`secondbrain.moc.map_shapes`)."""
    from .moc import map_shapes
    return map_shapes(snapshot, pointers=pointers, maps=maps)


def _map_doc(snapshot, title: str) -> dict:
    return ((snapshot.guides or {}).get('maps') or {}).get(title) or {}


def _home_doc(snapshot) -> dict:
    return (snapshot.guides or {}).get('home') or {}


def _unresolved(doc: dict) -> dict:
    return {u['id']: u for u in doc.get('unresolved') or [] if isinstance(u, dict) and isinstance(u.get('id'), str)}


def _pillar_current(entry: dict, loose: str, full: str, members: list) -> bool:
    if not isinstance(entry, dict) or not entry.get('basis'):
        return False
    if entry['basis'] == full:
        return True
    return entry.get('basis_loose') == loose and jaccard(entry.get('members') or [], members) >= JACCARD


def _scope_fits(entry: dict, language: str) -> bool:
    """True when a stored scope is within today's limits: ``not`` within :data:`LIMITS` and ``not_to`` within
    :func:`not_to_cap`. One written to wider limits is out of date (`sb guide` writes it again; until then its page
    line has no scope)."""
    lo, hi = LIMITS[language]['not']
    to = [n for n in entry.get('not_to') or [] if isinstance(n, str)]
    split = entry.get('split') if isinstance(entry.get('split'), dict) else {}
    return lo <= len(entry['not'].strip()) <= hi and len(to) <= not_to_cap(split_siblings=split.get('siblings') or ())


def order_covers(entry: dict, members) -> bool:
    """True when a pillar entry's reading ``order`` (written with its summary) is a list of card ids, none twice, that
    lists every one of ``members`` (cards gone from the pillar since may stay in it: the page skips them): a summary
    describes that order, so one without it, with a card twice, or missing a card the pillar has now, is written
    again. The same rule as the check of a writer's answer (:func:`_order_problems`), but for what is stored."""
    order = entry.get('order')
    if not isinstance(order, list) or not all(isinstance(c, str) for c in order) or len(set(order)) != len(order):
        return False
    return set(members) <= set(order)


def _texts(entry: dict, language: str, members=()) -> dict:
    out = {}
    if isinstance(entry.get('not'), str) and entry['not'].strip() and _scope_fits(entry, language):
        out['scope'] = {'not': entry['not'], 'not_to': [n for n in entry.get('not_to') or [] if isinstance(n, str)]}
    if isinstance(entry.get('summary'), str) and entry['summary'].strip() and order_covers(entry, members):
        out['summary'] = entry['summary']
    return out


def map_view(doc: dict, shape: dict, cards: dict, language: str) -> dict:
    """The current texts of one map: ``{pillars: {name: {not, not_to, summary}}, orders: {name: [card id, ...]},
    levels: {card id: n}, org, org_stale}``. ``orders`` is each pillar's reading order, written with its summary
    (its current members only). Out-of-date, unwritten and unresolved items are left out; ``org_stale`` is True when
    an ``org`` was written but no longer matches the map. Pure."""
    doc = doc if isinstance(doc, dict) else {}
    pillars, levels, orders = {}, {}, {}
    names = {p['name'] for p in shape['pillars']}
    entries = doc.get('pillars') or {}
    for p in shape['pillars']:
        entry = entries.get(p['name'])
        loose, full, members = pillar_basis(shape, p)
        if _pillar_current(entry, loose, full, members):
            texts, shown = _texts(entry, language, members), {}
            if 'scope' in texts:
                shown['not'] = texts['scope']['not']
                shown['not_to'] = [n for n in texts['scope']['not_to'] if n in names and n != p['name']]
            if 'summary' in texts:
                shown['summary'] = texts['summary']
                keep_ids = set(members)
                orders[p['name']] = list(dict.fromkeys(c for c in entry['order'] if c in keep_ids))
            if shown:
                pillars[p['name']] = shown
    stored = doc.get('levels') or {}
    for p in shape['pillars']:
        for cid in p['members']:
            row, card = stored.get(cid), cards.get(cid)
            if (card is not None and isinstance(row, dict) and row.get('level') in LEVELS
                    and row.get('basis') == level_basis(card, language)):
                levels[cid] = row['level']
    org, org_stale = None, False
    row = doc.get('org')
    if isinstance(row, dict) and isinstance(row.get('text'), str) and row['text'].strip():
        if row.get('basis') == org_basis(shape):
            org = row['text']
        else:
            org_stale = True
    return {'pillars': pillars, 'orders': orders, 'levels': levels, 'org': org, 'org_stale': org_stale}


def home_view(doc: dict, shapes_: list[dict]) -> dict:
    """``{map title: scope}``: the current HOME lines. Pure."""
    rows = (doc or {}).get('maps') or {}
    out = {}
    for shape in shapes_:
        row = rows.get(shape['map'])
        if isinstance(row, dict) and isinstance(row.get('scope'), str) and row['scope'].strip() \
                and row.get('basis') == scope_basis(shape):
            out[shape['map']] = row['scope']
    return out


def splits_of(doc: dict) -> dict:
    """``{pillar: split}``: the split each pillar of a map came from, as the guide file keeps it."""
    out = {}
    for name, entry in ((doc or {}).get('pillars') or {}).items():
        if isinstance(entry, dict) and isinstance(entry.get('split'), dict):
            out[name] = entry['split']
    return out


def _one_way(doc: dict, shape: dict, name: str, current: dict) -> list[str]:
    """The split siblings of ``name`` whose current ``not_to`` names it while its own does not name them."""
    split = splits_of(doc).get(name) or {}
    mine = set(((current.get(name) or {}).get('not_to')) or [])
    out = []
    for sib in split.get('siblings') or []:
        if sib != name and sib in current and name in (current[sib].get('not_to') or []) and sib not in mine:
            out.append(sib)
    return out


def scan(snapshot, pointers=None, *, maps=None, force: bool = False) -> list[dict]:
    """What `sb guide` would write: one row per job, ``{target, map, pillar?, write, reasons, ...}``, pillars first,
    then each map's paragraph, then HOME (``maps`` limits it to those maps). ``reasons`` per item: ``missing`` (never
    written), ``basis`` (written from what has changed since), ``limits`` (a scope written to wider limits than
    :data:`LIMITS` and :data:`NOT_TO_MAX`), ``one_way`` (a split sibling names this pillar and this
    pillar does not name it back), ``order`` (a summary written without a reading order, or before a card the pillar
    has now was there: :func:`order_covers`). Items recorded as ``unresolved`` for the current basis are listed in ``unresolved``
    and not written again unless ``force``. Pure."""
    language = _language(snapshot)
    all_shapes = shapes(snapshot, pointers)
    wanted = [s for s in all_shapes if maps is None or s['map'] in maps]
    rows, unresolved_rows = [], []
    for shape in wanted:
        doc = _map_doc(snapshot, shape['map'])
        unresolved = _unresolved(doc)
        view = map_view(doc, shape, snapshot.cards, language)
        current = view['pillars']
        stored_levels = doc.get('levels') or {}
        for p in shape['pillars']:
            if not p['members']:
                continue  # an empty pillar has nothing to guide to (`sb regroup --retire` removes it)
            loose, full, members = pillar_basis(shape, p)
            entry = (doc.get('pillars') or {}).get(p['name'])
            fresh = _pillar_current(entry, loose, full, members)
            texts = _texts(entry, language, members) if fresh else {}
            write, reasons = [], {}
            for item in ('scope', 'summary'):
                key = f'pillar:{p["name"]}:{item}'
                held = unresolved.get(key)
                if force:
                    write.append(item)
                    reasons[item] = 'force'
                elif item not in texts:
                    if held and held.get('basis') == full:
                        unresolved_rows.append({'map': shape['map'], 'pillar': p['name'], 'item': item,
                                                'reason': held.get('reason')})
                        continue
                    write.append(item)
                    reasons[item] = ('missing' if not entry else
                                     'limits' if fresh and item == 'scope' and str(entry.get('not') or '').strip()
                                     else 'order' if fresh and item == 'summary' and str(entry.get('summary') or '').strip()
                                     else 'basis')
            if 'scope' not in write and 'scope' in texts and _one_way(doc, shape, p['name'], current):
                write.append('scope')
                reasons['scope'] = 'one_way'
            level_ids = []
            held = unresolved.get(f'pillar:{p["name"]}:levels') or {}
            held_ids = set(held.get('cards') or [])
            for cid in levelled(p):
                card = snapshot.cards.get(cid)
                if card is None:
                    continue
                row = stored_levels.get(cid)
                current_level = (isinstance(row, dict) and row.get('level') in LEVELS
                                 and row.get('basis') == level_basis(card, language))
                if force or not current_level:
                    if not force and cid in held_ids and held.get('basis') == full:
                        continue
                    level_ids.append(cid)
            if held_ids and not force and held.get('basis') == full:
                unresolved_rows.append({'map': shape['map'], 'pillar': p['name'], 'item': 'levels',
                                        'cards': len(held_ids), 'reason': held.get('reason')})
            if level_ids:
                write.append('levels')
                reasons['levels'] = 'force' if force else 'missing'
            if write:
                rows.append({'target': 'pillar', 'map': shape['map'], 'pillar': p['name'],
                             'write': [i for i in PILLAR_ITEMS if i in write], 'reasons': reasons,
                             'level_ids': level_ids})
    for shape in wanted:
        doc = _map_doc(snapshot, shape['map'])
        if not shape['pillars']:
            continue
        row = doc.get('org') if isinstance(doc.get('org'), dict) else None
        held = _unresolved(doc).get('org')
        basis = org_basis(shape)
        if force or not row or row.get('basis') != basis:
            if not force and held and held.get('basis') == basis:
                unresolved_rows.append({'map': shape['map'], 'item': 'org', 'reason': held.get('reason')})
            else:
                rows.append({'target': 'map', 'map': shape['map'], 'write': ['org'],
                             'reasons': {'org': 'force' if force else ('missing' if not row else 'basis')}})
    home = _home_doc(snapshot)
    held_home = _unresolved(home)
    current = home_view(home, all_shapes)
    write, reasons = [], {}
    for shape in wanted:
        if shape['map'] in current and not force:
            continue
        held = held_home.get(f'home:{shape["map"]}')
        if not force and held and held.get('basis') == scope_basis(shape):
            unresolved_rows.append({'map': shape['map'], 'item': 'scope_home', 'reason': held.get('reason')})
            continue
        write.append(shape['map'])
        stored = ((home.get('maps') or {}).get(shape['map']))
        reasons[shape['map']] = 'force' if force else ('basis' if stored else 'missing')
    if write:
        rows.append({'target': 'home', 'write': write, 'reasons': reasons})
    for row in rows:
        row.setdefault('unresolved', [])
    return rows + ([{'target': 'unresolved', 'items': unresolved_rows}] if unresolved_rows else [])


def report(snapshot, pointers=None) -> dict:
    """What `sb status` shows: ``{stale, items, unresolved}``, counted by item (a pillar's levels count once)."""
    rows = scan(snapshot, pointers)
    items, unresolved = [], []
    for row in rows:
        if row['target'] == 'unresolved':
            unresolved = row['items']
            continue
        for item in row['write']:
            entry = {'map': row.get('map'), 'item': item, 'reason': row['reasons'].get(item)}
            if row['target'] == 'pillar':
                entry['pillar'] = row['pillar']
                if item == 'levels':
                    entry['cards'] = len(row['level_ids'])
            if row['target'] == 'home':
                entry = {'map': item, 'item': 'scope_home', 'reason': row['reasons'].get(item)}
            items.append(entry)
    return {'stale': len(items), 'items': items, 'unresolved': len(unresolved),
            **({'unresolved_items': unresolved} if unresolved else {})}


def view(snapshot, pointers=None) -> dict:
    """Every current text, for the pages: ``{maps: {title: map_view}, home: {title: scope}}``."""
    language = _language(snapshot)
    all_shapes = shapes(snapshot, pointers)
    return {'maps': {s['map']: map_view(_map_doc(snapshot, s['map']), s, snapshot.cards, language) for s in all_shapes},
            'home': home_view(_home_doc(snapshot), all_shapes)}


# --------------------------------------------------------------------------
# The jobs
# --------------------------------------------------------------------------
def latest_splits(root: Path, title: str) -> dict:
    """``{pillar: {together, apart, siblings, job, at}}``: the latest split of `sb regroup` that made each pillar of
    map ``title``, from ``placement_log.jsonl`` (``structure.after[]``)."""
    from .placement import load_log
    out = {}
    for entry in load_log(root):
        for row in entry.get('structure') or []:
            if not isinstance(row, dict) or row.get('change') != 'split' or row.get('moc') != title:
                continue
            after = [a for a in row.get('after') or [] if isinstance(a, dict) and isinstance(a.get('name'), str)]
            names = [a['name'] for a in after]
            for a in after:
                out[a['name']] = {'together': a.get('together') or '', 'apart': a.get('apart') or '',
                                  'siblings': [n for n in names if n != a['name']],
                                  'job': entry.get('job_id'), 'at': entry.get('at')}
    return out


def _shape_of(snapshot, title: str, pointers=None) -> dict:
    found = shapes(snapshot, pointers, maps={title})
    if not found:
        raise ValueError(f'no map titled {title!r}')
    return found[0]


def _relations(ids: set, cards: dict) -> list:
    from .ordering import BEFORE
    out = []
    for cid in sorted(ids):
        card = cards.get(cid)
        for rel in (card.fm.get('relations') or []) if card is not None else []:
            if isinstance(rel, dict) and rel.get('type') in BEFORE and rel.get('target') in ids:
                out.append([cid, rel['type'], rel['target']])
    return out


def _links_between(a: set, b: set, cards: dict) -> int:
    """Relations of any type between the cards of ``a`` and of ``b``, either way."""
    n = 0
    for here, there in ((a, b), (b, a)):
        for cid in here:
            card = cards.get(cid)
            for rel in (card.fm.get('relations') or []) if card is not None else []:
                if isinstance(rel, dict) and rel.get('target') in there:
                    n += 1
    return n


def packet_of(root: Path, snapshot, row: dict, pointers=None) -> tuple[dict, dict]:
    """The frozen input of one job of :func:`scan`, and what the program keeps beside it (the basis the texts are
    stored with; never shown to a model): ``(packet, keep)``."""
    language = _language(snapshot)
    head = {'kind': KIND, 'method_version': METHOD, 'language': language, 'target': row['target'],
            'limits': {k: list(v) for k, v in LIMITS[language].items()}, 'write': list(row['write']),
            'snapshot_fingerprint': snapshot.fingerprint,
            **({'force': True} if any(r == 'force' for r in row.get('reasons', {}).values()) else {})}
    if row['target'] == 'pillar':
        shape = _shape_of(snapshot, row['map'], pointers)
        p = next((q for q in shape['pillars'] if q['name'] == row['pillar']), None)
        if p is None:
            raise ValueError(f'no pillar {row["pillar"]!r} on map {row["map"]!r}')
        doc = _map_doc(snapshot, shape['map'])
        current = map_view(doc, shape, snapshot.cards, language)['pillars']
        splits = {**splits_of(doc), **latest_splits(root, shape['map'])}
        split = splits.get(p['name'])
        must = sorted(s for s in (split or {}).get('siblings') or []
                      if s in current and p['name'] in (current[s].get('not_to') or []))
        cards = [{'id': cid, 'title': snapshot.cards[cid].title, 'essence': _essence(snapshot.cards[cid], language)}
                 for cid in p['members'] if cid in snapshot.cards]
        placed = {c for s in p['sections'] for c in s['cards']}
        loose, full, members = pillar_basis(shape, p)
        packet = {**head, 'map': shape['map'], 'domains': shape['domains'], 'questions': shape['questions'],
                  'pillar': {'name': p['name'], 'why': p['why'],
                             'sections': [{'name': s['name'], 'why': s['why'], 'cards': s['cards']}
                                          for s in p['sections']],
                             **({'in_no_section': [c['id'] for c in cards if c['id'] not in placed]}
                                if p['sections'] else {})},
                  'cards': cards, 'relations': _relations(set(p['members']), snapshot.cards),
                  # the siblings a reader would most likely take this pillar for first: most relations between
                  # their cards and this pillar's (ties in page order)
                  'siblings': sorted(({'name': q['name'], 'why': q['why'],
                                       'links': _links_between(set(p['members']), set(q['members']), snapshot.cards),
                                       **({'not': current[q['name']]['not'], 'not_to': current[q['name']]['not_to']}
                                          if 'not' in current.get(q['name'], {}) else {})}
                                      for q in shape['pillars'] if q['name'] != p['name'] and q['members']),
                                     key=lambda r: -r['links']),
                  **({'split': {k: split[k] for k in ('together', 'apart', 'siblings')}} if split else {}),
                  'must_name': must, 'not_to_max': not_to_cap(must),
                  'level_ids': list(row.get('level_ids') or []),
                  **({'order_ids': [c['id'] for c in cards]} if 'summary' in row['write'] else {})}
        keep = {'basis': full, 'basis_loose': loose, 'members': members,
                'levels': {cid: level_basis(snapshot.cards[cid], language)
                           for cid in packet['level_ids'] if cid in snapshot.cards},
                **({'split': split} if split else {})}
        return packet, keep
    if row['target'] == 'map':
        shape = _shape_of(snapshot, row['map'], pointers)
        doc = _map_doc(snapshot, shape['map'])
        current = map_view(doc, shape, snapshot.cards, language)['pillars']
        splits = {**splits_of(doc), **latest_splits(root, shape['map'])}
        packet = {**head, 'map': shape['map'], 'domains': shape['domains'], 'questions': shape['questions'],
                  'groups': shape['groups'],
                  'pillars': [{'name': p['name'], 'why': p['why'], 'group': p.get('group'),
                               'cards': len(p['members']),
                               **({k: current[p['name']][k] for k in ('not', 'not_to') if k in current[p['name']]}
                                  if p['name'] in current else {})}
                              for p in shape['pillars']],
                  'splits': [{'pillar': n, 'together': s.get('together', ''), 'apart': s.get('apart', '')}
                             for n, s in sorted(splits.items()) if any(n == p['name'] for p in shape['pillars'])]}
        return packet, {'basis': org_basis(shape)}
    if row['target'] == 'home':
        all_shapes = shapes(snapshot, pointers)
        current = home_view(_home_doc(snapshot), all_shapes)
        packet = {**head, 'maps': [{'map': s['map'], 'questions': s['questions'],
                                    'largest_pillars': largest_pillars(s),
                                    'pillars': len(s['pillars']),
                                    'cards': len({c for p in s['pillars'] for c in p['members']}),
                                    **({'scope': current[s['map']]} if s['map'] in current else {})}
                                   for s in all_shapes]}
        return packet, {'basis': {s['map']: scope_basis(s) for s in all_shapes if s['map'] in row['write']}}
    raise ValueError(f'unknown guide target: {row["target"]!r}')


def job_id_of(packet: dict) -> str:
    return 'guide-' + digest(jobs.encoded(packet))[:16]


def prepare(root: Path, row: dict, *, snapshot=None, pointers=None) -> dict:
    """Freeze one job of :func:`scan`; the same input gives the same job."""
    from .vault import read_snapshot
    snapshot = snapshot if snapshot is not None else read_snapshot(root)
    packet, keep = packet_of(root, snapshot, row, pointers)
    return jobs.create(root, job_id_of(packet), KIND, packet, guide_keep=keep)


def items_of(packet: dict) -> list[str]:
    """The ids a review judges: a pillar's written items, ``org``, or HOME's map titles."""
    if packet['target'] == 'pillar':
        return [i for i in PILLAR_ITEMS if i in packet['write']]
    return list(packet['write'])


_LINK = re.compile(r'\[\[|\]\]')


def _text_problems(packet: dict, where: str, text, key: str, problems: list) -> None:
    lo, hi = packet['limits'][key]
    if not isinstance(text, str) or not lo <= len(text.strip()) <= hi:
        problems.append(f'{where}: must be {lo}-{hi} characters')
        return
    if _LINK.search(text):
        problems.append(f'{where}: no [[links]]; the program adds the links')
    ids = [c['id'] for c in packet.get('cards') or []]
    named = [cid for cid in ids if len(cid) >= 4 and cid in text]
    if named:
        problems.append(f'{where}: names card ids {named[:3]}; write what the cards say, not their ids')


def _order_problems(packet: dict, order, problems: list) -> None:
    """A pillar's reading ``order``: every card of ``order_ids`` exactly once."""
    want = list(packet.get('order_ids') or [])
    if not isinstance(order, list) or not all(isinstance(c, str) for c in order):
        problems.append('order: a list of the card ids of order_ids, in reading order')
        return
    wrong = [c for c in order if c not in want]
    if wrong:
        problems.append(f'order: {wrong[:5]} are not cards of this pillar (order_ids)')
    twice = sorted({c for c in order if order.count(c) > 1})
    if twice:
        problems.append(f'order: {twice[:5]} listed twice')
    left = [c for c in want if c not in order]
    if left:
        problems.append(f'order: not placed {left[:5]}{" …" if len(left) > 5 else ""} ({len(left)} cards)')


def validate(packet: dict, candidate: dict) -> dict:
    """The program's check of a writer's answer (see the module text); raises :class:`AnswerError` with every
    problem found."""
    if not isinstance(candidate, dict):
        raise AnswerError('the answer must be one JSON object')
    write = set(packet['write'])
    problems = []
    target = packet['target']
    allowed = {'pillar': {'scope': ('not', 'not_to'), 'summary': ('summary', 'order'), 'levels': ('levels',)},
               'map': {'org': ('org',)}, 'home': {}}[target]
    fields = {f for item in write for f in allowed.get(item, ())} if target != 'home' else {'scopes'}
    extra = sorted(set(candidate) - fields)
    if extra:
        problems.append(f'write only {sorted(fields)}; not {extra}')
    missing = sorted(fields - set(candidate))
    if missing:
        problems.append(f'missing {missing}')
    if target == 'pillar':
        name = packet['pillar']['name']
        siblings = [s['name'] for s in packet['siblings']]
        if 'scope' in write and 'not' in candidate:
            _text_problems(packet, 'not', candidate.get('not'), 'not', problems)
            to = candidate.get('not_to')
            if not isinstance(to, list) or not all(isinstance(x, str) for x in to):
                problems.append('not_to: a list of sibling pillar names')
            else:
                if len(set(to)) != len(to):
                    problems.append('not_to: a name is listed twice')
                wrong = [x for x in to if x not in siblings]
                if wrong:
                    problems.append(f'not_to: {wrong} are not pillars of this map (siblings: {siblings})'
                                    if name not in wrong else 'not_to: a pillar does not point at itself')
                if siblings and not to:
                    problems.append('not_to: name the sibling pillars that take what this pillar leaves out')
                cap = packet.get('not_to_max', NOT_TO_MAX)
                if len(to) > cap:
                    problems.append(f'not_to: at most {cap} siblings, the ones a reader would most likely take this '
                                    f'pillar for (siblings lists them by links first); it names {len(to)}')
                lacking = [x for x in packet.get('must_name') or [] if x not in to]
                if lacking:
                    problems.append(f'not_to: {lacking} came from the same split and name this pillar in their '
                                    'not_to; name them back')
        if 'summary' in write and 'summary' in candidate:
            _text_problems(packet, 'summary', candidate.get('summary'), 'summary', problems)
        if 'summary' in write and 'order' in candidate:
            _order_problems(packet, candidate.get('order'), problems)
        if 'levels' in write and 'levels' in candidate:
            rows = candidate.get('levels')
            want = list(packet.get('level_ids') or [])
            if not isinstance(rows, list):
                problems.append('levels: a list of {"id", "level"}')
            else:
                seen = []
                for i, r in enumerate(rows):
                    cid = r.get('id') if isinstance(r, dict) else None
                    level = r.get('level') if isinstance(r, dict) else None
                    if cid not in want:
                        problems.append(f'levels[{i}]: {cid!r} is not a card to level (level_ids)')
                    elif cid in seen:
                        problems.append(f'levels: {cid} is levelled twice')
                    seen.append(cid)
                    if not isinstance(level, int) or isinstance(level, bool) or level not in LEVELS:
                        problems.append(f'levels[{i}]: level must be a whole number 1-5')
                left = [c for c in want if c not in seen]
                if left:
                    problems.append(f'levels: not levelled {left[:5]}{" …" if len(left) > 5 else ""} '
                                    f'({len(left)} cards)')
    elif target == 'map':
        if 'org' in candidate:
            _text_problems(packet, 'org', candidate.get('org'), 'org', problems)
    else:
        rows = candidate.get('scopes')
        if not isinstance(rows, list):
            problems.append('scopes: a list of {"map", "scope"}')
        else:
            seen = []
            for i, r in enumerate(rows):
                title = r.get('map') if isinstance(r, dict) else None
                if title not in write:
                    problems.append(f'scopes[{i}]: {title!r} is not a map to write (write)')
                elif title in seen:
                    problems.append(f'scopes: {title} written twice')
                else:
                    _text_problems(packet, f'scopes[{i}] ({title})', r.get('scope'), 'scope', problems)
                seen.append(title)
            left = [t for t in packet['write'] if t not in seen]
            if left:
                problems.append(f'scopes: one line per map; missing {left}')
    if problems:
        raise AnswerError('The guide texts were refused:\n- ' + '\n- '.join(problems))
    return candidate


def check_review(packet: dict, candidate: dict, review: dict) -> dict:
    items = review.get('items') if isinstance(review, dict) else None
    ids = [x.get('id') for x in items or [] if isinstance(x, dict)]
    want = items_of(packet)
    if sorted(ids) != sorted(want):
        raise AnswerError(f'the review must judge every written item exactly once: {want}')
    for x in items:
        if x.get('decision') not in {'accept', 'revise'} or not str(x.get('reason', '')).strip():
            raise AnswerError(f'{x.get("id")}: decision accept|revise with a reason')
    return review


def _new_doc(title: str | None) -> dict:
    return {'schema': SCHEMA_ID, **({'map': title} if title else {})}


def _encode(doc: dict) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def updated_doc(doc: dict, packet: dict, candidate: dict, revised: dict, keep: dict, *, job_id: str,
                at: str) -> dict:
    """``doc`` with this job's accepted texts written and its revised items recorded as ``unresolved``."""
    doc = copy.deepcopy(doc) if doc else _new_doc(packet.get('map'))
    doc['schema'] = SCHEMA_ID
    unresolved = [u for u in doc.get('unresolved') or [] if isinstance(u, dict)]
    target = packet['target']

    def settle(key, reason, **extra):
        nonlocal unresolved
        unresolved = [u for u in unresolved if u.get('id') != key]
        if reason is not None:
            unresolved.append({'id': key, 'reason': reason, 'at': at, 'job': job_id, **extra})

    if target == 'pillar':
        name = packet['pillar']['name']
        pillars = doc.setdefault('pillars', {})
        entry = dict(pillars.get(name) or {})
        if entry.get('basis') != keep['basis']:
            # the texts written for another basis no longer stand beside this job's: only what this job writes,
            # and the texts of the pillar this job did not rewrite when they still match (few cards changed)
            if not (entry.get('basis_loose') == keep['basis_loose']
                    and jaccard(entry.get('members') or [], keep['members']) >= JACCARD):
                for k in ('not', 'not_to', 'summary', 'order'):
                    entry.pop(k, None)
        entry.update(basis=keep['basis'], basis_loose=keep['basis_loose'], members=keep['members'], job=job_id)
        if keep.get('split'):
            entry['split'] = keep['split']
        for item in ('scope', 'summary'):
            if item not in packet['write']:
                continue
            key = f'pillar:{name}:{item}'
            fields = ('not', 'not_to') if item == 'scope' else ('summary', 'order')
            if item in revised:
                for f in fields:
                    entry.pop(f, None)
                settle(key, revised[item], basis=keep['basis'])
            else:
                for f in fields:
                    entry[f] = candidate[f].strip() if isinstance(candidate[f], str) else list(candidate[f])
                settle(key, None)
        pillars[name] = entry
        if 'levels' in packet['write']:
            levels = doc.setdefault('levels', {})
            key = f'pillar:{name}:levels'
            if 'levels' in revised:
                for cid in packet['level_ids']:
                    levels.pop(cid, None)
                settle(key, revised['levels'], basis=keep['basis'], cards=list(packet['level_ids']))
            else:
                for r in candidate['levels']:
                    levels[r['id']] = {'level': r['level'], 'basis': keep['levels'].get(r['id'])}
                settle(key, None)
    elif target == 'map':
        if 'org' in revised:
            doc.pop('org', None)
            settle('org', revised['org'], basis=keep['basis'])
        else:
            doc['org'] = {'text': candidate['org'].strip(), 'basis': keep['basis'], 'job': job_id}
            settle('org', None)
    else:
        maps = doc.setdefault('maps', {})
        by_title = {r['map']: r['scope'].strip() for r in candidate['scopes']}
        for title in packet['write']:
            key = f'home:{title}'
            if title in revised:
                maps.pop(title, None)
                settle(key, revised[title], basis=keep['basis'].get(title))
            else:
                maps[title] = {'scope': by_title[title], 'basis': keep['basis'].get(title), 'job': job_id}
                settle(key, None)
    if unresolved:
        doc['unresolved'] = unresolved
    else:
        doc.pop('unresolved', None)
    return doc


def _prune_levels(doc: dict, shape: dict) -> None:
    """Drop the levels of cards that are no longer on the map, and the entries of pillars it no longer has."""
    members = {c for p in shape['pillars'] for c in p['members']}
    if isinstance(doc.get('levels'), dict):
        doc['levels'] = {cid: row for cid, row in doc['levels'].items() if cid in members}
    names = {p['name'] for p in shape['pillars']}
    if isinstance(doc.get('pillars'), dict):
        doc['pillars'] = {n: e for n, e in doc['pillars'].items() if n in names}


def apply(root: Path, job_id: str) -> dict:
    """Write a reviewed guide job: the guide file, and the pages it changes (the map's pages; HOME for the HOME
    job; the organisation page with the maps), in one transaction. Items the last review still revised are not
    written; they are recorded as ``unresolved``."""
    from .classification import snapshot_checks, writable_snapshot
    from .moc import build_mocs
    from .vault import read_snapshot
    root = Path(root)
    state = jobs.load(root, job_id)
    if state.get('kind') != KIND:
        raise ValueError(f'{job_id} is not a guide job')
    if state.get('status') in {'applied', 'published', 'partial'}:
        return state
    resumed = jobs.resume_transaction(root, job_id)
    if resumed is not None:
        return resumed
    packet = jobs.read_input(root, job_id)
    candidate = validate(packet, jobs.artifact(root, state, 'candidate'))
    review = jobs.require_independent_review(root, state)
    check_review(packet, candidate, review)
    revised = {x['id']: x['reason'] for x in review['items'] if x['decision'] == 'revise'}
    keep = state.get('guide_keep') or {}
    snapshot = read_snapshot(root)
    writable_snapshot(snapshot)
    lay = layouts.of(root)
    at = jobs.now()
    guides = copy.deepcopy(snapshot.guides or {})
    if packet['target'] == 'home':
        path = lay.guide_home
        doc = updated_doc(guides.get('home') or {}, packet, candidate, revised, keep, job_id=job_id, at=at)
        known = {s['map'] for s in shapes(snapshot)}
        doc['maps'] = {t: r for t, r in (doc.get('maps') or {}).items() if t in known}
        guides['home'] = doc
    else:
        title = packet['map']
        path = lay.guide_path(title)
        doc = updated_doc(guides.get('maps', {}).get(title) or {}, packet, candidate, revised, keep,
                          job_id=job_id, at=at)
        shape = next((s for s in shapes(snapshot, maps={title})), None)
        if shape is not None:
            _prune_levels(doc, shape)
        guides.setdefault('maps', {})[title] = doc
    raw = _encode(doc)
    before = read_bytes(root, path)
    changes = [] if before == raw else [Change(path, None if before is None else digest(before), raw)]
    projected = replace(snapshot, guides=guides)
    if packet['target'] == 'home':
        from .projections import current_day, entry_projection
        written = {c.relative_path for c in changes}
        pages = entry_projection(projected, current_day(), final_paths=written).files
    else:
        domains = set(packet['domains'])
        pages = build_mocs(projected, affected_domains=domains).files
    for rel, data in sorted(pages.items()):
        old = read_bytes(root, rel)
        if old != data:
            changes.append(Change(rel, None if old is None else digest(old), data))
    written_items = [i for i in items_of(packet) if i not in revised]
    result = {'status': 'applied', 'guide': {'target': packet['target'], 'map': packet.get('map'),
                                             'pillar': (packet.get('pillar') or {}).get('name'),
                                             'written': written_items, 'unresolved': sorted(revised)},
              'unresolved': sorted(revised)}
    if not changes:
        return jobs.update(root, job_id, **result, applied_paths=[])
    return jobs.finish_transaction(root, job_id, result, changes, checks=snapshot_checks(snapshot, changes))


def move_old_files(root: Path, snapshot) -> dict | None:
    """Move the guide files an earlier version wrote right under the guide folder to where they belong now
    (:meth:`VaultLayout.old_guide_target`), in one transaction: ``{moved: [new paths], left: [old paths], job_id:
    the transaction's id}`` (``job_id`` only when something moved), None when there are none. A file whose new place
    is taken already is left where it is, still reported by `sb status` (the file there was written later and is the
    one read; the old one is the owner's to delete); one gone since the folder was listed is passed over.

    ``snapshot`` is the vault as read just before (:func:`secondbrain.vault.read_snapshot`); nothing moves unless a
    write through it is allowed (:func:`secondbrain.classification.writable_snapshot`, which raises). A caller makes
    every check that can refuse its own write before this, and reads the vault again when something moved."""
    import uuid
    from .classification import writable_snapshot
    from .store import apply_changes
    from .vault import old_guide_files
    root = Path(root)
    changes, moved, left = [], [], []
    for old, new in old_guide_files(root, layouts.of(root)):
        raw = read_bytes(root, old)
        if raw is None:
            continue
        if read_bytes(root, new) is not None:
            left.append(old)
            continue
        changes += [Change(new, None, raw), Change(old, digest(raw), None)]
        moved.append(new)
    if not moved and not left:
        return None
    if not changes:
        return {'moved': moved, 'left': left}
    writable_snapshot(snapshot)
    job_id = f'guide-move-{uuid.uuid4().hex[:12]}'
    apply_changes(root, job_id, changes)
    return {'moved': moved, 'left': left, 'job_id': job_id}


# --------------------------------------------------------------------------
# A whole run
# --------------------------------------------------------------------------
def _maps_of(snapshot, domain: str | None) -> set | None:
    if domain is None:
        return None
    meta = ((snapshot.catalog or {}).get('domains') or {}).get(domain)
    if not isinstance(meta, dict) or not meta.get('moc'):
        raise ValueError(f'unknown domain: {domain}')
    return {meta['moc']}


def targets(snapshot, *, domain: str | None = None, pillar: str | None = None, home: bool = False,
            force: bool = False, pointers=None) -> list[dict]:
    """The jobs of :func:`scan` a `sb guide` with these options runs: ``--pillar`` that pillar's job; ``--home``
    the HOME job; ``--domain`` its map's pillars, paragraph and HOME line; nothing, all."""
    maps = _maps_of(snapshot, domain)
    rows = [r for r in scan(snapshot, pointers, maps=maps, force=force) if r['target'] != 'unresolved']
    if pillar is not None:
        rows = [r for r in rows if r['target'] == 'pillar' and r['pillar'] == pillar]
    elif home:
        rows = [r for r in rows if r['target'] == 'home']
    return rows


def _summary(state: dict) -> dict:
    g = state.get('guide') or {}
    return {'job_id': state.get('job_id'), 'status': state.get('status'),
            **{k: g.get(k) for k in ('target', 'map', 'pillar', 'written', 'unresolved') if g.get(k) is not None},
            **({'escalation_reason': state['escalation_reason']} if state.get('escalation_required') else {})}


def run(root: Path, *, producer=None, reviewer=None, domain: str | None = None, pillar: str | None = None,
        home: bool = False, force: bool = False, apply_changes: bool = False) -> dict:
    """`sb guide`: without ``apply_changes`` list the jobs it would run (no model call); with it, run each job
    (writer, reviewer, apply) in order: the pillars, then each map's paragraph, then HOME, each prepared from the
    vault as the jobs before it left it (guide files where an earlier version kept them are moved first,
    :func:`move_old_files`, once the options are checked). A pillar a split sibling names back after its own job is
    run once more. A host executor hands the first job off and the run stops there (continue with ``sb guide
    --job``)."""
    from .runner import run_job
    from .vault import read_snapshot
    root = Path(root)
    snapshot = read_snapshot(root)
    first = targets(snapshot, domain=domain, pillar=pillar, home=home, force=force)
    if not apply_changes:
        return {'status': 'planned', 'jobs': len(first),
                'targets': [{k: v for k, v in r.items() if k != 'level_ids'} | {'levels': len(r.get('level_ids', []))}
                            for r in first]}
    if producer is None or reviewer is None:
        raise ValueError('sb guide --apply needs a writer and a reviewer ([guide.writer] and [guide.reviewer], or '
                         'the [explain], [export] or [executor] pairs)')
    moved = move_old_files(root, snapshot)  # each job below reads the vault again
    done, runs = {}, []
    phases = ('pillar', 'map', 'home')
    for phase in phases:
        passes = 2 if phase == 'pillar' else 1
        for n in range(passes):
            snapshot = read_snapshot(root)
            rows = [r for r in targets(snapshot, domain=domain, pillar=pillar, home=home, force=force and n == 0)
                    if r['target'] == phase]
            if n > 0:  # the second pass: only a pillar a sibling now names back, and only once
                rows = [r for r in rows if r['reasons'].get('scope') == 'one_way' and done.get(_key(r), 0) < 2]
            for row in rows:
                snapshot = read_snapshot(root)
                state = prepare(root, row, snapshot=snapshot)
                out = run_job(root, state['job_id'], producer=producer, reviewer=reviewer, apply=True)
                done[_key(row)] = done.get(_key(row), 0) + 1
                runs.append(_summary(out))
                if out.get('status') == 'awaiting_submission':
                    return {'status': 'awaiting_submission', 'job_id': state['job_id'], 'handoff': out.get('handoff'),
                            'runs': runs, **({'guide_moved': moved} if moved else {})}
            if not rows:
                break
    after = report(read_snapshot(root))
    return {'status': 'applied', 'runs': runs, 'stale': after['stale'], 'unresolved': after['unresolved'],
            **({'guide_moved': moved} if moved else {})}


def _key(row: dict) -> tuple:
    return (row['target'], row.get('map'), row.get('pillar'))


def follow_regroup(root: Path, result: dict, *, producer=None, reviewer=None) -> dict:
    """After `sb regroup` changed a map (or HOME): write the guide texts that change made out of date, in the same
    command. Without a writer and a reviewer, only say what is now out of date and the command that writes it."""
    from .vault import read_snapshot
    snapshot = read_snapshot(root)
    domain = result.get('domain')
    if domain and domain not in ((snapshot.catalog or {}).get('domains') or {}):
        domain = None  # the domain the page stood in is gone (a new domain took its cards): look at every map
    rows = [r for r in scan(snapshot, maps=_maps_of(snapshot, domain)) if r['target'] != 'unresolved']
    if not rows:
        return {'status': 'current'}
    if producer is None or reviewer is None:
        return {'status': 'stale', 'jobs': len(rows),
                'hint': 'sb guide --apply' + (f' --domain {domain}' if domain else '')}
    return run(root, producer=producer, reviewer=reviewer, domain=domain, apply_changes=True)


def settings_pair(settings=None):
    """The (writer, reviewer) endpoints of `sb guide`: [guide.*], else [explain.*], else [export.*] (each falling back
    to [executor.*] when neither of its pair is set)."""
    settings = settings or config.current()
    for pair in (settings.guide, settings.explain, settings.export):
        if pair.writer or pair.reviewer:
            return replace(settings, producer=pair.writer or settings.producer,
                           reviewer=pair.reviewer or settings.reviewer)
    return settings
