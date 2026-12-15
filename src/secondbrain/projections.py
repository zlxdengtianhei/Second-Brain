"""HOME, entry-document blocks and the daily review page; no model calls."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

from . import jobs, labels
from .classification import projection_changes, writable_snapshot, snapshot_checks
from .moc import Projection, build_mocs
from .store import Conflict, digest, read_bytes
from .vault import read_snapshot


def _read(root, rel, reads):
    if rel not in reads:
        raw = read_bytes(root, rel)
        reads[rel] = raw
    return reads[rel]


def _record_checks(checks, reads, *, exclude=()):
    excluded = set(exclude)
    for rel, raw in reads.items():
        if rel in excluded:
            continue
        observed = None if raw is None else digest(raw)
        if rel in checks and checks[rel] != observed:
            raise Conflict(f'A projection input changed while it was read: {rel}')
        checks[rel] = observed


_CONTROLLED_MARKERS = ('kb-stats', 'secondbrain-entry', 'kb-dirs')


def entry_block(lang: str | None = None) -> list[str]:
    """The controlled command block kept up to date inside the configured entry documents."""
    return ['<!-- GENERATED:BEGIN secondbrain-entry -->', *labels.pages(lang)['entry_block'],
            '<!-- GENERATED:END secondbrain-entry -->']


def review_page(lay, today) -> str:
    """Vault path of the daily review page for ``today`` (name follows the language)."""
    return f'{lay.reviews}/{labels.pages()["review_page"].format(date=today)}.md'


def _scan_markers(text):
    """Validate all known markers in their document-wide token order."""
    token_re = r'<!-- GENERATED:(BEGIN|END) (' + '|'.join(
        re.escape(name) for name in _CONTROLLED_MARKERS) + r') -->'
    active = None
    for match in re.finditer(token_re, text):
        kind, name = match.group(1), match.group(2)
        if kind == 'BEGIN':
            if active is not None:
                return False, f'{name}: generated-block markers are nested (open block: {active})'
            active = name
        elif active != name:
            return False, f'{name}: generated-block markers are incomplete (open block: {active})'
        else:
            active = None
    if active is not None:
        return False, f'{active}: generated-block markers are incomplete'
    return True, None


def _marker_status(text, name, *, allow_zero=False):
    """Validate one named block after validating all known markers together."""
    valid, detail = _scan_markers(text)
    if not valid:
        return False, detail
    token_re = rf'<!-- GENERATED:(BEGIN|END) {re.escape(name)} -->'
    tokens = list(re.finditer(token_re, text))
    begins = sum(m.group(1) == 'BEGIN' for m in tokens)
    ends = len(tokens) - begins
    expected = {(0, 0), (1, 1)} if allow_zero else {(1, 1)}
    if (begins, ends) not in expected:
        return False, f'{name}: wrong number of generated-block markers (BEGIN={begins}, END={ends})'
    return True, None


def _replace_or_insert_entry(raw: bytes, migration: bytes) -> bytes:
    begin = b'<!-- GENERATED:BEGIN secondbrain-entry -->'
    end = b'<!-- GENERATED:END secondbrain-entry -->'
    start = raw.find(begin)
    if start >= 0:
        stop = raw.find(end, start)
        if stop < 0:
            raise Conflict('The secondbrain-entry block is incomplete')
        stop += len(end)
        return raw[:start] + migration + raw[stop:]
    stats_end = b'<!-- GENERATED:END kb-stats -->'
    stop = raw.find(stats_end)
    if stop < 0:
        raise Conflict('No kb-stats block, so there is no place to insert the secondbrain-entry block')
    stop += len(stats_end)
    return raw[:stop] + migration + raw[stop:]


def _validate_generated_document(raw: bytes, name: str) -> None:
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise Conflict(f'{name}: generated text is not UTF-8') from exc
    valid, detail = _scan_markers(text)
    if not valid:
        raise Conflict(f'{name}: generated text has invalid markers: {detail}')
    for marker, allow_zero in [('kb-stats', False), ('secondbrain-entry', False), ('kb-dirs', True)]:
        valid, detail = _marker_status(text, marker, allow_zero=allow_zero)
        if not valid:
            raise Conflict(f'{name}: generated text has a wrong number of markers: {detail}')


def planned_paths(changes) -> tuple[set, set]:
    """(paths a change set writes, paths it removes), for counting the vault as the write leaves it."""
    return ({c.relative_path for c in changes if c.after is not None},
            {c.relative_path for c in changes if c.after is None})


def _directory_counts(root, final_paths, removed=()):
    """Count the files of each folder as they will be: on disk, plus planned writes, minus removals."""
    from . import layout as layouts
    directories = layouts.of(root).counted_dirs
    counts = {}
    existing = set()
    for directory in directories:
        folder = root / directory
        if folder.is_dir():
            for p in folder.rglob('*'):
                if p.is_file() and not p.is_symlink() and not any(
                        x.startswith('.') for x in p.relative_to(folder).parts):
                    existing.add(p.relative_to(root).as_posix())
    final = (existing | set(final_paths)) - set(removed)
    for directory in directories:
        prefix = directory + '/'
        counts[directory] = len({p for p in final if p.startswith(prefix)})
    return counts


def current_day() -> date:
    """The day the generated pages are for: the current review day (starts at 04:00), else the calendar date."""
    from .reviews import learning_date
    return learning_date()


def review_time(today: date) -> datetime:
    """The moment the daily review page is computed for: noon of ``today``, local time."""
    return datetime.combine(today, time(12), tzinfo=datetime.now().astimezone().tzinfo)


#: Relation types shown when today's cards of a pillar are tied together (a forward side of each pair).
_TIE_TYPES = ('depends_on', 'part_of', 'example_of', 'contrasts_with', 'similar_to')


#: Cross-domain lines one pillar's part of the way back up lists; the rest is counted.
CROSS_LINES = 4


def back_up(snapshot, ids, T) -> list[str]:
    """The review page's way back up: for each pillar of today's cards (in queue order), what the pillar answers
    and what ties the cards together: the recap of the newest applied `sb explain --pillar` of that pillar, and
    the relations among today's cards."""
    from . import membership
    from .moc import PillarGraph
    domains = (snapshot.catalog or {}).get('domains') or {}
    graph = PillarGraph(snapshot)
    by_card_members: dict[str, list] = {}
    for m in membership.members(snapshot):
        by_card_members.setdefault(m.card_id, []).append(m)
    groups: dict = {}
    for cid in ids:
        card = snapshot.cards.get(cid)
        if card is None:
            continue
        for m in by_card_members.get(cid, ()):
            moc = (domains.get(m.domain) or {}).get('moc')
            if (moc, m.pillar) in graph.page:
                bucket = groups.setdefault((moc, m.domain, m.pillar), [])
                if all(c.id != card.id for c in bucket):
                    bucket.append(card)
    if not groups:
        return []
    recaps = _pillar_recaps(snapshot.root)
    out = []
    for (moc, domain, pillar), cards in groups.items():
        tax = snapshot.taxonomies.get(moc) or {}
        why = next((p.get('why') for p in tax.get('pillars') or [] if isinstance(p, dict) and p.get('name') == pillar), '')
        rel = graph.page[(moc, pillar)]
        page = T['back_up_page'].format(page=rel[:-3]) if (Path(snapshot.root) / rel).is_file() else ''
        out.append(T['back_up_pillar'].format(pillar=pillar, page=page, n=len(cards),
                                              titles=T['domain_sep'].join(c.title for c in cards)))
        if why:
            out.append(T['back_up_why'].format(why=why))
        recap = recaps.get((domain, pillar))
        if recap:
            out.append(T['back_up_recap'].format(recap=recap))
        here = {c.id: c for c in cards}
        links = []
        for c in cards:
            for rel in c.fm.get('relations') or []:
                if isinstance(rel, dict) and rel.get('type') in _TIE_TYPES and rel.get('target') in here \
                        and rel['target'] != c.id:
                    pair = (rel['type'], *sorted((c.id, rel['target']))) if rel['type'] in ('similar_to', 'contrasts_with') \
                        else (rel['type'], c.id, rel['target'])
                    if pair not in [x[0] for x in links]:
                        links.append((pair, T['back_up_link'].format(a=c.title, type=rel['type'],
                                                                     b=here[rel['target']].title)))
        if links:
            shown_links = T['domain_sep'].join(x[1] for x in links[:4])
            if len(links) > 4:
                shown_links += T['back_up_links_more'].format(n=len(links) - 4)
            out.append(T['back_up_links'].format(links=shown_links))
        crossing = _cross_lines(snapshot, domain, pillar, cards, T)
        out.extend(crossing[:CROSS_LINES])
        if len(crossing) > CROSS_LINES:  # never dropped without a word
            out.append(T['back_up_cross_more'].format(n=len(crossing) - CROSS_LINES))
        if not links and not recap and not crossing:
            out.append(T['back_up_alone'])
    return out


