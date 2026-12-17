"""Small shared service used by terminal commands and the MCP adapter."""
from __future__ import annotations

import json
import uuid
from collections import Counter
from pathlib import Path

from . import classification, jobs
from .catalog import validate_catalog
from .store import Change, apply_changes, digest, read_bytes, read_state
from .vault import card_packet, read_snapshot


#: Why an item waits for the owner (the design's ``owner_reason``); the first two can be on a card.
OWNER_REASONS = ('source_unclear', 'possible_repeat', 'dangling_link', 'conflict', 'pending', 'needs_taxonomy')
CARD_REASONS = OWNER_REASONS[:3]
#: The job kinds of the maintenance commands (`sb classify`, `sb curate`, `sb relocate`, `sb domain create`).
MAINTENANCE_KINDS = ('classification', 'curation', 'relocation', 'domcreate')


class Service:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        self._snapshot = None

    def snapshot(self):
        # One full, immutable read view per MCP process. Writes always reread.
        if self._snapshot is None:
            self._snapshot = read_snapshot(self.root)
        return self._snapshot

    def status(self, job_id: str | None = None):
        if job_id:
            return jobs.load(self.root, job_id)
        s = self.snapshot()
        missing = Counter(c.domain for c in s.cards.values()
                          if not c.fm.get('pillar') or not c.fm.get('topic'))
        from . import inbox, reviews
        from . import layout as layouts
        from .moc import build_mocs
        items = inbox.scan(self.root)
        inbox_counts = Counter(item['status'] for item in items)
        try:
            review = reviews.status(self.root, reviews.now_local())['totals']
        except (ValueError, OSError) as exc:
            review = {'unavailable': str(exc)}
        issues, map_issues = list(s.issues), Counter()
        if s.catalog:
            try:
                validate_catalog(s.catalog)
            except ValueError as exc:
                issues.append({'code': 'catalog_invalid', 'path': layouts.of(self.root).catalog, 'detail': str(exc)})
            else:  # what `sb refresh` reports about the maps (counts only; it lists each one)
                map_issues = Counter(i['code'] for i in build_mocs(s).issues)
        from .pipelines.ingest import open_conflicts
        from .pagelines import GROUP_ITEMS, HEADINGS, MAP_UNGROUPED_ITEMS, PILLAR_SPLIT_FROM, UNGROUPED_ITEMS, hints
        from . import bridges
        conflicts = open_conflicts(self.root, s)
        waiting = self.needs_review()
        owner = Counter(i['owner_reason'] for i in self.owner_items(scanned=items, conflicts=conflicts))
        from . import pointers as pointer_store
        ptr_rows = pointer_store.load(self.root)
        page_hints = hints(s, ptr_rows)
        cross = bridges.report(s.cards, ptr_rows)
        # whether a bridge can be strong at all: a catalog without the strong type writes every bridge weak
        cross['strong_type'] = bool(bridges.declared(s.catalog or {})['strong'])
        from .regroup import lookup as regroup_lookup
        for h in page_hints['over_line']:  # a page past a line: the regroup result, or the sb regroup command
            h.update(regroup_lookup(self.root, s, h, ptr_rows))
        from . import guide, split_hints
        guide_report = guide.report(s, ptr_rows)
        hints_report = split_hints.report(s)
        return {'cards': len(s.cards), 'missing_classification': sum(missing.values()),
                'owner_items': {r: owner[r] for r in OWNER_REASONS if owner[r]},
                **({'owner_items_hint': 'what waits for you, one list: sb status --owner-items'} if owner else {}),
                'pages': {'over_line': page_hints['over_line'], 'retire': page_hints['retire'],
                          'balance': page_hints['balance']},
                **({'pages_hint': f'map pages past a line (unheaded pillar page > {UNGROUPED_ITEMS} items or map page > '
                                  f'{MAP_UNGROUPED_ITEMS} pillars, > {HEADINGS} '
                                  f'headings, a heading over > {GROUP_ITEMS} items, or a pillar of > '
                                  f'{PILLAR_SPLIT_FROM} cards): `sb regroup --apply` sections the page first, and '
                                  'splits a pillar by content (each new pillar says why it is apart from its siblings) '
                                  'or carves a new domain only when the content is two subjects or sections cannot '
                                  'hold it, and the new names pass the smell check; or it records keep with when to '
                                  'look again. The home page past its line: `sb regroup --home`'}
                   if page_hints['over_line'] else {}),
                **({'retire_hint': 'empty sections, pillar groups or pillars: `sb regroup --retire --apply` '
                                   'removes them'} if page_hints['retire'] else {}),
                # the texts `sb guide` writes for the pages: how many are out of date or never written, and which
                'guide': guide_report,
                **({'guide_hint': 'texts on the map pages and HOME out of date or not written yet: `sb guide '
                                  '--apply` writes only those (`sb guide --scan` lists them); until then the pages '
                                  'show the pillars without them'} if guide_report['stale'] else {}),
                **({'guide_unresolved_hint': 'texts the reviewer still revised after the repair rounds are kept '
                                             'off the pages: `sb guide --all --apply` (with --domain or --pillar) '
                                             'tries them again'} if guide_report['unresolved'] else {}),
                # the owner's hints for regroup splits, when the vault has the file: the terms found nowhere
                **({'regroup_hints': hints_report} if hints_report is not None else {}),
                **({'regroup_hints_hint': 'terms of the regroup hints file that no section name and no card title '
                                          'holds: they bind no split until a page holds them; check the spelling'}
                   if hints_report and (hints_report['not_found'] or hints_report['unread']) else {}),
                **({'regroup_hints_title_hint': 'a term of the regroup hints file names cards by their title on a page '
                                                'where no section name holds it (`by: title` in regroup_hints.terms): '
                                                'a split of that page has to keep those cards as the hint says. To '
                                                'bind only sections, write the term as the section is named'}
                   if split_hints.by_title(hints_report) else {}),
                'missing_by_domain': dict(sorted(missing.items())), 'issues': issues,
                'map_issues': dict(sorted(map_issues.items())),
                **({'map_issues_hint': 'sb refresh lists each one'} if map_issues else {}),
                'snapshot_fingerprint': s.fingerprint, 'inbox': dict(sorted(inbox_counts.items())),
                'pending_items': sum(i.get('pending') or 0 for i in items if i['status'] == 'partial'),
                'conflicts': conflicts,
                # the same concept standing in two domains: bridges written between the two cards, and the
                # cross-domain pairs that share a cheap key and have no bridge yet (a merge check judges each)
                'cross_domain': cross,
                **({'cross_domain_hint': 'cards of two domains that may be the same concept: the ingest merge check '
                                         'decides it in one place (bridges.settle) -- the same concept gets one '
                                         'description and a pointer on the other domain\'s pillar page, a close one '
                                         'gets a narrow card joined by a strong bridge (same_concept_as, or '
                                         'similar_to when the catalog declares no strong type)'}
                   if cross['candidates'] else {}),
                **({'cross_domain_strong_hint': 'the catalog declares no strong bridge type, so every bridge is '
                                                'weak (similar_to) and one concept in two domains reads like two '
                                                'alike ones: `sb bridges --upgrade --apply` adds same_concept_as '
                                                '(`sb bridges --undo --apply` takes it back)'}
                   if not cross['strong_type'] and len((s.catalog or {}).get('domains') or {}) > 1 else {}),
                'needs_review': len(waiting),
                **({'needs_review_hint': 'these cards stay out of the review queue until their status is confirmed; '
                                         'sb status --needs-review lists them'} if waiting else {}),
                'state_dir': _state_size(self.root),
                **({'conflicts_hint': 'new and existing cards disagree here; each stays listed until the existing '
                                      f'card\'s text changes ({layouts.of(self.root).conflicts})'} if conflicts else {}),
                'review': review, 'jobs': jobs.list_jobs(self.root)}

    def owner_items(self, *, scanned=None, conflicts=None) -> list[dict]:
        """Everything that waits for the owner, one list; each item has its ``owner_reason`` (:data:`OWNER_REASONS`).

        Derived, not stored: needs-review cards by the reasons on them (``source_unclear``, ``possible_repeat``;
        a card marked before reasons were recorded counts as ``source_unclear``), open conflicts (``conflict``),
        and from the latest job of each partly written source its pending items (``pending``) and its passages
        and refused new topics that need a place in the taxonomy (``needs_taxonomy``); and the paragraphs of the
        latest export of each article that its review or its program check still did not pass when the repair
        rounds ran out (``pending``, ``kind: export_paragraph``; the article marks them too); the maintenance jobs
        that stopped to wait for the owner (``pending``, ``kind: maintenance_job``); the errors of the program
        while it read or checked an answer, or read the answers a job took (``pending``, ``kind: program_error``);
        and the jobs the program stopped on purpose (``pending``, ``kind: job_stopped``).
        """
        from . import inbox
        from .pipelines.ingest import open_conflicts
        s = self.snapshot()
        items = []
        waiting = {c.id for c in s.cards.values() if c.fm.get('status') == 'needs-review'}
        why = self._not_merged(waiting) if waiting else {}
        for c in sorted(s.cards.values(), key=lambda c: c.path):
            if c.fm.get('status') != 'needs-review':
                continue
            reasons = c.fm.get('review_reason') or []
            reasons = [reasons] if isinstance(reasons, str) else [r for r in reasons if isinstance(r, str)]
            card = {'id': c.id, 'title': c.title, 'path': c.path, **({'detail': why[c.id]} if c.id in why else {})}
            for reason in [r for r in reasons if r in CARD_REASONS] or ['source_unclear']:
                items.append({'owner_reason': reason, **card,
                              **({} if reasons else {'detail': 'marked needs-review with no reason recorded'})})
        for row in open_conflicts(self.root, s) if conflicts is None else conflicts:
            items.append({'owner_reason': 'conflict', **row})
        for source in inbox.scan(self.root) if scanned is None else scanned:
            if source['status'] != 'partial':
                continue
            where = {'source': source['name'], 'job_id': source['job_id']}
            try:
                job = jobs.load(self.root, source['job_id'])
            except (ValueError, OSError):
                items.append({'owner_reason': 'pending', **where, 'count': source.get('pending'),
                              'detail': 'the job record is gone; sb ingest --retry starts from the source'})
                continue
            items += [{'owner_reason': 'pending', **where, **row} for row in job.get('pending') or []]
            items += [{'owner_reason': 'needs_taxonomy', 'kind': 'passage', **where, **row}
                      for row in job.get('needs_taxonomy') or []]
            items += [{'owner_reason': 'needs_taxonomy', 'kind': 'refused_topic', **where, **row}
                      for row in job.get('refused_topics') or []]
        return items + self._export_items() + self._stopped_jobs() + self._program_errors()

    def _stopped_jobs(self) -> list[dict]:
        """The maintenance jobs that stopped to wait for the owner (``escalation_required``: an answer kept failing
        the program's checks, or the repair rounds ran out): the job, its kind, the step that stopped and why. Only
        the newest job of each operation counts (a later run of it replaces the one before); a classification's
        revision job is shown through the job it revises."""
        states = []
        for entry in jobs.list_jobs(self.root):
            if entry.get('kind') not in MAINTENANCE_KINDS:
                continue
            try:
                states.append(jobs.load(self.root, entry['job_id']))
            except (ValueError, OSError):
                continue
        children = {s.get('repair_child') for s in states}
        newest: dict = {}
        for s in states:
            group = jobs._prune_group(s)
            if s['job_id'] not in children and (s.get('created_at') or '') >= (newest.get(group) or {}).get(
                    'created_at', ''):
                newest[group] = s
        return [{'owner_reason': 'pending', 'kind': 'maintenance_job', 'job_id': s['job_id'], 'job_kind': s['kind'],
                 'step': s.get('escalation_step'), 'reason': s.get('escalation_reason'),
                 'detail': f'sb job show {s["job_id"]} shows its answers and reasons; running the command again '
                           'starts a new job, which takes its place here'}
                for s in sorted(newest.values(), key=lambda s: s['job_id']) if s.get('escalation_required')]

    def _program_errors(self) -> list[dict]:
        """The errors of the program while it read or checked an answer (``program_errors`` of a job, kept by the
        gate in :mod:`secondbrain.jobs`), one item per job, slot, role and step with how many times and the last
        error: the answer was counted as refused, and asking again will not help until the program is fixed. Only
        the newest job of each source or operation counts."""
        newest: dict = {}
        for entry in jobs.list_jobs(self.root):
            if entry.get('status') in (None, 'unreadable', 'archived') or entry.get('kind') == 'transaction':
                continue
            try:
                state = jobs.load(self.root, entry['job_id'])
            except (ValueError, OSError):
                continue
            group = jobs._prune_group(state)
            if (state.get('created_at') or '') >= (newest.get(group) or {}).get('created_at', ''):
                newest[group] = state
        items = []
        for state in sorted(newest.values(), key=lambda s: s['job_id']):
            seen: dict = {}
            for row in state.get('program_errors') or []:
                key = (row.get('slot'), row.get('role'), row.get('step'))
                seen[key] = {'owner_reason': 'pending', 'kind': 'program_error', 'job_id': state['job_id'],
                             'job_kind': state.get('kind'), 'slot': key[0], 'role': key[1], 'step': key[2],
                             'error': row.get('type'), 'message': row.get('message'), 'run_id': row.get('run_id'),
                             **({'stage': row['stage']} if row.get('stage') else {}),
                             'times': seen.get(key, {}).get('times', 0) + 1,
                             'detail': 'the program failed while it read or checked an answer; the answer was '
                                       'counted as refused, and asking again will not help until the program is '
                                       'fixed' if key[1] else
                                       'the program failed while it read the answers the job took, and no one '
                                       'answer is to blame; the job waits for you until the program is fixed'}
            items += list(seen.values())
            items += [{'owner_reason': 'pending', 'kind': 'job_stopped', 'job_id': state['job_id'],
                       'job_kind': state.get('kind'), 'error': row.get('type'), 'message': row.get('message'),
                       'times': row.get('times', 1),
                       'detail': 'the program stopped the job on purpose and waits for you (see the message)'}
                      for row in state.get('halts') or []]
        return items

    def _not_merged(self, ids: set) -> dict:
        """``{id: why}`` for the needs-review cards an ingest job wrote next to the existing card they extend: why
        that card did not take them (its patch was held, decision D-20, or the card cannot take a patch)."""
        out: dict = {}
        for entry in jobs.list_jobs(self.root):
            if entry.get('kind') != 'ingest' or entry.get('status') not in {'applied', 'partial'}:
                continue
            try:
                rows = jobs.load(self.root, entry['job_id']).get('needs_review') or []
            except (ValueError, OSError):
                continue
            out.update({r['id']: r['not_merged'] for r in rows if isinstance(r, dict) and r.get('id') in ids
                        and r.get('not_merged') and r['id'] not in out})
        return out

    def _export_items(self) -> list[dict]:
        """The flagged paragraphs of the latest finished export of each article (and tag)."""
        latest: dict = {}
        for entry in jobs.list_jobs(self.root):
            if entry.get('kind') != 'export' or entry.get('status') != 'complete':
                continue
            state = jobs.load(self.root, entry['job_id'])
            report = state.get('report') or {}
            key = (str(report.get('moc')), str(report.get('tag') or ''))
            if key not in latest or (state.get('updated_at') or '') > (latest[key].get('updated_at') or ''):
                latest[key] = state
        items = []
        for key in sorted(latest):
            state = latest[key]
            for row in (state.get('report') or {}).get('flagged') or []:
                items.append({'owner_reason': 'pending', 'kind': 'export_paragraph', 'article': key[0],
                              'job_id': state['job_id'], 'file': (state.get('files') or {}).get('markdown'), **row})
        return items

    def needs_review(self) -> list[dict]:
        """Every card marked ``status: needs-review``; the review queue leaves them out until they are confirmed."""
        return [{'id': c.id, 'title': c.title, 'path': c.path}
                for c in sorted(self.snapshot().cards.values(), key=lambda c: c.path)
                if c.fm.get('status') == 'needs-review']

    def job_show(self, job_id: str) -> dict:
        state = jobs.load(self.root, job_id)
        if state.get('status') == 'archived':  # run records keep the original job id
            return state
        return {**state, 'run_records': jobs.list_runs(self.root, job_id)}

    def job_packet(self, job_id: str, role: str, chunk: str | None = None) -> dict:
        """Create the next run for ``role`` and return its hand-off (packet file, run id, submit command)."""
        from .executors.host import HostExecutor
        host = HostExecutor.for_vault(self.root)
        if jobs.load(self.root, job_id)['kind'] == 'ingest':
            from .pipelines.ingest import packet_for
            return packet_for(self.root, job_id, role=role, chunk=chunk, executor=host)
        from .runner import run_job
        result = run_job(self.root, job_id, producer=host, reviewer=host, apply=False)
        if result.get('status') != 'awaiting_submission':
            raise ValueError('No model step is due for this job')
        return result['handoff']

    def job_advance(self, job_id: str, *, producer, reviewer, apply: bool = True) -> dict:
        """Run every step that can run now; writes knowledge when the gate passes and ``apply``."""
        kind = jobs.load(self.root, job_id)['kind']
        self._snapshot = None
        if kind == 'ingest':
            from .pipelines.ingest import advance
            return advance(self.root, job_id, producer=producer, reviewer=reviewer, apply=apply)
        if kind == 'export':
            from .export.pipeline import advance as advance_export
            from .export.checks import NodeMathJax
            return advance_export(self.root, job_id, producer=producer, reviewer=reviewer,
                                  checker=NodeMathJax.from_env())
        if kind == 'classification-batch':
            from .backlog import run as run_batch
            return run_batch(self.root, job_id, producer=producer, reviewer=reviewer, apply=apply)
        from .runner import run_job
        return run_job(self.root, job_id, producer=producer, reviewer=reviewer, apply=apply)

    def read_cards(self, ids: list[str]):
        if len(ids) > 50 or len(ids) != len(set(ids)):
            raise ValueError('read 1-50 distinct card ids at a time')
        s = self.snapshot()
        if any(i not in s.cards for i in ids):
            raise ValueError('unknown card id')
        return [card_packet(s.cards[i]) for i in ids]

    def read_task(self, job_id: str, part: str = 'overview', offset: int = 0, limit: int = 20):
        packet = jobs.read_input(self.root, job_id)
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError('offset must be >= 0 and limit 1-100')
        if part == 'overview':
            return {k: v for k, v in packet.items() if k not in {'cards', 'taxonomy', 'catalog', 'source', 'neighbors',
                                                                  'candidates', 'repair_feedback'}} | {
                'card_count': len(packet.get('cards', []))}
        if part == 'cards':
            cards = packet.get('cards', [])
            return {'total': len(cards), 'offset': offset, 'cards': cards[offset:offset + limit]}
        if part in {'candidates', 'neighbors'}:  # `neighbors`: the old name, read for one version
            return _candidates_part(packet)
        if part in {'taxonomy', 'catalog'}:
            if part not in packet:
                raise ValueError(f'this {packet["kind"]} job has no {part} part')
            return packet[part]
        if part in {'candidate', 'review'}:
            return jobs.artifact(self.root, jobs.load(self.root, job_id), part)
        raise ValueError('part must be overview, cards, taxonomy, catalog, candidates, candidate or review')

    def search(self, query: str, limit: int = 12):
        from .index import search
        if not query.strip() or not 1 <= limit <= 50:
            raise ValueError('query must not be empty and limit must be 1-50')
        return search(self.root, self.snapshot(), query, limit=limit)

    def submit(self, job_id: str, payload=None, *, role: str, run_id: str, model: str | None = None,
               raw: bytes | None = None):
        """Submit a host-mode run's answer, an object (``payload``) or a file's bytes (``raw``), through the one entry
        point (:func:`jobs.receive`): checked, counted when refused, never written to knowledge."""
        source = {'raw': raw} if raw is not None else {'answer': payload}
        return jobs.receive(self.root, job_id, run_id, role=role, model_reported=model,
                            attestation='self_reported', **source)


