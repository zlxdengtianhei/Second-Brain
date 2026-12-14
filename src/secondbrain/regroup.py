"""Closed-loop regrouping of map pages (`sb regroup`): a page past its lines is regrouped from the cheapest remedy up.

The lines are on the page (:mod:`secondbrain.pagelines`), so the scan looks at pages, not at pillar sizes:
1. Scan, or name, a page past a line: a pillar page (its cards) or a map's root page (its pillars);
2. Send its members and the page's reading in **one batch** to a model, which answers one decision:
   - ``section``: group the page under headings (a pillar's sections, a map's pillar groups); only the taxonomy
     changes, no card file;
   - ``split_pillars``: sibling pillars, when sections cannot hold the page (more than
     :func:`secondbrain.pagelines.grouped_capacity` items); sections follow their cards, and each new pillar must be
     a page sections can hold (past a line, the next scan sections it: the cheaper step finishes the job);
   - ``new_domain``: carve members out into a new domain (same condition);
   - ``keep``: with a reason and ``revisit_when``.
3. Validate mechanically (no catch-all names, every member placed once, a sectioned page within its lines, new
   pillars within what sections can hold, and no skipped step: a split or new domain where sections could hold the
   page is refused);
4. For a split or a new domain, the **name smell check**: another model family gets only the new names and their
   one-line why and files a sample of member cards under them (closed card sort); below
   ``[regroup] smell_pass`` the names are not clear enough to click on, so the groups become sections of the page
   instead (or keep, when sections cannot hold it), with the reason recorded;
5. After optional independent review, execute in **one atomic transaction** via :func:`secondbrain.placement.apply`
   (I1-I7, pointers kept in step, ``placement_log.jsonl`` records the structure change).
``retire`` (empty sections, pillar groups and pillars) needs no model: :func:`retire`.
"""
from __future__ import annotations

import contextvars
import copy
import json
import random
import re
from collections import Counter
from pathlib import Path

from . import config, gates, jobs, labels, membership, pagelines, placement, topics
from . import pointers as pointer_store
from .cards import essence_of
from .repillar import NAME_MAX, _ordered
from .schemas import AnswerError
from .store import digest
from .vault import read_snapshot

KIND = 'regroup'
METHOD = 'regroup/3'
DECISIONS = ('section', 'split_pillars', 'new_domain', 'keep')
#: Decisions open on a map's root page (its items are pillars, so splitting cards is not one of them).
MAP_DECISIONS = ('section', 'keep')
#: Decisions that add a level a reader must choose at: they pass the name smell check first.
SMELL_DECISIONS = ('split_pillars', 'new_domain')
#: Catch-all names that are rejected as pillar, section and group names (context-growth anti-catch-all rule).
FORBIDDEN_NAMES = labels.FORBIDDEN_PILLAR_NAMES
#: Valid new-domain slug pattern (matches :func:`secondbrain.domcreate._safe_domain` without importing ``domcreate``).
_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,39}$')
#: Characters of each member's essence shown in the batch packet.
ESSENCE = 120
#: Members past which the packet lists each member by id, title and section only (no essence, no relations): a page
#: this long is answered by whole sections (``from_sections``) and its packet must fit a flash model's context. The
#: packet says so (``members_brief``).
BRIEF_FROM = 300

_TARGET = {
    'type': 'object',
    'required': ['name', 'why'],
    'additionalProperties': False,
    'properties': {
        'name': {'type': 'string'},
        'why': {'type': 'string'},
        'card_ids': {'type': 'array', 'items': {'type': 'string'}},
        'from_sections': {'type': 'array', 'items': {'type': 'string'}},
    },
}

SCHEMA = {
    'type': 'object',
    'required': ['decision', 'argument'],
    'additionalProperties': False,
    'properties': {
        'decision': {'enum': list(DECISIONS)},
        'argument': {'type': 'string'},
        'revisit_when': {'type': 'string'},
        'program_fixes': {'type': 'array', 'items': {'type': 'string'}},
        'sections': {'type': 'array', 'items': _TARGET},
        'groups': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['name', 'why', 'pillars'],
                'additionalProperties': False,
                'properties': {
                    'name': {'type': 'string'},
                    'why': {'type': 'string'},
                    'pillars': {'type': 'array', 'items': {'type': 'string'}},
                },
            },
        },
        'pillars': {'type': 'array', 'items': _TARGET},
        'new_domain': {
            'type': 'object',
            'required': ['slug', 'moc', 'question', 'pillars'],
            'additionalProperties': False,
            'properties': {
                'slug': {'type': 'string'},
                'moc': {'type': 'string'},
                'question': {'type': 'string'},
                'track': {'type': 'string'},
                'pillars': {'type': 'array', 'items': _TARGET},
                'keep_in_source': {'type': 'array', 'items': {'type': 'string'}},
            },
        },
    },
}

REVIEW_SCHEMA = {
    'type': 'object',
    'required': ['items'],
    'additionalProperties': False,
    'properties': {
        'items': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['id', 'decision', 'reason'],
                'additionalProperties': False,
                'properties': {
                    'id': {'type': 'string'},
                    'decision': {'enum': ['accept', 'revise']},
                    'reason': {'type': 'string'},
                },
            },
        }
    },
}

SMELL_SCHEMA = {
    'type': 'object',
    'required': ['items'],
    'additionalProperties': False,
    'properties': {
        'items': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['id', 'name'],
                'additionalProperties': False,
                'properties': {'id': {'type': 'string'}, 'name': {'type': 'string'}},
            },
        }
    },
}

ITEM = 'regroup'


def _clip(text: str, n: int) -> str:
    text = ' '.join((text or '').split())
    return text if len(text) <= n else text[:n - 1] + '…'


#: The name the packet gives the members of a sectioned pillar page that are in no section (D-11), so a split by
#: whole sections takes them with ``from_sections`` like any section. Only the packet carries it: it is never written
#: as a section (it moves nowhere as one: a new pillar shows those cards in no section) and no answer may use it as a
#: name.
UNSECTIONED = labels.UNSECTIONED_IN_PACKET


def _language(snapshot) -> str:
    cat_lang = (snapshot.catalog or {}).get('language') if isinstance(snapshot.catalog, dict) else None
    return cat_lang if cat_lang in ('zh', 'en') else config.current().card_language


def _is_forbidden_name(name: str) -> bool:
    low = name.strip().lower()
    if low in FORBIDDEN_NAMES:
        return True
    return any(word in name for word in labels.FORBIDDEN_PILLAR_SUBSTRINGS)


# ---------------------------------------------------------------------------
# Scanning & batch evidence packet
# ---------------------------------------------------------------------------
def scan(snapshot, pointer_rows=None, *, domain: str | None = None) -> list[dict]:
    """Every pillar page and map root page past a line (:func:`secondbrain.pagelines.over`), worst first; each row
    names the ``domain`` to regroup it with."""
    from .moc import page_plan
    rows = pagelines.over(page_plan(snapshot, pointers=pointer_rows, domains=None if domain is None else [domain]))
    out = []
    for r in rows:
        dom = domain if domain in r['domains'] else r['domains'][0]
        out.append({**r, 'domain': dom})
    return out


def _page(snapshot, pointer_rows, domain: str, pillar: str | None):
    from .moc import page_plan
    for page in pagelines.whole(page_plan(snapshot, pointers=pointer_rows, domains=[domain])):
        if domain in page.domains and ((pillar is None and page.kind == 'map')
                                       or (pillar is not None and page.kind == 'pillar' and page.pillar == pillar)):
            return page
    raise ValueError(f'no map page for domain {domain!r}' if pillar is None
                     else f'no page for pillar {pillar!r} of domain {domain!r}')