def _cross_lines(snapshot, domain, pillar, cards, T) -> list[str]:
    """The lines of the way back up that cross into another domain: for each of today's cards that a bridge joins
    to a card of another domain, or that another domain points at, which card and how it differs; and the concepts
    the pillar holds only as a pointer. The lines are read from the cards and the pointer rows (:mod:`secondbrain.crossref`),
    so the review page says what the explanation pages say."""
    from . import crossref

    def link(card_id, title):
        other = snapshot.cards.get(card_id)
        return f'[[{other.path.removesuffix(".md")}|{title}]]' if other is not None else title
    out = []
    for card in cards:
        for b in crossref.bridged(snapshot, card):
            if b['strength'] == 'same':
                key = 'back_up_cross_same'
            elif b.get('type') == 'similar_to':
                key = 'back_up_cross_related'
            else:
                key = 'back_up_cross_close'
            line = T[key].format(a=card.title, domain=b['domain_title'], b=link(b['target'], b['title']))
            out.append(line + (T['back_up_cross_diff'].format(note=b['note'].replace('[[', '').replace(']]', '')) if b.get('note') else ''))
        if card.domain == domain:
            for where in crossref.pointed(snapshot, card):
                out.append(T['back_up_cross_pointer'].format(a=card.title, domain=where))
    for p in crossref.pointed_from(snapshot, domain, pillar):
        out.append(T['back_up_cross_held'].format(domain=p['domain_title'], b=link(p['target'], p['title'])))
    return out


