"""The owner's hints for `sb regroup` splits: which subjects stand together, which stand alone.

When the program cannot tell two cuts of a pillar apart by the relations between its cards, the owner's sense of what
belongs together decides. The owner writes it down once, in a file of the vault
(``_data/secondbrain/regroup_hints.md``, :attr:`secondbrain.layout.VaultLayout.regroup_hints`), one hint per list
item::

    - together: Topic A, Topic B
    - alone: Topic C

(the words and marks of every language in :data:`secondbrain.labels.SPLIT_HINT_WORDS`, ``SPLIT_HINT_COLONS`` and
``SPLIT_HINT_SEPARATORS`` are read in any vault). Every other line is a note
and is not read; a list item that starts with neither word is listed as unread. A term names what the cards are about:
the sections whose name holds it, or, where no section name does, the cards whose title holds it (spaces and case
aside).

- ``together: A, B``: when a split cuts a page that holds A and B, their cards stay in one new pillar.
- ``alone: C`` (or ``alone: C, D``): when a split cuts a page that holds C, the cards of C (and D) stay in one new
  pillar and that pillar holds no other card of the page but the cards in no section.

The hints bind only a cut into pillars (``split_pillars``, ``new_domain``); a ``section`` or ``keep`` answer cuts no
pillar. A hint whose terms are not on the page says nothing about it. They go into the regroup packet
(``owner_hints``, with what each term found on the page), the writer and the reviewer are told to follow them, and
:func:`check` refuses a cut that breaks one, naming the hint. Without the file the packet and the checks are as they
were. :func:`report` lists, for `sb status` and `sb regroup --scan`, the terms found nowhere in the vault and, for
each term, the pillar pages where it names something and whether by section name or by card title: a short term that
no section of a page holds can name a few cards of that page by their title, and an ``alone`` hint then asks a split of
that page for a pillar of those cards alone, which the writer may not be able to give.
"""
from __future__ import annotations

import re
from pathlib import Path

from . import labels

#: The words a hint starts with, per kind (either language is read in any vault).
#: ``alone`` and not ``apart``: in a regroup answer ``apart`` is a new pillar's reason (how it differs from its siblings).
KINDS = labels.SPLIT_HINT_WORDS
_ITEM = re.compile(r'^\s*[-*]\s+(.*\S)\s*$')
_COLON = re.escape(labels.SPLIT_HINT_COLONS)
_HEAD = re.compile(rf'^\s*([^{_COLON}]+?)\s*[{_COLON}]\s*(.*)$')
_SEP = re.compile(r'\s*[' + re.escape(labels.SPLIT_HINT_SEPARATORS) + r']\s*')


def _norm(text: str) -> str:
    return ''.join((text or '').split()).lower()


def path_of(snapshot) -> Path | None:
    root = getattr(snapshot, 'root', None)
    if root is None:
        return None
    from . import layout as layouts
    lay = getattr(snapshot, 'layout', None) or layouts.of(root)
    return Path(root) / lay.regroup_hints


def parse(text: str) -> tuple[list[dict], list[int]]:
    """``(hints, unread)``: ``hints`` as ``[{line, kind, terms}]`` in file order; ``unread`` the line numbers of list
    items that are no hint (no known first word, or no term after it)."""
    hints, unread = [], []
    words = {w: kind for kind, ws in KINDS.items() for w in ws}
    for n, line in enumerate(text.splitlines(), 1):
        item = _ITEM.match(line)
        if not item:
            continue
        head = _HEAD.match(item.group(1))
        kind = words.get(head.group(1).strip().lower()) if head else None
        terms = [t for t in _SEP.split(head.group(2).strip()) if t] if head else []
        if kind is None or not terms or (kind == 'together' and len(terms) < 2):
            unread.append(n)
            continue
        hints.append({'line': n, 'kind': kind, 'terms': terms})
    return hints, unread


def load(snapshot) -> dict | None:
    """``{path, hints, unread}`` of the vault's hints file, or None when there is none."""
    path = path_of(snapshot)
    if path is None or not path.is_file():
        return None
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeDecodeError):
        return {'path': str(path.relative_to(snapshot.root)), 'hints': [], 'unread': [], 'unreadable': True}
    hints, unread = parse(text)
    return {'path': str(path.relative_to(snapshot.root)), 'hints': hints, 'unread': unread}


def resolve(term: str, members: list[dict]) -> dict:
    """What ``term`` names among a pillar page's ``members`` (``{id, title, section?}``): ``{sections: [names],
    cards: [ids]}`` by section name, else ``{cards: [ids]}`` by card title; ``{}`` when nothing on the page."""
    key = _norm(term)
    if not key:
        return {}
    sections = sorted({m['section'] for m in members if m.get('section') and key in _norm(m['section'])})
    if sections:
        return {'sections': sections, 'cards': [m['id'] for m in members if m.get('section') in sections]}
    cards = [m['id'] for m in members if key in _norm(m.get('title') or '')]
    return {'cards': cards} if cards else {}


