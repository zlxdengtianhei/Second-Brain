"""Deterministic card rendering: structured fields in, Markdown card out.

Models never write card Markdown. The pipeline hands validated fields to
:func:`render_card`, which writes the frontmatter contract and the body
sections (essence, propositions, optional diagram, intuition and contrasts,
related, review cards). The "related" section is generated from the
frontmatter relations only: one ``type:: [[Title]]`` inline field per
(type, target) pair, so Breadcrumbs can read it, never a bare card id, never a
duplicate line. Relations marked ``tier: extension`` are folded into a
``<details>`` block in the plain ``[[Title]] — type`` form that Breadcrumbs
ignores. The diagram section is filled only from the diagram step's output
(validated IR turned into Mermaid by code); models never write Mermaid here.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

import yaml

from . import levels
from .rendering import normalize_markdown, normalize_math

#: Frontmatter keys that encode a card's current vault placement rather than its knowledge content.
PLACEMENT_KEYS = frozenset({'domain', 'pillar', 'topic'})


def content_digest(raw: bytes | str) -> str:
    """Content sha256 of a card independent of its vault placement.

    Removes ``domain``, ``pillar`` and ``topic`` from frontmatter (and normalizes the
    domain-scoped ``flashcards/<domain>`` tag to ``flashcards``) before hashing the
    canonical frontmatter plus body. Moving a card between pillars or domains keeps
    :func:`content_digest` strictly unchanged; editing the body, title, propositions,
    essence, relations, sources or non-placement metadata always changes it.
    """
    from .vault import parse_note
    data = raw.encode('utf-8') if isinstance(raw, str) else bytes(raw)
    fm, body = parse_note(data)
    domain = fm.get('domain') if isinstance(fm.get('domain'), str) else None
    domain_tag = f'flashcards/{domain}' if domain else None
    norm_fm: dict = {}
    for k, v in fm.items():
        if k in PLACEMENT_KEYS:
            continue
        if k == 'tags' and domain_tag is not None:
            if isinstance(v, list):
                v = ['flashcards' if t == domain_tag else t for t in v]
            elif v == domain_tag:
                v = 'flashcards'
        norm_fm[k] = v
    canonical = json.dumps(norm_fm, sort_keys=True, ensure_ascii=False, default=str) + '\n---\n' + body
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()

HEADINGS = {
    'zh': {'essence': '本质', 'propositions': '命题', 'diagram': '图',
           'intuition': '直觉与易混对比', 'related': '相关', 'flashcards': '复习卡',
           'intuition_label': '直觉：', 'contrast_label': '易混对比：', 'none': '暂无。',
           'extension': '拓展：可能存在关系（{n} 条）'},
    'en': {'essence': 'Essence', 'propositions': 'Propositions', 'diagram': 'Diagram',
           'intuition': 'Intuition and contrasts', 'related': 'Related', 'flashcards': 'Review cards',
           'intuition_label': 'Intuition: ', 'contrast_label': 'Contrast: ', 'none': 'None yet.',
           'extension': 'Extension: possible relations ({n})'},
}

KINDS = ('concept', 'mechanism', 'contrast', 'derivation', 'fact')
STATUSES = ('confirmed', 'needs-review')
#: Characters that break Obsidian file names or wiki links.
TITLE_FORBIDDEN = set('/\\:*?"<>|#^[]')
MAX_TITLE = 120
#: The longest title in UTF-8 bytes. A card's file is ``{title}.md``, and a file name holds 255 bytes on the common
#: file systems; what is left is room for the extension and for a suffix a sync tool or a rename may add. A Chinese or
#: Japanese character takes 3 bytes, so such a title holds 66 of them.
MAX_TITLE_BYTES = 200


def title_length_problem(title: str) -> str | None:
    """Why ``title`` is too long for a card's file name, or None: more than :data:`MAX_TITLE` characters, or more
    than :data:`MAX_TITLE_BYTES` bytes in UTF-8."""
    if len(title) > MAX_TITLE:
        return f'title is longer than {MAX_TITLE} characters'
    size = len(title.encode('utf-8'))
    if size > MAX_TITLE_BYTES:
        return (f'title takes {size} bytes as a file name (UTF-8), more than {MAX_TITLE_BYTES}: shorten it '
                f'(at most {MAX_TITLE_BYTES // 3} Chinese or Japanese characters)')
    return None


def title_problem(title: object) -> str | None:
    """``None`` when ``title`` can be used verbatim as the file name."""
    if not isinstance(title, str) or not title.strip():
        return 'title is empty'
    if title != title.strip():
        return 'title has leading or trailing spaces'
    if '\n' in title or '\r' in title or '\t' in title:
        return 'title contains a line break or tab'
    too_long = title_length_problem(title)
    if too_long:
        return too_long
    bad = sorted(set(title) & TITLE_FORBIDDEN)
    if bad:
        return f'title contains characters not allowed in file names or links: {"".join(bad)}'
    if title.startswith('.') or title.endswith('.'):
        return 'title must not start or end with a dot'
    return None


def slugify(value: str) -> str:
    slug = re.sub(r'[^a-z0-9]+', '-', value.lower()).strip('-')
    return slug[:60].strip('-')


@dataclass(frozen=True)
class Relation:
    type: str
    target: str            # card id
    target_title: str
    note: str | None = None
    tier: str | None = None


def _one_line(text: str) -> str:
    """``text`` on one Markdown line: each line break, with the blanks around it, becomes one space.

    Runs of spaces inside a line stay: they can be the point of the card (a
    string literal, or input such as ``3  10 -2`` read with ``split()``).
    """
    return re.sub(r'[ \t]*(?:\r\n|\r|\n)+[ \t]*', ' ', str(text)).strip()


def _patch_line(text: str) -> str:
    """One-line card text with LaTeX math normalized idempotently (preserves ``$...$`` and repairs bare math)."""
    return normalize_math(_one_line(text))[0]


def render_body(fields: dict, relations: list[Relation], *, language: str = 'en',
                diagram: str | None = None) -> str:
    """Body Markdown from validated fields.

    ``diagram`` is the finished text for the diagram section (a fenced Mermaid
    block from :func:`secondbrain.diagrams.fenced`) or ``None`` for no section.
    """
    h = HEADINGS[language]
    lines = [f'## {h["essence"]}', _one_line(fields['essence']), '',
             f'## {h["propositions"]}']
    lines += [f'- P{i}. {_one_line(p)}' for i, p in enumerate(fields['propositions'], 1)]
    lines.append('')
    if diagram:
        lines += [f'## {h["diagram"]}', diagram.strip('\n'), '']
    intuition = fields.get('intuition')
    confusions = fields.get('confusions') or []
    if intuition or confusions:  # an empty section is left out, as in hand-kept vaults
        lines.append(f'## {h["intuition"]}')
        if intuition:
            lines.append(f'- {h["intuition_label"]}{_one_line(intuition)}')
        lines += [f'- {h["contrast_label"]}{_one_line(c)}' for c in confusions]
        lines.append('')
    lines += render_related(relations, language=language)
    lines.append(f'## {h["flashcards"]}')
    lines += [f'{_one_line(c["q"])}::{_one_line(c["a"])}' for c in fields['flashcards']]
    text = '\n'.join(lines) + '\n'
    return normalize_markdown(text)[0]


def _related_lines(relations: list[Relation], language: str) -> tuple[list[str], list[str]]:
    """(core lines, extension lines) for ``relations``, one per (type, target)."""
    core, extension, seen = [], [], set()
    for rel in relations:
        key = (rel.type, rel.target)
        if key in seen or not rel.target_title:
            continue
        seen.add(key)
        note = _one_line(rel.note) if rel.note else ''
        suffix = (f'（{note}）' if language == 'zh' else f' ({note})') if note else ''
        if rel.tier == 'extension':
            extension.append(f'- [[{rel.target_title}]] — {rel.type}{suffix}')
        else:
            core.append(f'- {rel.type}:: [[{rel.target_title}]]{suffix}')
    return core, extension


def _details(extension: list[str], language: str) -> list[str]:
    summary = HEADINGS[language]['extension'].format(n=len(extension))
    return [f'<details><summary>{summary}</summary>', '', *extension, '', '</details>']


def render_related(relations: list[Relation], *, language: str = 'en') -> list[str]:
    """The related section; none when there are no relations (an empty section is left out)."""
    core, extension = _related_lines(relations, language)
    if not core and not extension:
        return []
    lines = [f'## {HEADINGS[language]["related"]}', *core]
    if extension:
        lines += [''] + _details(extension, language)
    lines.append('')
    return lines


def add_related(body: str, relations: list[Relation], *, language: str = 'en',
                all_relations: list[Relation] | None = None) -> str:
    """``body`` with ``relations`` added to its related section; every byte outside that section stays.

    New lines have the renderer's form. Lines already in the section, in any
    form, are kept as they are, and a relation whose ``[[title]]`` and type are
    already on one line there is not added again. A section that only says
    there is nothing yet, or a missing one (inserted before the review-card
    section, or at the end), is rendered from ``all_relations`` (the card's
    whole relation list) when given.
    """
    lines = body.split('\n')
    related = {f'## {h["related"]}': name for name, h in HEADINGS.items()}
    start = next((i for i, line in enumerate(lines) if line.rstrip() in related), None)
    # the card's own headings decide the language of what is added
    known = {f'## {text}': name for name, h in HEADINGS.items() for key, text in h.items()
             if key in {'essence', 'propositions', 'intuition', 'related', 'flashcards'}}
    language = next((known[line.rstrip()] for line in lines if line.rstrip() in known), language)
    end = len(lines) if start is None else next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
    section = [] if start is None else lines[start + 1:end]
    present = [line for line in section if line.strip()]
    fresh = [r for r in relations if r.target_title and not any(
        f'[[{r.target_title}]]' in line and r.type in line for line in present)]
    core, extension = _related_lines(fresh, language)
    if not core and not extension:
        return body
    core = normalize_markdown('\n'.join(core))[0].split('\n') if core else []
    if start is None or all(x.strip() in {h['none'] for h in HEADINGS.values()} for x in present):
        if all_relations is not None:
            core, extension = _related_lines(list(all_relations) + list(relations), language)
            core = normalize_markdown('\n'.join(core))[0].split('\n') if core else []
        block = [f'## {HEADINGS[language]["related"]}', *core]
        if extension:
            block += [''] + _details(extension, language)
        block.append('')
        if start is None:
            flash = {f'## {h["flashcards"]}' for h in HEADINGS.values()}
            at = next((i for i, line in enumerate(lines) if line.rstrip() in flash), None)
            if at is None:
                gap = '' if not body or body.endswith('\n\n') else ('\n' if body.endswith('\n') else '\n\n')
                return body + gap + '\n'.join(block)
            return '\n'.join(lines[:at] + block + lines[at:])
        return '\n'.join(lines[:start] + block + lines[end:])
    opened = next((i for i, line in enumerate(section) if line.startswith('<details>')), None)
    closed = next((i for i, line in enumerate(section) if line.strip() == '</details>'), None)
    if extension and opened is not None and closed is not None:
        at = closed
        while at > opened and not section[at - 1].strip():
            at -= 1
        section[at:at] = extension
        count = sum(1 for line in section[opened:closed + len(extension)] if line.startswith('- '))
        summary = re.sub(r'\d+', str(count), section[opened], count=1)
        section[opened] = summary
        extension = []
    limit = opened if opened is not None else len(section)
    last = max((i for i in range(limit) if section[i].strip()), default=-1)
    section[last + 1:last + 1] = core
    if extension:
        last = max((i for i in range(len(section)) if section[i].strip()), default=-1)
        section[last + 1:last + 1] = [''] + _details(extension, language)
    return '\n'.join(lines[:start + 1] + section + lines[end:])


#: How much of a card a model is shown, least to most. ``title``: id and title (a topic's shelf);
#: ``brief``: also domain, pillar, topic and the essence (cut to :data:`ESSENCE_CHARS`); ``full``: also every
#: proposition (review cards are decoupled from duplicate judgement and omitted unless ``include_flashcards=True``);
#: ``body``: the whole card body. Every packet takes existing cards through :func:`view`.
VIEWS = ('title', 'brief', 'full', 'body')
ESSENCE_CHARS = 300
#: A card not in sb format (no ``- Pn.`` propositions, or a review-card line without ``::``) shows this much
#: of its body at ``full`` (``excerpt``), marked ``format: legacy``.
LEGACY_CHARS = 1500
_PROPOSITION = re.compile(r'^- P(\d+)\.\s*(.*)$')


def sections(body: str) -> dict:
    """``{heading: text}`` of the ``## `` sections of a card body."""
    out, current = {}, None
    for line in body.split('\n'):
        if line.startswith('## '):
            current = line[3:].strip()
            out.setdefault(current, [])
        elif current is not None:
            out[current].append(line)
    return {k: '\n'.join(v).strip() for k, v in out.items()}


