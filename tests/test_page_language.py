"""Generated page text follows ``[cards] language`` (maps, HOME, entry block, review page).

The Chinese map pages must stay byte-identical to the recorded ones:
``tests/fixtures/pages/moc_zh_golden.json`` was first recorded by building
``tests/moc_fixture.snapshot()`` with the package at a87a7a8, before the page
text moved into :mod:`secondbrain.labels`; it was recorded again when pillar
pages stopped being cut by position (sections, pillar groups and the safety
line, branch sb-ia-depth-20261212), and again when sectioned pillar pages past 25 items became outlines with a
table of contents and folded sections, and grouped map pages got a table of contents (branch sb-form-v2-a; the
fixture gained a long sectioned pillar for it, and the pages it had before changed only on map A's root page;
recorded with ``[maps] representatives`` off, the default); and again when the map root pages stopped showing the
taxonomy's narrative and gained a line linking the organisation page, which the build now writes too (branch
sb-form-v2-c; nothing else changed); and again when that line moved after the pillars by default (``[maps]
organisation_link = "after"``, branch sb-form-v2-d; only that line changed, on the two map root pages); and again
when the cards in no section came to be listed in learning order too (branch sb-form-v2-f; only the learning-order
paragraph of the organisation page changed: no pillar page of the fixture had them out of order; that paragraph
changed once more on the branch, naming the map's order as the last tie). The fixture is small, so these tests lower
the safety line to 25 items to reach the text of a page cut in parts.
"""
from __future__ import annotations

import json
import re
import shlex
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from secondbrain import cli, config, labels, moc, projections
from secondbrain.layout import VaultLayout
from secondbrain.vault import read_snapshot
from tests import moc_fixture
from tests.helpers import ENTRY_DOCS_LAYOUT, build_vault

GOLDEN = Path(__file__).parent / 'fixtures' / 'pages' / 'moc_zh_golden.json'
CJK = re.compile(r'[　-〿一-鿿＀-￯]')
DAY = date(2026, 10, 13)


def use(language, representatives=False):
    config.activate(replace(config.Settings(), card_language=language,
                            maps=config.MapsConfig(representatives=representatives)))


@pytest.fixture(autouse=True)
def low_safety_line(monkeypatch):
    monkeypatch.setattr(moc, 'SAFETY_ITEMS', 25)


def literal_parts(template):
    """The fixed fragments of a %-format label (what must show up on a page)."""
    return [part for part in re.split(r'%[sdr]|%0\d+d', template) if part.strip()]


#: Rows of :mod:`secondbrain.pointers` a map build has to be able to draw: a pointer to a card of the fixture, and
#: one at a card the vault no longer holds (its line is a placeholder). The pillar is the fixture's first.
POINTER_ROWS = ({'kind': 'pointer', 'into': 'c001', 'domain': 'da',
                 'at': '2026-10-13T09:00:00+00:00'},
                {'kind': 'pointer', 'into': 'gone_card', 'domain': 'da',
                 'at': '2026-10-13T09:00:00+00:00'})


def with_strong_bridge(snapshot, words):
    """The fixture with one card of map B that names a card of map A by the strong bridge type: the recorded pages
    predate that type, so it is added here, where only the labels a build can reach are read."""
    card = moc_fixture._card(99, 'dc', words['card'] % 99, rels=[{'type': 'same_concept_as', 'target': 'c031'}])
    return replace(snapshot, cards={**snapshot.cards, card.id: card})


def built_pages(words):
    snapshot = with_strong_bridge(moc_fixture.snapshot(words), words)
    pillar = words['pillars'][0][0]
    rows = [{**row, 'pillar': pillar} for row in POINTER_ROWS]
    rows.append({**POINTER_ROWS[0], 'pillar': words['flat'][1][0]})  # a pointer beside a pillar's own cards
    return {k: v.decode('utf-8') for k, v in moc.build_mocs(snapshot, pointers=rows).files.items()}


