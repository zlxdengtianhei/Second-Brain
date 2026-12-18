"""Fixed text of generated pages (maps, HOME, the daily review page), per language.

``[cards] language`` selects the table, as it does for card section headings.
The ``zh`` map text reproduces the pages earlier versions wrote byte for byte
(``tests/test_page_language.py`` holds the golden pages), so switching to this
module does not change an existing Chinese vault's maps. Vault content (card
titles, taxonomy names, narratives) is never translated.

A vault has one language for its generated text. It is recorded as the
top-level ``language`` of the catalog (``sb init``, ``sb language --set``);
a vault made before the record existed is detected from its generated map
pages. ``[cards] language`` defaults to the vault's language, and a write
whose configured language differs from it is refused (:func:`check_language`).
"""
from __future__ import annotations

import json

from . import config

MOC = {
    'zh': {
        'residual': '待分类',
        'alias_pipe': '／',
        'card_sep': '　',
        'target_sep': '；',
        'cross_map': '［跨域→%s］',
        'cross_same': '［同一概念·跨域→%s］',
        'residual_title': '# %s · 待分类与非法分类',
        'navigation': '## 本页导航',
        'back_to_root': '回域入口',
        'covers': '_本 MOC 覆盖：%s ｜ 生成页 %d（含本页）_',
        'domain_sep': '、',
        'pillars': '## 支柱',
        'pillar_line': '- %s（%d 卡）',
        'pages': '　分页：',
        'residual_line': '- %s（%d 卡，待分类＋非法分类）',
        'bridges': '## 相关 MOC 桥',
        'pointers': '## 指针（同一概念的正本在别的领域）',
        'pointer_line': '- %s · 正本在「%s」领域，那边讲的是：%s',
        'pointer_missing': '- %s · 正本卡已不在库里',
        'unknown': '（未知）',
        'page_index': '## 分页索引（全部可达）',
        'this_page': '- [[%s|本页 · 域入口]]',
        'page_label': '页 p%d',
        'missing_header': '待分类（缺 pillar 或 topic）',
        'invalid_header': '非法分类（不属于本 MOC taxonomy）',
        'missing_both': '缺pillar/topic',
        'missing_pillar': '缺pillar',
        'missing_topic': '缺topic',
        'bad_pillar': 'pillar=%r 不在本 MOC taxonomy',
        'bad_topic': 'topic=%r 不属于 pillar=%r',
        'pillar_page': '_本页过长被切开 %d/%d（过了安全线，在分节之间切开；拆支柱之后不再切）_',
        'unsectioned': '未分节的卡',
        'pointers_short': '指针',
        'part_range': '%s—%s',
        'own_cards': '本支柱的卡',
        'ungrouped': '未分组的支柱',
        'continued': '（承接上一页）',
        'no_previous': '⟵ 上一页（无）',
        'previous': '上一页',
        'no_next': '⟶ 下一页（末页）',
        'next': '下一页',
        'breadcrumb_sep': ' › ',
        'covers_what': '**讲：**%s',
        'toc': '## 本页目录（按学习顺序）',
        'toc_line': '%d. %s（%d 张）',
        'toc_reps': ' · 代表：%s',
        'rep': '「%s」',
        'rep_sep': '',
        'fold': '> [!note]- 展开 %d 张卡（按学习顺序）',
        'previous_pillar': '⟵ 上一个支柱：%s',
        'next_pillar': '⟶ 下一个支柱：%s',
        'map_toc': '## 本页目录',
        'map_toc_line': '%d. %s（%d 个支柱，%d 卡）',
    },
    'en': {
        'residual': 'Unclassified',
        'alias_pipe': '/',
        'card_sep': ' · ',
        'target_sep': '; ',
        'cross_map': ' [other map: %s]',
        'cross_same': ' [same concept, other map: %s]',
        'residual_title': '# %s · Unclassified and invalid',
        'navigation': '## Navigation',
        'back_to_root': 'Back to the map',
        'covers': '_This map covers: %s | %d generated pages, this one included_',
        'domain_sep': ', ',
        'pillars': '## Pillars',
        'pillar_line': '- %s (cards: %d)',
        'pages': ' · pages: ',
        'residual_line': '- %s (cards: %d, unclassified or invalid)',
        'bridges': '## Related maps',
        'pointers': '## Pointers (the canonical card of this concept stands in another domain)',
        'pointer_line': '- %s · the canonical card stands in "%s". What it says there: %s',
        'pointer_missing': '- %s · the canonical card is no longer in the vault',
        'unknown': '(unknown)',
        'page_index': '## Page index (every page)',
        'this_page': '- [[%s|This page · map root]]',
        'page_label': 'page %d',
        'missing_header': 'Unclassified (pillar or topic missing)',
        'invalid_header': "Invalid (not in this map's taxonomy)",
        'missing_both': 'pillar and topic missing',
        'missing_pillar': 'pillar missing',
        'missing_topic': 'topic missing',
        'bad_pillar': "pillar=%r is not in this map's taxonomy",
        'bad_topic': 'topic=%r is not under pillar=%r',
        'pillar_page': '_Page cut in parts %d/%d (past the safety line, cut between sections; split, it is one page again)_',
        'unsectioned': 'Cards in no section yet',
        'pointers_short': 'Pointers',
        'part_range': '%s – %s',
        'own_cards': 'Cards of this pillar',
        'ungrouped': 'Pillars in no group',
        'continued': ' (continued)',
        'no_previous': '⟵ previous (none)',
        'previous': 'previous',
        'no_next': '⟶ next (last page)',
        'next': 'next',
        'breadcrumb_sep': ' › ',
        'covers_what': '**Covers:** %s',
        'toc': '## On this page (in learning order)',
        'toc_line': '%d. %s (cards: %d)',
        'toc_reps': ' · e.g. %s',
        'rep': '"%s"',
        'rep_sep': ', ',
        'fold': '> [!note]- Show %d cards (in learning order)',
        'previous_pillar': '⟵ previous pillar: %s',
        'next_pillar': '⟶ next pillar: %s',
        'map_toc': '## On this page',
        'map_toc_line': '%d. %s (pillars: %d, cards: %d)',
    },
}