def _reading(page) -> dict:
    """What the model is told about the page: its size, the lines it is past, and whether sections could hold it."""
    return {'kind': page.kind, 'path': page.path, 'items': page.items, 'headings': page.headings,
            'largest_group': page.largest_group, 'over_line': pagelines.over_line(page),
            'sections_can_fit': page.items <= pagelines.grouped_capacity(),
            'lines': {'ungrouped_items': pagelines.ungrouped_limit(page.kind), 'headings': pagelines.HEADINGS,
                      'group_items': pagelines.GROUP_ITEMS, 'grouped_capacity': pagelines.grouped_capacity()}}


def evidence(snapshot, domain: str, pillar: str | None, pointer_rows=None) -> dict:
    """The single-batch evidence packet for one page: a pillar page (its members, sections and Louvain hints) or,
    with ``pillar=None``, the map's root page (its pillars and groups)."""
    domains = (snapshot.catalog or {}).get('domains') or {}
    if domain not in domains:
        raise ValueError(f'unknown domain: {domain}')
    meta = domains[domain] if isinstance(domains[domain], dict) else {}
    moc_title = meta.get('moc')
    tax = snapshot.taxonomies.get(moc_title) or {}
    pillars = [p for p in tax.get('pillars') or [] if isinstance(p, dict) and isinstance(p.get('name'), str)]
    page = _page(snapshot, pointer_rows, domain, pillar)
    all_dom_mems = membership.members(snapshot, pointer_rows, domain=domain)
    counts = Counter(m.pillar for m in all_dom_mems if m.pillar)
    head = {
        'page': _reading(page),
        'domain': {'id': domain, 'title': moc_title or domain, 'question': meta.get('question', ''),
                   'members': sum(counts.values()),
                   'pillars': [{'name': p['name'], 'why': p.get('why', ''), 'members': counts.get(p['name'], 0),
                                **({'group': p['group']} if p.get('group') else {})} for p in pillars]},
        'other_domains': sorted(d for d in domains if d != domain),
    }
    if pillar is None:
        groups = [{'name': g.name, 'why': g.why, 'pillars': list(g.items)} for g in page.groups if g.kind == 'group']
        return {**head, 'groups': groups}

    pillar_mems = [m for m in all_dom_mems if m.pillar == pillar]
    if not pillar_mems:
        raise ValueError(f'no members under pillar {pillar!r} of domain {domain!r}')
    member_ids = {m.card_id for m in pillar_mems if m.card_id in snapshot.cards}
    via_map = {m.card_id: m.via for m in pillar_mems}
    section_of = {cid: g.name for g in page.groups if g.kind in ('section', 'topic') for cid in g.items}
    unsectioned = UNSECTIONED[_language(snapshot)]
    if section_of:  # a sectioned page: its members in no section are one more section of the packet
        section_of.update({m.card_id: unsectioned for m in pillar_mems
                           if m.card_id in snapshot.cards and m.card_id not in section_of})
    try:
        groups, scattered = topics.partition(snapshot, member_ids)
    except ImportError:
        groups, scattered = [sorted(member_ids)], []
    page_order = [cid for g in page.groups for cid in g.items]
    rank = {cid: i for i, cid in enumerate(page_order)}
    brief = len(pillar_mems) > BRIEF_FROM
    members_payload = []
    for m in sorted(pillar_mems, key=lambda m: (rank.get(m.card_id, 10 ** 6), m.card_id)):
        card = snapshot.cards.get(m.card_id)
        if card is None:
            continue
        rels = [{'type': r['type'], 'target': r['target']}
                for r in (card.fm.get('relations') or ())
                if isinstance(r, dict) and isinstance(r.get('type'), str) and isinstance(r.get('target'), str)
                and r['target'] in member_ids]
        if brief:
            members_payload.append({'id': card.id, 'title': card.title, 'via': m.via,
                                    **({'home_domain': m.home_domain} if m.via == 'pointer' else {}),
                                    **({'section': section_of[card.id]} if card.id in section_of else {})})
            continue
        members_payload.append({
            'id': card.id, 'title': card.title, 'essence': _clip(essence_of(card.body) or '', ESSENCE),
            'via': m.via, 'home_domain': m.home_domain,
            **({'section': section_of[card.id]} if card.id in section_of else {}),
            'relations': rels,
        })
    why = next((p.get('why', '') for p in pillars if p['name'] == pillar), '')
    sections = [{'name': g.name, 'why': g.why, 'kind': g.kind, 'size': len(g.items)}
                for g in page.groups if g.kind in ('section', 'topic')]
    loose = sum(1 for m in members_payload if m.get('section') == unsectioned)
    if loose:
        sections.append({'name': unsectioned, 'kind': 'unsectioned', 'size': loose,
                         'why': 'the members in no section (pointers included): a split places them too, e.g. '
                                'whole with from_sections; not a name for a section or a pillar'})
    return {
        **head,
        'pillar': {'name': pillar, 'why': why, 'total_members': len(members_payload),
                   'home_count': sum(1 for m in members_payload if m['via'] == 'home'),
                   'pointer_count': sum(1 for m in members_payload if m['via'] == 'pointer')},
        'sections': sections,
        **({'members_brief': f'more than {BRIEF_FROM} members: each is listed by id, title and section only; '
                             'answer by whole sections (from_sections) where you can, the section of the '
                             'cards in no section included'} if brief else {}),
        'members': members_payload,
        'louvain_hints': {
            'groups': [{'id': f'g{i}', 'size': len(g), 'card_ids': list(g),
                        'pointer_ids': [cid for cid in g if via_map.get(cid) == 'pointer']}
                       for i, g in enumerate(groups, 1)],
            'scattered': list(scattered),
        },
    }


def packet_of(snapshot, domain: str, pillar: str | None, pointer_rows=None) -> dict:
    return {'kind': KIND, 'method_version': METHOD, 'language': _language(snapshot),
            **evidence(snapshot, domain, pillar, pointer_rows)}


def job_id_of(packet: dict) -> str:
    return 'regroup-' + digest(jobs.encoded(packet))[:16]


def prepare(root: Path, *, domain: str | None = None, pillar: str | None = None, map_page: bool = False) -> dict:
    """Freeze one page's evidence packet into a regroup job: the named pillar page (or the map root page with
    ``map_page``), else the worst page past a line (in ``domain`` when given)."""
    root = Path(root)
    snapshot = read_snapshot(root)
    ptrs = pointer_store.load(root)
    if pillar is None and not map_page:
        rows = scan(snapshot, ptrs, domain=domain)
        if not rows:
            raise ValueError('no map page past its lines to regroup')
        domain, pillar = rows[0]['domain'], rows[0]['pillar']
    elif pillar is not None and domain is None:
        found = sorted({m.domain for m in membership.members(snapshot, ptrs, pillar=pillar)})
        if len(found) != 1:
            raise ValueError(f'pillar {pillar!r} is in {len(found)} domains; give --domain' if found
                             else f'no members under pillar {pillar!r}')
        domain = found[0]
    elif domain is None:
        raise ValueError('--map needs --domain')
    packet = packet_of(snapshot, domain, pillar, ptrs)
    return jobs.create(root, job_id_of(packet), KIND, packet)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _members_of(packet: dict, entry: dict, problems: list, where: str) -> list:
    """The member ids an answer entry names: its ``card_ids`` plus every member of its ``from_sections``."""
    ids = entry.get('card_ids') or []
    if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
        problems.append(f'{where}: card_ids must be a list of member ids')
        ids = []
    out = list(ids)
    names = entry.get('from_sections') or []
    known = {s['name'] for s in packet.get('sections') or ()}
    for name in names if isinstance(names, list) else []:
        if name not in known:
            problems.append(f'{where}: from_sections names {name!r}, which is not a section of this page')
            continue
        out.extend(m['id'] for m in packet.get('members') or () if m.get('section') == name)
    if not out:
        problems.append(f'{where}: name its cards with card_ids and/or from_sections')
    return out