def test_zh_map_pages_are_byte_identical_to_the_recorded_pages():
    use('zh')
    golden = json.loads(GOLDEN.read_text(encoding='utf-8'))
    files = moc.build_mocs(moc_fixture.snapshot(moc_fixture.ZH)).files
    assert sorted(files) == sorted(golden)
    for path, data in files.items():
        assert data == golden[path].encode('utf-8'), path


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_the_fixture_reaches_every_map_label(language):
    use(language, representatives=True)  # the representatives' labels show only with them on
    words = moc_fixture.ZH if language == 'zh' else moc_fixture.EN
    text = '\n'.join(built_pages(words).values())
    for key, value in labels.moc(language).items():
        for part in literal_parts(value):
            assert part in text, (key, part)


def test_english_map_pages_carry_no_chinese_text():
    use('en')
    pages = built_pages(moc_fixture.EN)
    assert 'Example Map A/00Unclassified--01.md' in ' '.join(pages).replace('20_MOCs/', '')
    for path, text in pages.items():
        assert not CJK.search(path + text), (path, CJK.findall(path + text))
    root = pages['20_MOCs/Example Map A.md']
    assert '## Pillars' in root and '## Related maps' in root and '- **(unknown)**' in root
    assert '[other map: Example Map B]' in pages['20_MOCs/Example Map A/01Structure--03.md']
    assert '[[10_Knowledge/db/c032.md|A/B compared]]' in pages['20_MOCs/Example Map A/01Structure--03.md']


def test_without_a_config_file_pages_are_english():
    pages = built_pages(moc_fixture.EN)
    assert not any(CJK.search(text) for text in pages.values())
    assert labels.language() == 'en'


def sb_commands(text):
    """Every `sb ...` span in ``text``, placeholders replaced by a value."""
    found = []
    for span in re.findall(r'`(sb [^`]+)`', text):
        found.append(shlex.split(re.sub(r'<[^>]+>', 'x', span))[1:])
    return found


def home_and_docs(tmp_path, language, lay=None):
    use(language)
    root = build_vault(tmp_path, lay=lay)
    for name in (lay.entry_docs if lay else ()):
        (root / name).write_text('<!-- GENERATED:BEGIN kb-stats -->old<!-- GENERATED:END kb-stats -->\n',
                                 encoding='utf-8')
    # the organisation page is written with the map pages (`sb docs --refresh` writes both), so HOME links it
    projection = projections.entry_projection(read_snapshot(root), DAY,
                                              final_paths=[(lay or VaultLayout()).organisation])
    return {k: v.decode('utf-8') for k, v in projection.files.items()}


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_home_points_daily_review_to_the_plugin_and_names_current_commands(tmp_path, language):
    files = home_and_docs(tmp_path, language, ENTRY_DOCS_LAYOUT)
    home = files['HOME.md']
    assert '\n```secondbrain-review\n```\n' in home
    assert '`sb review status`' in home and '`sb review queue`' in home
    for stale in ('Spaced Repetition', 'secondbrain today', 'secondbrain classify', 'secondbrain resume',
                  '`secondbrain '):
        assert stale not in home, stale
    # without the plugin: a link to today's review page once it exists, else how to make it
    block_end = home.index('```secondbrain-review\n```\n') + len('```secondbrain-review\n```\n')
    assert home[block_end:].lstrip('\n').startswith(labels.pages(language)['review_missing'].format(date=DAY))
    page = projections.review_page(ENTRY_DOCS_LAYOUT, DAY)
    root = tmp_path / 'with-page'
    build_vault(root, lay=ENTRY_DOCS_LAYOUT)
    for planned, on_disk in ((True, False), (False, True)):
        if on_disk:
            (root / page).parent.mkdir(parents=True, exist_ok=True)
            (root / page).write_text('# review\n', encoding='utf-8')
        made = projections.entry_projection(read_snapshot(root), DAY, final_paths=[page] if planned else [])
        linked = made.files['HOME.md'].decode('utf-8')
        assert linked[linked.index('```secondbrain-review\n```\n'):].split('\n\n')[1].startswith(f'[[{page[:-3]}|')
        assert '`sb daily --apply`' in linked
    commands = sb_commands(home) + sb_commands(files['使用指南.md'])
    assert ['docs', '--apply'] in commands and ['review', 'queue'] in commands
    for argv in commands:
        cli.parser().parse_args(argv)  # exits (fails the test) on a command the CLI does not have
    assert '[[使用指南]] · [[系统总览]]' in home
    if language == 'en':
        assert not CJK.search(home.replace('使用指南', '').replace('系统总览', ''))
        assert "## Today's review" in home and '## Commands' in files['使用指南.md']
    else:
        assert '## 今日复习' in home and '## 当前操作入口' in files['使用指南.md']