#: How the pillars connect, on map pages (:class:`secondbrain.moc.PillarGraph`); a table of its own so the
#: recorded map pages of :data:`MOC` stay as they were for maps whose pillars have no relations between them.
MOC_GRAPH = {
    'zh': {
        'pillar_links': '## 支柱之间的连接',
        'pillar_links_note': '_按卡片之间的关系汇总。一张卡只放在一个支柱下，跨支柱、跨域的关系把支柱连成图。→ 有方向，照关系读（左 depends_on 右：左边要先懂右边；左 part_of 右：左边是右边的一部分），↔ 没有方向。_',
        'pillar_links_more': '- ……另有 %d 对',
        'pillar_link_line': '- %s %s %s：%s',
        'pillar_neighbours': '相连的支柱：%s',
        'pillar_neighbour': '%s（%d 条关系）',
        'neighbour_sep': ' · ',
        'type_count_sep': '、',
    },
    'en': {
        'pillar_links': '## How the pillars connect',
        'pillar_links_note': '_Summed from the relations between cards. A card sits under one pillar; relations across pillars and maps link the pillars into a graph. → has a direction, read as the relation (left depends_on right: learn the right one first; left part_of right: the left one is a part of the right one); ↔ has none._',
        'pillar_links_more': '- ... %d more pairs',
        'pillar_link_line': '- %s %s %s: %s',
        'pillar_neighbours': 'Connected pillars: %s',
        'pillar_neighbour': '%s (%d relations)',
        'neighbour_sep': ' · ',
        'type_count_sep': ', ',
    },
}

#: `sb explain` page text (:mod:`secondbrain.explain`).
EXPLAIN = {
    'zh': {'domain': '领域', 'pillar': '支柱', 'group': '知识点', 'card': '卡', 'ref': '见上',
           'title': '讲解：%s', 'lead': '从领域一层层下到细节卡与前提；讲解由 `sb explain` 写，另一位复核者按卡片内容核过。',
           'drill': '下钻讲解', 'path': '复习：由细到粗',
           'path_lead': '先复习最底下的卡（前提在前），每学完一组就回到上一层，用一句话串起来，最后回到领域。',
           'back': '回到上一层「%s」：这几张卡怎样合起来？', 'elsewhere': '（在「%s」支柱）', 'seen': '已在上文：%s',
           'bridge_same': '这个概念在「%s」领域也用到，那边讲的是：%s',
           'bridge_close': '这个概念在「%s」领域也用到，那边侧重不同，讲的是：%s',
           'bridge_diff': '两边的差别：%s',
           'pointer_note': '这个概念在「%s」领域也用到，那边只挂指针，讲的就是这里',
           'pointer_here': '这个支柱里的概念「%s」只挂指针，正本卡在「%s」领域，讲的是：%s',
           'wrap': '（%s）', 'cross': '跨领域', 'cross_sep': '；',
           'unreviewed': '复核没过：%s', 'more': '同组还有：%s', 'more_sep': '、', 'q': '问', 'a': '答',
           'qa_sep': '：', 'show': '看答案', 'step': '第 %d / %d 步', 'prev': '上一步', 'next': '下一步',
           'tab_drill': '讲解', 'tab_path': '复习', 'quote': '「%s」'},
    'en': {'domain': 'Domain', 'pillar': 'Pillar', 'group': 'Group', 'card': 'Card', 'ref': 'see above',
           'title': 'Explained: %s',
           'lead': 'From the domain down to the detail cards and their prerequisites; written by `sb explain`, checked against the cards by another reviewer.',
           'drill': 'Drill-down', 'path': 'Review: from the details up',
           'path_lead': 'Review the lowest cards first (prerequisites first); after each group go back up one level and tie it together in a sentence; end at the domain.',
           'back': 'Back up to "%s": how do these cards fit together?', 'elsewhere': ' (pillar "%s")', 'seen': 'Above: %s',
           'bridge_same': 'this concept is also used in "%s"; what it says there: %s',
           'bridge_close': 'this concept is also used in "%s", with another emphasis; what it says there: %s',
           'bridge_diff': 'where the two differ: %s',
           'pointer_note': 'this concept is also used in "%s", which points here: the description is this one',
           'pointer_here': 'this pillar holds the concept "%s" only as a pointer; its card stands in "%s" and says: %s',
           'wrap': ' (%s)', 'cross': 'Across domains', 'cross_sep': '; ',
           'unreviewed': 'Not passed by the review: %s', 'more': 'Also in this group: %s', 'more_sep': ', ',
           'q': 'Q', 'a': 'A', 'qa_sep': ': ', 'show': 'Show the answer', 'step': 'Step %d of %d',
           'prev': 'Previous', 'next': 'Next', 'tab_drill': 'Explanation', 'tab_path': 'Review', 'quote': '"%s"'},
}