def _pillar_recaps(root) -> dict:
    """``{(domain, pillar): recap}`` of the newest applied whole-pillar explanation of each pillar
    that has not been invalidated by a later :mod:`secondbrain.placement` relocation."""
    from .placement import load_recap_invalidations
    invalidated = load_recap_invalidations(root)
    out, when = {}, {}
    try:
        listed = jobs.list_jobs(root)
    except (OSError, ValueError):
        return out
    for row in listed:
        if row.get('kind') != 'explain' or row.get('status') != 'applied':
            continue
        try:
            packet = jobs.read_input(root, row['job_id'])
            state = jobs.load(root, row['job_id'])
            anchor = packet.get('anchor') or {}
            if anchor.get('kind') != 'pillar':
                continue
            pillar_node = next(n['id'] for n in packet['nodes'] if n['kind'] == 'pillar')
            text = next(r.get('recap') for r in jobs.artifact(root, state, 'candidate')['nodes']
                        if r.get('id') == pillar_node)
        except (OSError, ValueError, KeyError, StopIteration):
            continue
        key = (anchor.get('domain'), anchor.get('pillar'))
        updated_at = state.get('updated_at', '')
        inv_at = invalidated.get(key)
        if inv_at and updated_at:
            try:
                u_dt = datetime.fromisoformat(updated_at.replace('Z', '+00:00'))
                i_dt = datetime.fromisoformat(inv_at.replace('Z', '+00:00'))
                if u_dt <= i_dt:
                    continue
            except ValueError:
                if updated_at <= inv_at:
                    continue
        elif inv_at:
            continue
        if text and updated_at >= when.get(key, ''):
            from .explain import MARKER
            titles = {n['id']: n.get('title') for n in packet['nodes']}
            names = {r['id']: r.get('title') for r in jobs.artifact(root, state, 'candidate')['nodes'] if r.get('title')}
            quote = labels.explain()['quote']
            out[key] = MARKER.sub(lambda m: quote % (names.get(m.group(1)) or titles.get(m.group(1)) or m.group(1)), text)
            when[key] = updated_at
    return out