def _state_size(root: Path) -> dict:
    """Where the vault's job records and caches are, how large each part is, and what `sb job prune` can free."""
    import os
    from .store import state_root
    try:
        base = state_root(root)
    except ValueError as exc:
        return {'error': str(exc)}
    parts: Counter = Counter()
    for folder, _, names in os.walk(base):
        top = os.path.relpath(folder, base).split(os.sep)[0]
        for name in names:
            try:
                parts[name if top == '.' else top] += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass

    def mb(size):
        return round(size / 1e6, 1)
    try:
        prunable = jobs.prune(root)['mb']
    except (OSError, ValueError):
        prunable = None
    cache, records = parts.get('cache', 0), parts.get('jobs', 0)
    if cache >= records:  # drill 3: 99 of 181 MB, while sb job prune found nothing
        hint = (f'most of it is the parse cache and search index (cache/, {mb(cache)} MB); they grow with the '
                'vault and are rebuilt when missing, so nothing there needs cleaning up')
    else:
        hint = f'most of it is job records (jobs/, {mb(records)} MB)'
    if prunable:
        hint += f'; sb job prune --apply frees {prunable} MB of rollback journals older than 30 days'
    elif prunable is not None:
        hint += '; sb job prune finds no rollback journal older than 30 days (--days N looks at newer ones)'
    return {'path': str(base), 'mb': mb(sum(parts.values())),
            'parts': {name: mb(size) for name, size in sorted(parts.items())}, 'prunable_mb': prunable, 'hint': hint}