PAGES = {
    'zh': {
        'review_page': '今日复习-{date}',
        # meaning of a relation type as shown to models (catalog.relation_meanings)
        'relation_plain': 'A {type} B',
        'relation_forward': 'A {type} B：{gloss}',
        'relation_inverse': 'A {type} B 等于 B {other} A',
        'relation_inverse_gloss': 'A {type} B 等于 B {other} A；{other}：{gloss}',
        'relation_symmetric': 'A {type} B 与 B {type} A 同义',
        'strong_bridge_gloss': '与目标卡是同一个概念，两个领域各讲自己的侧重（由归属领域持有正本）',
        'relation_symmetric_gloss': 'A {type} B 与 B {type} A 同义：{gloss}',
        'review_title': '# 今日复习 {date}',
        'review_intro': '先合上笔记复述，再打开核对；评级用 HOME 里的 SecondBrain Review 面板。',
        'back_home': '返回首页',
        'due_cards': '到期卡',
        'new_today': '今日新卡',
        'scope_perspective': '［{domain}视角］',
        'reviewed_other_domains': '今日已在 {domains} 复习过',
        'buried_cross_domain_note': '同日跨领域顺延：{n} 条跨领域上下文今日已顺延，避免启动效应干扰；切到单领域复习时仍可独立复习。',
        'none': '本项暂无。',
        'back_up': '学完以上的卡，回到高层',
        'back_up_intro': '每个支柱一段：先想一想它要回答什么，再用一句话把今天这几张卡串起来。',
        'back_up_pillar': '- **「{pillar}」**（{page}今天 {n} 张：{titles}）',
        'back_up_page': '[[{page}|支柱页]]，',
        'back_up_why': '  - 它回答：{why}',
        'back_up_recap': '  - 串起来：{recap}',
        'back_up_links': '  - 这几张怎样连：{links}',
        'back_up_links_more': '（其余 {n} 条）',
        'back_up_alone': '  - 这几张之间没有直接关系；在支柱页里看它们各连到哪几张。',
        'back_up_link': '「{a}」{type}「{b}」',
        'back_up_cross_same': '  - 跨领域：「{a}」这个概念在「{domain}」领域也有一张卡：{b}',
        'back_up_cross_close': '  - 跨领域：「{a}」这个概念在「{domain}」领域也有一张卡，侧重不同：{b}',
        'back_up_cross_related': '  - 跨领域关联：「{a}」与「{domain}」领域的 {b} 相关',
        'back_up_cross_diff': '；两边的差别：{note}',
        'back_up_cross_pointer': '  - 跨领域：「{a}」这个概念在「{domain}」领域也用到，那边只挂指针，讲的就是这张卡',
        'back_up_cross_more': '  - 跨领域：还有 {n} 条没列在这里，在支柱页和 `sb explain` 里看全',
        'back_up_cross_held': '  - 跨领域：这个支柱在「{domain}」领域还有概念 {b}，这里只挂指针，正本在那边',
        'new_left': '未开始的新卡共 {available} 张，排入 {n} 张。这一页是 {date} 这个复习日（{hour:02d}:00 起算）的队列，'
                    '与这个复习日里 `sb review queue` 给出的相同。',
        'inventory': '当前库存（{date} 现算）：**{cards:,} 张概念卡**，{domains} 个域；空分类字段 {missing:,} 张。',
        'track_table': ['| 轨 | 域（卡数） |', '|---|---|'],
        'domain_sep': '、',
        'dirs_title': '### 目录（本轮最终路径集合）',
        'dirs_table': ['| 目录 | 文件数 |', '|---|---|'],
        'dirs_live_table': ['| 目录 | 现有文件（现算） |', '|---|---|'],
        'stats_note': '> 现值用 `sb status` 查询；完整卡片与策展 YAML 是真源。',
        'stats_marker': '<!-- 由secondbrain从完整库存生成 -->',
        'home': [
            '# HOME — SecondBrain', '',
            '## 今日复习', '',
            '```secondbrain-review',
            '```', '',
            '{review_link}', '',
            '面板由 SecondBrain Review 插件显示；没有启用这个插件时，上面只是一个空代码块，用复习页链接即可。'
            '终端里用 `sb review status` 看进度，`sb review queue` 看今天的卡。', '',
            '## 现在做什么', '',
            '1. 复习：用上面的面板，或终端 `sb review queue`。',
            '2. 新资料放进 `{inbox}/`，运行 `sb inbox list`，再 `sb ingest <文件>`。',
            '3. 未完成的任务：`sb job list`；部分写入的源：`sb ingest --retry <任务>`。',
        ],
        'needs_review': '{i}. 标为 needs-review 的卡：**{n:,}** 张。把 `status` 改为 `confirmed` 之前，它们不进复习队列；'
                        '在 Obsidian 里搜索 `[status:needs-review]`，或运行 `sb status --needs-review` 列出它们，'
                        '再逐张合并、修改或确认。',
        'conflicts': '{i}. 新卡与已有卡在事实上说法不一：**{n:,}** 处。`sb status` 列出每一处和两张卡各自的说法，'
                     '由你判断哪张对、改正说错的那张。已有卡的正文改动之前，这一处一直列在那里。',
        'review_link': '[[{review}|打开 {date} 的复习页]]：不依赖插件；`sb daily --apply` 生成当天的复习页，'
                       '并把这里改成当天的链接。',
        'review_missing': '{date} 的复习页还没有生成：运行 `sb daily --apply`，它生成复习页并在这里加上链接'
                          '（不依赖插件）。',
        'review_no_extra': '复习页需要 review 扩展：{install}，然后运行 `sb daily --apply`。',
        # the project is installed from its folder; a PyPI package with the same name is someone else's
        'install': '在 Second-Brain 目录（安装 `sb` 的那个目录）里运行 `pip install -e ".[{extra}]"`',
        'domains_title': '## 领域入口',
        'domain_cell_pointers': '{domain} {total}（含指针 {ptrs}）',
        'map_line': '- [[{path}|{title}]] · {n} 张',
        'map_line_pointers': '（其中 {n} 张经指针）',
        'stats_title': '## 库存',
        'maintenance': [
            '## 录入与维护', '',
            '`sb ingest <文件>`：完整来源 → 分卡 → 分类与关系 → 独立复核 → 事务写入 → MOC。', '',
            '`sb classify --domain <域>` 补分类；`sb refresh` 预览 MOC 变化，`sb refresh --apply` 写入；'
            '`sb recover <任务> --rollback` 撤销一次写入；`sb docs --apply` 重写本页。', '',
            '缺主题或领域的内容会留下待办；分类与 MOC 不改复习记录。', '',
        ],
        'entry_block': [
            '## 当前操作入口', '',
            '使用 `sb`：`sb status` 查库存，`sb inbox list` 看待办，`sb ingest <文件>` 录入，'
            '`sb classify --domain <域>` 分类，',
            '`sb review queue` 看今天要复习的卡，`sb refresh --apply` 刷新 MOC，`sb job list` 查看未完成任务。',
            '这些命令不自动打开 Obsidian；生成后从 HOME 或左侧目录打开。',
            '本块由 `sb` 生成；块外的文字是手写的，`sb` 不会更新。那里提到的其他命令（例如旧系统的命令）不是 `sb` 的功能。',
        ],
    },
    'en': {
        'review_page': 'Daily review {date}',
        'review_title': '# Daily review {date}',
        'review_intro': 'Recall first with the note closed, then open it to check; rate cards in the '
                        'SecondBrain Review dashboard on HOME.',
        'back_home': 'Back to HOME',
        'relation_plain': 'A {type} B',
        'relation_forward': 'A {type} B: {gloss}',
        'relation_inverse': 'A {type} B means B {other} A',
        'relation_inverse_gloss': 'A {type} B means B {other} A; {other}: {gloss}',
        'relation_symmetric': 'A {type} B means the same as B {type} A',
        'strong_bridge_gloss': 'the same concept as the target card; each of the two domains keeps its own emphasis',
        'relation_symmetric_gloss': 'A {type} B means the same as B {type} A: {gloss}',
        'due_cards': 'Due cards',
        'new_today': "Today's new cards",
        'scope_perspective': '[{domain} perspective]',
        'reviewed_other_domains': 'also reviewed today in {domains}',
        'buried_cross_domain_note': 'Cross-domain sibling burying: {n} cross-domain context(s) buried today to prevent same-day priming; switching to single-domain study still schedules them independently.',
        'none': 'Nothing here.',
        'back_up': 'After these cards, back up to the higher level',
        'back_up_intro': 'One part per pillar: recall what it answers, then tie today\'s cards together in one sentence.',
        'back_up_pillar': '- **{pillar}** ({page}today {n}: {titles})',
        'back_up_page': '[[{page}|pillar page]]; ',
        'back_up_why': '  - It answers: {why}',
        'back_up_recap': '  - Together: {recap}',
        'back_up_links': '  - How they connect: {links}',
        'back_up_links_more': ' ({n} more)',
        'back_up_alone': '  - These cards link to none of the others; the pillar page shows what each one links to.',
        'back_up_link': '"{a}" {type} "{b}"',
        'back_up_cross_same': '  - Across domains: the concept of "{a}" also has a card in "{domain}": {b}',
        'back_up_cross_close': '  - Across domains: the concept of "{a}" also has a card in "{domain}", with another emphasis: {b}',
        'back_up_cross_related': '  - Across domains: "{a}" is related to {b} in "{domain}"',
        'back_up_cross_diff': '; where the two differ: {note}',
        'back_up_cross_pointer': '  - Across domains: the concept of "{a}" is also used in "{domain}", which only points here: the description is this card',
        'back_up_cross_more': '  - Across domains: {n} more not listed here; the pillar page and `sb explain` show them all',
        'back_up_cross_held': '  - Across domains: this pillar holds the concept {b} of "{domain}" only as a pointer; the card stands there',
        'new_left': "New cards not started yet: {available}; {n} of them are in this day's queue. "
                    'This page is the queue of review day {date} (days start at {hour:02d}:00), '
                    'the same as `sb review queue` gives during that day.',
        'inventory': 'Counted on {date}: **cards: {cards:,}** · domains: {domains} · '
                     'without pillar or topic: {missing:,}.',
        'track_table': ['| Track | Domains (cards) |', '|---|---|'],
        'domain_sep': ', ',
        'dirs_title': '### Folders (paths after this run)',
        'dirs_table': ['| Folder | Files |', '|---|---|'],
        'dirs_live_table': ['| Folder | Files now |', '|---|---|'],
        'stats_note': '> Current numbers: `sb status`. The cards and the curated taxonomy YAML are the source of truth.',
        'stats_marker': '<!-- generated by secondbrain from the full inventory -->',
        'home': [
            '# HOME — SecondBrain', '',
            "## Today's review", '',
            '```secondbrain-review',
            '```', '',
            '{review_link}', '',
            'The dashboard comes from the SecondBrain Review plugin; without the plugin the block above is empty, and the '
            'review page link works instead. In a terminal use `sb review status` '
            "for progress and `sb review queue` for today's cards.", '',
            '## What to do now', '',
            '1. Review: use the dashboard above, or `sb review queue` in a terminal.',
            '2. Put new material into `{inbox}/`, run `sb inbox list`, then `sb ingest <file>`.',
            '3. Unfinished jobs: `sb job list`; sources with pending cards: `sb ingest --retry <job>`.',
        ],
        'needs_review': '{i}. Cards marked needs-review: **{n:,}**. They stay out of the review queue until their '
                        '`status` is `confirmed`: search `[status:needs-review]` in Obsidian, or run '
                        '`sb status --needs-review`, then merge, fix or confirm each.',
        'conflicts': '{i}. New and existing cards that disagree on a fact: **{n:,}**. `sb status` lists each one '
                     'with what both cards say; decide which is right and fix the wrong one. Each stays listed '
                     "until the existing card's text changes.",
        'review_link': "[[{review}|Open the review page of {date}]]: works without the plugin; "
                       "`sb daily --apply` makes each day's page and points this link to it.",
        'review_missing': 'The review page of {date} has not been made yet: run `sb daily --apply`; it makes '
                          'the page and adds the link here (works without the plugin).',
        'review_no_extra': 'The review page needs the review extra: {install}, then run `sb daily --apply`.',
        'install': 'run `pip install -e ".[{extra}]"` in your Second-Brain folder (the one `sb` was installed from)',
        'domains_title': '## Maps',
        'domain_cell_pointers': '{domain} {total} (incl. {ptrs} ptr)',
        'map_line': '- [[{path}|{title}]] · cards: {n}',
        'map_line_pointers': ' (incl. {n} via pointers)',
        'stats_title': '## Inventory',
        'maintenance': [
            '## Ingest and maintenance', '',
            '`sb ingest <file>`: whole source → cards → classification and relations → independent review '
            '→ one transaction → maps.', '',
            '`sb classify --domain <domain>` fills in missing classification; `sb refresh` previews map '
            'changes and `sb refresh --apply` writes them; `sb recover <job> --rollback` undoes a write; '
            '`sb docs --apply` rewrites this page.', '',
            'Material that needs a new topic or domain stays listed as pending; classification and maps never '
            'change review records.', '',
        ],
        'entry_block': [
            '## Commands', '',
            'Use `sb`: `sb status` for the inventory, `sb inbox list` for new material, `sb ingest <file>` to '
            'make cards, `sb classify --domain <domain>` to classify,',
            "`sb review queue` for today's reviews, `sb refresh --apply` to rebuild the maps, "
            '`sb job list` for unfinished jobs.',
            'These commands do not open Obsidian; open the pages from HOME or the file list.',
            '`sb` writes this block; text outside it is written by hand and `sb` does not update it. Other '
            'commands named there (for example those of an older system) are not `sb` commands.',
        ],
    },
}