def review_projection(snapshot, today: date, *, extra_targets=(), generated_at=None,
                      reads=None) -> Projection:
    """Today's review page from the review registry: the same due and new cards as `sb review queue`."""
    from . import reviews
    reads = {} if reads is None else reads
    lay = _layout(snapshot)
    now = review_time(today)
    queue = reviews.queue(snapshot.root, now, snapshot=snapshot)
    due = [{'id': r['id'], 'title': r['title'], 'path': r['path'][:-3], 'domain': r['domain'],
            'due': reviews.local_day(r['due'], now.tzinfo),
            **({'scope_domain': r['scope_domain']} if r.get('scope_domain') else {}),
            **({'overlap_notice': r['overlap_notice']} if r.get('overlap_notice') else {}),
            **({'reviewed_in_other_domains_today': r['reviewed_in_other_domains_today']}
               if r.get('reviewed_in_other_domains_today') else {})}
           for r in queue['cards'] if r['kind'] == 'due']
    new = [{'id': r['id'], 'title': r['title'], 'path': r['path'][:-3], 'domain': r['domain'],
            **({'scope_domain': r['scope_domain']} if r.get('scope_domain') else {}),
            **({'overlap_notice': r['overlap_notice']} if r.get('overlap_notice') else {}),
            **({'reviewed_in_other_domains_today': r['reviewed_in_other_domains_today']}
               if r.get('reviewed_in_other_domains_today') else {})}
           for r in queue['cards'] if r['kind'] == 'new']
    buried = list(queue.get('buried_cross_domain') or ())
    cycles = queue['prerequisite_cycles']
    issues = ([{'code': 'learning_order_cycle', 'groups': cycles['groups'], 'cards': cycles['cards'],
                'queue_breaks': queue['cycle_breaks'],
                'detail': f'{cycles["groups"]} groups of cards ({cycles["cards"]} cards in all) have prerequisite links '
                          'that lead back to themselves; to get past them, the queue took '
                          f'{queue["cycle_breaks"]} not-yet-learned cards out of prerequisite order. '
                          'sb refresh lists the groups.'}]
              if queue['cycle_breaks'] else [])
    counts = {'scanned': len(snapshot.cards), 'due': len(due), 'new': len(new),
              'new_available': queue['new_available'], 'new_quota': queue['new_quota'],
              'buried_cross_domain': len(buried)}
    state = {'date': today.isoformat(), 'source': 'review registry', 'due': due, 'new': new,
             'buried_cross_domain': buried,
             'counts': counts, 'issues': issues, 'generated_by': 'secondbrain'}
    from . import membership, pointers as pointer_store
    ptr_rows = pointer_store.load(snapshot.root) if snapshot.root is not None else []
    multi_domain_ids = {
        cid for cid in snapshot.cards
        if len(membership.domains_of(cid, snapshot, ptr_rows)) > 1
    }
    T = labels.pages()
    lines = ['---', f'date: {today.isoformat()}', 'generated_by: secondbrain', '---', '',
             T['review_title'].format(date=today.isoformat()), '',
             T['review_intro'], '', f'[[{lay.home[:-3]}|{T["back_home"]}]]', '']
    for title, rows, label in [(T['due_cards'], due, 'due'), (T['new_today'], new, None)]:
        lines.extend([f'## {title}', ''])
        for r in rows:
            detail = f' · {r[label]}' if label else ''
            scope_dom = r.get('scope_domain') or (r['domain'] if r['id'] in multi_domain_ids else None)
            scope_str = (
                f' · {T["scope_perspective"].format(domain=membership.domain_display_name(snapshot, scope_dom))}'
                if scope_dom and (scope_dom != r['domain'] or r['id'] in multi_domain_ids)
                else ''
            )
            other = (
                f' · {T["reviewed_other_domains"].format(domains=T["domain_sep"].join(membership.domain_display_name(snapshot, d) for d in r["reviewed_in_other_domains_today"]))}'
                if r.get('reviewed_in_other_domains_today') else ''
            )
            notice = f' · _{r["overlap_notice"]}_' if r.get('overlap_notice') else ''
            lines.append(f'- [[{r["path"]}|{r["title"]}]]{detail}{scope_str}{other}{notice}')
        if not rows:
            lines.append(T['none'])
        lines.append('')
    if buried:
        lines.extend([T['buried_cross_domain_note'].format(n=len(buried)), ''])
    lines.extend([T['new_left'].format(available=queue['new_available'], n=len(new), date=today.isoformat(),
                                       hour=reviews.day_start_hour()), ''])
    back = back_up(snapshot, [r['id'] for r in due + new], T)
    if back:
        lines.extend([f"## {T['back_up']}", '', T['back_up_intro'], '', *back, ''])
    trend = []
    for i in range(6, -1, -1):
        rel = f'{lay.projections}/review_state_{(today - timedelta(days=i)).isoformat()}.json'
        old = _read(snapshot.root, rel, reads)
        value = state if i == 0 else json.loads(old) if old else None
        if value:
            # older pages stored Spaced Repetition counts as due_notes / due_inline
            count = len(value.get('due', value.get('due_notes', []))) + len(value.get('due_inline', []))
            trend.append({'date': (today - timedelta(days=i)).isoformat(), 'due_count': count})
    known = {c.path.removesuffix('.md') for c in snapshot.cards.values()}
    known.update(str(p).removesuffix('.md') for p in extra_targets)
    stems = {Path(p).name for p in known}
    broken = []
    for target in re.findall(r'\[\[([^\]|#]+)', '\n'.join(lines)):
        target = target.removesuffix('.md')
        rel = target + '.md'
        raw = _read(snapshot.root, rel, reads)
        exists = raw is not None
        if target not in known and Path(target).name not in stems and not exists:
            broken.append(target)
    site = {'date': today.isoformat(),
            'generated_at': generated_at or datetime.now().astimezone().isoformat(timespec='seconds'),
            'broken_links': len(broken), 'broken_links_measured': True, 'broken_links_scope': 'review_page',
            'due_count': len(due), 'new_count': len(new),
            'due_top': [{'title': x['title'], 'due': x['due']} for x in due[:10]], 'trend_7d': trend}
    return Projection({review_page(lay, today): '\n'.join(lines).encode(),
                       f'{lay.projections}/review_state_{today}.json': jobs.encoded(state),
                       f'{lay.projections}/kb_review.json': jobs.encoded(site)}, counts, issues)


