"""Classification packets and checked metadata-only changes."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from . import jobs, labels
from .catalog import category_pairs, taxonomy_packet
from .evidence import check_verbatim
from .schemas import AnswerError
from .store import Change, Conflict, apply_changes, digest, read_bytes
from .vault import (Card, Snapshot, card_packet, parse_note, patch_frontmatter, pillars_of, placement_updates,
                    read_snapshot, with_topic)


class AnswerConflict(Conflict, AnswerError):
    """An answer a check refuses because it names a state other than the one the job froze (a conflict the answer
    makes): the answer's refusal, counted like any other."""


def writable_snapshot(snapshot: Snapshot) -> None:
    # Missing curated MOCs are residuals to resolve; malformed identity/storage
    # is not safe to write through, even when a different card was requested.
    # an unreadable guide file only takes its texts off the pages; the next `sb guide` writes it again (one where an
    # earlier version kept it: the next `sb refresh --apply` or `sb guide --apply` moves it)
    fatal = [x for x in snapshot.issues
             if x.get('code') not in {'missing_taxonomy', 'guide_unreadable', 'guide_old_location'}]
    if fatal:
        shown = '; '.join(_describe_issue(x) for x in fatal[:5])
        more = f' (and {len(fatal) - 5} more)' if len(fatal) > 5 else ''
        raise ValueError(f'The vault has {len(fatal)} unresolved problem(s); nothing is written until they are '
                         f'fixed: {shown}{more}. Run `sb status` for the full list.')
    labels.check_language(snapshot)


def _describe_issue(issue: dict) -> str:
    where = issue.get('path') or issue.get('id') or issue.get('card') or ''
    detail = issue.get('message') or issue.get('detail') or ''
    return ' '.join(str(x) for x in (issue.get('code'), where, detail) if x)


def prepare(root: Path, *, ids: list[str] | None = None, domain: str | None = None,
            limit: int | None = None, job_id: str,
            repair_invalid: bool = False, _snapshot: Snapshot | None = None) -> dict:
    snapshot = _snapshot or read_snapshot(root)
    if snapshot.root.resolve() != root.resolve():
        raise ValueError('the snapshot belongs to another vault')
    writable_snapshot(snapshot)
    if ids is not None:
        if len(ids) != len(set(ids)) or any(i not in snapshot.cards for i in ids):
            raise ValueError('Card ids repeated or unknown')
        cards = [snapshot.cards[i] for i in ids]
    else:
        def eligible(c):
            pair = (c.fm.get('pillar'), c.fm.get('topic'))
            return (all(pair) and pair not in category_pairs(snapshot, c.domain)) if repair_invalid else not all(pair)
        cards = [c for c in snapshot.cards.values() if (not domain or c.domain == domain) and eligible(c)]
    cards.sort(key=lambda c: (c.domain, c.id))
    if limit is not None:
        if limit < 1:
            raise ValueError('Batch size must be positive')
        cards = cards[:limit]
    if not cards:
        return {'status': 'unchanged', 'job_id': job_id, 'input_count': 0}
    packet = {'kind': 'classification', 'method_version': 'classification/1',
              'repair_invalid': repair_invalid,
              'cards': [card_packet(c) for c in cards],
              'catalog': snapshot.catalog,
              'taxonomy': taxonomy_packet(snapshot, sorted({c.domain for c in cards})),
              'taxonomy_sha256': taxonomy_fingerprint(snapshot, sorted({c.domain for c in cards})),
              'taxonomy_scope': sorted({c.domain for c in cards}),
              'snapshot_fingerprint': snapshot.fingerprint}
    state = jobs.create(root, job_id, 'classification', packet)
    return {**state, 'input_count': len(cards), 'domains': sorted({c.domain for c in cards})}


def taxonomy_fingerprint(snapshot: Snapshot, domains: list[str] | None = None) -> str:
    taxonomies = snapshot.taxonomies
    if domains is not None:
        mocs = {snapshot.catalog['domains'][d]['moc'] for d in domains}
        taxonomies = {m: snapshot.taxonomies.get(m) for m in sorted(mocs)}
    return digest(jobs.encoded({'catalog': snapshot.catalog, 'taxonomies': taxonomies}))