#: `sb export` article text by language: the Typora hint under the front matter,
#: the closing list of unused cards, and the section for cards without a valid place.
EXPORT = {
    'zh': {'hint': '> Typora：偏好设置 → Markdown → 勾选“内联公式”（Inline Math），然后重开 Typora；本文的行内公式写作 `$…$`。',
           'unused': '未写进正文的卡', 'residual': '未归类的卡', 'flag': '〔此段复核未通过：{reason}〕',
           'missing': '〔此处缺一段，没有写成：{reason}。这一段本来要写这些卡：{cards}〕', 'card_sep': '、',
           'unchecked': '〔本文的公式未经 MathJax 解析检查：{reason}〕',
           'canonical_note': '正本在 {domain} 领域'},
    'en': {'hint': '> Typora: Preferences → Markdown → tick "Inline Math", then reopen Typora; inline formulas here '
                   'are written `$…$`.',
           'unused': 'Cards not used in the text', 'residual': 'Unclassified cards',
           'flag': '[This paragraph did not pass review: {reason}]',
           'missing': '[A part is missing here; it was not written: {reason}. It was to cover these cards: {cards}]',
           'card_sep': ', ',
           'unchecked': '[The formulas of this article were not parse-checked by MathJax: {reason}]',
           'canonical_note': 'Canonical card stands in domain {domain}'},
}