def entry_projection(snapshot, today: date, *, final_paths=(), removed_paths=(), reads=None,
                     conflicts: int | None = None) -> Projection:
    """HOME and the generated blocks of the entry docs.

    ``snapshot`` is the vault as the current write leaves it; ``final_paths``
    and ``removed_paths`` are the files that write creates and removes, so the
    folder table counts the same state as the card count. ``conflicts`` is the
    number of open conflicts when the write records new ones; otherwise they
    are counted from the conflict record on disk, as `sb status` does.
    """
    from . import membership
    reads = {} if reads is None else reads
    lay = _layout(snapshot)
    all_members = membership.members(snapshot)
    member_ids_by_domain: dict[str, set[str]] = {}
    ptr_ids_by_domain: dict[str, set[str]] = {}
    for m in all_members:
        member_ids_by_domain.setdefault(m.domain, set()).add(m.card_id)
        if m.via == 'pointer':
            ptr_ids_by_domain.setdefault(m.domain, set()).add(m.card_id)
    counts = Counter({d: len(ids) for d, ids in member_ids_by_domain.items()})
    ptr_counts = Counter({d: len(ids) for d, ids in ptr_ids_by_domain.items()})
    missing = sum(not c.fm.get('pillar') or not c.fm.get('topic') for c in snapshot.cards.values())
    catalog = snapshot.catalog
    directory_counts = _directory_counts(snapshot.root, final_paths, removed_paths)
    T = labels.pages()
    rows = [T['inventory'].format(date=today, cards=len(snapshot.cards), domains=len(catalog['domains']),
                                  missing=missing), '', *T['track_table']]
    def _dom_cell(d: str) -> str:
        if ptr_counts[d] > 0:
            return T['domain_cell_pointers'].format(domain=d, total=counts[d], ptrs=ptr_counts[d])
        return f'{d} {counts[d]}'
    for track in catalog['tracks']:
        rows.append(f'| {track["title"]} | ' + T['domain_sep'].join(_dom_cell(d) for d in track['domains']) + ' |')
    rows += ['', T['dirs_title'], '', *T['dirs_table']]
    rows += [f'| `{d}/` | {directory_counts[d]:,} |' for d in directory_counts]
    rows += ['', T['stats_note']]
    stats = '\n'.join(rows)
    from .reviews import available as reviews_available
    page = review_page(lay, today)
    # link the day's review page only when it exists or this write makes it, so the link resolves;
    # otherwise name the command that makes the page and rewrites this line (`sb daily`)
    made = page in set(final_paths) or (snapshot.root is not None and (snapshot.root / page).is_file())
    if made:
        review_line = T['review_link'].format(review=page[:-3], date=today.isoformat())
    elif reviews_available():
        review_line = T['review_missing'].format(date=today.isoformat())
    else:
        review_line = T['review_no_extra'].format(install=labels.install_hint('review', labels.language()))
    home = [line.format(inbox=lay.inbox, review_link=review_line) for line in T['home']]
    from .moc import org_link, org_link_at_top
    # link the organisation page only when it exists or this write makes it (`sb refresh` writes it with the map
    # pages), so the link resolves; HOME links it from its next write after that
    org = lay.organisation in set(final_paths) or (snapshot.root is not None
                                                   and (snapshot.root / lay.organisation).is_file())
    if org and org_link_at_top():
        home[2:2] = [org_link(lay), '']  # under the title: the organisation page, read first
    waiting = sum(c.fm.get('status') == 'needs-review' for c in snapshot.cards.values())
    if conflicts is None:
        from .pipelines.ingest import open_conflicts
        conflicts = len(open_conflicts(snapshot.root, snapshot)) if snapshot.root is not None else 0
    # both wait for the owner: needs-review cards never reach the review queue, conflicts are never settled by sb
    step = 4  # after the three steps every HOME has
    for key, n in (('needs_review', waiting), ('conflicts', conflicts)):
        if n:
            home.append(T[key].format(i=step, n=n))
            step += 1
    home.append('')
    if lay.entry_docs:
        home += [' · '.join(f'[[{name[:-3]}]]' for name in lay.entry_docs), '']
    home += [T['domains_title'], '']
    from . import guide
    scopes = guide.home_view((getattr(snapshot, 'guides', None) or {}).get('home') or {},
                             guide.shapes(snapshot)) if (getattr(snapshot, 'guides', None) or {}).get('home') else {}
    G = labels.guide()
    seen = set()
    for track in catalog['tracks']:  # a track is a group of the domains entry, one heading level below it
        home.extend([f'### {track["title"]}', ''])
        for d in track['domains']:
            title = catalog['domains'][d]['moc']
            if title not in seen:
                seen.add(title)
                moc_doms = [x for x, m in catalog['domains'].items() if m['moc'] == title]
                unique_ids = set().union(*(member_ids_by_domain.get(x, set()) for x in moc_doms))
                home_ids = {c.id for c in snapshot.cards.values() if c.domain in moc_doms}
                ptr_n = len(unique_ids - home_ids)
                line = T['map_line'].format(path=f'{lay.mocs}/{title}', title=title, n=len(unique_ids))
                if ptr_n > 0:
                    line += T['map_line_pointers'].format(n=ptr_n)
                if title in scopes:
                    line += G['home_scope'] % scopes[title]
                home.append(line)
        home.append('')
    if org and not org_link_at_top():  # after the domains ([maps] organisation_link = "after")
        home += [org_link(lay), '']
    home += [T['stats_title'], '', stats, '', *T['maintenance']]
    files = {lay.home: '\n'.join(home).encode()}
    issues = []
    documents = []
    for name in lay.entry_docs:
        raw = _read(snapshot.root, name, reads)
        if raw is None:
            issues.append({'path': name, 'code': 'missing_document',
                           'detail': 'Document missing; its generated blocks were not refreshed'})
            continue
        try:
            text = raw.decode()
        except UnicodeDecodeError:
            issues.append({'path': name, 'code': 'invalid_document_encoding', 'detail': 'Document is not UTF-8; left unchanged'})
            continue
        for marker, allow_zero, code in [
                ('kb-stats', False, 'missing_or_duplicate_stats_markers'),
                ('secondbrain-entry', True, 'missing_or_duplicate_entry_markers'),
                ('kb-dirs', True, 'missing_or_duplicate_dirs_markers')]:
            valid, detail = _marker_status(text, marker, allow_zero=allow_zero)
            if not valid:
                issues.append({'path': name, 'code': code, 'detail': detail})
        documents.append((name, text))

    # Validate every document before producing any document bytes.  A malformed
    # peer must not allow a valid peer's controlled block to be persisted.
    marker_codes = {'missing_or_duplicate_stats_markers',
                    'missing_or_duplicate_entry_markers',
                    'missing_or_duplicate_dirs_markers'}
    if not any(issue['code'] in marker_codes for issue in issues):
        for name, text in documents:
            stats_pattern = r'(?s)(<!-- GENERATED:BEGIN kb-stats -->).*?(<!-- GENERATED:END kb-stats -->)'
            text = re.sub(stats_pattern, lambda m: m[1] + '\n' + T['stats_marker'] + '\n\n' + stats + '\n' + m[2],
                          text, count=1)
            dirs_pattern = r'(?s)(<!-- GENERATED:BEGIN kb-dirs -->).*?(<!-- GENERATED:END kb-dirs -->)'
            if re.search(dirs_pattern, text):
                dirs = list(T['dirs_live_table'])
                dirs += [f'| `{d}/` | {directory_counts[d]:,} |' for d in directory_counts]
                text = re.sub(dirs_pattern, lambda m: m[1] + '\n\n' + '\n'.join(dirs) + '\n\n' + m[2], text, count=1)
            migration = '\n'.join(entry_block()).encode()
            candidate = _replace_or_insert_entry(text.encode(), migration)
            _validate_generated_document(candidate, name)
            files[name] = candidate
    return Projection(files, {'cards': len(snapshot.cards), 'domains': len(catalog['domains']), 'directories': directory_counts}, issues)