def validate(packet: dict, proposal: dict, *, check_evidence: bool = True,
             check_assignment: bool = True) -> list[dict]:
    rows = proposal.get('items')
    if not isinstance(rows, list):
        raise AnswerError('A classification proposal must be {items:[...]}')
    expected = {c['id']: c for c in packet['cards']}
    ids = [r.get('id') for r in rows if isinstance(r, dict)]
    if len(ids) != len(rows) or len(ids) != len(set(ids)) or set(ids) != set(expected):
        import collections
        dupes = sorted(i for i, n in collections.Counter(ids).items() if n > 1)
        missing = sorted(set(expected) - set(ids))
        unknown = sorted(set(ids) - set(expected))
        detail = []
        if missing:
            detail.append('missing: ' + ', '.join(missing[:12])
                          + (f' and more ({len(missing)} in all)' if len(missing) > 12 else ''))
        if dupes:
            detail.append('repeated: ' + ', '.join(dupes[:8]))
        if unknown:
            detail.append('not in this batch: ' + ', '.join(unknown[:8]))
        raise AnswerError('A classification proposal must cover every id of the batch exactly once (' + '; '.join(detail) + ')')
    version_errors = []
    for row in rows:
        card = expected[row['id']]
        got = row.get('input_sha256')
        if isinstance(got, str):
            got = got.strip()
            row['input_sha256'] = got
        if not got:
            # The binding means "this proposal is about the frozen bytes", and the frozen packet
            # holds them; when the model leaves the hash out it is filled in from the packet, which
            # does not weaken the binding (unknown ids were refused above).
            row['input_sha256'] = card['sha256']
        elif got != card['sha256']:
            exp = card['sha256']
            pos = next((i for i, (a, b) in enumerate(zip(exp, got)) if a != b), min(len(exp), len(got)))
            version_errors.append(
                f'{row["id"]} should be {exp}; the submitted value differs from position {pos} on '
                f'(submitted part {got[max(0, pos - 4):pos + 8]!r}, length {len(got)}; '
                f'check for invisible or full-width characters and the length)')
    if version_errors:
        raise AnswerConflict('Wrong input_sha256 in the proposal (expected values listed; fix them from the frozen packet '
                       'and submit again): ' + '; '.join(version_errors))
    for row in rows:
        card = expected[row['id']]
        if row.get('disposition') not in {'assigned', 'taxonomy_gap', 'needs_domain_review'}:
            raise AnswerError(f'No valid disposition: {row["id"]}')
        if check_evidence:
            problem = check_verbatim(card['body'], row.get('evidence_quote'))
            if problem:
                raise AnswerError(f'Evidence is not a verbatim quote of the card body: {row["id"]} ({problem})')
        if not isinstance(row.get('reason'), str) or not row['reason'].strip():
            raise AnswerError(f'Classification reason missing: {row["id"]}')
        if check_assignment and row['disposition'] == 'assigned' and (not row.get('pillar') or not row.get('topic')):
            raise AnswerError(f'Fill both pillar and topic, not only one: {row["id"]}')
    return rows


def _frozen_category_pairs(packet: dict, domain: str) -> set[tuple[str, str]]:
    taxonomy = packet.get('taxonomy')
    if (not isinstance(taxonomy, dict)
            or not isinstance(taxonomy.get('taxonomies'), dict)
            or not isinstance(packet.get('catalog'), dict)):
        return set()
    return category_pairs(SimpleNamespace(catalog=packet.get('catalog'),
                                          taxonomies=taxonomy['taxonomies']), domain)