def language() -> str:
    """The active language: ``[cards] language``, or the vault's when the config file does not set it.

    In a job step, the language the job froze.
    """
    return config.active().card_language


def effective_language(snapshot, configured) -> str:
    """The language a write to ``snapshot``'s vault uses with the ``configured`` settings: theirs when the config
    file sets it or the vault has none, else the vault's (what :func:`check_language` makes active)."""
    vault = vault_language(snapshot.root, catalog=snapshot.catalog)
    return vault if vault and not configured.card_language_set else configured.card_language


def recorded_language(catalog) -> str | None:
    """The ``language`` recorded in a catalog mapping, if any."""
    value = catalog.get('language') if isinstance(catalog, dict) else None
    return value if value in MOC else None


def detected_language(root) -> str | None:
    """Language of the generated map root pages (``<mocs>/*.md``); None when there are none."""
    from . import layout as layouts
    from .store import read_bytes
    if root is None:
        return None
    folder = layouts.of(root).mocs
    try:
        names = sorted(p.name for p in (root / folder).iterdir() if p.suffix == '.md')
    except OSError:
        return None
    markers = [(lang, table['page_index'].encode()) for lang, table in MOC.items()]
    for name in names:
        try:
            raw = read_bytes(root, f'{folder}/{name}') or b''
        except (OSError, ValueError):
            continue
        for lang, marker in markers:
            if marker in raw:
                return lang
    return None


def _catalog(root):
    from . import layout as layouts
    from .store import read_bytes
    try:
        raw = read_bytes(root, layouts.of(root).catalog)
        return json.loads(raw) if raw else None
    except (OSError, ValueError):
        return None


def vault_language(root, *, catalog=None) -> str | None:
    """The vault's language: recorded in the catalog, else detected from its maps, else None."""
    if catalog is None and root is not None:
        catalog = _catalog(root)
    return recorded_language(catalog) or detected_language(root)


def describe(root) -> dict:
    """Where the vault's language comes from and which language writes use (`sb language`)."""
    settings = config.active()
    recorded = recorded_language(_catalog(root))
    detected = detected_language(root)
    vault = recorded or detected
    return {'recorded': recorded, 'detected': detected, 'vault': vault,
            'configured': settings.card_language if settings.card_language_set else None,
            'config_file': str(settings.source) if settings.source else None,
            'active': settings.card_language,
            'writes_allowed': vault is None or vault == settings.card_language}


def check_language(snapshot) -> None:
    """Refuse a write whose generated text would not be in the vault's language.

    Called by every writer through ``writable_snapshot``. When the config file
    does not set ``[cards] language``, the vault's language becomes the active
    one instead.
    """
    vault = vault_language(snapshot.root, catalog=snapshot.catalog)
    settings = config.active()
    if vault is None or vault == settings.card_language:
        return
    if config.in_job():
        raise ValueError(f'This vault\'s generated text is {vault} now, but this job was frozen to write '
                         f'{settings.card_language}; nothing was written. Roll the job back or reset it and ingest '
                         'the source again.')
    if not settings.card_language_set:
        config.use_language(vault)
        return
    source = recorded_language(snapshot.catalog) and 'recorded in the catalog' or 'found in the map pages'
    where = f'in {settings.source}' if settings.source else 'in the active settings'
    want = settings.card_language
    raise ValueError(
        f'This vault\'s generated text is {vault} ({source}), but [cards] language = "{want}" {where}. '
        f'Writing now would mix {want} maps, HOME and cards into a {vault} vault, so nothing was written. '
        f'To keep {vault}, remove `language` from [cards] (the vault\'s language is then used). '
        f'To switch the vault to {want}, run `sb language --set {want}`, then `sb refresh --apply` and '
        f'`sb docs --apply` to rewrite the generated pages.')