def _resolve_sections(packet: dict, sections: list, problems: list) -> tuple[list, list, list]:
    """The member ids of each section of a ``section`` answer, with the program settling what is only copying:
    a card named by ``card_ids`` leaves the whole section another entry takes with ``from_sections``; a card named
    twice stays in the first section that names it; an id that is not a member of the page is dropped. A section
    only changes how the page reads (no card file), so these are settled rather than refused, and listed
    (``program_fixes``) for the review and the log; a section left with no card is dropped. Returns
    ``([(name, ids)], fixes, kept)``, ``kept`` the indexes of the sections given that remain."""
    members = packet.get('members') or []
    member_set = {m['id'] for m in members}
    known = {s['name'] for s in packet.get('sections') or ()}
    explicit: dict[str, int] = {}
    fixes, twice, unknown = [], [], []
    for i, s in enumerate(sections):
        ids = s.get('card_ids') or []
        if not isinstance(ids, list) or not all(isinstance(x, str) for x in ids):
            problems.append(f'sections[{i}]: card_ids must be a list of member ids')
            continue
        for cid in ids:
            if cid not in member_set:
                unknown.append(cid)
            elif cid in explicit:
                if explicit[cid] != i:
                    twice.append(cid)
            else:
                explicit[cid] = i
    taken_sections: dict[str, int] = {}
    out, kept = [], []
    for i, s in enumerate(sections):
        ids = [cid for cid in dict.fromkeys(s.get('card_ids') or []) if explicit.get(cid) == i]
        names = list(s.get('from_sections') or [])
        if not ids and not names and (s.get('name') or '').strip() in known:
            names = [(s.get('name') or '').strip()]  # an existing section named with no cards: it stays as it is
            fixes.append(f'sections[{i}] ({names[0]}) named with no cards: kept whole as the existing section')
        for name in names:
            if name not in known:
                problems.append(f'sections[{i}]: from_sections names {name!r}, which is not a section of this page')
                continue
            if name in taken_sections:
                problems.append(f'sections[{i}]: section {name!r} is already taken whole by sections[{taken_sections[name]}]')
                continue
            taken_sections[name] = i
            ids += [m['id'] for m in members if m.get('section') == name and m['id'] not in explicit]
        if not ids:  # a heading with no card is not shown: dropped, not refused (the cards are judged as placed)
            fixes.append(f'sections[{i}] ({(s.get("name") or "").strip()}) has no cards: dropped')
            continue
        out.append(((s.get('name') or '').strip(), ids))
        kept.append(i)
    if twice:
        fixes.append(f'{len(twice)} card(s) named in two sections stay in the first: {sorted(set(twice))[:8]}')
    if unknown:
        fixes.append(f'{len(unknown)} id(s) not on this page dropped: {sorted(set(unknown))[:8]}')
    return out, fixes, kept


def _check_name(name: str, where: str, problems: list, seen: set, taken=frozenset()) -> None:
    if not 2 <= len(name) <= NAME_MAX or '\n' in name:
        problems.append(f'{where}: name must be 2-{NAME_MAX} chars on one line')
    elif name in UNSECTIONED.values():
        problems.append(f'{where}: {name!r} stands for the cards in no section; give a name that says what they are')
    elif _is_forbidden_name(name):
        problems.append(f'{where}: catch-all name {name!r} is not allowed')
    elif name in taken:
        problems.append(f'{where}: {name!r} is already another pillar of this domain')
    elif name in seen:
        problems.append(f'{where}: duplicate name {name!r}')
    seen.add(name)


def _page_after(kind: str, sections: list[tuple[str, list]], all_ids: list, pointer_ids: set) -> pagelines.PageSpec:
    """The page a set of sections would give: pointers in no section under their heading, then the sections, then
    the members in no section."""
    placed = {cid for _, ids in sections for cid in ids}
    groups = []
    ptr = tuple(c for c in all_ids if c in pointer_ids and c not in placed)
    if ptr:
        groups.append(pagelines.Group(None, ptr, 'pointers'))
    groups += [pagelines.Group(name, tuple(ids), 'section') for name, ids in sections]
    tail = tuple(c for c in all_ids if c not in placed and c not in pointer_ids)
    if tail:
        groups.append(pagelines.Group(None, tail, 'tail'))
    return pagelines.PageSpec(kind, '', '', (), None, tuple(groups))


def _carried(packet: dict, ids: list) -> list[tuple[str, list]]:
    """The sections that follow ``ids`` into a new pillar: each current section, cut to the ids that go there."""
    wanted = set(ids)
    out = []
    for s in packet.get('sections') or ():
        if s.get('kind') != 'section' and s.get('kind') != 'topic':
            continue
        here = [m['id'] for m in packet['members'] if m.get('section') == s['name'] and m['id'] in wanted]
        if here:
            out.append((s['name'], here))
    return out


def _section_whys(packet: dict) -> dict:
    """``{section name: why}`` of the page's current sections: a section that follows its cards into a new pillar
    keeps the sentence that leads it."""
    return {s['name']: s.get('why') or '' for s in packet.get('sections') or ()
            if s.get('kind') in ('section', 'topic') and isinstance(s.get('name'), str)}


def _lines_problem(page: pagelines.PageSpec, where: str) -> str | None:
    lines = pagelines.over_line(page)
    if not lines:
        return None
    shown = '; '.join((f"{x['line']} {x['value']} > {x['limit']}" + (f" ({x['group']})" if x.get('group') else ''))
                      for x in lines[:4])
    tail = next((g for g in page.groups if g.kind == 'tail'), None)
    if tail is not None and page.headings > 1:  # the reader sees the cards left out under one more heading
        shown += (f'; {len(tail.items)} card(s) are in no section and are listed under one more heading, which '
                  f'counts: place every card, or use at most {pagelines.HEADINGS - 1} sections')
    return f'{where} would still be past its lines: {shown}'


def _capacity_problem(page: pagelines.PageSpec, where: str) -> str | None:
    """A new pillar must be a page sections can hold: past a line it is sectioned next (the cheaper step), but
    not past what sections can hold at all."""
    if not pagelines.beyond_sections(page):
        return None
    return (f'{where} would list {page.items} items, more than sections can hold '
            f'({pagelines.grouped_capacity()}): split finer')


def _blank(value) -> bool:
    """True for a value that says nothing: None, empty text, an empty list, or an object of only such values
    (``{"slug": "", "pillars": []}``)."""
    if value is None or value == '' or value == []:
        return True
    if isinstance(value, dict):
        return all(_blank(v) for v in value.values())
    return False