def _section(parts: dict, key: str) -> str | None:
    """The text of the section named ``key`` (essence, propositions ...) in any language, or None."""
    return next((parts[h[key]] for h in HEADINGS.values() if h[key] in parts), None)


def essence_of(body: str) -> str:
    """The card's one sentence: its essence section, else the first line of its first section."""
    text = ' '.join((_section(sections(body), 'essence') or '').split())
    if not text:
        match = re.search(r'^## [^\n]*\n+([^\n#][^\n]*)', body, re.M)
        text = (match.group(1) if match else body.strip().split('\n', 1)[0]).strip()
    return text[:ESSENCE_CHARS]


def propositions_of(body: str) -> list[str] | None:
    """The propositions in order (without ``- Pn.``), or None when they are not numbered ``P1``, ``P2`` ... ."""
    text = _section(sections(body), 'propositions')
    if text is None:
        return None
    lines = [line for line in text.split('\n') if line.strip()]
    out = []
    for n, line in enumerate(lines, 1):
        match = _PROPOSITION.match(line.strip())
        if not match or int(match.group(1)) != n:
            return None
        out.append(match.group(2).strip())
    return out


def flashcards_of(body: str) -> list[dict] | None:
    """The review cards ``[{q, a}]`` (none without that section), or None when a line of it has no ``::``."""
    text = _section(sections(body), 'flashcards')
    if text is None:
        return []
    out = []
    for line in (x for x in text.split('\n') if x.strip()):
        q, sep, a = line.partition('::')
        if not sep:
            return None
        out.append({'q': q.strip(), 'a': a.strip()})
    return out


