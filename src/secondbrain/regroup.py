"""Closed-loop pillar regrouping (`sb regroup`): scan/inspect oversize pillars, batch-plan, apply via `placement`.

Replaces the split two-step workflow (read-only ``sb advise`` + manual ``sb repillar``) with one closed loop:
1. Scan or select an oversize pillar (home cards + cross-domain pointers >= :data:`secondbrain.topics.PILLAR_REVIEW_AT`);
2. Send every member (title, essence, relations, pointer marker) + Louvain hint groups in **one batch** to a model;
3. Validate the plan (no catch-all "Other" / misc pillar names, every home card and pointer member assigned exactly once,
   or ``decision="keep"`` with reason and ``revisit_when``);
4. After optional independent review, execute directly in **one atomic transaction** via
   :func:`secondbrain.placement.apply` (enforcing I1–I7, synchronizing ``pointers.jsonl``, logging to
   ``placement_log.jsonl``). Supports ``dry_run=True`` preview and ``decision="new_domain"`` via ``placement``.
"""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from pathlib import Path

from . import config, jobs, labels, levels, membership, placement, topics
from . import pointers as pointer_store
from .cards import essence_of
from .repillar import NAME_MAX, _ordered
from .schemas import AnswerError
from .store import digest
from .vault import read_snapshot

KIND = 'regroup'
METHOD = 'regroup/1'
DECISIONS = ('split_pillars', 'new_domain', 'keep')
#: Catch-all names that are rejected as pillar names (context-growth anti-catch-all rule).
FORBIDDEN_NAMES = labels.FORBIDDEN_PILLAR_NAMES
#: Valid new-domain slug pattern (matches :func:`secondbrain.domcreate._safe_domain` without importing ``domcreate``).
_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,39}$')
#: Characters of each member's essence shown in the batch packet.
ESSENCE = 120