def org_page(snapshot, lay=None) -> str:
    """The organisation page (``[layout] organisation``): how the engine organises the pages, from the template of
    :func:`secondbrain.labels.guide` with the lines of :mod:`secondbrain.pagelines`, then one line per map, with the
    latest split of its pillars as `sb guide` keeps it (why the new pillars are apart). No model writes it: it says
    what the engine does, which changes with the engine, not with the cards."""
    from . import pagelines
    lay = lay or _layout(snapshot)
    G = labels.guide()
    catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    titles = sorted({m['moc'] for m in (catalog.get('domains') or {}).values()
                     if isinstance(m, dict) and isinstance(m.get('moc'), str) and m['moc']})
    lines = [line.format(title=G['org_alias'], home=lay.home[:-3], fold=pagelines.FOLD_FROM,
                         group=pagelines.GROUP_ITEMS, map_items=pagelines.MAP_UNGROUPED_ITEMS,
                         home_items=pagelines.HOME_TRACK_ITEMS, split=pagelines.PILLAR_SPLIT_FROM)
             for line in G['org_page']]
    docs = (getattr(snapshot, 'guides', None) or {}).get('maps') or {}
    from .moc import _safe_segment
    for title in titles:
        line = G['org_map'].format(path=f'{lay.mocs}/{_safe_segment(title, "moc")}', title=title)
        splits = [(e['split'].get('at') or '', name, e['split'].get('apart') or '')
                  for name, e in sorted(((docs.get(title) or {}).get('pillars') or {}).items())
                  if isinstance(e, dict) and isinstance(e.get('split'), dict) and e['split'].get('apart')]
        if splits:
            latest = max(at for at, _n, _a in splits)
            line += G['org_split'].format(split=G['org_split_sep'].join(
                G['org_split_one'].format(name=n, apart=a) for at, n, a in splits if at == latest))
        lines.append(line)
    return '\n'.join(lines).rstrip('\n') + '\n'