def install_hint(extra: str, lang: str | None = 'en') -> str:
    """How to add an optional extra: a path install from the checkout, never a PyPI name."""
    return PAGES[lang or language()]['install'].format(extra=extra)


def moc(lang: str | None = None) -> dict:
    """Map page text for ``lang`` (default: the configured language)."""
    return MOC[lang or language()]


def moc_graph(lang: str | None = None) -> dict:
    """The text of how pillars connect on map pages, for ``lang`` (default: the configured language)."""
    return MOC_GRAPH[lang or language()]


def explain(lang: str | None = None) -> dict:
    """`sb explain` page text for ``lang`` (default: the configured language)."""
    return EXPLAIN[lang or language()]


def export(lang: str | None = None) -> dict:
    """`sb export` article text for ``lang`` (default: the configured language)."""
    return EXPORT[lang or language()]


def pages(lang: str | None = None) -> dict:
    """HOME, entry block and review page text for ``lang`` (default: configured)."""
    return PAGES[lang or language()]


#: The text the pages take from `sb guide` (:mod:`secondbrain.guide`), and the organisation page. A table of its own:
#: the recorded map pages of :data:`MOC` carry none of it (a map without a guide file renders as before).
#: The full stops a text may end with, in either language: dropped where it is joined to another text.
FULL_STOPS = '。.'

GUIDE = {
    'zh': {
        'org_alias': '这个库怎样组织',
        'org_link': '先读一页：[[%s|%s]]（几层各是什么、支柱怎样拆、学习顺序怎样排、找卡从哪走、agent 读页先看哪几行）',
        'org_link_after': '拿不准从哪走：[[%s|%s]]（几层各是什么、支柱怎样拆、学习顺序怎样排、找卡从哪走、agent 读页先看哪几行）',
        'row_scope': '· 讲：%s；别于%s',
        'row_not': '· 别于%s',
        'row_to': '（%s）',
        'name_sep': '、',
        'page_not': '**不讲：**%s',
        'page_to': '（去 %s）',
        'scope_sep': '　',
        'org_heading': '## 组织思路',
        'org_stale': '_组织思路待更新：运行 `sb guide --apply`。_',
        'home_scope': ' · %s',
        'org_page': [
            '# {title}', '',
            '_本页由 `sb` 按模板生成，讲引擎怎样组织这些页面；随引擎版本变，不随卡片变。_', '',
            '## 四层', '',
            '- **首页**（[[{home}]]）：按大类分组列出各领域，每个领域后面一句范围说明。',
            '- **领域页**（每个领域一页）：每个支柱一行，写它讲什么、别于哪几个兄弟支柱；支柱多时分组，页首有目录。',
            '- **支柱页**：一个支柱一页；卡多时页首放目录，各节折叠，节标题下一句总领。',
            '- **卡**：一张卡讲一个概念。', '',
            '## 几条线', '',
            '- 支柱页多于 {fold} 项、至少两节时，各节折叠，页首放目录。',
            '- 一节多于 {group} 项时再分节；领域页多于 {map_items} 个支柱时分组；首页一组多于 {home_items} 个领域时再分组。',
            '- 支柱多于 {split} 张、已经分节时，可以按内容拆成兄弟支柱。', '',
            '## 支柱怎样拆', '',
            '拆分要讲清两件事：这几节为什么在一起，和兄弟支柱在内容上有什么不同。'
            '说不出内容上的差别，或几节是同一件事的几段（一段长证明、一个流程的前后步），就不拆，留成分节。不按长度切页。', '',
            '## 学习顺序', '',
            '节内的卡、不在任何节里的卡都按关系排：一张卡依赖、属于、举例或测试另一张时，另一张在前；'
            '关系定不了时按深浅（入门的在前；没定级的按中间一级），再按同一组里有多少张卡建立在它上面（多的在前），'
            '再照地图原来的次序。'
            '节的次序照分类文件，关系明显相反时由程序调整。', '',
            '## 找卡怎样走', '',
            '首页看范围说明选领域，领域页看每个支柱那一行选支柱，支柱页看目录选节，点开那一节找卡。'
            '从卡返回时 Obsidian 回到页顶，各节仍收着，点开刚才那一节接着看。', '',
            '## agent 读页先看哪几行', '',
            '首页每个领域后面的范围说明；领域页每个支柱那一行的“讲……；别于……”；支柱页的“讲／不讲”、总述与目录。'
            '折叠不省 agent 读原文的字：直接读 Markdown 时，收起的卡行照样读到。', '',
            '## 各领域', '',
        ],
        'org_map': '- [[{path}|{title}]]',
        'org_split': '（最近一次拆分：{split}）',
        'org_split_one': '「{name}」：{apart}',
        'org_split_sep': '；',
    },
    'en': {
        'org_alias': 'How this vault is organised',
        'org_link': 'Read first: [[%s|%s]] (what each level is, how pillars split, the learning order, where to start '
                    'finding a card, what an agent reads first)',
        'org_link_after': 'Not sure where to go: [[%s|%s]] (what each level is, how pillars split, the learning order, '
                          'where to start finding a card, what an agent reads first)',
        'row_scope': ' · covers: %s; not: %s',
        'row_not': ' · not: %s',
        'row_to': ' (%s)',
        'name_sep': ', ',
        'page_not': '**Not here:** %s',
        'page_to': ' (see %s)',
        'scope_sep': ' · ',
        'org_heading': '## How this map is organised',
        'org_stale': '_The organisation paragraph is out of date: run `sb guide --apply`._',
        'home_scope': ' · %s',
        'org_page': [
            '# {title}', '',
            '_Written by `sb` from a template: how the engine organises these pages. It changes with the engine, '
            'not with the cards._', '',
            '## Four levels', '',
            '- **Home** ([[{home}]]): the domains in groups, each with one line on what it covers.',
            '- **Map page** (one per domain): one line per pillar, what it covers and which sibling pillars it is not; '
            'many pillars stand in groups, with a table of contents at the top.',
            '- **Pillar page**: one per pillar; a long one opens with a table of contents and folds its sections, each '
            'with one line on what it holds.',
            '- **Card**: one concept per card.', '',
            '## The lines', '',
            '- A pillar page of more than {fold} items and at least two sections folds its sections under a table of '
            'contents.',
            '- A section of more than {group} items is sectioned again; a map page of more than {map_items} pillars is '
            'grouped; a home group of more than {home_items} domains is grouped again.',
            '- A sectioned pillar of more than {split} cards may be split by content into sibling pillars.', '',
            '## How pillars split', '',
            'A split says two things: why these sections stand together, and how the content differs from the sibling '
            'pillars. When no difference of content can be said, or the sections are parts of one thing (a long '
            'proof, the steps of one process), the pillar stays whole, in sections. Pages are not cut by length.', '',
            '## Learning order', '',
            'The cards of a section, and the cards in no section, follow their relations: a card another depends on, '
            'is part of, is an example of or tests comes first; where no relation decides, the level (first steps '
            'first; a card with no level counts as the middle one), then how many cards of the same run build on '
            'it (more first), then the order the map had. Sections keep the taxonomy order unless the relations '
            'clearly say otherwise.', '',
            '## Finding a card', '',
            'On Home pick the domain by its line; on the map page the pillar by its line; on the pillar page the '
            'section by the table of contents; open the section. Back from a card, Obsidian shows the top of the page '
            'with the sections still folded: open the same section again.', '',
            '## What an agent reads first', '',
            'The line after each domain on Home; the "covers ...; not ..." of each pillar on its map page; the covers '
            'and not lines, the summary and the table of contents of a pillar page. Folding saves an agent nothing: '
            'reading the Markdown, it reads the folded card lines too.', '',
            '## The domains', '',
        ],
        'org_map': '- [[{path}|{title}]]',
        'org_split': ' (latest split: {split})',
        'org_split_one': '"{name}": {apart}',
        'org_split_sep': '; ',
    },
}