def view(card, level: str, *, include_flashcards: bool = False) -> dict:
    """``card`` (a vault card) as a model sees it at ``level``, one of :data:`VIEWS`.

    Every level holds the ones before it. At ``full``, review cards are excluded by
    default so duplicate/overlap judgement reads knowledge propositions only; pass
    ``include_flashcards=True`` when a caller explicitly needs review cards. A card
    whose propositions (or review cards when included) are not in sb format shows
    the start of its body instead (``format: legacy``).
    """
    if level not in VIEWS:
        raise ValueError(f'view level must be one of {", ".join(VIEWS)}, got {level!r}')
    out = {'id': card.id, 'title': card.title}
    if level == 'title':
        return out
    fm = card.fm or {}
    out.update(domain=card.domain, pillar=fm.get('pillar'), topic=fm.get('topic'), essence=essence_of(card.body))
    if fm.get('split_from'):
        out['split_from'] = fm['split_from']
    if level == 'brief':
        return out
    if level == 'body':
        return {**out, 'body': card.body}
    props = propositions_of(card.body)
    if props is None:
        return {**out, 'format': 'legacy', 'excerpt': card.body[:LEGACY_CHARS]}
    if include_flashcards:
        flashcards = flashcards_of(card.body)
        if flashcards is None:
            return {**out, 'format': 'legacy', 'excerpt': card.body[:LEGACY_CHARS]}
        return {**out, 'propositions': props, 'flashcards': flashcards}
    return {**out, 'propositions': props}