def home_page(snapshot):
    """What the home page lists, as :mod:`secondbrain.pagelines` measures it: one group per track of the catalog,
    named by its title, its items the maps it lists (a map shared by several domains once, in the first track that
    names one of them, as :func:`entry_projection` writes it). ``None`` without a catalog with domains."""
    from .pagelines import Group, PageSpec
    catalog = snapshot.catalog if isinstance(snapshot.catalog, dict) else {}
    domains = catalog.get('domains') or {}
    if not domains:
        return None
    seen, groups = set(), []
    for track in catalog.get('tracks') or []:
        if not isinstance(track, dict):
            continue
        titles = []
        for d in track.get('domains') or []:
            title = (domains.get(d) or {}).get('moc') if isinstance(domains.get(d), dict) else None
            if title and title not in seen:
                seen.add(title)
                titles.append(title)
        groups.append(Group(str(track.get('title') or track.get('id') or ''), tuple(titles), 'track'))
    from . import layout as layouts
    lay = getattr(snapshot, 'layout', None) or (layouts.of(snapshot.root) if snapshot.root is not None
                                                else layouts.VaultLayout())
    return PageSpec('home', '', lay.home, tuple(domains), None, tuple(groups))


def _layout(snapshot):
    from . import layout as layouts
    return getattr(snapshot, 'layout', None) or layouts.of(snapshot.root)


def _merge_projections(projections):
    files, issues, metrics = {}, [], {}
    for projection in projections:
        for path, data in projection.files.items():
            if path in files:
                raise ValueError(f'Two projections write the same path: {path}')
            files[path] = data
        issues.extend(projection.issues)
        metrics.update(projection.metrics)
    return files, issues, metrics


def _projection_files(snapshot, today, *, reviews, entries, refresh_mocs=False, generated_at=None):
    from .reviews import available as reviews_available
    reads = {}
    lay = _layout(snapshot)
    skipped = []
    if reviews and entries and not reviews_available():
        # `sb daily` without the review extra: write HOME and the docs, say why the review page is missing.
        reviews = False
        skipped.append({'code': 'review_extra_missing',
                        'detail': f'The daily review page needs the review extra: {labels.install_hint("review")}'})
    moc = build_mocs(snapshot) if refresh_mocs else None
    review_targets = ({review_page(lay, today),
                       f'{lay.projections}/review_state_{today}.json',
                       f'{lay.projections}/kb_review.json'} if reviews else set())
    planned = set(moc.files) if moc else set()
    planned.update(review_targets)
    if entries:
        planned.add(lay.home)
    entry = entry_projection(snapshot, today, final_paths=planned, reads=reads) if entries else None
    entry_targets = set(entry.files) if entry else set()
    review = review_projection(snapshot, today,
                               extra_targets=tuple(sorted((set(moc.files) if moc else set()) |
                                                          entry_targets | review_targets)),
                               generated_at=generated_at, reads=reads) if reviews else None
    projections = [p for p in (moc, entry, review) if p is not None]
    files, issues, metrics = _merge_projections(projections)
    return files, skipped + issues, reads, metrics


def _projection_changes(root, files, reads):
    changes = []
    for rel, data in sorted(files.items()):
        before = reads.get(rel)
        if rel not in reads:
            before = read_bytes(root, rel)
            reads[rel] = before
        if before != data:
            from .store import Change
            changes.append(Change(rel, None if before is None else digest(before), data))
    return changes