def initialize(root: Path, catalog: dict, job_id: str = 'initialize-catalog'):
    validate_catalog(catalog)
    if 'language' not in catalog:
        # Record the vault's generated-text language: configured, else found in existing maps, else English.
        from . import config, labels
        settings = config.current()
        language = settings.card_language if settings.card_language_set else (
            labels.detected_language(root) or settings.card_language)
        catalog = {**catalog, 'language': language}
    raw = jobs.encoded(catalog)
    from . import layout as layouts
    lay = layouts.of(root)
    existing = read_bytes(root, lay.catalog)
    if existing is not None and existing != raw:
        raise ValueError('a catalog exists already; change domains through a reviewed proposal')
    # what an ingest needs besides the catalog: an empty card registry and the card, taxonomy and inbox folders
    changes = [] if existing is not None else [Change(lay.catalog, None, raw)]
    if read_bytes(root, lay.registry) is None:
        changes.append(Change(lay.registry, None, jobs.encoded({'notes': []})))
    folders = [d for d in (lay.knowledge, lay.taxonomy, lay.inbox) if not (Path(root) / d).is_dir()]
    if changes:
        if existing is not None:  # an older `sb init` wrote the catalog only
            job_id = f'{job_id}-{uuid.uuid4().hex[:12]}'
        result = apply_changes(root, job_id, changes)
    else:
        result = {'status': 'unchanged'}
    for folder in folders:
        (Path(root) / folder).mkdir(parents=True, exist_ok=True)
    # taxonomy files are the owner's to write (docs/new-vault.md); a domain without one gets no cards
    missing = sorted({lay.taxonomy_path(d['moc']) for d in catalog['domains'].values()
                      if not (Path(root) / lay.taxonomy_path(d['moc'])).is_file()})
    return {**result, 'created_folders': folders, 'taxonomy_files_missing': missing}