SCHEMA = {
    'type': 'object',
    'required': ['decision', 'argument'],
    'additionalProperties': False,
    'properties': {
        'decision': {'enum': list(DECISIONS)},
        'argument': {'type': 'string'},
        'revisit_when': {'type': 'string'},
        'pillars': {
            'type': 'array',
            'items': {
                'type': 'object',
                'required': ['name', 'why', 'card_ids'],
                'additionalProperties': False,
                'properties': {
                    'name': {'type': 'string'},
                    'why': {'type': 'string'},
                    'card_ids': {'type': 'array', 'items': {'type': 'string'}},
                },
            },
        },
        'new_domain': {
            'type': 'object',
            'required': ['slug', 'moc', 'question', 'pillars'],
            'additionalProperties': False,
            'properties': {
                'slug': {'type': 'string'},
                'moc': {'type': 'string'},
                'question': {'type': 'string'},
                'track': {'type': 'string'},
                'pillars': {
                    'type': 'array',
                    'items': {
                        'type': 'object',
                        'required': ['name', 'why', 'card_ids'],
                        'additionalProperties': False,
                        'properties': {
                            'name': {'type': 'string'},
                            'why': {'type': 'string'},
                            'card_ids': {'type': 'array', 'items': {'type': 'string'}},
                        },
                    },
                },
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

ITEM = 'regroup'


def _clip(text: str, n: int) -> str:
    text = ' '.join((text or '').split())
    return text if len(text) <= n else text[:n - 1] + '…'


def _is_forbidden_name(name: str) -> bool:
    low = name.strip().lower()
    if low in FORBIDDEN_NAMES:
        return True
    if any(word in name for word in labels.FORBIDDEN_PILLAR_SUBSTRINGS):
        return True
    return False


# ---------------------------------------------------------------------------
# Scanning & batch evidence packet
# ---------------------------------------------------------------------------
def scan_oversize(snapshot, pointer_rows=None, *, threshold: int | None = None,
                  domain: str | None = None) -> list[dict]:
    """Return every pillar whose total members (home + cross-domain pointers) reach ``threshold``."""
    line = topics.PILLAR_REVIEW_AT if threshold is None else threshold
    mems = membership.members(snapshot, pointer_rows, domain=domain)
    by_pillar: dict[tuple[str, str], dict[str, int]] = {}
    for m in mems:
        if not m.pillar:
            continue
        bucket = by_pillar.setdefault((m.domain, m.pillar), {'home': 0, 'pointer': 0})
        bucket['pointer' if m.via == 'pointer' else 'home'] += 1
    out = []
    for (dom, pil), counts in by_pillar.items():
        total = counts['home'] + counts['pointer']
        if total >= line:
            out.append({
                'domain': dom,
                'pillar': pil,
                'total_members': total,
                'home_count': counts['home'],
                'pointer_count': counts['pointer'],
                'threshold': line,
            })
    out.sort(key=lambda r: (-r['total_members'], r['domain'], r['pillar']))
    return out


def evidence(snapshot, domain: str, pillar: str, pointer_rows=None) -> dict:
    """Build the single-batch evidence packet for one pillar (all home + pointer members + Louvain hints)."""
    domains = (snapshot.catalog or {}).get('domains') or {}
    if domain not in domains:
        raise ValueError(f'unknown domain: {domain}')
    meta = domains[domain] if isinstance(domains[domain], dict) else {}
    tax = snapshot.taxonomies.get(meta.get('moc')) or {}
    pillars = [p for p in tax.get('pillars') or [] if isinstance(p, dict) and isinstance(p.get('name'), str)]

    all_dom_mems = membership.members(snapshot, pointer_rows, domain=domain)
    counts = Counter(m.pillar for m in all_dom_mems if m.pillar)
    pillar_mems = [m for m in all_dom_mems if m.pillar == pillar]
    if not pillar_mems:
        raise ValueError(f'no members under pillar {pillar!r} of domain {domain!r}')

    member_ids = {m.card_id for m in pillar_mems if m.card_id in snapshot.cards}
    via_map = {m.card_id: m.via for m in pillar_mems}
    try:
        groups, scattered = topics.partition(snapshot, member_ids)
    except ImportError:
        groups, scattered = [sorted(member_ids)], []

    members_payload = []
    for m in pillar_mems:
        card = snapshot.cards.get(m.card_id)
        if card is None:
            continue
        rels = [
            {'type': r['type'], 'target': r['target']}
            for r in (card.fm.get('relations') or ())
            if isinstance(r, dict) and isinstance(r.get('type'), str) and isinstance(r.get('target'), str)
            and r['target'] in member_ids
        ]
        members_payload.append({
            'id': card.id,
            'title': card.title,
            'essence': _clip(essence_of(card.body) or '', ESSENCE),
            'via': m.via,
            'home_domain': m.home_domain,
            'relations': rels,
        })

    why = next((p.get('why', '') for p in pillars if p['name'] == pillar), '')
    return {
        'domain': {
            'id': domain,
            'title': meta.get('moc') or domain,
            'question': meta.get('question', ''),
            'members': sum(counts.values()),
            'pillars': [{'name': p['name'], 'why': p.get('why', ''), 'members': counts.get(p['name'], 0)}
                        for p in pillars],
        },
        'other_domains': sorted(d for d in domains if d != domain),
        'pillar': {
            'name': pillar,
            'why': why,
            'total_members': len(members_payload),
            'home_count': sum(1 for m in members_payload if m['via'] == 'home'),
            'pointer_count': sum(1 for m in members_payload if m['via'] == 'pointer'),
            'review_at': topics.PILLAR_REVIEW_AT,
        },
        'members': members_payload,
        'louvain_hints': {
            'groups': [{'id': f'g{i}', 'size': len(g), 'card_ids': list(g),
                        'pointer_ids': [cid for cid in g if via_map.get(cid) == 'pointer']}
                       for i, g in enumerate(groups, 1)],
            'scattered': list(scattered),
        },
    }


def packet_of(snapshot, domain: str, pillar: str, pointer_rows=None) -> dict:
    cat_lang = (snapshot.catalog or {}).get('language') if isinstance(snapshot.catalog, dict) else None
    language = cat_lang if cat_lang in ('zh', 'en') else config.current().card_language
    return {
        'kind': KIND,
        'method_version': METHOD,
        'language': language,
        **evidence(snapshot, domain, pillar, pointer_rows),
    }


def job_id_of(packet: dict) -> str:
    return 'regroup-' + digest(jobs.encoded(packet))[:16]


def prepare(root: Path, *, domain: str | None = None, pillar: str | None = None,
            threshold: int | None = None) -> dict:
    """Freeze one oversize (or named) pillar's evidence packet into a regroup job."""
    root = Path(root)
    snapshot = read_snapshot(root)
    ptrs = pointer_store.load(root)
    if pillar is None:
        oversize = scan_oversize(snapshot, ptrs, threshold=threshold, domain=domain)
        if not oversize:
            raise ValueError('no oversize pillar found to regroup')
        domain = oversize[0]['domain']
        pillar = oversize[0]['pillar']
    elif domain is None:
        found = sorted({m.domain for m in membership.members(snapshot, ptrs, pillar=pillar)})
        if len(found) != 1:
            raise ValueError(
                f'pillar {pillar!r} is in {len(found)} domains; give --domain' if found
                else f'no members under pillar {pillar!r}'
            )
        domain = found[0]
    packet = packet_of(snapshot, domain, pillar, ptrs)
    return jobs.create(root, job_id_of(packet), KIND, packet)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def validate(packet: dict, candidate: dict) -> dict:
    """Validate a model's regroup plan against ``packet`` (raises :class:`AnswerError`)."""
    if not isinstance(candidate, dict):
        raise AnswerError('regroup answer must be a JSON object')
    problems: list[str] = []
    decision = candidate.get('decision')
    if decision not in DECISIONS:
        problems.append(f'decision must be one of {list(DECISIONS)}')
    argument = candidate.get('argument')
    if not isinstance(argument, str) or len(argument.strip()) < 8:
        problems.append('argument must be a clear non-empty explanation (>= 8 characters)')

    all_member_ids = [m['id'] for m in packet.get('members') or ()]
    member_set = set(all_member_ids)
    other_pillars = {p['name'] for p in (packet.get('domain') or {}).get('pillars') or ()} - {
        (packet.get('pillar') or {}).get('name')
    }

    if decision == 'split_pillars':
        named = candidate.get('pillars')
        if not isinstance(named, list) or len(named) < 2:
            problems.append('split_pillars requires at least 2 target pillars')
            named = []
        seen_names: set[str] = set()
        assigned: list[str] = []
        for i, p in enumerate(named):
            if not isinstance(p, dict):
                problems.append(f'pillars[{i}] must be an object')
                continue
            name = (p.get('name') or '').strip()
            why = (p.get('why') or '').strip()
            cids = p.get('card_ids')
            if not 2 <= len(name) <= NAME_MAX or '\n' in name:
                problems.append(f'pillars[{i}]: name must be 2-{NAME_MAX} chars on one line')
            elif _is_forbidden_name(name):
                problems.append(f'pillars[{i}]: catch-all pillar name {name!r} is not allowed')
            elif name in other_pillars:
                problems.append(f'pillars[{i}]: {name!r} is already another pillar of this domain')
            elif name in seen_names:
                problems.append(f'pillars[{i}]: duplicate pillar name {name!r}')
            seen_names.add(name)
            if len(why) < 4:
                problems.append(f'pillars[{i}] ({name}): why must explain what this pillar answers')
            if not isinstance(cids, list) or not cids or not all(isinstance(x, str) for x in cids):
                problems.append(f'pillars[{i}] ({name}): card_ids must be a non-empty list of member ids')
            else:
                assigned.extend(cids)
        if named:
            if len(assigned) != len(set(assigned)):
                dups = sorted(cid for cid, n in Counter(assigned).items() if n > 1)
                problems.append(f'members assigned to multiple pillars: {dups[:8]}')
            missing = sorted(member_set - set(assigned))
            extra = sorted(set(assigned) - member_set)
            if missing:
                problems.append(f'split_pillars must assign every member (including pointers); missing: {missing[:8]}')
            if extra:
                problems.append(f'unknown member ids not in this pillar: {extra[:8]}')
        if candidate.get('new_domain'):
            problems.append('split_pillars must not include new_domain')

    elif decision == 'keep':
        revisit = candidate.get('revisit_when')
        if not isinstance(revisit, str) or len(revisit.strip()) < 4:
            problems.append('keep requires revisit_when describing what evidence triggers re-evaluation')
        if candidate.get('pillars') or candidate.get('new_domain'):
            problems.append('keep must not include pillars or new_domain')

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
            if not isinstance(nd.get('moc'), str) or not nd['moc'].strip():
                problems.append('new_domain.moc must be non-empty')
            if not isinstance(nd.get('question'), str) or not nd['question'].strip():
                problems.append('new_domain.question must be non-empty')
            nd_pillars = nd.get('pillars')
            if not isinstance(nd_pillars, list) or not nd_pillars:
                problems.append('new_domain.pillars must be a non-empty list')
                nd_pillars = []
            moved_ids: list[str] = []
            seen_nd_names: set[str] = set()
            for i, p in enumerate(nd_pillars):
                if not isinstance(p, dict):
                    problems.append(f'new_domain.pillars[{i}] must be an object')
                    continue
                name = (p.get('name') or '').strip()
                why = (p.get('why') or '').strip()
                cids = p.get('card_ids')
                if not 2 <= len(name) <= NAME_MAX or _is_forbidden_name(name):
                    problems.append(f'new_domain.pillars[{i}]: invalid or catch-all name {name!r}')
                if name in seen_nd_names:
                    problems.append(f'new_domain.pillars[{i}]: duplicate name {name!r}')
                seen_nd_names.add(name)
                if len(why) < 4:
                    problems.append(f'new_domain.pillars[{i}]: why must be non-empty')
                if not isinstance(cids, list) or not cids:
                    problems.append(f'new_domain.pillars[{i}]: card_ids must be non-empty')
                else:
                    moved_ids.extend(cids)
            if len(moved_ids) != len(set(moved_ids)):
                problems.append('new_domain assigns a card twice')
            unknown = sorted(set(moved_ids) - member_set)
            if unknown:
                problems.append(f'new_domain references unknown members: {unknown[:8]}')
            if not moved_ids:
                problems.append('new_domain must move at least one member')
        if candidate.get('pillars'):
            problems.append('new_domain must not include top-level pillars')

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
# Build PlacementPlan & execute closed loop
# ---------------------------------------------------------------------------
def build_placement_plan(root: Path, snapshot, packet: dict, candidate: dict, *, job_id: str) -> placement.PlacementPlan:
    """Translate a validated regroup ``candidate`` into a single atomic :class:`placement.PlacementPlan`."""
    domain = packet['domain']['id']
    old_pillar = packet['pillar']['name']
    decision = candidate['decision']
    member_by_id = {m['id']: m for m in packet['members']}

    if decision == 'keep':
        return placement.plan(
            snapshot,
            reason=candidate['argument'].strip(),
            evidence=(job_id,),
            rebuild_entries=False,
            review_page_mode='none',
            rebuild_all_mocs=False,
            keep_records=({
                'domain': domain,
                'pillar': old_pillar,
                'reason': candidate['argument'].strip(),
                'revisit_when': candidate['revisit_when'].strip(),
            },),
            touched_pillars=((domain, old_pillar),),
        )

    if decision == 'split_pillars':
        domains_meta = snapshot.catalog.get('domains') or {}
        moc_title = domains_meta[domain]['moc']
        taxonomy = snapshot.taxonomies.get(moc_title)
        if not isinstance(taxonomy, dict) or not isinstance(taxonomy.get('pillars'), list):
            raise ValueError(f'map {moc_title!r} has no taxonomy file')

        targets = [
            {'name': p['name'].strip(), 'why': p['why'].strip(), 'ids': list(p['card_ids'])}
            for p in candidate['pillars']
        ]
        target_names = [t['name'] for t in targets]
        emptied = {old_pillar} if old_pillar not in set(target_names) else set()

        new_tax = copy.deepcopy(taxonomy)
        ordered, _ = _ordered(new_tax, targets, old_pillar, emptied)
        whys = {t['name']: t['why'] for t in targets}
        for p in ordered:
            if p['name'] in whys:
                p['why'] = whys[p['name']]
            p['topics'] = levels.pillar_topics(p)
        new_tax['pillars'] = ordered

        moves: list[placement.Move] = []
        pointer_moves: list[placement.PointerMove] = []
        for t in targets:
            new_p = t['name']
            for cid in t['ids']:
                m = member_by_id[cid]
                if m['via'] == 'pointer':
                    pointer_moves.append(placement.PointerMove(domain, old_pillar, new_p, cid))
                else:
                    moves.append(placement.Move(cid, domain, new_p, new_p))

        touched = [(domain, old_pillar)] + [(domain, name) for name in target_names]
        return placement.plan(
            snapshot,
            moves=moves,
            pointer_moves=pointer_moves,
            taxonomy_overrides={moc_title: new_tax},
            pillar_map={domain: {old_pillar: target_names}},
            reason=candidate['argument'].strip(),
            evidence=(job_id,),
            rebuild_entries=True,
            review_page_mode='if_exists',
            rebuild_all_mocs=True,
            touched_pillars=touched,
            only_placement_lines=True,
        )

    # decision == 'new_domain'
    from .domcreate import _catalog_after
    nd = candidate['new_domain']
    new_slug = nd['slug'].strip()
    new_moc = nd['moc'].strip()
    new_question = nd['question'].strip()
    tracks = snapshot.catalog.get('tracks') or []
    track_id = nd.get('track') or (tracks[0]['id'] if tracks else 'default')
    new_catalog = _catalog_after(
        snapshot.catalog,
        {'domain': new_slug, 'moc': new_moc, 'question': new_question, 'track': track_id},
        {'relation_words': []},
    )
    new_tax = {
        'title': new_moc,
        'narrative': new_question,
        'pillars': [
            {'name': p['name'].strip(), 'order': i, 'why': p['why'].strip(), 'topics': [p['name'].strip()]}
            for i, p in enumerate(nd['pillars'], 1)
        ],
    }

    moves = []
    add_ptrs = []
    remove_ptrs = []
    moved_all: set[str] = set()
    now_iso = jobs.now()
    for p in nd['pillars']:
        pname = p['name'].strip()
        for cid in p['card_ids']:
            moved_all.add(cid)
            m = member_by_id[cid]
            if m['via'] == 'pointer':
                # Re-mount pointer in the new domain instead of old domain
                remove_ptrs.append((domain, old_pillar, cid))
                if m['home_domain'] != new_slug:
                    add_ptrs.append(pointer_store.make_row(new_slug, pname, cid, at=now_iso, job_id=job_id))
            else:
                moves.append(placement.Move(cid, new_slug, pname, pname))

    # If every member of old_pillar left (and domain still has another pillar), remove old_pillar
    tax_overrides: dict[str, dict] = {new_moc: new_tax}
    src_moc = (snapshot.catalog.get('domains') or {})[domain]['moc']
    src_tax = copy.deepcopy(snapshot.taxonomies.get(src_moc) or {})
    remaining_members = [cid for cid in member_by_id if cid not in moved_all]
    if not remaining_members and isinstance(src_tax.get('pillars'), list) and len(src_tax['pillars']) > 1:
        src_tax['pillars'] = [p for p in src_tax['pillars']
                              if not (isinstance(p, dict) and p.get('name') == old_pillar)]
        tax_overrides[src_moc] = src_tax

    return placement.plan(
        snapshot,
        moves=moves,
        add_pointers=add_ptrs,
        remove_pointers=remove_ptrs,
        taxonomy_overrides=tax_overrides,
        catalog_override=new_catalog,
        pillar_map={domain: {old_pillar: [p['name'].strip() for p in nd['pillars']]}},
        reason=candidate['argument'].strip(),
        evidence=(job_id,),
        rebuild_entries=True,
        review_page_mode='if_exists',
        rebuild_all_mocs=True,
        touched_pillars=((domain, old_pillar),),
    )


def apply(root: Path, job_id: str, *, dry_run: bool = False, require_review: bool = False) -> dict:
    """Validate and apply (or dry-run) a regroup job via :func:`secondbrain.placement.apply`."""
    root = Path(root)
    state = jobs.load(root, job_id)
    if state.get('kind') != KIND:
        raise ValueError(f'{job_id} is not a regroup job')
    packet = jobs.read_input(root, job_id)
    candidate = validate(packet, jobs.artifact(root, state, 'candidate'))
    review = jobs.artifact(root, state, 'review') if state.get('review') else None
    if require_review:
        if review is None:
            raise ValueError(f'regroup job {job_id} requires an independent review before apply')
        check_review(packet, candidate, review)
        item = (review.get('items') or [{}])[0]
        if item.get('decision') != 'accept':
            return jobs.update(root, job_id, status='needs_revision',
                               pending=[{'decision': item.get('decision'), 'reason': item.get('reason')}],
                               applied_paths=[])

    snapshot = read_snapshot(root)
    pplan = build_placement_plan(root, snapshot, packet, candidate, job_id=job_id)
    res = placement.apply(root, pplan, job_id=job_id, dry_run=dry_run, snapshot=snapshot)

    summary = {
        'decision': candidate['decision'],
        'domain': packet['domain']['id'],
        'pillar': packet['pillar']['name'],
        'argument': candidate['argument'],
        'moves': len(res.moves),
        'pointer_moves': len(res.pointer_moves),
        'pillar_map': res.pillar_map,
        'pages_written': res.pages_written,
        'pages_removed': list(res.pages_removed),
        'changed_files': res.changed_files,
        'paths': list(res.paths),
        **({'revisit_when': candidate['revisit_when']} if candidate.get('revisit_when') else {}),
        **({'rollback': res.rollback} if res.rollback else {}),
        **({'review': (review.get('items') or [{}])[0]} if review else {}),
    }
    if dry_run:
        return {'status': 'planned', 'job_id': job_id, 'regroup': summary, **summary}

    return jobs.update(
        root,
        job_id,
        status='applied',
        regroup=summary,
        applied_paths=list(res.paths),
        rollback=res.rollback,
    )


def apply_reviewed(root: Path, job_id: str) -> dict:
    """Runner apply callback: apply an independently reviewed regroup job."""
    return apply(root, job_id, dry_run=False, require_review=True)


def run(
    root: Path,
    *,
    domain: str | None = None,
    pillar: str | None = None,
    producer=None,
    reviewer=None,
    plan_spec: dict | None = None,
    apply_changes: bool = False,
    threshold: int | None = None,
    require_review: bool = True,
) -> dict:
    """Closed-loop regroup entry point: freeze evidence -> obtain/validate plan -> execute via ``placement.apply``."""
    root = Path(root)
    state = prepare(root, domain=domain, pillar=pillar, threshold=threshold)
    job_id = state['job_id']
    packet = jobs.read_input(root, job_id)

    if plan_spec is not None:
        candidate = validate(packet, plan_spec)
        snapshot = read_snapshot(root)
        pplan = build_placement_plan(root, snapshot, packet, candidate, job_id=job_id)
        res = placement.apply(root, pplan, job_id=job_id, dry_run=not apply_changes, snapshot=snapshot)
        summary = {
            'status': res.status,
            'job_id': job_id,
            'decision': candidate['decision'],
            'domain': packet['domain']['id'],
            'pillar': packet['pillar']['name'],
            'argument': candidate['argument'],
            'moves': len(res.moves),
            'pointer_moves': len(res.pointer_moves),
            'pillar_map': res.pillar_map,
            'pages_written': res.pages_written,
            'pages_removed': list(res.pages_removed),
            'changed_files': res.changed_files,
            'paths': list(res.paths),
            **({'revisit_when': candidate['revisit_when']} if candidate.get('revisit_when') else {}),
            **({'rollback': res.rollback} if res.rollback else {}),
        }
        if apply_changes:
            jobs.update(root, job_id, status='applied', regroup=summary, applied_paths=list(res.paths))
        return summary

    if producer is None:
        raise ValueError('provide either producer executor or plan_spec')

    if reviewer is not None and require_review:
        from .runner import run_job
        out = run_job(root, job_id, producer=producer, reviewer=reviewer, apply=apply_changes)
        if not apply_changes and out.get('status') == 'review_submitted':
            return apply(root, job_id, dry_run=True, require_review=True)
        return out

    # Single-stage producer (no independent review required)
    from .runner import call_executor, prompt as load_prompt
    call_executor(
        root, job_id, producer, role='producer', step='produce',
        prompt_text=load_prompt('regroup.md'), packet=packet, output_schema=SCHEMA,
    )
    return apply(root, job_id, dry_run=not apply_changes, require_review=False)


def lookup(root: Path, snapshot, domain: str, pillar: str, pointer_rows=None) -> dict:
    """What ``sb status`` shows for an oversize pillar: existing regroup job summary or the ``sb regroup`` command."""
    try:
        job_id = job_id_of(packet_of(snapshot, domain, pillar, pointer_rows))
    except ValueError:
        return {}
    try:
        state = jobs.load(root, job_id)
    except ValueError:
        state = None
    if state and state.get('status') == 'applied' and state.get('regroup'):
        return {'regroup_result': {**state['regroup'], 'job': job_id}}
    return {'regroup': f'sb regroup --domain {domain} --pillar {pillar} --apply'}