def generate(root: Path, *, job_id: str, apply: bool = False, today: date | None = None,
             reviews: bool = True, entries: bool = True, refresh_mocs: bool | None = None,
             generated_at=None):
    """Preview or apply deterministic review/entry/MOC projections."""
    terminal = {'applied', 'published', 'partial', 'rolled_back'}
    existing = None
    frozen = None
    if apply:
        try:
            existing = jobs.load(root, job_id)
        except ValueError:
            pass
        if existing and existing.get('commit_intent') and existing.get('status') not in terminal:
            return jobs.resume_transaction(root, job_id)
        if existing and existing.get('status') in terminal:
            frozen = jobs.read_input(root, job_id)
            requested_kind = 'daily' if reviews and entries else ('today' if reviews else 'docs')
            requested_refresh = bool(refresh_mocs) if refresh_mocs is not None else False
            frozen_options = frozen.get('options') or {'reviews': True, 'entries': True}
            if (frozen.get('projection') != requested_kind or
                    bool(frozen_options.get('reviews', True)) != bool(reviews) or
                    bool(frozen_options.get('entries', True)) != bool(entries) or
                    (today is not None and frozen.get('date') != today.isoformat()) or
                    bool(frozen_options.get('refresh_mocs', False)) != requested_refresh or
                    (generated_at is not None and frozen.get('generated_at') != generated_at)):
                raise Conflict('This job id is already bound to other input')
            return jobs.resume_transaction(root, job_id) or existing
        if existing and existing.get('status') == 'prepared' and not existing.get('commit_intent'):
            # Read the durable packet before making a fresh clock value or calling
            # create; this makes a same-argv retry replay the prepared plan.
            frozen = jobs.read_input(root, job_id)
            requested_kind = 'daily' if reviews and entries else ('today' if reviews else 'docs')
            if frozen.get('projection') != requested_kind:
                raise Conflict('The prepared job is for another projection kind; not rebuilding its input')
            frozen_options = frozen.get('options') or {'reviews': True, 'entries': True}
            requested_options = {'reviews': reviews, 'entries': entries}
            if refresh_mocs is not None:
                requested_options['refresh_mocs'] = bool(refresh_mocs)
            for key, value in requested_options.items():
                if bool(frozen_options.get(key, False)) != bool(value):
                    raise Conflict('The prepared job has other options; not rebuilding its input')
            if today is not None and frozen.get('date') != today.isoformat():
                raise Conflict('The prepared job has another date; not rebuilding its input')
            if generated_at is not None and frozen.get('generated_at') != generated_at:
                raise Conflict('The prepared job has another generated_at; not rebuilding its input')
            today = date.fromisoformat(frozen['date'])
            generated_at = frozen.get('generated_at') or datetime.now().astimezone().isoformat(timespec='seconds')
            refresh_mocs = bool(frozen_options.get('refresh_mocs', False))

    s = read_snapshot(root)
    writable_snapshot(s)
    # one day for every generated page: the review day, as `sb review queue` counts it
    today = today or current_day()
    generated_at = generated_at or datetime.now().astimezone().isoformat(timespec='seconds')
    refresh_mocs = bool(refresh_mocs)
    sub_kind = 'daily' if reviews and entries else ('today' if reviews else 'docs')
    packet = {'kind': jobs.PROJECTION_KIND, 'projection': sub_kind, 'date': today.isoformat(),
              'generated_at': generated_at,
              'options': {'reviews': reviews, 'entries': entries},
              'snapshot_fingerprint': s.fingerprint}
    if refresh_mocs:
        packet['options']['refresh_mocs'] = True
    if not apply:
        files, issues, reads, _ = _projection_files(s, today, reviews=reviews, entries=entries,
                                                     refresh_mocs=refresh_mocs, generated_at=generated_at)
        changes = _projection_changes(root, files, reads)
        return {'status': 'planned', 'date': str(today), 'paths': list(files),
                'changed_files': len(changes), 'issues': issues}

    if frozen is None:
        state = jobs.create(root, job_id, jobs.PROJECTION_KIND, packet)
        if state.get('commit_intent') or state['status'] != 'prepared':
            return jobs.resume_transaction(root, job_id) or state
        frozen = jobs.read_input(root, job_id)
    if frozen.get('snapshot_fingerprint') and frozen['snapshot_fingerprint'] != s.fingerprint:
        raise Conflict('The vault changed since the job was prepared (snapshot fingerprint); not rebuilding its input')
    # Existing prepared input is authoritative; never rebuild it with new options.
    today = date.fromisoformat(frozen['date'])
    generated_at = frozen.get('generated_at') or generated_at
    options = frozen.get('options') or {'reviews': True, 'entries': True, 'refresh_mocs': False}
    files, issues, reads, _ = _projection_files(s, today, reviews=options.get('reviews', True),
                                                 entries=options.get('entries', True),
                                                 refresh_mocs=options.get('refresh_mocs', False),
                                                 generated_at=generated_at)
    changes = _projection_changes(root, files, reads)
    checks = snapshot_checks(s, changes)
    _record_checks(checks, reads, exclude={c.relative_path for c in changes})
    result = {'status': 'applied', 'date': str(today), 'paths': [c.relative_path for c in changes],
              'changed_files': len(changes), 'issues': issues}
    return jobs.freeze_projection(root, job_id, changes, checks=checks, result=result)