def validate(packet: dict, candidate: dict) -> dict:
    """Validate a model's regroup plan against ``packet`` (raises :class:`AnswerError`)."""
    if not isinstance(candidate, dict):
        raise AnswerError('regroup answer must be a JSON object')
    problems: list[str] = []
    page = packet.get('page') or {}
    is_map = page.get('kind') == 'map'
    allowed = MAP_DECISIONS if is_map else DECISIONS
    decision = candidate.get('decision')
    if decision not in allowed:
        problems.append(f'decision must be one of {list(allowed)} for a {page.get("kind")} page')
    argument = candidate.get('argument')
    if not isinstance(argument, str) or len(argument.strip()) < 8:
        problems.append('argument must be a clear non-empty explanation (>= 8 characters)')
    for key in ('sections', 'groups', 'pillars', 'new_domain'):
        expected = {'section': ('groups',) if is_map else ('sections',), 'split_pillars': ('pillars',),
                    'new_domain': ('new_domain',), 'keep': ()}.get(decision, ())
        if key in expected or key not in candidate:
            continue
        if _blank(candidate[key]):  # an empty form of another decision's field (a schema echo): dropped
            del candidate[key]
        else:
            problems.append(f'{decision} must not include {key}')
    if decision in SMELL_DECISIONS and page.get('sections_can_fit'):
        problems.append(f'sections can hold this page ({page.get("items")} items <= '
                        f'{page.get("lines", {}).get("grouped_capacity")}): group it with decision "section" first; '
                        f'{decision} adds a level a reader must choose at and comes only when sections cannot')

    members = packet.get('members') or []
    all_ids = [m['id'] for m in members]
    member_set = set(all_ids)
    pointer_ids = {m['id'] for m in members if m.get('via') == 'pointer'}
    other_pillars = {p['name'] for p in (packet.get('domain') or {}).get('pillars') or ()} - {
        (packet.get('pillar') or {}).get('name')}

    section_of = {m['id']: m.get('section') for m in packet.get('members') or []}

    def exactly_once(assigned, label, need_all):
        if len(assigned) != len(set(assigned)):
            dups = sorted(cid for cid, n in Counter(assigned).items() if n > 1)
            problems.append(f'{label} placed more than once: {dups[:8]}')
        extra = sorted(set(assigned) - member_set)
        if extra:
            problems.append(f'unknown member ids not on this page: {extra[:8]}')
        missing = sorted(member_set - set(assigned))
        if need_all and missing:
            # every missing id, up to 60, so one repair can place them all; and the sections they are in (the
            # cards in no section are a section of the packet too, the one a split by whole sections forgets)
            by_section = Counter(section_of.get(cid) or '' for cid in missing)
            where = '; '.join(f'{n} in section {name!r}' + (' (the cards in no section: take it with from_sections)'
                                                            if name in UNSECTIONED.values() else '')
                              for name, n in by_section.most_common() if name)
            problems.append(f'{decision} must place every member (including pointers); missing {len(missing)}: '
                            f'{missing[:60]}' + (f'; {where}' if where else ''))

    if decision == 'section' and not is_map:
        sections = candidate.get('sections')
        if not isinstance(sections, list) or not sections:
            problems.append('section needs a non-empty list of sections')
            sections = []
        seen: set = set()
        for i, s in enumerate(sections):
            if not isinstance(s, dict):
                problems.append(f'sections[{i}] must be an object')
                continue
            _check_name((s.get('name') or '').strip(), f'sections[{i}]', problems, seen)
        given = [s for s in sections if isinstance(s, dict)]
        resolved, fixes, kept = _resolve_sections(packet, given, problems)
        if not problems:  # the answer as it will run: every section by its card ids, empty ones dropped
            candidate['sections'] = [given[i] for i in kept]
            for s, (_name, ids) in zip(candidate['sections'], resolved):
                s['card_ids'] = ids
                s.pop('from_sections', None)
            if fixes:
                candidate['program_fixes'] = fixes
        if resolved and not problems:
            msg = _lines_problem(_page_after('pillar', resolved, all_ids, pointer_ids), 'the sectioned page')
            if msg:
                problems.append(msg + ' (re-cut the sections; when sections cannot hold the page, answer keep, or a '
                                      'split when the page is past the grouped capacity)')

    elif decision == 'section' and is_map:
        groups = candidate.get('groups')
        if not isinstance(groups, list) or not groups:
            problems.append('section on a map page needs a non-empty list of groups')
            groups = []
        known = [p['name'] for p in (packet.get('domain') or {}).get('pillars') or ()]
        seen: set = set()
        assigned, resolved = [], []
        for i, g in enumerate(groups):
            if not isinstance(g, dict):
                problems.append(f'groups[{i}] must be an object')
                continue
            name = (g.get('name') or '').strip()
            _check_name(name, f'groups[{i}]', problems, seen)
            names = g.get('pillars')
            if not isinstance(names, list) or not names:
                problems.append(f'groups[{i}] ({name}): pillars must be a non-empty list of pillar names')
                names = []
            assigned.extend(names)
            resolved.append((name, list(names)))
        unknown = sorted(set(assigned) - set(known))
        if unknown:
            problems.append(f'groups name pillars this map does not have: {unknown[:8]}')
        if len(assigned) != len(set(assigned)):
            problems.append('a pillar is placed in more than one group')
        if resolved and not problems:
            msg = _lines_problem(_page_after('map', resolved, known, set()), 'the grouped map page')
            if msg:
                problems.append(msg)

    elif decision == 'split_pillars':
        named = candidate.get('pillars')
        if not isinstance(named, list) or len(named) < 2:
            problems.append('split_pillars requires at least 2 target pillars')
            named = []
        seen: set = set()
        assigned: list[str] = []
        resolved = []
        for i, p in enumerate(named):
            if not isinstance(p, dict):
                problems.append(f'pillars[{i}] must be an object')
                continue
            name = (p.get('name') or '').strip()
            _check_name(name, f'pillars[{i}]', problems, seen, other_pillars)
            if len((p.get('why') or '').strip()) < 4:
                problems.append(f'pillars[{i}] ({name}): why must explain what this pillar answers')
            ids = _members_of(packet, p, problems, f'pillars[{i}] ({name})')
            assigned.extend(ids)
            resolved.append((name, ids))
        if named:
            exactly_once(assigned, 'members', need_all=True)
        if resolved and not problems:
            for name, ids in resolved:
                msg = _capacity_problem(_page_after('pillar', _carried(packet, ids), ids, pointer_ids),
                                        f'new pillar {name!r}')
                if msg:
                    problems.append(msg)

    elif decision == 'keep':
        revisit = candidate.get('revisit_when')
        if not isinstance(revisit, str) or len(revisit.strip()) < 4:
            problems.append('keep requires revisit_when describing what evidence triggers re-evaluation')

    elif decision == 'new_domain':
        nd = candidate.get('new_domain')
        if not isinstance(nd, dict):
            problems.append('new_domain requires {slug, moc, question, pillars}')
        else:
            slug = (nd.get('slug') or '').strip() if isinstance(nd.get('slug'), str) else ''
            if not _SLUG_RE.fullmatch(slug):
                problems.append(f'new_domain.slug {slug!r} must match [a-z0-9][a-z0-9_-]{{0,39}}')
            elif slug in {packet['domain']['id'], *packet.get('other_domains', ())}:
                problems.append(f'new_domain.slug {slug!r} already exists')
            for key in ('moc', 'question'):
                if not isinstance(nd.get(key), str) or not nd[key].strip():
                    problems.append(f'new_domain.{key} must be non-empty')
            nd_pillars = nd.get('pillars')
            if not isinstance(nd_pillars, list) or not nd_pillars:
                problems.append('new_domain.pillars must be a non-empty list')
                nd_pillars = []
            moved: list[str] = []
            seen: set = set()
            for i, p in enumerate(nd_pillars):
                if not isinstance(p, dict):
                    problems.append(f'new_domain.pillars[{i}] must be an object')
                    continue
                name = (p.get('name') or '').strip()
                _check_name(name, f'new_domain.pillars[{i}]', problems, seen)
                if len((p.get('why') or '').strip()) < 4:
                    problems.append(f'new_domain.pillars[{i}]: why must be non-empty')
                ids = _members_of(packet, p, problems, f'new_domain.pillars[{i}] ({name})')
                moved.extend(ids)
                msg = _capacity_problem(_page_after('pillar', _carried(packet, ids), ids, pointer_ids),
                                        f'new pillar {name!r} of the new domain')
                if msg and ids:
                    problems.append(msg)
            exactly_once(moved, 'new_domain members', need_all=False)
            if not moved:
                problems.append('new_domain must move at least one member')

    if problems:
        raise AnswerError('The regroup plan was refused:\n- ' + '\n- '.join(problems))
    return candidate