def guide(lang: str | None = None) -> dict:
    """The text the pages take from `sb guide`, and the organisation page, for ``lang`` (default: configured)."""
    return GUIDE[lang or language()]


#: Default one-sentence overlap notice text (:func:`secondbrain.membership.overlap_notice`).
OVERLAP = {
    'zh': {
        'prefix': '提示：可能重复——',
        'sep': '；',
        'end': '。',
        'list_sep': '、',
        'cross_domain': '此卡跨领域共享（正本在 {home}，另关联 {others}），不同领域复习时会分别出现',
        'multi_source': '由 {n} 份来源合并而成',
        'multi_source_merges': '由 {n} 份来源合并（{m} 次合并）',
        'multi_source_active': '含多源合并记录',
        'multi_source_active_count': '含 {m} 次概念合并记录',
        'relations': '与其他卡存在关联（{tags}）',
        'conflict': '存在未解决的事实冲突待人工确认',
        'pillar_line_with_pointers': '- %s（%d 卡，其中 %d 张经指针）',
    },
    'en': {
        'prefix': 'Note: possible overlap — ',
        'sep': '; ',
        'end': '.',
        'list_sep': ', ',
        'cross_domain': 'shared across domains (canonical in {home}, also linked from {others}); '
                        'appears separately when reviewing each domain',
        'multi_source': 'merged from {n} sources',
        'multi_source_merges': 'merged from {n} sources ({m} merges)',
        'multi_source_active': 'contains an active multi-source merge',
        'multi_source_active_count': 'contains {m} active merge records',
        'relations': 'closely related to other cards ({tags})',
        'conflict': 'has an unresolved factual conflict pending review',
        'pillar_line_with_pointers': '- %s (cards: %d, incl. %d via pointers)',
    },
}


def overlap(lang: str | None = None) -> dict:
    """Overlap notice text for ``lang`` (default: configured)."""
    return OVERLAP[lang or language()]


#: Catch-all pillar names forbidden by :mod:`secondbrain.regroup`.
FORBIDDEN_PILLAR_NAMES = frozenset({
    '其他', '其它', '杂项', '未分类', '综合', '其余',
    'other', 'others', 'misc', 'miscellaneous', 'uncategorized',
})
FORBIDDEN_PILLAR_SUBSTRINGS = ('其他', '其它', '杂项')

#: The name a regroup packet gives the members of a sectioned pillar page in no section (``regroup.UNSECTIONED``).
UNSECTIONED_IN_PACKET = {'zh': '（未分节）', 'en': '(in no section)'}

#: The first words of the owner's split hints (:mod:`secondbrain.split_hints`), by kind; every language is read in any
#: vault. The colons after them and the marks between terms, of either language.
SPLIT_HINT_WORDS = {'together': ('together', '放一起'), 'alone': ('alone', '单拆')}
SPLIT_HINT_COLONS = ':：'
SPLIT_HINT_SEPARATORS = ',，、;；'

#: The most characters of a split's reasons (``together``, ``apart`` of each new pillar), and the fewest: a sentence
#: or two, as a reader reads them on the map page. By the language the answer is written in.
SPLIT_REASON_CHARS = {'zh': {'together': (8, 120), 'apart': (8, 160)},
                      'en': {'together': (20, 360), 'apart': (20, 480)}}