def view_chars(shown: dict) -> int:
    """What a view costs in a packet: the characters of its JSON text."""
    import json
    return len(json.dumps(shown, ensure_ascii=False))


class PatchRefused(ValueError):
    """An existing card that cannot take a patch without changing more than its propositions, review cards,
    sources and relations."""


class PatchLost(PatchRefused):
    """The patched card would not hold an item of the patch it takes (``missing``: each named); nothing is written."""

    def __init__(self, missing: list[str]):
        self.missing = list(missing)
        super().__init__('; '.join(self.missing))


def patchable(body: str) -> str | None:
    """Why an existing card cannot take propositions and review cards, or None.

    Its propositions must be numbered ``- P1.`` ... in order. A missing review-card
    section is allowed (review cards can be appended freely); when present, every
    non-empty line of it must hold ``::``.
    """
    parts = sections(body)
    if _section(parts, 'propositions') is None:
        return 'it has no propositions section'
    if propositions_of(body) is None:
        return 'its propositions are not numbered - P1., - P2. ... in order'
    if _section(parts, 'flashcards') is not None and flashcards_of(body) is None:
        return 'a line of its review cards has no ::'
    return None


def patch(raw: bytes, *, taken: dict, add_props=(), replace_props=None, add_flashcards=(), replace_flashcards=None,
          add_source=None, add_relations=(), title_of=None, language: str = 'en') -> bytes:
    """``raw`` (an existing card) with propositions and review cards added, propositions and review cards replaced,
    a source and relations added; every other byte stays.

    ``replace_props`` maps a proposition number to its new wording, and
    ``replace_flashcards`` a review card's number to its new ``{q, a}``; new
    propositions get the next numbers and new review cards go after the old
    ones. Review cards not named in ``replace_flashcards`` are never changed (the
    review schedule is kept by card, so a swapped one keeps the card's progress).
    ``add_source`` is appended to ``sources``; ``add_relations``
    (``{type, target, note?, tier?}``) to ``relations`` and to the related
    section (:func:`add_related`, so lines in an older form stay), with
    ``title_of(id)`` naming each target. Raises :class:`PatchRefused` when the
    card is not in sb format (:func:`patchable`) or the result would change
    anything else.

    ``taken`` is the patch the card takes, as it was given (``propositions``,
    ``flashcards``, ``replace``): before the bytes are
    returned, every item of it must be in the patched card, or be the same as one
    of its items (:func:`secondbrain.pipelines.source_check.lost`); else
    :class:`PatchLost`. The one function that writes an existing card's knowledge
    sections checks its own result, so no caller can leave the check out.
    """
    from .vault import append_list_items, parse_note
    fm, body = parse_note(raw)
    problem = patchable(body)
    if problem:
        raise PatchRefused(problem)
    props = propositions_of(body)
    replace_props = dict(replace_props or {})
    if any(not isinstance(n, int) or not 1 <= n <= len(props) for n in replace_props):
        raise PatchRefused(f'a replaced proposition must be one of P1-P{len(props)}')
    replace_flashcards = dict(replace_flashcards or {})
    old_cards = flashcards_of(body)
    if any(not isinstance(n, int) or not 1 <= n <= len(old_cards) for n in replace_flashcards):
        raise PatchRefused(f'a replaced review card must be one of Q1-Q{len(old_cards)}')
    language = next((name for name, h in HEADINGS.items() if f'## {h["propositions"]}' in body), language)
    h = HEADINGS[language]
    lines = body.split('\n')

    def section_range(heading):
        start = next(i for i, line in enumerate(lines) if line.rstrip() == f'## {heading}')
        end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith('## ')), len(lines))
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        return start, end
    start, end = section_range(h['propositions'])
    numbered = [i for i in range(start + 1, end) if _PROPOSITION.match(lines[i].strip())]
    for number, text in replace_props.items():
        lines[numbered[number - 1]] = f'- P{number}. {_patch_line(text)}'
    fresh = [f'- P{n}. {_patch_line(t)}' for n, t in enumerate(add_props, len(props) + 1)]
    lines[end:end] = fresh
    if add_flashcards or replace_flashcards:
        fc_heading = f'## {h["flashcards"]}'
        if any(line.rstrip() == fc_heading for line in lines):
            start, end = section_range(h['flashcards'])
            asked = [i for i in range(start + 1, end) if lines[i].strip()]  # one review card a line (patchable)
            for number, card in replace_flashcards.items():
                lines[asked[number - 1]] = f'{_patch_line(card["q"])}::{_patch_line(card["a"])}'
            lines[end:end] = [f'{_patch_line(c["q"])}::{_patch_line(c["a"])}' for c in add_flashcards]
        elif add_flashcards:
            if lines and lines[-1] != '':
                lines.append('')
            lines.append(fc_heading)
            lines.extend(f'{_patch_line(c["q"])}::{_patch_line(c["a"])}' for c in add_flashcards)
            lines.append('')
    new_body = '\n'.join(lines)
    head = raw[:len(raw) - len(body.encode('utf-8'))]
    out = head + new_body.encode('utf-8')
    if add_source is not None:
        out = append_list_items(out, 'sources', [add_source])
    relations = [r for r in add_relations]
    if relations:
        out = append_list_items(out, 'relations', relations)
        fm2, body2 = parse_note(out)
        shown = [Relation(r['type'], r['target'], (title_of or (lambda _: ''))(r['target']), r.get('note'),
                          r.get('tier')) for r in relations]
        whole = [Relation(e['type'], e['target'], (title_of or (lambda _: ''))(e['target']), e.get('note'),
                          e.get('tier')) for e in fm2.get('relations') or []
                 if isinstance(e, dict) and isinstance(e.get('target'), str)]
        body3 = add_related(body2, shown, language=language, all_relations=whole)
        out = out[:len(out) - len(body2.encode('utf-8'))] + body3.encode('utf-8')
    _check_patch(raw, out, fm, body, bool(add_source), bool(relations), set(replace_flashcards))
    from .pipelines.source_check import lost
    _, body2 = parse_note(out)
    missing = lost(propositions_of(body2) or [], flashcards_of(body2) or [], taken)
    if missing:
        raise PatchLost(missing)
    return out