def for_page(snapshot, members: list[dict]) -> list[dict] | None:
    """The hints that speak about one pillar page, for its regroup packet: ``[{line, kind, terms, on_page: {term:
    {sections?, cards}}}]`` (a ``together`` hint with two or more of its terms on the page, an ``alone`` hint with one
    or more); None when the vault has no hints file (the packet is then as it was)."""
    loaded = load(snapshot)
    if loaded is None:
        return None
    out = []
    for hint in loaded['hints']:
        found = {t: r for t in hint['terms'] if (r := resolve(t, members))}
        if len(found) >= (2 if hint['kind'] == 'together' else 1):
            out.append({**hint, 'on_page': found})
    return out


def _where(ids, targets) -> list[str]:
    ids = set(ids)
    return [name for name, members in targets if ids & set(members)]


def check(hints: list[dict], targets: list[tuple[str, list]], members: list[dict], unsectioned: str) -> list[str]:
    """The problems of a cut (``targets``: ``[(new pillar, member ids)]``, the part that stays included) against the
    page's ``hints`` (:func:`for_page`); one line per hint broken, naming it."""
    problems = []
    loose = {m['id'] for m in members if m.get('section') == unsectioned}
    for hint in hints or ():
        said = f'{hint["kind"]}: {", ".join(hint["terms"])}'
        found = hint.get('on_page') or {}
        ids = [cid for r in found.values() for cid in r.get('cards') or ()]
        where = _where(ids, targets)
        if hint['kind'] == 'together':
            if len(where) > 1:
                parts = '; '.join(f'{t} in {_where(r["cards"], targets)}' for t, r in found.items())
                problems.append(f'the owner\'s hint "{said}" (line {hint["line"]} of the hints file) is broken: '
                                f'{parts}; keep them in one pillar')
            continue
        if len(where) > 1:
            problems.append(f'the owner\'s hint "{said}" (line {hint["line"]} of the hints file) is broken: its cards '
                            f'are in {where}; keep them in one pillar of their own')
            continue
        allowed = set(ids) | loose
        if where:
            others = [cid for name, members_ in targets if name == where[0] for cid in members_ if cid not in allowed]
            if others:
                problems.append(f'the owner\'s hint "{said}" (line {hint["line"]} of the hints file) is broken: '
                                f'{where[0]!r} also holds {len(others)} other cards of the page ({others[:5]}); give '
                                f'{", ".join(found)} a pillar of their own')
    return problems


def placements(snapshot, hints: list[dict]) -> list[dict]:
    """Where each term of ``hints`` names something, as each pillar page's regroup packet would have it
    (:func:`resolve` on :func:`secondbrain.regroup.hint_members`): ``[{line, term, pages: [{domain, pillar, by,
    sections?, cards}]}]``, ``by`` ``section`` (``sections`` the names) or ``title``, ``cards`` how many."""
    from .regroup import hint_members
    pages = hint_members(snapshot) if hints else []
    out = []
    for hint in hints:
        for term in hint['terms']:
            where = []
            for domain, pillar, members in pages:
                found = resolve(term, members)
                if found:
                    where.append({'domain': domain, 'pillar': pillar,
                                  'by': 'section' if 'sections' in found else 'title',
                                  **({'sections': found['sections']} if 'sections' in found else {}),
                                  'cards': len(found['cards'])})
            out.append({'line': hint['line'], 'term': term, 'pages': where})
    return out


def report(snapshot) -> dict | None:
    """What `sb status` and `sb regroup --scan` show of the hints file: ``{path, hints, not_found: [{line, term}],
    unread: [line], terms}`` (a term is not found when no section of any map and no card title holds it; ``terms``
    is :func:`placements`, where each term names what, page by page); None without a file."""
    loaded = load(snapshot)
    if loaded is None:
        return None
    from .moc import map_shapes
    sections = [_norm(s['name']) for shape in map_shapes(snapshot) for p in shape['pillars']
                for s in p['sections'] if s.get('name')]
    titles = [_norm(c.title) for c in snapshot.cards.values()]
    missing = []
    for hint in loaded['hints']:
        for term in hint['terms']:
            key = _norm(term)
            if not any(key in s for s in sections) and not any(key in t for t in titles):
                missing.append({'line': hint['line'], 'term': term})
    return {'path': loaded['path'], 'hints': len(loaded['hints']), 'not_found': missing,
            'unread': loaded['unread'], 'terms': placements(snapshot, loaded['hints']),
            **({'unreadable': True} if loaded.get('unreadable') else {})}


def by_title(reported: dict | None) -> bool:
    """True when a term of the :func:`report` names cards by their title on some page (no section name there holds
    it)."""
    return any(p['by'] == 'title' for t in (reported or {}).get('terms') or () for p in t['pages'])