def _validate_candidate_shape(packet: dict, candidate: dict) -> list[dict]:
    if not isinstance(candidate, dict) or not isinstance(candidate.get('items'), list):
        raise AnswerError('A classification proposal must be {items:[...]}')
    rows = candidate['items']
    for row in rows:
        if not isinstance(row, dict):
            raise AnswerError('Every item of a classification proposal must be an object')
        cid = row.get('id')
        if not isinstance(cid, str) or not cid:
            raise AnswerError('Every classification proposal id must be a non-empty string')
        disposition = row.get('disposition')
        if not isinstance(disposition, str) or disposition not in {
                'assigned', 'taxonomy_gap', 'needs_domain_review'}:
            raise AnswerError(f'No valid disposition: {cid}')
    return rows


def validate_submission(packet: dict, payload: dict, *, role: str,
                        candidate: dict | None = None, **_context) -> dict:
    """Validate a submission before it can become a persisted artifact."""
    if role == 'producer':
        rows = _validate_candidate_shape(packet, payload)
        validate(packet, payload, check_evidence=True)
        for row in rows:
            for key in ('pillar', 'topic'):
                if key in row and row[key] is not None and not isinstance(row[key], str):
                    raise AnswerError(f'{key} must be null or a string: {row["id"]}')
            card = next(c for c in packet['cards'] if c['id'] == row['id'])
            if 'domain' in row and (not isinstance(row['domain'], str)
                                    or row['domain'] != card.get('domain')):
                raise AnswerConflict(f'A classification submission cannot move a card to another domain: {row["id"]}')
            if row['disposition'] == 'assigned':
                if (not isinstance(row.get('pillar'), str) or not row['pillar'].strip()
                        or not isinstance(row.get('topic'), str) or not row['topic'].strip()):
                    raise AnswerError(f'An assigned item needs non-empty pillar and topic strings: {row["id"]}')
                if (row['pillar'], row['topic']) not in _frozen_category_pairs(packet, card.get('domain')):
                    raise AnswerError(f'Classification is not in the frozen taxonomy: {row["id"]}')
        return payload
    if role != 'reviewer':
        raise ValueError(f'Unknown submission role: {role}')
    if candidate is None:
        raise ValueError('A review submission needs the candidate it reviews')
    candidate_rows = _validate_candidate_shape(packet, candidate)
    validate(packet, candidate, check_evidence=False, check_assignment=False)
    review_items = payload.get('items') if isinstance(payload, dict) else None
    if not isinstance(review_items, list):
        raise AnswerError('A review must be {items:[{id,decision,reason}]}')
    for finding in review_items:
        if not isinstance(finding, dict) or not isinstance(finding.get('id'), str) or not finding['id']:
            raise AnswerError('Every review item id must be a non-empty string')
        if (not isinstance(finding.get('decision'), str)
                or finding['decision'] not in {'accept', 'revise'}
                or not isinstance(finding.get('reason'), str)
                or not finding['reason'].strip()):
            raise AnswerError('Every review item needs a decision and a specific reason')
    findings = review_rows(candidate_rows, payload)
    inputs = {c['id']: c for c in packet['cards']}
    for row in candidate_rows:
        card = inputs[row['id']]
        if 'domain' in row and (not isinstance(row['domain'], str)
                                or row['domain'] != card.get('domain')):
            raise AnswerConflict(f'A classification submission cannot move a card to another domain: {row["id"]}')
        if findings[row['id']]['decision'] != 'accept':
            continue
        for key in ('pillar', 'topic'):
            if key in row and row[key] is not None and not isinstance(row[key], str):
                raise AnswerError(f'{key} must be null or a string: {row["id"]}')
        if check_verbatim(card['body'], row.get('evidence_quote')):
            raise AnswerError(f'Evidence of an accepted item is not a verbatim quote of the card body: {row["id"]}')
        if row['disposition'] == 'assigned':
            if (row['pillar'], row['topic']) not in _frozen_category_pairs(packet, card.get('domain')):
                raise AnswerError(f'Classification is not in the frozen taxonomy: {row["id"]}')
    return payload


def evidence_errors(packet: dict, rows: list[dict]) -> dict[str, str]:
    inputs = {c['id']: c for c in packet['cards']}
    return {r['id']: 'The quote is not verbatim from the frozen card body; revise it and have it reviewed again'
            for r in rows if check_verbatim(inputs[r['id']]['body'], r.get('evidence_quote'))}