def check_review(packet: dict, candidate: dict, review: dict) -> dict:
    items = review.get('items') if isinstance(review, dict) else None
    if not isinstance(items, list) or [x.get('id') for x in items if isinstance(x, dict)] != [ITEM]:
        raise AnswerError(f'the review must judge the single item {ITEM!r}')
    x = items[0]
    if x.get('decision') not in {'accept', 'revise'} or not str(x.get('reason', '')).strip():
        raise AnswerError(f'{ITEM}: decision accept|revise with a reason')
    return review


# ---------------------------------------------------------------------------
# The name smell check (a closed card sort by another model family)
# ---------------------------------------------------------------------------
def _targets(packet: dict, candidate: dict) -> list[tuple[str, str, list]]:
    """``[(name, why, member ids)]`` a reader would choose between after ``candidate``: the new pillars (with, for a
    new domain, the source pillar the other members stay in)."""
    sink: list = []
    if candidate['decision'] == 'split_pillars':
        return [(p['name'].strip(), p['why'].strip(), _members_of(packet, p, sink, '')) for p in candidate['pillars']]
    nd = candidate['new_domain']
    out = [(p['name'].strip(), p['why'].strip(), _members_of(packet, p, sink, '')) for p in nd['pillars']]
    moved = {cid for _, _, ids in out for cid in ids}
    rest = [m['id'] for m in packet['members'] if m['id'] not in moved]
    if rest:
        out.append((packet['pillar']['name'], packet['pillar'].get('why', ''), rest))
    return out


def smell_sample(packet: dict, candidate: dict, *, per_group: int, seed: str) -> dict:
    """The closed card sort the smell check asks: the names (with their why) and a sample of member cards, at most
    ``per_group`` per name (all when fewer), shuffled; plus the answer key, kept apart from the packet."""
    rng = random.Random(seed)
    by_id = {m['id']: m for m in packet['members']}
    names, cards, key = [], [], {}
    for name, why, ids in _targets(packet, candidate):
        names.append({'name': name, 'why': why})
        picked = list(ids) if len(ids) <= per_group else rng.sample(sorted(ids), per_group)
        for cid in picked:
            key[cid] = name
            cards.append({'id': cid, 'title': by_id[cid]['title'], 'essence': by_id[cid].get('essence', '')})
    rng.shuffle(cards)
    rng.shuffle(names)
    return {'packet': {'kind': 'regroup_smell', 'language': packet.get('language'), 'names': names, 'cards': cards},
            'key': key}


def _plan_writer_run(root: Path, job_id: str) -> dict | None:
    """The run that wrote the plan under judgement (the job's candidate), or None for a plan given to the program."""
    ref = (jobs.load(root, job_id).get('candidate') or {})
    if not ref.get('run_id'):
        return None
    try:
        return jobs.load_run(root, job_id, ref['run_id'])
    except (ValueError, OSError):
        return None


def _smell_families(packet: dict, writer: dict | None, smell_run: dict) -> None:
    """Refuse a smell check by the plan writer's own model family (the same gate as the independent review,
    :func:`secondbrain.gates.assess_families`, on the job's review rules): a model files cards under names it would
    itself have written, so the check would not test whether the names are clear to another reader. Run before the
    call (the configured model) and after it (the model the gateway reports)."""
    if writer is None:
        return
    try:
        gates.assess_families(writer, smell_run, jobs.policy_of(packet))
    except gates.IndependenceError as exc:
        raise gates.IndependenceError(f'the name smell check must use another model family than the plan writer: '
                                      f'{exc}') from exc


def smell_check(root: Path, job_id: str, packet: dict, candidate: dict, executor, *, threshold: float | None = None,
                per_group: int | None = None, candidate_sha256: str | None = None) -> dict:
    """Run the name smell check of ``candidate`` with ``executor`` (another model family than the plan's writer) and
    record it on the job: ``{score, threshold, passed, sampled, correct, model, wrong: [...]}``."""
    from .executors.base import Task
    from .runner import prompt as load_prompt
    settings = config.current().regroup
    threshold = settings.smell_pass if threshold is None else threshold
    per_group = settings.smell_per_group if per_group is None else per_group
    writer = _plan_writer_run(root, job_id)
    _smell_families(packet, writer, {'model_requested': getattr(executor, 'model', None),
                                     'attestation': getattr(executor, 'attestation', None)})  # before the call
    sample = smell_sample(packet, candidate, per_group=per_group, seed=job_id)
    if any(not c['essence'] for c in sample['packet']['cards']):  # a brief packet: read the sampled cards' essences
        cards = read_snapshot(root).cards
        for c in sample['packet']['cards']:
            if not c['essence'] and c['id'] in cards:
                c['essence'] = _clip(essence_of(cards[c['id']].body) or '', ESSENCE)
    task = Task(job_id=job_id, run_id='smell', role='reviewer', step='review', prompt=load_prompt('regroup_smell.md'),
                packet=sample['packet'], packet_sha256=digest(jobs.encoded(sample['packet'])),
                output_schema=SMELL_SCHEMA)
    result = executor.run(task)
    if result.status != 'completed' or not isinstance(result.output, dict):
        raise ValueError(f'the smell check model gave no answer: {result.error or result.status}')
    _smell_families(packet, writer, {'model_requested': getattr(executor, 'model', None),  # what really answered
                                     'model_reported': result.model_reported,
                                     'attestation': getattr(result, 'attestation', None)})
    answers = {x.get('id'): x.get('name') for x in result.output.get('items') or [] if isinstance(x, dict)}
    key = sample['key']
    correct = sum(1 for cid, name in key.items() if answers.get(cid) == name)
    score = correct / len(key) if key else 0.0
    out = {'score': round(score, 3), 'threshold': threshold, 'passed': score >= threshold, 'sampled': len(key),
           'correct': correct, 'model': result.model_reported or executor.model,
           'names': [n['name'] for n in sample['packet']['names']],
           'wrong': [{'id': cid, 'expected': name, 'answered': answers.get(cid)}
                     for cid, name in sorted(key.items()) if answers.get(cid) != name],
           **({'usage': result.usage} if isinstance(getattr(result, 'usage', None), dict) else {}),
           **({'candidate_sha256': candidate_sha256} if candidate_sha256 else {})}
    jobs.update(root, job_id, smell=out)
    return out


