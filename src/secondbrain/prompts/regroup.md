## Task: regroup one map page that is past its lines

You are given one batch packet for one generated map page of a knowledge vault. `page` says what kind of page it is
(`pillar`: it lists the cards of one pillar; `map`: it lists the pillars of a domain; `home`: the vault's home page,
it lists the domains under one heading per track), how many items it lists, how many headings it has, its largest
group, which lines it is past (`over_line`) and the lines themselves (`lines`).
A reader scans a page top to bottom: an unheaded page reads well up to `lines.ungrouped_items` items; a page with
headings reads well up to `lines.headings` headings of at most `lines.group_items` items each.

A pillar page packet lists every member (home cards and cross-domain pointer members, marked `via`), with title,
essence, relations among them, the section each is in now (`section`, when it has one), the page's current
`sections`, and Louvain hint groups (`louvain_hints`, structural hints only). On a page a split may answer it also
has `cohesion`: the page's sections as `units` (size, relations per hundred pairs of cards inside), the `density`
between units (`[i, j, relations per hundred pairs]`), whether the relations are too `sparse` to judge a cut by, and
`candidates`: cuts along whole sections, each with every group's density inside and its highest density towards a
sibling, and their `ratio`. They are hints from the relations only, not the answer: a cut by relations alone has
not found the cut by content. A map page packet lists the domain's pillars (`domain.pillars`, with sizes and current
`group`) and the current `groups`. A home page packet lists the `domains` (id, map title, question, cards, first
pillars, current `track`) and the current `tracks`.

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
2. `split_pillars` — sibling pillars in the same domain, split by content. Open when `page.split_allowed` is true
   (a sectioned pillar of more than `lines.pillar_split_from` cards) or `page.sections_can_fit` is false (sections
   cannot hold the page); a page past `pillar_split_from` without sections is sectioned first.
   `pillars: [{name, why, together, apart, card_ids?, from_sections?}]`; every member exactly once.
   - Split only when the new pillars answer different kinds of question (for example: principles and products, a
     protocol and how to write for it, a method and its tooling: a different question, method or level). When the
     sections are parts of one thing (the steps of one process, one long argument or proof), do not split: answer
     `section` (re-order or re-cut the sections) or `keep`, and say in `argument` that the content is one piece.
   - `together` (one or two sentences): why the sections of this pillar belong together, the one question they
     answer. `apart` (one or two sentences): how this pillar differs in content from its siblings, naming at least
     one sibling pillar by its exact name ("<sibling> covers ...; this pillar covers ..."). Size is never a reason:
     an `apart` that only says the pillar was too large or too long is refused.
   - Each new pillar holds `lines.pillar_min` to `lines.pillar_overshoot` cards. Do not split to stay under
     `lines.pillar_split_from`: a new pillar between `pillar_split_from` and `pillar_overshoot` cards is fine when its
     content is one piece; name it in `argument` and say why it is not split further. A smaller pillar stands only
     when it is whole sections with no relation to the rest of the page.
   - Cut along whole sections (`from_sections`): each current section follows its cards and stays intact. On a
     sectioned page the members in no section are listed as one more section (`kind: unsectioned`); a split places
     them too, whole with `from_sections` or by `card_ids`, and they stay in no section in their new pillar.
   - The program checks the cut against the relations: inside each new pillar its cards must link at least
     `lines.cohesion_ratio` times as densely as towards any sibling (see `cohesion`), unless the relations are sparse.
   - Each new pillar must hold at most `lines.grouped_capacity` items; a new pillar still past a line is sectioned in
     a later round.
   - `owner_hints`, when the packet has them, are what the vault's owner wrote down about how this content divides
     (for example: tool calling and the protocol for tools are close and stay together, while prompt design is a
     different matter and stands alone). `together` hint: the cards of its terms stay in one new pillar. `alone`
     hint: the cards of its terms stay in one new pillar that holds no other card of the page but the cards in no
     section. `on_page` says which sections (or cards) each term names here. Follow them when you split or carve a
     new domain; the program refuses a cut that breaks one. They do not ask for a split: `section` and `keep` stay
     open when the page needs no cut.
3. `new_domain` — carve members into a new domain (`slug`, `moc`, `question`, `pillars` as above). Only when
   `page.sections_can_fit` is false and the members form a subject that can be learned on its own.
4. `keep` — leave the page as it is; give `argument` and `revisit_when` (the concrete evidence that should trigger
   another look). A pillar past `lines.pillar_split_from` whose content is one piece is kept (or re-sectioned).

On the home page only `section` and `keep` are open. `section` groups the domains into tracks:
`groups: [{name, why, domains: [domain ids]}]`, every domain exactly once, the domains of one map in one group,
`lines.groups_min` to `lines.groups_max` groups of at most `lines.track_items` maps each. Group by kind of subject so a
reader finds a domain from the group names (for example, foundations before applications), and list the groups and
the domains in each in the order a learner would take them.

Names (sections, groups, pillars): 2–48 characters, say what the cards are about so a reader knows where to look
without opening it; NEVER catch-alls like "其他", "其它", "杂项", "Other", "Misc". A split or a new domain is checked
afterwards: another model is given only your new names and their `why` and must file sample cards under the right
one; names that fail become sections of this page instead.

Every decision needs an `argument` (why this decision, from the cards). Return strict JSON matching the provided
schema.