def set_language(root: Path, language: str, job_id: str | None = None):
    """Record ``language`` as the vault's generated-text language (the explicit way to switch it).

    Pages already written keep their text until ``sb refresh --apply`` and
    ``sb docs --apply`` rewrite them; existing cards keep their headings.
    """
    from . import labels
    from . import layout as layouts
    catalog_rel = layouts.of(root).catalog
    raw = read_bytes(root, catalog_rel)
    if raw is None:
        raise ValueError('No catalog yet; `sb init` records the language when it creates one')
    catalog = json.loads(raw)
    before = labels.recorded_language(catalog)
    if before == language:
        return {'status': 'unchanged', 'language': language}
    catalog['language'] = language
    validate_catalog(catalog)
    job_id = job_id or f'language-{language}-{uuid.uuid4().hex[:12]}'
    result = apply_changes(root, job_id, [Change(catalog_rel, digest(raw), jobs.encoded(catalog))])
    return {**result, 'language': language, 'previous': before or labels.detected_language(root),
            'next': ['sb refresh --apply', 'sb docs --apply']}


def describe_moc_changes(root: Path, changes) -> dict:
    """What a MOC refresh would change, by kind and by MOC.

    Kinds: ``new`` (page does not exist yet), ``breadcrumbs_field_only`` (the
    page differs only by the ``BC-list-note-field`` frontmatter that current
    pages carry), ``removed`` and ``content``.
    """
    from . import layout as layouts
    from .moc import BC_FRONTMATTER
    mocs = layouts.of(root).mocs + '/'
    kinds: Counter = Counter()
    by_moc: dict = {}
    for change in changes:
        before = read_bytes(root, change.relative_path)
        if before is None:
            kind = 'new'
        elif change.after is None:
            kind = 'removed'
        elif change.after == BC_FRONTMATTER.encode('utf-8') + before:
            kind = 'breadcrumbs_field_only'
        else:
            kind = 'content'
        kinds[kind] += 1
        rel = change.relative_path
        name = rel[len(mocs):].split('/', 1)[0] if rel.startswith(mocs) else rel
        moc = name[:-3] if name.endswith('.md') else name
        by_moc.setdefault(moc, Counter())[kind] += 1
    return {'kinds': dict(sorted(kinds.items())),
            'by_moc': {moc: dict(sorted(c.items())) for moc, c in sorted(by_moc.items())}}