def fallback(packet: dict, candidate: dict, smell: dict) -> dict:
    """What a split or new domain becomes when its names fail the smell check: the same groups as sections of the
    page (no level added), if sections can hold them; else keep, with the reason."""
    why = (f'the new names did not pass the smell check ({smell["correct"]}/{smell["sampled"]} = {smell["score"]:.0%} '
           f'< {smell["threshold"]:.0%}, model {smell["model"]}): readers would not know which to open')
    sections = [{'name': name, 'why': w, 'card_ids': ids} for name, w, ids in _targets(packet, candidate)]
    as_sections = {'decision': 'section', 'argument': why + '; kept as sections of this page instead. '
                   + candidate['argument'], 'sections': sections}
    try:
        return validate(packet, as_sections)
    except AnswerError:
        return {'decision': 'keep', 'argument': why + '; and sections cannot hold this page. ' + candidate['argument'],
                'revisit_when': 'names for the groups that another model files the sampled cards under at or above '
                                f'{smell["threshold"]:.0%}'}


# ---------------------------------------------------------------------------
# Build PlacementPlan & execute closed loop
# ---------------------------------------------------------------------------
def _sections_entry(name: str, why: str, ids: list) -> dict:
    return {'name': name, **({'why': why} if why else {}), 'cards': list(ids)}


def _source_track(catalog: dict, domain: str) -> str:
    tracks = catalog.get('tracks') or []
    for t in tracks:
        if domain in (t.get('domains') or []):
            return t['id']
    return tracks[0]['id'] if tracks else 'default'


def build_placement_plan(root: Path, snapshot, packet: dict, candidate: dict, *, job_id: str,
                         smell: dict | None = None) -> placement.PlacementPlan:
    """Translate a validated regroup ``candidate`` into a single atomic :class:`placement.PlacementPlan`."""
    domain = packet['domain']['id']
    is_map = packet['page']['kind'] == 'map'
    old_pillar = None if is_map else packet['pillar']['name']
    decision = candidate['decision']
    domains_meta = snapshot.catalog.get('domains') or {}
    moc_title = domains_meta[domain]['moc']
    sharing = tuple(sorted(d for d, m in domains_meta.items() if isinstance(m, dict) and m.get('moc') == moc_title))
    member_by_id = {m['id']: m for m in packet.get('members') or ()}
    reason = candidate['argument'].strip()
    smell_note = {'smell': smell} if smell else {}

    if decision == 'keep':
        return placement.plan(
            snapshot, reason=reason, evidence=(job_id,), rebuild_entries=False, review_page_mode='none',
            rebuild_all_mocs=False,
            keep_records=({'domain': domain, 'pillar': old_pillar, 'reason': reason,
                           'revisit_when': candidate['revisit_when'].strip(), **smell_note},),
            touched_pillars=((domain, old_pillar),),
        )

    taxonomy = snapshot.taxonomies.get(moc_title)
    if not isinstance(taxonomy, dict) or not isinstance(taxonomy.get('pillars'), list):
        raise ValueError(f'map {moc_title!r} has no taxonomy file')
    new_tax = copy.deepcopy(taxonomy)

    if decision == 'section' and is_map:
        groups = candidate['groups']
        before = [{'name': g.get('name'), 'pillars': g.get('pillars')} for g in packet.get('groups') or ()]
        new_tax['groups'] = [{'name': g['name'].strip(), 'why': g['why'].strip(), 'order': i}
                             for i, g in enumerate(groups, 1)]
        group_of = {name: g['name'].strip() for g in groups for name in g['pillars']}
        for p in new_tax['pillars']:
            if isinstance(p, dict):
                p.pop('group', None)
                if p.get('name') in group_of:
                    p['group'] = group_of[p['name']]
        structure = {'moc': moc_title, 'page': packet['page']['path'], 'change': 'groups', 'before': before,
                     'after': [{'name': g['name'], 'pillars': g['pillars']} for g in groups], **smell_note}
        return placement.plan(
            snapshot, taxonomy_overrides={moc_title: new_tax}, reason=reason, evidence=(job_id,),
            rebuild_entries=False, review_page_mode='none', rebuild_all_mocs=False, affected_domains=sharing,
            touched_pillars=((domain, None),), structure=(structure,),
        )

    if decision == 'section':
        sink: list = []
        sections = [_sections_entry(s['name'].strip(), (s.get('why') or '').strip(), _members_of(packet, s, sink, ''))
                    for s in candidate['sections']]
        for p in new_tax['pillars']:
            if isinstance(p, dict) and p.get('name') == old_pillar:
                p['sections'] = sections
        structure = {'moc': moc_title, 'page': packet['page']['path'], 'pillar': old_pillar, 'change': 'sections',
                     'before': [{'name': s['name'], 'size': s['size']} for s in packet.get('sections') or ()],
                     'after': [{'name': s['name'], 'size': len(s['cards'])} for s in sections], **smell_note}
        return placement.plan(
            snapshot, taxonomy_overrides={moc_title: new_tax}, reason=reason, evidence=(job_id,),
            rebuild_entries=False, review_page_mode='none', rebuild_all_mocs=False, affected_domains=sharing,
            touched_pillars=((domain, old_pillar),), structure=(structure,),
        )

    pointer_ids = {m['id'] for m in packet['members'] if m.get('via') == 'pointer'}
    if decision == 'split_pillars':
        sink = []
        targets = [{'name': p['name'].strip(), 'why': p['why'].strip(), 'ids': _members_of(packet, p, sink, '')}
                   for p in candidate['pillars']]
        target_names = [t['name'] for t in targets]
        emptied = {old_pillar} if old_pillar not in set(target_names) else set()
        ordered, _ = _ordered(new_tax, targets, old_pillar, emptied)
        whys = {t['name']: t['why'] for t in targets}
        section_why = _section_whys(packet)
        carried = {t['name']: [_sections_entry(n, section_why.get(n, ''), ids) for n, ids in _carried(packet, t['ids'])]
                   for t in targets}
        for p in ordered:
            if p['name'] in whys:
                p['why'] = whys[p['name']]
                p.pop('topics', None)  # a new pillar files its cards directly; its sections came with them
                if carried[p['name']]:
                    p['sections'] = carried[p['name']]
                else:
                    p.pop('sections', None)
        new_tax['pillars'] = ordered
        moves, pointer_moves = [], []
        for t in targets:
            for cid in t['ids']:
                if cid in pointer_ids:
                    pointer_moves.append(placement.PointerMove(domain, old_pillar, t['name'], cid))
                else:
                    moves.append(placement.Move(cid, domain, t['name'], t['name']))
        structure = {'moc': moc_title, 'page': packet['page']['path'], 'pillar': old_pillar, 'change': 'split',
                     'after': [{'name': t['name'], 'size': len(t['ids']),
                                'sections': [s['name'] for s in carried[t['name']]]} for t in targets],
                     **smell_note}
        return placement.plan(
            snapshot, moves=moves, pointer_moves=pointer_moves, taxonomy_overrides={moc_title: new_tax},
            pillar_map={domain: {old_pillar: target_names}}, reason=reason, evidence=(job_id,),
            rebuild_entries=True, review_page_mode='if_exists', rebuild_all_mocs=True,
            touched_pillars=[(domain, old_pillar)] + [(domain, name) for name in target_names],
            only_placement_lines=True, structure=(structure,),
        )

    # decision == 'new_domain'
    from .domcreate import _catalog_after
    nd = candidate['new_domain']
    new_slug, new_moc, new_question = nd['slug'].strip(), nd['moc'].strip(), nd['question'].strip()
    track_id = nd.get('track') or _source_track(snapshot.catalog, domain)
    new_catalog = _catalog_after(snapshot.catalog, {'domain': new_slug, 'moc': new_moc, 'question': new_question,
                                                    'track': track_id}, {'relation_words': []})
    sink = []
    nd_targets = [(p['name'].strip(), p['why'].strip(), _members_of(packet, p, sink, '')) for p in nd['pillars']]
    new_pillars = []
    section_why = _section_whys(packet)
    for i, (name, why, ids) in enumerate(nd_targets, 1):
        entry = {'name': name, 'order': i, 'why': why}
        sec = [_sections_entry(n, section_why.get(n, ''), s) for n, s in _carried(packet, ids)]
        if sec:
            entry['sections'] = sec
        new_pillars.append(entry)
    nd_tax = {'title': new_moc, 'narrative': new_question, 'pillars': new_pillars}
    moves, add_ptrs, remove_ptrs = [], [], []
    moved_all: set[str] = set()
    now_iso = jobs.now()
    for name, _why, ids in nd_targets:
        for cid in ids:
            moved_all.add(cid)
            m = member_by_id[cid]
            if m['via'] == 'pointer':
                remove_ptrs.append((domain, old_pillar, cid))
                if m['home_domain'] != new_slug:
                    add_ptrs.append(pointer_store.make_row(new_slug, name, cid, at=now_iso, job_id=job_id))
            else:
                moves.append(placement.Move(cid, new_slug, name, name))
    tax_overrides: dict[str, dict] = {new_moc: nd_tax}
    remaining = [cid for cid in member_by_id if cid not in moved_all]
    src_pillars = [p for p in new_tax['pillars'] if isinstance(p, dict)]
    if not remaining and len(src_pillars) > 1:
        new_tax['pillars'] = [p for p in src_pillars if p.get('name') != old_pillar]
    else:
        for p in src_pillars:  # the sections of the source pillar keep only the cards that stay
            if p.get('name') == old_pillar and p.get('sections'):
                p['sections'] = [{**s, 'cards': [c for c in s.get('cards') or [] if c not in moved_all]}
                                 for s in p['sections']]
    tax_overrides[moc_title] = new_tax
    structure = {'moc': moc_title, 'page': packet['page']['path'], 'pillar': old_pillar, 'change': 'new_domain',
                 'new_domain': new_slug, 'track': track_id,
                 'after': [{'name': n, 'size': len(ids)} for n, _w, ids in nd_targets], **smell_note}
    return placement.plan(
        snapshot, moves=moves, add_pointers=add_ptrs, remove_pointers=remove_ptrs, taxonomy_overrides=tax_overrides,
        catalog_override=new_catalog, pillar_map={domain: {old_pillar: [n for n, _w, _i in nd_targets]}},
        reason=reason, evidence=(job_id,), rebuild_entries=True, review_page_mode='if_exists', rebuild_all_mocs=True,
        touched_pillars=((domain, old_pillar),), structure=(structure,),
    )


