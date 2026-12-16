"""Command line entry (`sb` / `secondbrain`). Output is JSON; never interactive.

Exit codes: 0 success, 2 user or input error, 3 conflict (retry or re-prepare),
4 executor failure.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path

from dataclasses import replace

from . import config, jobs, labels
from .executors.base import ExecutorFailure
from .service import Service
from .store import Conflict

MODEL_KINDS = ('classify', 'curate', 'relocate', 'domcreate', 'backlog', 'resume')


def _default_vault() -> Path | None:
    value = os.environ.get('SECONDBRAIN_VAULT')
    return Path(value).expanduser() if value else None


def parser():
    p = argparse.ArgumentParser(prog='sb', description='SecondBrain: turn inbox material into reviewable atomic cards')
    p.add_argument('--vault', type=Path, default=_default_vault(),
                   help='Vault folder (default: $SECONDBRAIN_VAULT, then `vault` in the config file)')
    p.add_argument('--config', type=Path, help='Config file (default: $SECONDBRAIN_CONFIG or ~/.config/secondbrain/config.toml)')
    sub = p.add_subparsers(dest='command', required=True)
    init = sub.add_parser('init', help='Initialize vault metadata from a reviewed catalog')
    init.add_argument('--catalog', type=Path, required=True)
    stat = sub.add_parser('status'); stat.add_argument('--job')
    stat.add_argument('--needs-review', action='store_true', help='List every card marked status: needs-review')
    stat.add_argument('--owner-items', action='store_true',
                      help='List everything that waits for you: unclear sources, possible repeats, conflicts, '
                           'pending items, material without a place in the taxonomy')
    lang = sub.add_parser('language', help="The vault's generated-text language; --set switches it")
    lang.add_argument('--set', choices=['en', 'zh'], dest='set_language',
                      help='Record this language in the catalog (then rewrite pages with refresh and docs)')
    search = sub.add_parser('search'); search.add_argument('query'); search.add_argument('--limit', type=int, default=12)
    read = sub.add_parser('read'); read.add_argument('ids', nargs='+')
    for name in MODEL_KINDS:
        q = sub.add_parser(name)
        if name == 'classify':
            q.add_argument('--domain'); q.add_argument('--ids', nargs='+'); q.add_argument('--limit', type=int, default=50)
            q.add_argument('--repair-invalid', action='store_true', help='Repair non-empty classifications that are no longer legal')
        if name == 'curate':
            q.add_argument('--domain', nargs='+', required=True); q.add_argument('--ids', nargs='+')
        if name == 'relocate':
            q.add_argument('--source-job', nargs='+', required=True, help='Classification jobs whose reviewed rows suggest a move')
            q.add_argument('--ids', nargs='+', help='Only these reviewed move suggestions')
        if name == 'domcreate':
            q.add_argument('--domain', required=True, help='New domain slug')
            q.add_argument('--moc', required=True, help='Title of the new domain MOC')
            q.add_argument('--question', required=True, help='One-sentence guiding question')
            q.add_argument('--track', required=True, help='Existing track id to join')
            q.add_argument('--evidence-pillar-substr', required=True,
                           help='Collect evidence cards whose pillar contains this text (any domain)')
            q.add_argument('--reason', required=True, help='Why a new domain is warranted')
        if name == 'backlog':
            q.add_argument('--domain', help='Only this domain; default: whole vault')
            q.add_argument('--batch-size', type=int, default=50)
            q.add_argument('--repair-invalid', action='store_true')
            q.add_argument('--include-pending', action='store_true')
        q.add_argument('--job', required=name == 'resume')
        q.add_argument('--prepare-only', action='store_true', help='Freeze the input; no model call')
        q.add_argument('--proposal-only', action='store_true', help='Produce and review, but do not write knowledge')
        q.add_argument('--parallel', type=int, default=1, help='Concurrent batches (1-3)')
        q.add_argument('--max-batches', type=int)
        q.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    flatten = sub.add_parser('flatten', help="Move a domain's map to three levels (domain, pillar, card); "
                             'preview unless --apply')
    flatten.add_argument('--domain', required=True); flatten.add_argument('--apply', action='store_true')
    flatten.add_argument('--job')
    repillar = sub.add_parser('repillar', help='File cards under another pillar of their domain '
                              '(move cards by hand or apply a JSON plan); preview unless --apply')
    which = repillar.add_mutually_exclusive_group(required=True)
    which.add_argument('--ids', nargs='+', help='Card ids to move (with --to)')
    which.add_argument('--plan', type=Path, help='A JSON file {"pillars": [{"name", "why", "ids"}]}')
    repillar.add_argument('--to', help='The pillar the --ids cards go to (a new one needs --why)')
    repillar.add_argument('--why', help='What the --to pillar answers (sets it on an existing pillar too)')
    repillar.add_argument('--domain', help='The domain (when the cards do not tell it)')
    repillar.add_argument('--apply', action='store_true'); repillar.add_argument('--job')
    bridgecmd = sub.add_parser('bridges', help='Bridge strengths the catalog declares; --upgrade adds the strong one '
                             '(same_concept_as), --undo takes it back; preview unless --apply')
    step = bridgecmd.add_mutually_exclusive_group()
    step.add_argument('--upgrade', action='store_true', help='Declare the strong bridge type in the catalog')
    step.add_argument('--undo', action='store_true',
                      help='Take it back: strong relations on cards become similar_to, then the catalog loses it')
    bridgecmd.add_argument('--apply', action='store_true'); bridgecmd.add_argument('--job')
    refresh = sub.add_parser('refresh', help='Deterministic MOC projection; preview unless --apply')
    refresh.add_argument('--domain', action='append'); refresh.add_argument('--apply', action='store_true'); refresh.add_argument('--job')
    for name, text in [('today', "Today's review page"),
                       ('docs', 'HOME and the generated blocks of [layout] entry_docs'),
                       ('daily', 'today and docs together')]:
        q = sub.add_parser(name, help=text + '; preview unless --apply')
        q.add_argument('--apply', action='store_true'); q.add_argument('--job')
    daily = sub.choices['daily']
    daily.add_argument('--refresh-mocs', action='store_true')
    daily.add_argument('--date', help='ISO date (default: today)')
    recover = sub.add_parser('recover', help='Resume or roll back a frozen transaction')
    recover.add_argument('id', nargs='?', help='Job id')
    recover.add_argument('--job', help='Job id (older spelling)')
    mode = recover.add_mutually_exclusive_group()
    mode.add_argument('--resume', action='store_const', const='resume', dest='action')
    mode.add_argument('--rollback', action='store_const', const='rollback', dest='action')
    mode.add_argument('--action', choices=['resume', 'rollback'], dest='action')
    inbox = sub.add_parser('inbox', help='Inbox items and their status (S0)')
    inbox_sub = inbox.add_subparsers(dest='inbox_command')
    inbox_sub.add_parser('list')
    ishow = inbox_sub.add_parser('show'); ishow.add_argument('item'); ishow.add_argument('--head', type=int, default=40)
    iskip = inbox_sub.add_parser('skip'); iskip.add_argument('item'); iskip.add_argument('--reason', required=True)
    ingest = sub.add_parser('ingest', help='Turn sources into reviewed cards (S1-S9)')
    ingest.add_argument('paths', nargs='*', type=Path)
    ingest.add_argument('--all', action='store_true', help='Every new or unfinished inbox item')
    ingest.add_argument('--retry', metavar='JOB', help='Redo only the pending items of a partial job (child job)')
    ingest.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    ingest.add_argument('--prepare-only', action='store_true', help='Freeze input and chunks; no model call')
    ingest.add_argument('--proposal-only', action='store_true', help='Produce and review, but do not write')
    ingest.add_argument('--max-rounds', type=int, help='Override [review] max_repair_rounds for this run')
    ingest.add_argument('--domain', help='Where the cards go: this domain (producers file elsewhere only a card '
                                         'whose subject has its own topic there)')
    ingest.add_argument('--pillar', help='... and this pillar of it (needs --domain)')
    ingest.add_argument('--topic', help='... and this topic of the pillar (needs --pillar)')
    review = sub.add_parser('review', help='Review registry: status, daily queue, agent reviews')
    review_sub = review.add_subparsers(dest='review_command', required=True)
    rstatus = review_sub.add_parser('status', help='Study states and due counts, per domain')
    rqueue = review_sub.add_parser('queue', help='Due cards first, then new cards in prerequisite order')
    rqueue.add_argument('--new', type=int, dest='new_per_day', help='New cards per day (default 10)')
    rqueue.add_argument('--domain', action='append', default=[], help='Only new cards of these domains')
    rqueue.add_argument('--limit', type=int)
    rqueue.add_argument('--questions', action='store_true', help='Include each card\'s review questions')
    rqueue.add_argument('--section', help='Review section heading (default from [cards] language)')
    rlog = review_sub.add_parser('log', help='Append one agent review of a card')
    rlog.add_argument('--card', required=True)
    rlog.add_argument('--domain', help='Domain context for this review (defaults to card home domain)')
    rlog.add_argument('--rating', type=int, choices=[1, 2, 3, 4], help='1 again, 2 hard, 3 good, 4 easy')
    rlog.add_argument('--item', action='append', default=[],
                      help='Per question: "<question text or h:id>=<1-4>[:hit|partial|miss]" (repeatable)')
    rlog.add_argument('--grader', help='Who graded the answers (model or person)')
    rimport = review_sub.add_parser('import-sr', help='One-time import of Spaced Repetition plugin schedules')
    rimport.add_argument('--dry-run', action='store_true')
    for q in (rstatus, rqueue, rlog, rimport):
        q.add_argument('--now', help='ISO 8601 time with offset (default: now)')
    for q in (rlog, rimport):
        q.add_argument('--device', help='Writer id for the log file name (default: cli-<host hash>)')
        q.add_argument('--format', choices=['jsonl', 'md'], default='jsonl', dest='log_format')
    diagrams = sub.add_parser('diagrams', help='Diagram batch tools (python -m secondbrain.diagrams)',
                              add_help=False)
    diagrams.add_argument('args', nargs=argparse.REMAINDER)
    explain = sub.add_parser('explain', help='A drill-down explanation of one concept (domain, pillar, card, '
                             'prerequisites) and a review path back up; Markdown and HTML')
    explain.add_argument('query', nargs='?', help='A concept, card id, pillar or domain')
    explain.add_argument('--ids', nargs='+', help='These cards')
    explain.add_argument('--pillar', help='A whole pillar (with --domain when the name is in several)')
    explain.add_argument('--domain', help='A whole domain, or the domain of --pillar')
    explain.add_argument('--depth', type=int, default=3, help='Levels below a card: prerequisites and parts (1-5)')
    explain.add_argument('--max-children', type=int, default=5, help='Children shown under one node (1-8)')
    explain.add_argument('--out', type=Path, help='Folder for the pages (default: [layout] articles/explain)')
    explain.add_argument('--job', help='Continue this explain job (after host sub-agents submitted)')
    explain.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    explain.add_argument('--prepare-only', action='store_true', help='Freeze the tree; no model call')
    guide_p = sub.add_parser('guide', help='The texts on the map pages and HOME that a model writes (what each '
                             'pillar leaves to its siblings, its summary, its cards\' levels, each map\'s '
                             'organisation paragraph, a line per map on HOME): one writer, a reviewer of another '
                             'family; only the texts out of date are written; preview unless --apply')
    guide_p.add_argument('--domain', help="Only this domain's map (its pillars, its paragraph, its HOME line)")
    guide_p.add_argument('--pillar', help='Only this pillar (with --domain when the name is in several)')
    guide_p.add_argument('--home', action='store_true', help='Only the HOME lines')
    guide_p.add_argument('--all', action='store_true', dest='all_items',
                         help='Write every text again, current or not')
    guide_p.add_argument('--scan', action='store_true', help='List the texts out of date; no model call')
    guide_p.add_argument('--job', help='Continue this guide job (after a host sub-agent submitted)')
    guide_p.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    guide_p.add_argument('--prepare-only', action='store_true', help='Freeze the first job; no model call')
    guide_p.add_argument('--apply', action='store_true', help='Run the writer and the reviewer and write the texts')
    regroup = sub.add_parser('regroup', help='Closed-loop regrouping of a map page past its lines: section it, or '
                             'split the pillar by content (past the pillar-cards line, with reasons) / carve a new '
                             'domain when sections cannot hold it (after the name smell check), or keep; group the '
                             'home page with --home; batch-plan with a model or --plan, apply atomically via placement')
    regroup.add_argument('--pillar', help='The pillar whose page to regroup (omit to pick the worst page past a line)')
    regroup.add_argument('--domain', help='Its domain (when the pillar name is in several, or to filter --scan)')
    regroup.add_argument('--map', action='store_true', help="Regroup the domain's map root page (its pillars)")
    regroup.add_argument('--home', action='store_true',
                         help='Regroup the home page: group the domains into tracks (with --scan: is it past its line)')
    regroup.add_argument('--scan', action='store_true', help='List the map pages past a line, worst first')
    regroup.add_argument('--retire', action='store_true',
                         help='Remove empty sections, pillar groups and pillars (no model); preview unless --apply')
    regroup.add_argument('--plan', type=Path, help='Apply/preview a validated regroup plan JSON directly')
    regroup.add_argument('--job', help='Continue or apply this regroup job')
    regroup.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    regroup.add_argument('--prepare-only', action='store_true', help='Freeze the batch evidence packet; no model call')
    regroup.add_argument('--apply', action='store_true', help='Commit the regroup plan via placement.apply')
    regroup.add_argument('--no-review', action='store_true', help='Skip independent review when running with a model')
    unmerge_p = sub.add_parser('unmerge', help='Reverse a recorded merge by merge_id; preview unless --apply')
    unmerge_p.add_argument('merge_id', help='The merge_id recorded in _data/secondbrain/merge_ledger.jsonl')
    unmerge_p.add_argument('--apply', action='store_true', help='Commit the unmerge atomically and check I1-I7')
    unmerge_p.add_argument('--force-keep', action='store_true',
                           help='Keep post-merge edits on conflicted lines instead of aborting (exit 3)')
    unmerge_p.add_argument('--reason', default='', help='Reason recorded on the unmerged tombstone row')
    unmerge_p.add_argument('--job', help='Optional explicit job id for the transaction')
    digest_p = sub.add_parser('digest', help='Batch card digestion: scan oversize/merged cards, split with split_from, or unmerge')
    digest_p.add_argument('--scan', action='store_true', help='Scan oversize and actively merged cards per pillar')
    digest_p.add_argument('--domain', help='Filter scan to this domain')
    digest_p.add_argument('--pillar', help='Filter scan to this pillar')
    digest_p.add_argument('--threshold', type=int, help='Proposition signal threshold (default 12)')
    digest_p.add_argument('--split-from', help='Card id to split sibling cards from (with --plan)')
    digest_p.add_argument('--plan', type=Path, help='JSON plan for --split-from: {"new_cards": [...], "keep_propositions"?: [...]}')
    digest_p.add_argument('--unmerge', metavar='MERGE_ID', help='Reverse a suspect merge_id via merge.unmerge')
    digest_p.add_argument('--force-keep', action='store_true', help='Pass --force-keep when using --unmerge')
    digest_p.add_argument('--reason', default='', help='Reason recorded in ledger')
    digest_p.add_argument('--apply', action='store_true', help='Commit changes atomically; preview otherwise')
    digest_p.add_argument('--job', help='Optional explicit job id')
    rehome_p = sub.add_parser('rehome', help='Batch cross-domain home re-evaluation with evidence cooldown')
    rehome_p.add_argument('--scan', action='store_true', help='Scan pointers & bilingual candidates for --domains A B')
    rehome_p.add_argument('--domains', nargs=2, metavar=('DOMAIN_A', 'DOMAIN_B'), help='Domain pair to scan')
    rehome_p.add_argument('--plan', type=Path, help='JSON plan: [{"card_id", "to_domain", "to_pillar", "evidence", "reason"}]')
    rehome_p.add_argument('--apply', action='store_true', help='Commit approved moves atomically; preview otherwise')
    rehome_p.add_argument('--job', help='Optional explicit job id')
    export = sub.add_parser('export', help="Write one map's cards up as an article (Markdown, optional HTML)")
    scope = export.add_mutually_exclusive_group()
    scope.add_argument('--domain', help='The map (MOC) of this domain')
    scope.add_argument('--moc', help='The map with this title')
    export.add_argument('--ids', nargs='+', help='Only these cards of the map')
    export.add_argument('--mode', choices=['sequential', 'parallel'],
                        help='Write unit after unit (each sees the previous one) or all units at once '
                             '(default: [export] mode, sequential)')
    export.add_argument('--tag', default='', help='Free text kept in the job input; a new tag starts a new job')
    export.add_argument('--job', help='Continue this export job (after host sub-agents submitted)')
    export.add_argument('--out', type=Path, help='Folder for the article (default: [layout] articles in the vault)')
    export.add_argument('--html', action='store_true', help='Also write an HTML page with typeset formulas')
    export.add_argument('--executor', choices=['api', 'host'], help='Override [executor].default')
    export.add_argument('--parallel', type=int, default=4, help='Concurrent model calls in API mode (1-8)')
    export.add_argument('--max-rounds', type=int, help='Override [review] max_repair_rounds for this run')
    export.add_argument('--prepare-only', action='store_true', help='Freeze the skeleton; no model call')
    export.add_argument('--no-formula-check', action='store_true',
                        help='Go on without the MathJax parse check (the article says so at the top)')
    job = sub.add_parser('job', help='Jobs, runs and host-mode hand-off')
    job_sub = job.add_subparsers(dest='job_command', required=True)
    job_sub.add_parser('list')
    show = job_sub.add_parser('show'); show.add_argument('id')
    jpacket = job_sub.add_parser('packet', help='Create the next producer/reviewer packet for a sub-agent')
    jpacket.add_argument('id'); jpacket.add_argument('--role', choices=['producer', 'reviewer'], required=True)
    jpacket.add_argument('--chunk')
    jsubmit = job_sub.add_parser('submit', help='Submit a sub-agent answer for one run')
    jsubmit.add_argument('id'); jsubmit.add_argument('--role', choices=['producer', 'reviewer'], required=True)
    jsubmit.add_argument('--run-id', required=True); jsubmit.add_argument('--file', type=Path, required=True)
    jsubmit.add_argument('--model', help='Model that produced the answer (recorded as self-reported)')
    jadvance = job_sub.add_parser('advance', help='Run every step that can run now')
    jadvance.add_argument('id'); jadvance.add_argument('--executor', choices=['api', 'host'])
    jadvance.add_argument('--proposal-only', action='store_true')
    jreset = job_sub.add_parser('reset', help='Set aside a job that left nothing in the vault (never written or '
                                              'rolled back) so its source can be prepared again')
    jreset.add_argument('id'); jreset.add_argument('--reason', required=True)
    jprune = job_sub.add_parser('prune', help='Rollback journals of old writes that are not the newest of their '
                                              'source; preview unless --apply')
    jprune.add_argument('--days', type=int, default=30, help='Only writes older than this (default 30)')
    jprune.add_argument('--apply', action='store_true', help='Delete them; those writes can no longer be undone')
    jskip = job_sub.add_parser('skip-source-check', help='Write an ingest job without its source check, after the '
                                                          "check's answers were rejected or its runs given up")
    jskip.add_argument('id'); jskip.add_argument('--reason', required=True)
    jabandon = job_sub.add_parser('abandon', help='Give up a run that will not be submitted')
    jabandon.add_argument('id'); jabandon.add_argument('--run-id', required=True)
    jabandon.add_argument('--reason', required=True)
    doctor = sub.add_parser('doctor', help='Check configuration, parser, index and endpoints')
    doctor.add_argument('--live', action='store_true', help='Send one tiny request to each endpoint')
    serve = sub.add_parser('serve', help='MCP stdio server (read-only unless --writer)')
    serve.add_argument('--writer', action='store_true')
    return p


def make_executors(args, root: Path):
    """Return ``(producer, reviewer)`` executors for this invocation."""
    from .executors.factory import build
    return build(config.current(), getattr(args, 'executor', None), vault=str(root))


def export_executors(args, root: Path):
    """``(writer, reviewer)`` for `sb export`: [export.writer] and [export.reviewer] when set, each falling back to
    the [executor] producer and reviewer."""
    from .executors.factory import build
    settings = config.current()
    chosen = settings.export
    if chosen.writer or chosen.reviewer:
        settings = replace(settings, producer=chosen.writer or settings.producer,
                           reviewer=chosen.reviewer or settings.reviewer)
    return build(settings, getattr(args, 'executor', None), vault=str(root))


def _explain(args, root: Path) -> dict:
    from . import explain
    from .executors.factory import build
    from .runner import run_job
    if args.job:
        job_id = args.job
    else:
        job_id = explain.prepare(root, query=args.query, ids=args.ids, pillar=args.pillar, domain=args.domain,
                                 depth=args.depth, max_children=args.max_children, out=args.out)['job_id']
    if args.prepare_only:
        return {**jobs.load(root, job_id), 'nodes': jobs.read_input(root, job_id)['nodes']}
    settings = config.current()
    writer = settings.explain.writer or settings.export.writer
    reviewer = settings.explain.reviewer or settings.export.reviewer
    if writer or reviewer:
        settings = replace(settings, producer=writer or settings.producer, reviewer=reviewer or settings.reviewer)
    producer, review = build(settings, args.executor, vault=str(root))
    return run_job(root, job_id, producer=producer, reviewer=review)


def _guide_executors(args, root: Path):
    """(writer, reviewer) of `sb guide`: [guide.*], else [explain.*], else [export.*], else [executor.*]."""
    from . import guide
    from .executors.factory import build
    return build(guide.settings_pair(config.current()), getattr(args, 'executor', None), vault=str(root))


def _guide(args, root: Path) -> dict:
    """`sb guide`: see :mod:`secondbrain.guide`."""
    from . import guide
    from .runner import run_job
    from .vault import read_snapshot
    if args.scan:
        return {'status': 'scanned', **guide.report(read_snapshot(root))}
    if args.job:
        producer, review = _guide_executors(args, root)
        return run_job(root, args.job, producer=producer, reviewer=review)
    if args.prepare_only:
        rows = guide.targets(read_snapshot(root), domain=args.domain, pillar=args.pillar, home=args.home,
                             force=args.all_items)
        if not rows:
            return {'status': 'current', 'jobs': 0}
        state = guide.prepare(root, rows[0])
        return {**state, 'input': jobs.read_input(root, state['job_id']), 'jobs': len(rows)}
    producer = review = None
    if args.apply:
        producer, review = _guide_executors(args, root)
    return guide.run(root, producer=producer, reviewer=review, domain=args.domain, pillar=args.pillar,
                     home=args.home, force=args.all_items, apply_changes=args.apply)


def _regroup(args, root: Path) -> dict:
    """`sb regroup`: closed-loop regrouping of a map page via :mod:`secondbrain.regroup` & `placement`."""
    from . import regroup
    from .executors.factory import build
    from .vault import read_snapshot
    if args.scan:
        from . import guide
        snapshot = read_snapshot(root)
        rows = (regroup.scan_home(snapshot) if args.home else regroup.scan(snapshot, domain=args.domain))
        from . import split_hints
        hints = split_hints.report(snapshot)
        return {'status': 'scanned', 'over_line': rows, 'count': len(rows),
                'guide_stale': guide.report(snapshot)['stale'], **({'hints': hints} if hints is not None else {})}
    if args.retire:
        return regroup.retire(root, domain=args.domain, apply_changes=args.apply)
    settings = config.current()
    writer = settings.explain.writer or settings.export.writer
    reviewer = settings.explain.reviewer or settings.export.reviewer
    if writer or reviewer:
        settings = replace(settings, producer=writer or settings.producer, reviewer=reviewer or settings.reviewer)

    def models():
        return build(settings, args.executor, vault=str(root))
    if args.plan:
        plan_spec = json.loads(Path(args.plan).read_text(encoding='utf-8'))
        smell = None
        if plan_spec.get('decision') in regroup.SMELL_DECISIONS:
            smell = models()[1]  # the name smell check: the reviewer, another family than the writer
        return regroup.run(root, domain=args.domain, pillar=args.pillar, map_page=args.map, home=args.home,
                           plan_spec=plan_spec, smell=smell, apply_changes=args.apply)
    if args.prepare_only:
        job_id = args.job or regroup.prepare(root, domain=args.domain, pillar=args.pillar,
                                             map_page=args.map, home=args.home)['job_id']
        return {**jobs.load(root, job_id), 'evidence': jobs.read_input(root, job_id)}
    if args.job and jobs.load(root, args.job).get('candidate'):
        smell = None
        if jobs.artifact(root, jobs.load(root, args.job), 'candidate').get('decision') in regroup.SMELL_DECISIONS:
            smell = models()[1]
        return regroup.apply(root, args.job, dry_run=not args.apply, require_review=not args.no_review,
                             smell_executor=smell)
    producer, review = models()
    guide_writer, guide_reviewer = (_guide_executors(args, root) if args.apply and not args.no_review
                                    else (None, None))
    return regroup.run(
        root, domain=args.domain, pillar=args.pillar, map_page=args.map, home=args.home, producer=producer,
        reviewer=None if args.no_review else review, smell=review,
        apply_changes=args.apply, require_review=not args.no_review,
        guide_writer=guide_writer, guide_reviewer=guide_reviewer,
    )


def _ingest(args, root: Path) -> list:
    from . import inbox
    from .pipelines import ingest
    paths = list(args.paths)
    if args.max_rounds is not None:
        if args.max_rounds < 0:
            raise ValueError('--max-rounds must be 0 or more')
        config.set_review_policy(replace(config.review_policy(), max_repair_rounds=args.max_rounds))
    placement = {'domain': args.domain, 'pillar': args.pillar, 'topic': args.topic}
    if args.retry:
        if paths or args.all:
            raise ValueError('--retry takes a job id instead of paths or --all')
        if any(placement.values()):
            raise ValueError('A retry keeps the placement its source was frozen with; drop --domain/--pillar/--topic')
        child = ingest.retry(root, args.retry)
        if args.prepare_only or child['status'] in {'applied', 'partial', 'failed'}:
            return [child]
        producer, reviewer = make_executors(args, root)
        return [ingest.advance(root, child['job_id'], producer=producer, reviewer=reviewer,
                               apply=not args.proposal_only)]
    if args.all:
        lay_items = [i for i in inbox.scan(root) if i['status'] in {'new', 'in_progress'}]
        paths += [root / i['path'] for i in lay_items]
    if not paths:
        raise ValueError('Give source paths or --all')
    results = []
    executors = None
    for path in paths:
        try:
            prepared = ingest.prepare(root, path, placement=placement)
        except ingest.IngestError as exc:
            results.append({'path': str(path), 'status': 'failed', 'error': str(exc)})
            continue
        finished = prepared.get('status') in {'unchanged', 'skipped', 'applied', 'partial', 'failed', 'published'}
        if args.prepare_only or finished or 'schema' not in prepared:
            results.append(prepared)
            continue
        executors = executors or make_executors(args, root)
        advanced = ingest.advance(root, prepared['job_id'], producer=executors[0],
                                  reviewer=executors[1], apply=not args.proposal_only)
        # a frozen source keeps its placement; say so next to what advance printed (V1 C5)
        note = {'placement_note': prepared['placement_note']} if prepared.get('placement_note') else {}
        results.append({**advanced, **note})
    return results


def _job(args, root: Path):
    service = Service(root)
    if args.job_command == 'list':
        return jobs.list_jobs(root)
    if args.job_command == 'show':
        return service.job_show(args.id)
    if args.job_command == 'submit':
        # the file's bytes go to the one entry point, which reads them as an API executor reads an answer
        return service.submit(args.id, role=args.role, run_id=args.run_id, model=args.model,
                              raw=args.file.read_bytes())
    if args.job_command == 'abandon':
        return jobs.abandon_run(root, args.id, args.run_id, reason=args.reason)
    if args.job_command == 'skip-source-check':
        from .pipelines import ingest
        return ingest.skip_source_check(root, args.id, reason=args.reason)
    if args.job_command == 'prune':
        return jobs.prune(root, days=args.days, apply=args.apply)
    if args.job_command == 'reset':
        return jobs.archive(root, args.id, reason=args.reason)
    if args.job_command == 'packet':
        return service.job_packet(args.id, args.role, args.chunk)
    producer, reviewer = make_executors(args, root)
    return service.job_advance(args.id, producer=producer, reviewer=reviewer, apply=not args.proposal_only)


def _export(args, root: Path) -> dict:
    from .export import pipeline
    from .export.checks import NodeMathJax
    from . import layout as layouts
    if not 1 <= args.parallel <= 8:
        raise ValueError('--parallel must be 1-8')
    if args.max_rounds is not None:
        if args.max_rounds < 0:
            raise ValueError('--max-rounds must be 0 or more')
        config.set_review_policy(replace(config.review_policy(), max_repair_rounds=args.max_rounds))
    if args.job:
        if args.domain or args.moc or args.ids:
            raise ValueError('--job continues a frozen export; drop --domain/--moc/--ids')
        job_id = args.job
    else:
        if not (args.domain or args.moc):
            raise ValueError('Give --domain or --moc (or --job to continue)')
        job_id = pipeline.prepare(root, domain=args.domain, moc=args.moc, ids=args.ids,
                                  mode=args.mode or config.current().export.mode, tag=args.tag)['job_id']
    if args.prepare_only:
        return jobs.load(root, job_id)
    producer, reviewer = export_executors(args, root)
    out = args.out if args.out is not None else root / layouts.of(root).articles
    return pipeline.advance(root, job_id, producer=producer, reviewer=reviewer,
                            checker=NodeMathJax.from_env(), workers=args.parallel, out_dir=out, html=args.html,
                            formula_check=not args.no_formula_check)


def _review(args, root: Path):
    from . import reviews
    now = reviews.now_local(args.now)
    command = args.review_command
    if command == 'status':
        return reviews.status(root, now)
    if command == 'queue':
        return reviews.queue(root, now, new_per_day=args.new_per_day, domains=args.domain, limit=args.limit,
                             questions=args.questions, section=args.section)
    if command == 'log':
        items = [reviews.parse_item(text) for text in args.item]
        return reviews.log(root, args.card, now, rating=args.rating, items=items, grader=args.grader,
                           device=args.device, fmt=args.log_format, domain=args.domain)
    return reviews.import_sr(root, now, device=args.device, fmt=args.log_format, dry_run=args.dry_run)


def _inbox(args, root: Path):
    from . import inbox
    command = args.inbox_command or 'list'
    if command == 'list':
        return inbox.scan(root)
    if command == 'skip':
        return inbox.skip(root, args.item, args.reason)
    item = inbox.find(root, args.item)
    text = (root / item['path']).read_text(encoding='utf-8', errors='replace')
    return {**item, 'head': '\n'.join(text.splitlines()[:max(1, args.head)])}


def _doctor(args, root: Path) -> dict:
    import dataclasses

    import yaml as _yaml
    from . import index
    from . import layout as layouts
    from .store import state_root
    settings = config.current()
    report = {'config_file': str(settings.source) if settings.source else None, 'vault': str(root),
              'vault_exists': root.is_dir(), 'layout': dataclasses.asdict(layouts.of(root)),
              'libyaml': bool(getattr(_yaml, '__with_libyaml__', False)),
              'fts5': index.fts5_available(), 'executor_default': settings.executor_default}
    try:
        report['state_root'] = str(state_root(root))
    except ValueError as exc:
        report['state_root_error'] = str(exc)
    report['catalog'] = _catalog_check(root)
    for role in ('producer', 'reviewer'):
        endpoint = getattr(settings, role)
        if endpoint is None:
            report[role] = None
            continue
        entry = {'kind': endpoint.kind, 'base_url': endpoint.base_url, 'model': endpoint.model}
        try:
            endpoint.api_key()
            entry['key'] = 'available'
        except (ValueError, OSError) as exc:
            entry['key'] = f'unavailable: {exc}'
        report[role] = entry
    if settings.producer and settings.reviewer:
        from .executors.factory import check_families
        try:
            report['families'] = check_families(settings)
        except ValueError as exc:
            report['families_error'] = str(exc)
    if args.live:
        report['live'] = live_check(settings)
    return report


def _catalog_check(root: Path) -> str:
    """``valid``, ``missing``, or why the catalog file (for example after a hand edit) is not valid."""
    from . import layout as layouts
    from .catalog import validate_catalog
    path = root / layouts.of(root).catalog
    if not path.is_file():
        return 'missing (sb init writes it)'
    try:
        validate_catalog(json.loads(path.read_text(encoding='utf-8')))
    except (ValueError, UnicodeDecodeError) as exc:
        return f'invalid: {exc}'
    return 'valid'


def live_check(settings, transport=None) -> dict:
    """One minimal request per endpoint; reports the model each provider names."""
    from .executors.api import ApiExecutor
    from .executors.base import Task
    out = {}
    schema = {'type': 'object', 'required': ['ok'], 'properties': {'ok': {'type': 'boolean'}}}
    for role in ('producer', 'reviewer'):
        endpoint = getattr(settings, role)
        if endpoint is None:
            out[role] = 'not configured'
            continue
        result = ApiExecutor(endpoint, transport=transport).run(Task(
            job_id='doctor', run_id='doctor', role=role, step='produce',
            prompt='Health check. Return {"ok": true}.', packet={}, packet_sha256='', output_schema=schema))
        out[role] = {'status': result.status, 'model_reported': result.model_reported,
                     'output': result.output, 'error': result.error}
    return out


def _domcreate_evidence(root: Path, substr: str) -> list[str]:
    from .vault import read_snapshot
    snap = read_snapshot(root)
    ids = sorted(c.id for c in snap.cards.values() if substr in (c.fm.get('pillar') or ''))
    if not ids:
        raise ValueError(f'No card has a pillar containing {substr!r}')
    return ids


def _run_model_command(args, root: Path) -> dict:
    cmd = args.command
    job_id = args.job or f'{cmd}-{uuid.uuid4().hex[:16]}'
    if cmd == 'backlog':
        from .backlog import prepare
        result = prepare(root, job_id=job_id, domain=args.domain, batch_size=args.batch_size,
                         repair_invalid=args.repair_invalid, include_pending=args.include_pending)
    elif cmd == 'resume':
        result = jobs.load(root, job_id)
    elif cmd == 'classify':
        from .classification import prepare
        result = prepare(root, ids=args.ids, domain=args.domain, limit=args.limit, job_id=job_id,
                         repair_invalid=args.repair_invalid)
    elif cmd == 'relocate':
        from .relocate import prepare
        result = prepare(root, source_jobs=args.source_job, ids=args.ids, job_id=job_id)
    elif cmd == 'domcreate':
        from .domcreate import prepare
        result = prepare(root, domain=args.domain, moc=args.moc, question=args.question,
                         track=args.track, evidence_ids=_domcreate_evidence(root, args.evidence_pillar_substr),
                         job_id=job_id, reason=args.reason)
    else:
        from .curation import prepare
        result = prepare(root, args.domain, selected_ids=args.ids, job_id=job_id)
    if args.prepare_only or result.get('status') == 'unchanged':
        return result
    producer, reviewer = make_executors(args, root)
    kind = jobs.load(root, job_id)['kind']
    if kind == 'classification-batch':
        from .backlog import run as run_batch
        return run_batch(root, job_id, producer=producer, reviewer=reviewer, parallel=args.parallel,
                         apply=not args.proposal_only, max_batches=args.max_batches)
    from .runner import run_job
    return run_job(root, job_id, producer=producer, reviewer=reviewer, apply=not args.proposal_only)


def _activate(args) -> Path:
    """Load the config file and make it apply to the vault this command uses."""
    settings = config.load(args.config) if args.config else config.load()
    vault = args.vault.expanduser().absolute() if args.vault else settings.vault
    if vault is None:
        raise ValueError('No vault: pass --vault, set SECONDBRAIN_VAULT, or set `vault` in the config file')
    if not settings.card_language_set:
        # [cards] language not in the config file: generated text follows the vault.
        settings = replace(settings, card_language=labels.vault_language(vault) or settings.card_language)
    config.activate(replace(settings, vault=vault))
    return vault


def main(argv=None):
    p = parser()
    args, extra = p.parse_known_args(argv)
    if args.command == 'diagrams':
        from .diagrams.__main__ import main as diagrams_main
        return diagrams_main(args.args + extra)
    if extra:
        p.error(f'unrecognized arguments: {" ".join(extra)}')
    try:
        root = _activate(args)
    except (ValueError, OSError) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    try:
        cmd = args.command
        service = Service(root)
        if cmd == 'serve':
            from .mcp_server import serve
            serve(root, writer=args.writer)
            return 0
        if cmd == 'init':
            from .service import initialize
            result = initialize(root, json.loads(args.catalog.read_text()))
        elif cmd == 'status':
            result = service.needs_review() if args.needs_review else service.owner_items() \
                if args.owner_items else service.status(args.job)
        elif cmd == 'language':
            from .service import set_language
            result = set_language(root, args.set_language) if args.set_language else labels.describe(root)
        elif cmd == 'search':
            result = service.search(args.query, args.limit)
        elif cmd == 'read':
            result = service.read_cards(args.ids)
        elif cmd in MODEL_KINDS:
            result = _run_model_command(args, root)
        elif cmd == 'flatten':
            from .flatten import run as flatten
            result = flatten(root, domain=args.domain, apply=args.apply, job_id=args.job)
        elif cmd == 'repillar':
            result = _repillar(args, root)
        elif cmd == 'bridges':
            from .bridgetypes import run as bridge_types
            result = bridge_types(root, upgrade=args.upgrade, undo=args.undo, apply=args.apply, job_id=args.job)
        elif cmd == 'refresh':
            from .service import refresh
            result = refresh(root, job_id=args.job or f'moc-{uuid.uuid4().hex[:16]}', domains=args.domain, apply=args.apply)
        elif cmd in {'today', 'docs', 'daily'}:
            from .projections import generate
            from datetime import date
            requested_date = date.fromisoformat(args.date) if cmd == 'daily' and args.date else None
            result = generate(root, job_id=args.job or f'{cmd}-{uuid.uuid4().hex[:16]}',
                              apply=args.apply, today=requested_date, reviews=cmd != 'docs', entries=cmd != 'today',
                              refresh_mocs=(args.refresh_mocs if cmd == 'daily' else False))
        elif cmd == 'recover':
            from .store import recover
            job_id = args.id or args.job
            if not job_id:
                raise ValueError('recover needs a job id')
            if jobs.pruned_note(root, job_id):
                raise ValueError(jobs.pruned_note(root, job_id))
            if args.action == 'rollback':
                from .pipelines.ingest import check_rollback
                check_rollback(root, job_id)
                result = recover(root, job_id, 'rollback')
                if _has_state(root, job_id):
                    jobs._internal_update(root, job_id, status='rolled_back')
            else:
                result = (jobs.resume_transaction(root, job_id) if _has_state(root, job_id) else None) \
                    or recover(root, job_id, 'resume')
        elif cmd == 'job':
            result = _job(args, root)
        elif cmd == 'inbox':
            result = _inbox(args, root)
        elif cmd == 'review':
            result = _review(args, root)
        elif cmd == 'ingest':
            result = _ingest(args, root)
        elif cmd == 'doctor':
            result = _doctor(args, root)
        elif cmd == 'export':
            result = _export(args, root)
        elif cmd == 'explain':
            result = _explain(args, root)
        elif cmd == 'regroup':
            result = _regroup(args, root)
        elif cmd == 'guide':
            result = _guide(args, root)
        elif cmd == 'unmerge':
            result = _unmerge(args, root)
        elif cmd == 'digest':
            result = _digest(args, root)
        elif cmd == 'rehome':
            result = _rehome(args, root)
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except ExecutorFailure as exc:
        print(json.dumps({'error': str(exc), 'executor_error': exc.error}, ensure_ascii=False), file=sys.stderr)
        return 4
    except Conflict as exc:
        print(json.dumps({'error': str(exc), 'conflict': True}, ensure_ascii=False), file=sys.stderr)
        return 3
    except Exception as exc:
        from .merge import MergeError, UnmergeConflictError, UnmergeDependencyError
        if isinstance(exc, MergeError):
            payload = {'error': str(exc), 'code': exc.exit_code}
            if isinstance(exc, UnmergeConflictError):
                payload['conflicts'] = exc.conflicts
            elif isinstance(exc, UnmergeDependencyError):
                payload['dependencies'] = exc.dependencies
            print(json.dumps(payload, ensure_ascii=False), file=sys.stderr)
            return exc.exit_code
        if isinstance(exc, (ValueError, OSError)):
            print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
        raise


def _unmerge(args, root: Path) -> dict:
    from dataclasses import asdict
    from . import merge
    res = merge.unmerge(
        root,
        args.merge_id,
        apply=args.apply,
        force_keep=args.force_keep,
        reason=args.reason,
        job_id=args.job,
    )
    return asdict(res)


def _digest(args, root: Path) -> dict:
    from . import card_digest
    from .vault import read_snapshot
    if args.unmerge:
        return card_digest.apply_unmerge(
            root, args.unmerge, apply=args.apply, force_keep=args.force_keep, reason=args.reason,
        )
    if args.split_from:
        if not args.plan:
            raise ValueError('--split-from requires --plan <file.json>')
        data = json.loads(args.plan.read_text(encoding='utf-8'))
        new_cards = data.get('new_cards') if isinstance(data, dict) else data
        keep_props = data.get('keep_propositions') if isinstance(data, dict) else None
        return card_digest.apply_split(
            root, args.split_from, new_cards, keep_propositions=keep_props,
            job_id=args.job, reason=args.reason, apply=args.apply,
        )
    return card_digest.scan(
        read_snapshot(root),
        threshold=args.threshold if args.threshold is not None else card_digest.PROPOSITION_SIGNAL,
        domain=args.domain, pillar=args.pillar,
    )


def _rehome(args, root: Path) -> dict:
    from . import rehome
    from .vault import read_snapshot
    if args.plan:
        data = json.loads(args.plan.read_text(encoding='utf-8'))
        items = data.get('moves') if isinstance(data, dict) else data
        return rehome.apply_rehome(root, items, job_id=args.job, apply=args.apply)
    if not args.domains:
        raise ValueError('rehome needs --scan --domains A B or --plan <file.json>')
    return rehome.scan_domain_pair(read_snapshot(root), args.domains[0], args.domains[1])


def _repillar(args, root: Path) -> dict:
    from . import repillar
    if args.ids:
        spec = repillar.spec_from_ids(args.ids, args.to, args.why, args.domain)
    else:
        if args.to or args.why:
            raise ValueError('--to and --why go with --ids; the plan file names its pillars')
        spec = repillar.spec_from_file(args.plan, args.domain)
    return repillar.run(root, spec, apply=args.apply, job_id=args.job)


def _has_state(root: Path, job_id: str) -> bool:
    from .store import read_state
    return read_state(root, jobs.location(job_id)) is not None


if __name__ == '__main__':
    raise SystemExit(main())