def test_entry_docs_are_empty_by_default(tmp_path):
    assert VaultLayout().entry_docs == ()
    files = home_and_docs(tmp_path, 'en')
    assert set(files) == {'HOME.md'}
    head, maps = files['HOME.md'].split('## Maps')
    # no doc links (and no review page yet) above the maps; the organisation page is linked after them (the default)
    assert head.count('[[') == 0 and '\nNot sure where to go: [[ORGANISATION|How this vault is organised]]' in maps


@pytest.mark.parametrize('language, name, title', [
    ('zh', '50_Reviews/今日复习-2026-10-13.md', '# 今日复习 2026-10-13'),
    ('en', '50_Reviews/Daily review 2026-10-13.md', '# Daily review 2026-10-13'),
])
def test_review_page_name_and_text_follow_the_language(tmp_path, language, name, title):
    use(language)
    root = build_vault(tmp_path)
    files = projections.review_projection(read_snapshot(root), DAY).files
    assert name in files
    text = files[name].decode('utf-8')
    assert title in text and 'Spaced Repetition' not in text
    T = labels.pages(language)
    for key in ('due_cards', 'new_today'):
        assert f'## {T[key]}\n' in text, key
    assert T['new_left'].format(available=1, n=1, date=DAY, hour=4) in text and '`sb review queue`' in text
    # the one card of the fixture is new (no registry events); its title is content, not page text
    [card] = read_snapshot(root).cards.values()
    assert f'[[{card.path[:-3]}|{card.title}]]' in text
    if language == 'en':
        assert not CJK.search(text.replace(card.title, ''))


def test_sb_docs_apply_rewrites_only_home(tmp_path, capsys):
    root = build_vault(tmp_path)
    (root / 'HOME.md').write_text('# old home\n', encoding='utf-8')
    assert cli.main(['--vault', str(root), 'docs', '--apply']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'applied' and result['applied_paths'] == ['HOME.md']
    assert '```secondbrain-review' in (root / 'HOME.md').read_text(encoding='utf-8')


@pytest.mark.parametrize('language, meaning', [
    ('en', 'A controlled_by B means B controls A; controls: steers'),
    ('zh', 'A controlled_by B 等于 B controls A；controls：steers'),
])
def test_a_new_inverse_relation_word_is_explained_from_its_gloss_in_the_vault_language(language, meaning):
    from secondbrain import catalog as catalogs, domcreate
    from tests.helpers import CATALOG
    use('zh' if language == 'en' else 'en')  # the catalog's recorded language decides, not the active one
    packet = {'domain': 'robotics', 'moc': 'Robotics Map', 'question': 'How do robots move?', 'track': 'ml'}
    proposal = {'relation_words': [{'type': 'controls', 'inverse': 'controlled_by', 'gloss': 'steers'}]}
    out = domcreate._catalog_after({**CATALOG, 'language': language}, packet, proposal)
    assert out['relation_gloss'] == {'controls': 'steers'}  # the inverse is not glossed separately
    assert {'controls', 'controlled_by'} <= set(out['relation_types'])  # both words are usable relations
    assert catalogs.relation_meanings(out)['controlled_by'] == meaning