def refresh(root: Path, *, job_id: str, domains: list[str] | None = None, apply: bool = False):
    """`sb refresh`: the map pages from the vault; a preview unless ``apply``. With ``apply``, guide files where an
    earlier version kept them are moved first (:func:`secondbrain.guide.move_old_files`), so the pages carry their
    texts; the preview lists them (``guide_old_files``). The move comes after every check that refuses the call (a
    vault not safe to write, an unknown domain, a job id already bound to other input), so a refused call writes
    nothing; a job id already used runs as it was frozen, without a move."""
    from datetime import date
    from . import guide
    from .moc import build_mocs
    s = read_snapshot(root)
    classification.writable_snapshot(s)
    if domains and not set(domains) <= s.catalog['domains'].keys():
        raise ValueError('unknown domain')
    if not apply:
        p = build_mocs(s, affected_domains=set(domains) if domains else None)
        changes = classification.projection_changes(root, p)
        old = [i['path'] for i in s.issues if i.get('code') == 'guide_old_location']
        return {'status': 'planned', 'changed_files': len(changes), 'drift': describe_moc_changes(root, changes),
                'metrics': p.metrics, 'issues': p.issues, 'paths': [c.relative_path for c in changes],
                **({'guide_old_files': old} if old else {})}
    moved = None
    if read_state(root, jobs.location(job_id)) is None:  # a new job
        moved = guide.move_old_files(root, s)
        if moved and moved.get('job_id'):  # the pages are made from the vault as moved
            s = read_snapshot(root)
            classification.writable_snapshot(s)
    packet = {'kind': jobs.PROJECTION_KIND, 'projection': 'refresh', 'date': date.today().isoformat(),
              'options': {'domains': list(domains or [])}, 'snapshot_fingerprint': s.fingerprint}
    state = jobs.create(root, job_id, jobs.PROJECTION_KIND, packet)
    if state.get('commit_intent') or state['status'] != 'prepared':
        return jobs.resume_transaction(root, job_id) or state
    p = build_mocs(s, affected_domains=set(domains) if domains else None)
    changes = classification.projection_changes(root, p)
    result = {'status': 'applied', 'changed_files': len(changes), 'metrics': p.metrics,
              'issues': p.issues, 'paths': [c.relative_path for c in changes],
              **({'guide_moved': moved} if moved else {})}
    return jobs.freeze_projection(root, job_id, changes,
                                  checks=classification.snapshot_checks(s, changes), result=result)


def _candidates_part(packet: dict) -> dict:
    """The candidate cards a job froze: a top-level ``candidates`` (or old ``neighbors``), else an ingest job's per chunk.

    The old part read only a top-level ``neighbors``, which no job kind writes; an
    ingest job keeps its candidate cards in each chunk.
    """
    for key in ('candidates', 'neighbors'):
        if key in packet:
            return packet[key]
    chunks = [c for c in packet.get('chunks') or [] if isinstance(c, dict) and ('candidates' in c or 'neighbors' in c)]
    if not chunks:
        raise ValueError(f'this {packet.get("kind")} job has no candidates part')
    return {c['chunk_id']: {'candidates': c.get('candidates'), 'candidate_cards': c.get('candidate_cards')}
            if 'candidates' in c else {'neighbors': c.get('neighbors')} for c in chunks}