def _check_patch(raw: bytes, out: bytes, fm: dict, body: str, sourced: bool, linked: bool,
                 swapped: set = frozenset()) -> None:
    """Refuse a patch that changed anything but propositions, review cards, ``sources`` and relations, or a review
    card the card has other than the ones it swaps (``swapped``: their numbers)."""
    from .vault import parse_note
    fm2, body2 = parse_note(out)
    allowed = ({'sources'} if sourced else set()) | ({'relations'} if linked else set())
    changed = {k for k in set(fm) | set(fm2) if fm.get(k) != fm2.get(k)} - allowed
    if changed:
        raise PatchRefused(f'the patch would change {", ".join(sorted(changed))}')
    keep = {h[k] for h in HEADINGS.values() for k in ('propositions', 'flashcards', 'related')}
    before = {k: v for k, v in sections(body).items() if k not in keep}
    after = {k: v for k, v in sections(body2).items() if k not in keep}
    if before != after:
        raise PatchRefused('the patch would change another section of the card')
    old = flashcards_of(body) or []
    new = (flashcards_of(body2) or [])[:len(old)]
    if len(new) != len(old) or any(a != b for n, (a, b) in enumerate(zip(old, new), 1) if n not in swapped):
        raise PatchRefused('the patch would change a review card the card has')


def render_frontmatter(meta: dict) -> str:
    """YAML frontmatter text; key order follows the card contract."""
    order = ['id', 'title', 'kind', 'domain', 'pillar', 'topic', 'tags', 'aliases', 'sources',
             'relations', 'status', 'created']
    meta = {k: v for k, v in meta.items() if k != 'topic' or levels.stored_topic(meta.get('pillar'), v) is not None}
    ordered = {k: meta[k] for k in order if k in meta}
    ordered.update({k: v for k, v in meta.items() if k not in ordered})
    text = yaml.safe_dump(ordered, allow_unicode=True, sort_keys=False,
                          default_flow_style=False, width=1000000)
    return '---\n' + text + '---\n'


def render_card(meta: dict, fields: dict, relations: list[Relation], *, language: str = 'en',
                diagram: str | None = None) -> bytes:
    return (render_frontmatter(meta) + render_body(fields, relations, language=language,
                                                   diagram=diagram)).encode('utf-8')
