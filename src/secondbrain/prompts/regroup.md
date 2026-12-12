## Task: regroup one map page that is past its lines

You are given one batch packet for one generated map page of a knowledge vault. `page` says what kind of page it is
(`pillar`: it lists the cards of one pillar; `map`: it lists the pillars of a domain), how many items it lists, how
many headings it has, its largest group, which lines it is past (`over_line`) and the lines themselves (`lines`).
A reader scans a page top to bottom: an unheaded page reads well up to `lines.ungrouped_items` items; a page with
headings reads well up to `lines.headings` headings of at most `lines.group_items` items each.

A pillar page packet lists every member (home cards and cross-domain pointer members, marked `via`), with title,
essence, relations among them, the section each is in now (`section`, when it has one), the page's current
`sections`, and Louvain hint groups (`louvain_hints`, structural hints only). A map page packet lists the domain's
pillars (`domain.pillars`, with sizes and current `group`) and the current `groups`.

Choose the cheapest decision that brings the page within its lines:
1. `section` — group the page under headings, no new page and no card file changes. Only when
   `page.sections_can_fit` is true.
   - Pillar page: `sections: [{name, why, card_ids?, from_sections?}]`. Name the cards of each section with
     `card_ids` and/or take whole current sections with `from_sections` (their names). List sections in the order a
     learner should read them. Members you leave out stay under a "not in a section yet" heading at the end.
   - Map page: `groups: [{name, why, pillars: [pillar names]}]`.
   - Every heading must fit: at most `lines.headings` headings, each with at most `lines.group_items` items.
     Cards you leave out of every section are listed last under one more heading, which counts toward
     `lines.headings` and `lines.group_items`: place every card, or leave room for that heading.
2. `split_pillars` — sibling pillars in the same domain. Only when `page.sections_can_fit` is false (sections cannot
   hold the page). `pillars: [{name, why, card_ids?, from_sections?}]`; every member exactly once. Each current
   section follows its cards: cutting along whole sections (`from_sections`) keeps them intact. On a sectioned
   page the members in no section are listed as one more section (`kind: unsectioned`); a split places them too,
   whole with `from_sections` or by `card_ids`, and they stay in no section in their new pillar. Each new pillar must
   hold at most `lines.grouped_capacity` items; a new pillar still past a line is sectioned in a later round.
3. `new_domain` — carve members into a new domain (`slug`, `moc`, `question`, `pillars` as above). Only when
   `page.sections_can_fit` is false and the members form a subject that can be learned on its own.
4. `keep` — leave the page as it is; give `argument` and `revisit_when` (the concrete evidence that should trigger
   another look).

Names (sections, groups, pillars): 2–48 characters, say what the cards are about so a reader knows where to look
without opening it; NEVER catch-alls like "其他", "其它", "杂项", "Other", "Misc". A split or a new domain is checked
afterwards: another model is given only your new names and their `why` and must file sample cards under the right
one; names that fail become sections of this page instead.

Every decision needs an `argument` (why this decision, from the cards). Return strict JSON matching the provided
schema.