def _summary(res, packet: dict, candidate: dict, *, proposed: dict | None = None, smell: dict | None = None) -> dict:
    return {
        'decision': candidate['decision'],
        'domain': packet['domain']['id'],
        'page': packet['page']['path'],
        'pillar': (packet.get('pillar') or {}).get('name'),
        'argument': candidate['argument'],
        'moves': len(res.moves),
        'pointer_moves': len(res.pointer_moves),
        'pillar_map': res.pillar_map,
        'pages_written': res.pages_written,
        'pages_removed': list(res.pages_removed),
        'changed_files': res.changed_files,
        'paths': list(res.paths),
        **({'revisit_when': candidate['revisit_when']} if candidate.get('revisit_when') else {}),
        **({'proposed': proposed['decision']} if proposed and proposed['decision'] != candidate['decision'] else {}),
        **({'smell': smell} if smell else {}),
        **({'rollback': res.rollback} if res.rollback else {}),
    }


#: What a host executor is told when a split or a new domain is in reach (D-12). The key it names is one
#: :func:`secondbrain.config.parse` reads (a test holds it to that).
HOST_SMELL_REFUSAL = (
    'a split or a new domain needs the name smell check, answered within the run by a model of another family than '
    'the plan writer; a host executor hands its tasks off instead. Set [executor.reviewer] in the config file '
    '($SECONDBRAIN_CONFIG, else ~/.config/secondbrain/config.toml) to a model of another family than '
    '[executor.producer], and run with --executor api; a host executor can still section the pages sections can hold')


def _is_host(executor) -> bool:
    return getattr(executor, 'name', None) == 'host'


def _decide(root: Path, job_id: str, packet: dict, candidate: dict, smell_executor) -> tuple[dict, dict | None]:
    """The decision to execute: ``candidate``, or its :func:`fallback` when its new names fail the smell check."""
    if candidate['decision'] not in SMELL_DECISIONS:
        return candidate, None
    if smell_executor is None:
        raise ValueError(f'{candidate["decision"]} needs the name smell check: give a model of another family than '
                         'the plan\'s writer (the reviewer), or choose section or keep')
    if _is_host(smell_executor):  # a plan given with --plan, or a job continued with --job, under --executor host
        raise ValueError(HOST_SMELL_REFUSAL)
    sha = digest(jobs.encoded(candidate))
    smell = jobs.load(root, job_id).get('smell')
    if not (isinstance(smell, dict) and smell.get('candidate_sha256') == sha):
        smell = smell_check(root, job_id, packet, candidate, smell_executor, candidate_sha256=sha)
    return (candidate if smell['passed'] else fallback(packet, candidate, smell)), smell


def apply(root: Path, job_id: str, *, dry_run: bool = False, require_review: bool = False,
          smell_executor=None) -> dict:
    """Validate and apply (or dry-run) a regroup job via :func:`secondbrain.placement.apply`."""
    root = Path(root)
    state = jobs.load(root, job_id)
    if state.get('kind') != KIND:
        raise ValueError(f'{job_id} is not a regroup job')
    packet = jobs.read_input(root, job_id)
    proposed = validate(packet, jobs.artifact(root, state, 'candidate'))
    review = jobs.artifact(root, state, 'review') if state.get('review') else None
    if require_review:
        if review is None:
            raise ValueError(f'regroup job {job_id} requires an independent review before apply')
        check_review(packet, proposed, review)
        item = (review.get('items') or [{}])[0]
        if item.get('decision') != 'accept':
            return jobs.update(root, job_id, status='needs_revision',
                               pending=[{'decision': item.get('decision'), 'reason': item.get('reason')}],
                               applied_paths=[])
    if smell_executor is None and proposed['decision'] in SMELL_DECISIONS:
        smell_executor = _configured_smell_executor()
    candidate, smell = _decide(root, job_id, packet, proposed, smell_executor)
    snapshot = read_snapshot(root)
    pplan = build_placement_plan(root, snapshot, packet, candidate, job_id=job_id, smell=smell)
    res = placement.apply(root, pplan, job_id=job_id, dry_run=dry_run, snapshot=snapshot)
    summary = {**_summary(res, packet, candidate, proposed=proposed, smell=smell),
               **({'review': (review.get('items') or [{}])[0]} if review else {})}
    if dry_run:
        return {'status': 'planned', 'job_id': job_id, 'regroup': summary, **summary}
    return jobs.update(root, job_id, status='applied', regroup=summary, applied_paths=list(res.paths),
                       rollback=res.rollback)