def require_accepted_evidence(packet, rows, findings):
    for cid in evidence_errors(packet, rows):
        if findings[cid]['decision'] == 'accept':
            raise ValueError(f'Evidence of an accepted item is not a verbatim quote of the card body: {cid}')


def review_rows(rows: list[dict], review: dict) -> dict[str, dict]:
    findings = review.get('items')
    if not isinstance(findings, list):
        raise AnswerError('A review must be {items:[{id,decision,reason}]}')
    ids = [x.get('id') for x in findings if isinstance(x, dict)]
    if len(ids) != len(findings) or len(ids) != len(set(ids)) or set(ids) != {x['id'] for x in rows}:
        raise AnswerError('The independent review does not cover every candidate item')
    for x in findings:
        if x.get('decision') not in {'accept', 'revise'} or not isinstance(x.get('reason'), str) or not x['reason'].strip():
            raise AnswerError('Every review item needs a decision and a specific reason')
    return {x['id']: x for x in findings}


def check_review(packet: dict, candidate: dict, review: dict) -> dict:
    """A review covers the proposal it answers, each item once, as :func:`apply` reads it."""
    return review_rows(validate(packet, candidate, check_evidence=False), review)


def stage_changes(snapshot: Snapshot, packet: dict, rows: list[dict], findings: dict[str, dict]):
    require_accepted_evidence(packet, rows, findings)
    if taxonomy_fingerprint(snapshot, packet.get('taxonomy_scope')) != packet['taxonomy_sha256']:
        raise Conflict('The taxonomy changed after preparation; prepare the affected cards again')
    inputs = {c['id']: c for c in packet['cards']}
    pending, changes, updated = [], [], dict(snapshot.cards)
    for row in rows:
        card = snapshot.cards.get(row['id'])
        if card is None or card.sha256 != inputs[row['id']]['sha256']:
            raise Conflict(f'Card changed after preparation: {row["id"]}')
        decision = findings[row['id']]
        if decision['decision'] != 'accept' or row['disposition'] != 'assigned':
            pending.append({'id': row['id'], 'disposition': row['disposition'],
                            'reason': decision['reason'] if decision['decision'] != 'accept' else row['reason'],
                            'proposal': row})
            continue
        if (row['pillar'], row['topic']) not in category_pairs(snapshot, card.domain):
            raise ValueError(f"Classification is not in this domain's taxonomy: {card.id}")
        old_pair = (card.fm.get('pillar'), card.fm.get('topic'))
        may_repair = packet.get('repair_invalid') is True and all(old_pair) and old_pair not in category_pairs(snapshot, card.domain)
        for key in ['pillar', 'topic']:
            if not may_repair and card.fm.get(key) and card.fm[key] != row[key]:
                raise Conflict(f'This run only fills empty fields and cannot overwrite the existing {key}: {card.id}')
        patches = {k: row[k] for k in ['pillar', 'topic'] if not card.fm.get(k) or (may_repair and card.fm.get(k) != row[k])}
        if not patches:
            continue
        if 'topic' in patches:  # a flat pillar's implicit topic is not stored (levels)
            patches['topic'] = placement_updates(row['pillar'], row['topic'])['topic']
        raw = patch_frontmatter(card.raw, patches)
        fm, body = parse_note(raw)
        fm = with_topic(fm, pillars_of(snapshot, card.domain))
        if body != card.body:
            raise ValueError(f'The classification patch would change the card body: {card.id}')
        changes.append(Change(card.path, card.sha256, raw))
        updated[card.id] = replace(card, raw=raw, fm=fm, body=body, sha256=digest(raw))
    return changes, replace(snapshot, cards=updated), pending


def projection_changes(root: Path, projection) -> list[Change]:
    result = []
    for rel, data in sorted(projection.files.items()):
        before = read_bytes(root, rel)
        if before != data:
            result.append(Change(rel, None if before is None else digest(before), data))
    return result