#: Words that speak of a pillar's size, not of its content (a signal, not a judgement: an ``apart`` made of these, the
#: pillar names and :data:`SPLIT_FILLER_WORDS` alone is sent back once). Longest first within a language.
SPLIT_SIZE_WORDS = {
    'zh': ('拆开更方便', '拆开方便', '便于拆分', '方便拆分', '卡片太多', '卡太多', '页面太长', '页太长', '篇幅', '张数',
           '卡数', '数量', '规模', '体量', '容量', '上限', '太多', '过多', '太长', '过长', '太大', '过大', '超过',
           '超出', '太满', '较多', '较长', '较大'),
    'en': ('number of cards', 'card count', 'easier to split', 'easier to read', 'easier to browse', 'too many',
           'too long', 'too large', 'too big', 'too much', 'capacity', 'length', 'limit', 'large', 'long', 'many',
           'size', 'big', 'count', 'number'),
}
#: Words that carry no content difference of their own in an ``apart`` (connectives, "pillar", "split", "cards").
SPLIT_FILLER_WORDS = {
    'zh': ('本支柱', '兄弟支柱', '支柱', '本柱', '兄弟', '因为', '所以', '为了', '由于', '因此', '拆分', '拆开', '拆成',
           '分开', '分成', '单独', '独立', '卡片', '页面', '内容', '部分', '阅读', '浏览', '查找', '方便', '可以',
           '需要', '应该', '没有', '一个', '两个', '这些', '那些', '这个', '那个', '所有', '全部', '其中', '以及',
           '和', '与', '及', '或', '是', '的', '了', '在', '把', '被', '而', '则', '也', '都', '就', '会', '能', '太',
           '很', '更', '较', '讲', '卡', '张', '页', '两', '个', '这', '那', '其', '它', '之', '中', '里', '后', '前',
           '不', '只', '各', '另', '本', '为', '让', '使', '从', '对', '于', '要', '有', '多', '少', '大', '长'),
    'en': ('the', 'a', 'an', 'and', 'or', 'of', 'to', 'in', 'on', 'for', 'from', 'with', 'by', 'is', 'are', 'be',
           'it', 'its', 'this', 'that', 'these', 'those', 'than', 'so', 'as', 'because', 'since', 'which', 'one',
           'two', 'other', 'each', 'own', 'pillar', 'pillars', 'sibling', 'siblings', 'split', 'separate',
           'separately', 'apart', 'card', 'cards', 'page', 'pages', 'content', 'part', 'parts', 'covers', 'cover',
           'here', 'there', 'more', 'less', 'not', 'into', 'would', 'should', 'can', 'could', 'make', 'makes',
           'keep', 'keeps', 'read', 'reader', 'readers', 'find', 'whole', 'rest', 'about'),
}
#: The fewest characters (zh) or words (en) of an ``apart`` left once names, size and filler words are taken out.
SPLIT_CONTENT_LEFT = {'zh': 4, 'en': 2}
#: What a reviewer writes in its reason when the new pillars of a split are parts of one subject (a long proof, the
#: steps of one process): the split falls back to sections of the page and a keep record (`sb regroup`).
ONE_PIECE_MARKERS = ('内容一体', 'one piece')


def apart_without_content(text: str, names, language: str | None = None) -> bool:
    """True when ``text`` (an ``apart`` of a split) says nothing about content once the pillar ``names``,
    :data:`SPLIT_SIZE_WORDS` and :data:`SPLIT_FILLER_WORDS` are taken out: what is left is shorter than
    :data:`SPLIT_CONTENT_LEFT`. Both languages' word lists are applied (an answer may mix them)."""
    import re
    rest = ' ' + (text or '').lower() + ' '
    for name in sorted({n for n in names if n}, key=len, reverse=True):
        rest = rest.replace(name.lower(), ' ')
    for word in sorted(SPLIT_SIZE_WORDS['zh'] + SPLIT_FILLER_WORDS['zh'], key=len, reverse=True):
        rest = rest.replace(word, ' ')
    english = set(SPLIT_SIZE_WORDS['en']) | set(SPLIT_FILLER_WORDS['en'])
    for phrase in sorted((w for w in english if ' ' in w), key=len, reverse=True):
        rest = rest.replace(phrase, ' ')
    words = [w for w in re.findall(r'[a-z][a-z0-9+#.-]*', rest) if w.strip('.-') not in english]
    cjk = re.findall(r'[\u3400-\u9fff]', rest)
    if language == 'en' or (language != 'zh' and not cjk):
        return len([w for w in words if len(w) > 1]) + len(cjk) // 2 < SPLIT_CONTENT_LEFT['en']
    return len(cjk) + 2 * len([w for w in words if len(w) > 1]) < SPLIT_CONTENT_LEFT['zh']


#: Words :func:`secondbrain.textnorm.near_same` leaves out before it compares two texts: pointers ("this"), question
#: words ("how") and function words, so that two questions are compared on what they ask about. Longest first.
NEAR_IGNORED = {
    'zh': ('为什么', '这个', '那个', '这种', '那种', '这些', '那些', '什么', '怎么', '怎样', '如何', '为何', '哪些',
           '哪个', '多少', '这', '那', '它', '其', '该', '此', '哪', '几', '吗', '呢', '吧', '是', '的', '了', '会',
           '都', '也', '就'),
    'en': ('a', 'an', 'the', 'this', 'that', 'these', 'those', 'it', 'its', 'they', 'them', 'their', 'is', 'are',
           'was', 'were', 'be', 'been', 'do', 'does', 'did', 'what', 'which', 'who', 'whom', 'whose', 'how', 'why',
           'when', 'where', 'of', 'to', 'in', 'on', 'at', 'for', 'by', 'with', 'and', 'or', 'as', 'can', 'could',
           'should', 'would', 'will'),
}