def _configured_smell_executor():
    """The reviewer of the configured pair (another family than the producer, by the config's gate); ``None`` when
    no API pair is configured."""
    settings = config.current()
    if settings.reviewer is None:
        return None
    from .executors.api import ApiExecutor
    return ApiExecutor(settings.reviewer)


#: The smell-check executor of the :func:`run` under way, for the runner's apply callback (:func:`apply_reviewed`).
_SMELL: contextvars.ContextVar = contextvars.ContextVar('regroup_smell', default=None)


def apply_reviewed(root: Path, job_id: str) -> dict:
    """Runner apply callback: apply an independently reviewed regroup job."""
    return apply(root, job_id, dry_run=False, require_review=True, smell_executor=_SMELL.get())


def run(
    root: Path,
    *,
    domain: str | None = None,
    pillar: str | None = None,
    map_page: bool = False,
    producer=None,
    reviewer=None,
    smell=None,
    plan_spec: dict | None = None,
    apply_changes: bool = False,
    require_review: bool = True,
) -> dict:
    """Closed-loop regroup entry point: freeze evidence -> obtain/validate plan -> smell check -> execute.

    ``smell`` is the executor of the name smell check (another family than ``producer``); without it the reviewer
    is used, then the configured reviewer."""
    root = Path(root)
    state = prepare(root, domain=domain, pillar=pillar, map_page=map_page)
    job_id = state['job_id']
    packet = jobs.read_input(root, job_id)
    smell = smell or reviewer
    if plan_spec is None and not (packet.get('page') or {}).get('sections_can_fit', True) \
            and _is_host(smell):
        # this page may need a split, and a split needs the smell check now, inside this run: a host hand-off
        # answers later, so say so before any plan is written rather than stop half way
        raise ValueError('this page may be past what sections hold: ' + HOST_SMELL_REFUSAL)

    if plan_spec is not None:
        proposed = validate(packet, plan_spec)
        if smell is None and proposed['decision'] in SMELL_DECISIONS:
            smell = _configured_smell_executor()
        candidate, smell_result = _decide(root, job_id, packet, proposed, smell)
        snapshot = read_snapshot(root)
        pplan = build_placement_plan(root, snapshot, packet, candidate, job_id=job_id, smell=smell_result)
        res = placement.apply(root, pplan, job_id=job_id, dry_run=not apply_changes, snapshot=snapshot)
        summary = {'status': res.status, 'job_id': job_id,
                   **_summary(res, packet, candidate, proposed=proposed, smell=smell_result)}
        if apply_changes:
            jobs.update(root, job_id, status='applied', regroup=summary, applied_paths=list(res.paths))
        return summary

    if producer is None:
        raise ValueError('provide either producer executor or plan_spec')

    if reviewer is not None and require_review:
        from .runner import run_job
        token = _SMELL.set(smell)
        try:
            out = run_job(root, job_id, producer=producer, reviewer=reviewer, apply=apply_changes)
            if not apply_changes and out.get('status') == 'review_submitted':
                return apply(root, job_id, dry_run=True, require_review=True, smell_executor=smell)
            return out
        finally:
            _SMELL.reset(token)

    from .runner import call_executor, prompt as load_prompt
    call_executor(root, job_id, producer, role='producer', step='produce',
                  prompt_text=load_prompt('regroup.md'), packet=packet, output_schema=SCHEMA)
    return apply(root, job_id, dry_run=not apply_changes, require_review=False, smell_executor=smell)


def lookup(root: Path, snapshot, row: dict, pointer_rows=None) -> dict:
    """What ``sb status`` shows for a page past a line: the applied regroup of that page, or the command."""
    domain = row['domains'][0] if row.get('domains') else row.get('domain')
    try:
        job_id = job_id_of(packet_of(snapshot, domain, row.get('pillar'), pointer_rows))
    except ValueError:
        return {}
    try:
        state = jobs.load(root, job_id)
    except ValueError:
        state = None
    if state and state.get('status') == 'applied' and state.get('regroup'):
        return {'regroup_result': {**state['regroup'], 'job': job_id}}
    return {}


# ---------------------------------------------------------------------------
# retire: empty sections, groups and pillars (no model)
# ---------------------------------------------------------------------------
def retire(root: Path, *, domain: str | None = None, apply_changes: bool = False) -> dict:
    """Remove the empty sections (and four-level topics), pillar groups and pillars of the maps (of ``domain``) from
    their taxonomies in one transaction; a map keeps at least one pillar. Nothing is asked of a model: emptiness is
    a count."""
    from .moc import page_plan
    root = Path(root)
    snapshot = read_snapshot(root)
    ptrs = pointer_store.load(root)
    rows = pagelines.retirable(page_plan(snapshot, pointers=ptrs, domains=None if domain is None else [domain]))
    if not rows:
        return {'status': 'unchanged', 'retired': []}
    taxes: dict[str, dict] = {}
    done = []
    for r in rows:
        tax = taxes.setdefault(r['moc'], copy.deepcopy(snapshot.taxonomies[r['moc']]))
        pillars = [p for p in tax.get('pillars') or [] if isinstance(p, dict)]
        if r['kind'] == 'pillar':
            if len(pillars) <= 1:
                continue
            tax['pillars'] = [p for p in pillars if p.get('name') != r['name']]
        elif r['kind'] == 'group':
            tax['groups'] = [g for g in tax.get('groups') or [] if not (isinstance(g, dict) and g.get('name') == r['name'])]
            for p in pillars:
                if p.get('group') == r['name']:
                    p.pop('group', None)
        else:
            key = 'sections' if r['kind'] == 'section' else 'topics'
            owner = next((p for p in pillars if p.get('name') == r['pillar'] and isinstance(p.get(key), list)), None)
            if owner is None or (key == 'topics' and len(owner[key]) <= 1):
                continue  # a four-level pillar keeps at least one topic
            owner[key] = [x for x in owner[key] if (x.get('name') if isinstance(x, dict) else x) != r['name']]
        done.append(r)
    if not done:  # every row was one a map must keep (its last pillar, a pillar's last topic): nothing to write
        return {'status': 'unchanged', 'retired': []}
    taxes = {moc: tax for moc, tax in taxes.items() if any(r['moc'] == moc for r in done)}
    affected = sorted({d for d, m in ((snapshot.catalog or {}).get('domains') or {}).items()
                       if isinstance(m, dict) and m.get('moc') in taxes})
    pplan = placement.plan(snapshot, taxonomy_overrides=taxes, reason='retire empty sections, groups and pillars',
                           rebuild_entries=False, review_page_mode='none', rebuild_all_mocs=False,
                           affected_domains=affected, structure=tuple({**r, 'change': 'retire'} for r in done))
    res = placement.apply(root, pplan, job_id='retire-' + digest(json.dumps(done, ensure_ascii=False,
                                                                           sort_keys=True).encode())[:16],
                          dry_run=not apply_changes, snapshot=snapshot)
    return {'status': res.status, 'retired': done, 'changed_files': res.changed_files, 'paths': list(res.paths),
            **({'rollback': res.rollback} if res.rollback else {})}