def snapshot_checks(snapshot: Snapshot, changes: list[Change]) -> dict:
    """Bind projection inputs to the bytes actually read, including other cards."""
    checks = dict(snapshot.read_hashes)
    for change in changes:
        if change.relative_path in checks:
            if checks[change.relative_path] != change.before_sha256:
                raise Conflict(f'A projection input changed after it was read: {change.relative_path}')
            del checks[change.relative_path]
    return checks


def apply(root: Path, job_id: str) -> dict:
    from . import levels, placement
    state = jobs.load(root, job_id)
    if state['kind'] != 'classification':
        raise ValueError('This job is not a classification job')
    if state['status'] in {'applied', 'published', 'partial'}:
        return state
    resumed = jobs.resume_transaction(root, job_id)
    if resumed is not None:
        return resumed
    packet = jobs.read_input(root, job_id)
    proposal = jobs.artifact(root, state, 'candidate')
    rows = validate(packet, proposal, check_evidence=False)
    review = jobs.require_independent_review(root, state)
    findings = review_rows(rows, review)
    snapshot = read_snapshot(root)
    writable_snapshot(snapshot)
    changes, projected, pending = stage_changes(snapshot, packet, rows, findings)
    if not changes:
        return jobs.update(root, job_id, status='needs_revision' if pending else 'applied', pending=pending,
                           applied_paths=[], classified_count=0)
    changed_paths = {c.relative_path for c in changes}
    moves = []
    affected = set()
    for cid, card in projected.cards.items():
        if card.path not in changed_paths:
            continue
        affected.add(card.domain)
        moves.append(placement.Move(
            card_id=cid,
            to_domain=card.domain,
            to_pillar=card.fm['pillar'],
            to_topic=levels.stored_topic(card.fm['pillar'], card.fm.get('topic')),
        ))
    pplan = placement.PlacementPlan(
        moves=tuple(moves),
        reason='classification repair' if packet.get('repair_invalid') else 'classification apply',
        rebuild_entries=True,
        rebuild_all_mocs=False,
        review_page_mode='none',
        affected_domains=tuple(sorted(affected)),
    )
    pres = placement.apply(
        root,
        pplan,
        job_id=job_id,
        extra_changes=changes,
        check_invariants=True,
        snapshot=snapshot,
        record_log=bool(packet.get('repair_invalid')),
        finish_job_update={
            'status': 'partial' if pending else 'applied',
            'pending': pending,
            'classified_count': len(moves),
        },
    )
    return pres.job_state or jobs.load(root, job_id)


def reviewed_rows_with_repairs(root: Path, job_id: str, *, _depth: int = 0) -> list[dict]:
    """Resolve the single-child repair chain without a depth-based cutoff."""
    resolved = {}
    seen = set()
    current_id = job_id
    root_rows = None
    while current_id:
        if current_id in seen:
            raise Conflict('The chain of revision jobs has a cycle')
        seen.add(current_id)
        state = jobs.load(root, current_id)
        packet = jobs.read_input(root, current_id)
        rows = validate(packet, jobs.artifact(root, state, 'candidate'), check_evidence=False)
        findings = review_rows(rows, jobs.require_independent_review(root, state))
        require_accepted_evidence(packet, rows, findings)
        if root_rows is None:
            root_rows = rows
        for row in rows:
            resolved[row['id']] = {'row': row, 'finding': findings[row['id']], 'job_id': current_id}
        child_id = state.get('repair_child')
        if not child_id:
            break
        child_packet = jobs.read_input(root, child_id)
        rejected = {i for i, f in findings.items() if f['decision'] == 'revise'}
        if (child_packet.get('repair_parent') != current_id
                or child_packet.get('repair_parent_candidate') != state['candidate']['sha256']
                or child_packet.get('repair_parent_review') != state['review']['sha256']
                or {c['id'] for c in child_packet['cards']} != rejected):
            raise Conflict('The revision job does not belong to the counterexamples of this review')
        parent_cards = {c['id']: c for c in packet['cards']}
        if any(c != parent_cards[c['id']] for c in child_packet['cards']):
            raise Conflict('The revised cards differ from the versions in the parent job')
        current_id = child_id
    return [resolved[r['id']] for r in root_rows]
