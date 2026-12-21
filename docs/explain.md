# Three levels, the graph of pillars, and drill-down explanations

[中文](explain.zh-CN.md)

## Three levels in storage

A vault may keep three levels: domain, pillar, card. A pillar written without `topics` in its taxonomy file files its
cards directly. Such a pillar has one implicit topic, named like the pillar: everything that reads the taxonomy sees
it (placement, shelves, review order, the checks of ingest), and nothing that is stored names it. Its cards have no
`topic` line, their registry notes have none, and the taxonomy file has no `topics` list. A pillar with topics of
its own keeps four levels; both kinds can stand in one vault.

Under a three-level pillar, ingest refuses new topics, the map page lists the cards directly (no topic headings,
one page while the page budget allows), and an export has no sub-sections in that pillar.

To move a map to three levels:

```sh
sb flatten --domain <slug>            # plan: what changes, and the topics each card had
sb flatten --domain <slug> --apply    # one recoverable transaction
sb recover <job> --rollback           # every byte back
```

Each topic becomes a section of its pillar, listed by card id in the taxonomy file, so the pillar page keeps its
headings. The command changes only the `topics` lists and `sections` of the taxonomy file, the `topic` line of each
classified card (every other byte of the card stays), the `topic` of their registry notes, and the map pages. A pillar page the new map no longer has is removed;
its bytes stay in the rollback journal. The result lists `topics_before` per card.

## When a page grows

The lines are on the generated page, not on how deep the map is (`secondbrain.pagelines`): a pillar page without
headings reads well up to 25 items, a map's root page up to 9 pillars (each pillar line says more than a card line);
a page with headings, up to 15 headings of at most 40 items each. A page is not cut into
numbered parts by position; only past a safety line of 400 items is it cut, between sections (a section is cut
inside only when it alone holds more, reported as `section_over_safety_line`), each part titled and linked by its
first and last section, and `sb refresh` reports that (`page_over_safety_line`). The numbers are signal lines for looking again, tuned by tree-test readings, not limits.

A sectioned pillar page of more than 25 items is an outline: under the title a breadcrumb (map › group › pillar)
and what the pillar covers, then a table of contents in learning order (each section with its number of cards; with
`[maps] representatives` on, also two or three representative cards, the most pointed-at, as plain text), then each section's heading, its
leading sentence and its cards in a callout folded by default (`> [!note]-`), and at the bottom the previous and
next pillar of the map page. Obsidian opens a page at its top when the reader comes back from a card; folded, the
reader opens the section again instead of scrolling a long list. A model reading the markdown still reads every
card line: the table of contents is what saves it reading. A page of at most 25 items, or
of one section, is rendered as before. A grouped map page opens with a table of contents of its groups. A heading
of a section, topic or group leaves out the characters a heading link cannot carry (`[ ] | # ^`, each becomes a
space), and the table of contents links to it by those same words.

Inside a section, inside a topic of a four-level pillar, and among the cards in no section (all the cards of a
three-level pillar with no sections), the cards are in learning order (`secondbrain.ordering`). Where `sb guide` wrote
the pillar's reading order with its summary, the cards follow it, so the summary's "first … then … finally …" and the
list under it say the same thing; only a card it lists before one it depends on or follows, specializes, is an
example or a step of, tests or is derived from is moved after that card, and the move is listed in
`section_order_fixes`. Part and whole
(`part_of`, `has_part`) are left to the reading order: a whole is sometimes the overview read first and sometimes the
comparison of its parts read last (of 13 such pairs on a real map, readers judging blind put 7 whole-first). Until a
pillar has a reading order, a card comes after the cards it depends on or follows, specializes, is a part of, is an
example or a step of, tests or is derived from; where no relation decides, the card's level (`sb guide`; a card with none counts as 3)
comes first, then the card more cards of the same run build on, then the order the map had. Where relations make a cycle, it is broken inside the cycle, at a cycle no
other card left leads into, so a card outside it still comes after what it builds on; the page reports a
`page_order_cycle` (without a section for the cards in no section) naming the cards placed first, unless those
cards all belong to learning-order cycles `sb status` already counts. `sb status` and `sb regroup` count a page's lines without the
levels (every card as 3), so their order of a group can differ from the written page's. Sections keep the taxonomy's order, except
that a section that two or more relations say builds on a later one (and none the other way) moves behind it on
the page; `sb refresh` lists each move under `section_order_fixes` of the map's metrics. A map page's pillars are
checked by the same rule but not moved, since a pillar page's file name carries its number: a pillar listed before
one that two or more relations between their cards (none the other way) say comes first is a `pillar_order` issue
(`sb refresh` lists it, `sb status` counts it under `map_issues`). A map page lists its groups by their `order`,
the pillars of each group by theirs, then the pillars in no group by theirs, so the issue says, for each pillar
that should come first, what to change in the taxonomy file: the pillars' `order` for one in the same group (or
with both in no group), the groups' `order` or a pillar's `group` for one in another group, a pillar's `group`
for one in no group. The review queue's order
and the learning-order cycles `sb status` counts still read only `depends_on`, `follows`, `required_by` and
`precedes`.

`sb status` lists the pages past a line under `pages.over_line` (worst first, with the `sb regroup` command), the
empty sections, pillar groups and pillars under `pages.retire`, and under `pages.balance` the pillars of more than
150 cards (`large`) and of fewer than 8 (`small`, each with its closest sibling by relations); balance is reported
only, nothing is changed or refused. `sb regroup` runs the closed loop (plan + atomic
apply via `placement`), from the cheapest remedy up:

```bash
sb regroup --scan                                              # pages past a line
sb regroup --pillar <pillar> [--domain <domain>] --executor api --apply   # a pillar page
sb regroup --map --domain <domain> --executor api --apply                  # a map's root page (its pillars)
sb regroup --home --executor api --apply                                    # the home page: group the domains
sb regroup --home --scan                                                    # is the home page past its line
sb regroup --retire [--domain <domain>] --apply                            # empty sections, groups, pillars; no model
```

**Under `--executor host`** (the plugin's default), `sb regroup` hands the plan and its review to the host's
sub-agents like any job: answer each run with `sb job submit`, then `sb regroup --job <id> [--apply]`. That serves
`section` (a pillar page sections can hold, a map's root page, the home page) and `keep`. A split (`split_pillars`)
or a new domain needs the name smell check inside the run, which a hand-off cannot answer. So on a page past what
sections hold (more than 400 items) the run is refused before any plan is written, and a split given with `--plan`
or continued with `--job` under host is refused the same way. On a sectioned pillar past 150 cards a split is open
but not needed, so a host run goes ahead and only a split answer is refused. For those pages, set `[executor.reviewer]` in the config file
(`$SECONDBRAIN_CONFIG`, else `~/.config/secondbrain/config.toml`) to a model of another family than
`[executor.producer]`, and run with `--executor api`; `sb regroup` reads `[explain.reviewer]`, then
`[export.reviewer]`, first when they are set ([configuration.md](configuration.md#regroup)).

The program freezes the evidence: the page's size and the lines it is past, the domain's question and pillars, the
pillar's `why`, all member cards (home cards plus cross-domain pointers, title, essence and current section; on a sectioned page the cards in no section are listed as one more section, "(in no section)", which a split can take whole), and
Louvain hint groups. The model answers one decision:

- `section`: headings on the page (a pillar's sections, a map's pillar groups), written to the taxonomy file only;
- `split_pillars`: sibling pillars **by content**. Open on a sectioned pillar page of more than 150 cards
  (`pagelines.PILLAR_SPLIT_FROM`; the page is listed past the `pillar_cards` line, and `split_allowed` is true), or
  when sections cannot hold the page (more than 15 × 40 × 0.8 = 480 items, real sections not being all full, and
  never more than the 400-item safety line, past which a page is cut however it is sectioned). A pillar past 150
  cards without sections is sectioned first. Each current section follows its cards. Each new pillar says why its
  sections belong together (`together`) and how its content differs from its siblings, naming one (`apart`; an
  `apart` that only speaks of size is sent back); it holds 30 to 180 cards (`PILLAR_MIN`, `PILLAR_OVERSHOOT`; one of
  150 to 180 is named in the argument with why it stays whole; a smaller one only when it is whole sections with no
  relation to the rest of the page); and the cut passes the **cohesion check**: inside each new pillar its cards
  link at least 3 times as densely as towards any sibling (`SPLIT_COHESION_RATIO`; relations per hundred pairs of
  cards, `secondbrain.cohesion`), reported only when the page has fewer than 0.5 relations per card. The packet gives
  the model the sections' densities and two or three cuts along whole sections as hints (`cohesion`); relations
  alone do not find the cut by content, so the model decides and another family reviews. A pillar whose sections are
  parts of one thing (one long proof, the steps of one process) is not split: when the review says so ("one piece"),
  the program keeps the cards in one pillar as sections of the page, with a keep record, and asks no repair;
- `new_domain`: only when sections cannot hold the page, as before. Before a split or a new domain runs, the **name
  smell check**: another model family gets only the new names and their one-line why and files a sample of the
  cards under them (10 per name, or all); below `[regroup] smell_pass` (0.8) the groups become sections of the page
  instead (or the page's own sections, listed group by group), or `keep` when sections cannot hold them, with the
  reason recorded;
- `keep`: with a reason and `revisit_when`.

Where the relations cannot tell two cuts apart, the owner's sense of what belongs together decides. The owner writes
it once in `_data/secondbrain/regroup_hints.md` (under `[layout] data`), one hint per list item; other lines are notes:

```md
- together: Topic A, Topic B
- alone: Topic C
```

(also `放一起：`, `单拆：`; both languages are read in any vault; terms separated by commas or `、`). A term names the sections whose name holds
it, or, where no section name does, the cards whose title holds it. `together`: a split of a page that holds two or
more of the terms keeps their cards in one new pillar. `alone`: the cards of its terms stay in one new pillar that
holds no other card of the page but those in no section. The hints about a page go into its packet (`owner_hints`,
with what each term found there), the writer and the reviewer are told to follow them, and a split or a new domain
that breaks one is refused with the hint named; `section` and `keep` cut no pillar and are not bound. A vault without
the file is regrouped as before. `sb status` (`regroup_hints`) and `sb regroup --scan` (`hints`) list the terms that name nothing
on any pillar page (no section or topic name and no card title there holds them), list items that are no hint (`unread`), and, for each term, the pillar pages
where it names something, by section name or by card title (`terms`: `by`, `sections`, `cards`). Check them after
writing the file: a short term that no section of a page holds can name a few cards of that page by their title, and
an `alone` hint then asks that page's split for a pillar of those cards alone, which the writer may not be able to
give (`sb status` says so in `regroup_hints_title_hint`); writing the term as the section is named keeps it to the
sections. The file is kept apart from the
taxonomy because `sb curate` replaces a taxonomy's pillars whole and a split renames them; a hint names content, which
outlives both.

The answer is validated (no catch-all names, every member placed once, the resulting pages within their lines, no
skipped step, sections in learning order: a section two or more relations say builds on a later one moves behind
it, listed in `program_fixes`), reviewed, and applied atomically via `placement`; `placement_log.jsonl` records what
the structure change did (for a split, each new pillar's `together`, `apart` and densities, and the cut's cohesion).

**The home page** lists the domains under one heading per track of the catalog. A track of more than 9 maps
(`HOME_TRACK_ITEMS`) puts the home page past its line (`track_items`; `sb status` lists it with `sb regroup --home`).
`sb regroup --home` sends each domain (map, question, cards, first eight pillars) to the model, which answers
`section`, 3 to 9 groups with a name and a why, every domain exactly once and the domains of one map together, or
`keep`. A `section` rewrites the catalog's `tracks` (a group keeps the id of a track of the same title, else `t1` …)
and nothing else of the catalog, in one transaction with `HOME.md`. The catalog the vault holds is the one that
counts: a catalog file a vault was created from (`sb init --catalog`) is not updated.

### Carrying out a manual split: `sb repillar`

`sb repillar` files cards under another pillar of their own domain from explicit `--ids` or a JSON `--plan`:

```sh
sb repillar --ids <id> <id> --to <pillar> [--why "<text>"]   # by hand; a new pillar needs --why
sb repillar --plan <file.json>                               # {"pillars": [{"name", "why", "ids"}]}
sb repillar --plan <file.json> --apply                       # one recoverable transaction
sb recover <job> --rollback                                  # every byte back
```

It carries out a manual move or a plan file via `placement`. A card that no group took (`scattered`) stays where it was
(`kept_in_place`). The command judges no meaning and asks no model. One transaction changes only: the `pillar` line
of each moved card (and its `topic` line, when it had one; every other byte stays, and the plan checks the card line
by line), the same fields of the registry notes, the taxonomy file, the map pages, `HOME.md`, and today's review page
when there is one. A new pillar files its cards directly and stands where the pillar its cards came from stood; the
pillars after it move down one number. A pillar that the move leaves without cards is removed with its page; a
pillar that had no cards before stays. When a page the program does not write still names a page that the move
removes or renumbers, nothing is written and the result names the files. `sb relocate` moves cards to another
domain; `sb domcreate` makes a new domain and removes, in the same transaction, the pillars its moves leave empty.

## Texts on the pages: `sb guide`

A reader (a person in Obsidian, or an agent reading the Markdown for one card) chooses at each page where to go next.
`sb guide` writes the short texts that make the choice easy, and keeps each with the fingerprint of what it was
written from, so only texts that no longer match are written again:

- **per pillar**: what it leaves to its sibling pillars and which siblings hold it (`not`, `not_to`), and a summary
  of two or three sentences (the order its sections build on each other). The pillar's `why` stays the "covers" text.
  A map page's pillar line reads `NN·name (n cards) · covers: <why>; not: <not> (NN, NN)`: `not` is a short phrase
  (at most 25 characters in Chinese, 80 in English) and names at most two siblings, the ones a reader would most
  likely take it for (the writer gets the siblings ordered by the relations between their cards), shown by their
  number on the page. An agent reads every line of a map page; with longer phrases and every sibling named in full a
  map page of 21 pillars read four times the tokens of the hand-made page it replaced. The pillar page opens with
  *covers / not here* (the siblings linked by name) and the summary. Two pillars made by one split name each other: the
  second one written is told that the first names it and must name it back (more than two only when more siblings of
  the split name it). A scope written to the earlier, wider limits is out of date (`sb guide --scan`: reason
  `limits`) and off the page until written again.
- **per pillar, with the summary**: its reading order (`order`), every card once, first to read first. The page lists
  each section's cards, and the cards in no section, in it (relations of `ordering.AFTER_READING_ORDER` still win:
  every order relation but part and whole). A summary
  written without one, or whose order lists a card twice or misses a card the pillar has now, is out of date
  (`sb guide --scan`: reason
  `order`) and off the page until written again.
- **per card**: its level, 1 (first steps) to 5 (advanced), asked of the cards under a heading; it orders the cards of
  a pillar whose summary has no reading order yet (until a card has one it counts as 3). The writer of a pillar's
  texts gets its headings: its sections, or its topics, in page order; a new order of them makes the summary out of
  date.
- **per map**: a paragraph on how the map is organised. It is written and kept; it is on the map page only with
  `[maps] organisation_paragraph` (off by default).
- **per map on HOME**: one line on what it covers and how it differs from the maps near it, after its count. The
  writer gets each map's five largest pillars with their card counts and is told to cover the largest few, not only
  one of them: a line that names one part of a map sends a reader whose question falls in another part to the map
  next to it. HOME lines written before this are written again (`sb guide --apply`).

The map pages no longer show the taxonomy's narrative: written for the pillars of its time, it no longer matched them
after splits. It stays in the taxonomy for `sb curate`, `sb explain` and `sb export`. HOME and every map page link, in one line
after the list of domains or pillars, as "Not sure where to go: …" (or, with `[maps] organisation_link = "top"`, under the title, as "Read first: …"), the organisation page (`[layout] organisation`, `ORGANISATION.md` by default): how the levels, the
lines, splits and the learning order work, how to find a card and what an agent reads first, and per map the reason of
its latest split. A template writes it with the map pages; no model does. HOME links it only once it is there (or
written in the same write): in a vault whose organisation page `sb refresh` has not written yet, HOME has no such line
until its next write after that (`sb docs`, `sb daily`).

The texts are kept in `_data/secondbrain/guide/maps/<map>.json` and `guide/home.json` (the maps in a folder of their own,
so no map title can name HOME's file; a file an earlier build kept right under `guide/` is listed by `sb status` and
moved by `sb refresh --apply` or `sb guide --apply`), not in the taxonomy (`sb curate`
replaces a taxonomy's pillars whole). A pillar's texts are current while its name, why, section names and its
siblings' names and whys are as they were written from, and its cards overlap the old ones by 0.8 or more (Jaccard),
so an ingest of a few cards does not make them be written again; a card's level while its title and first sentence
are; a map's paragraph while its pillars, groups and the tens of their card counts are; a HOME line while the map's
questions and pillar names are. A page shows only current texts; one out of date, or never written, leaves the page
as it would be without it.

```sh
sb guide --scan                       # what is out of date or never written; no model call
sb guide                              # the jobs a run would do; no model call
sb guide --apply                      # write them: the pillars, then each map's paragraph, then HOME
sb guide --domain <d> --apply         # only that domain's map and its HOME line
sb guide --pillar <p> --all --apply   # write that pillar's texts again, current or not
```

One job per pillar (its sections, its cards' titles and first sentences, the order relations between them, its
siblings), one per map, one for HOME. The program checks each answer (lengths, `not_to` names sibling pillars of the
same map, a split sibling that names this pillar is named back, every card levelled once from 1 to 5, every card of the
pillar once in its reading order, no card id and
no link in the texts, one HOME line per map). A reviewer of another model family judges each item; a revised item goes
back to the writer while `[review] max_repair_rounds` last, and one still revised is kept off the pages and listed
(`sb status` → `guide.unresolved`; `sb guide --all --apply` tries it again). Each job writes its texts, the guide file
and the pages they change in one transaction. The writer and reviewer are `[guide.writer]` and `[guide.reviewer]`,
else those of `[explain.*]`, `[export.*]`, `[executor.*]`.

`sb status` reports `guide.stale` (the items out of date) and `guide.unresolved`. After `sb regroup --apply` changes a
map, the same command runs `sb guide` on that map with the guide models; with `--plan` it says what is out of date and
the command to run.

## The graph of pillars

A card sits under one pillar, so the pillars of a map form a list. The relations of the cards cross pillars and
maps, and make the pillars a graph. Each map's root page has a section *How the pillars connect*: every pair of
pillars with relations between their cards, summed by type (`→` with a direction, read as the relation: the left
`depends_on` the right; `↔` without one). A pillar of another map is named with its map. Each pillar page names its
connected pillars.

## Drill-down explanations: `sb explain`

```sh
sb explain "<concept>"                    # its best card; or a card id, a pillar, a domain
sb explain --pillar "<pillar>" [--domain <slug>]
sb explain --domain <slug>
sb explain "<concept>" --executor api     # [explain.writer] and [explain.reviewer]
```

The program builds a tree for the concept: the domain, the pillar, the card, then the card's prerequisites and parts
(`depends_on`, `has_part`) down to the basic cards (`--depth`, 3 levels below the card by default; `--max-children`,
5). A card met a second time is a reference to where it already stands. A whole pillar is cut into groups of related
cards. The tree is a view: it is never stored, and storage keeps its three levels.

A writer gives one text per node. `explain` says what the node is at the reader's level and names each child with
what it adds, so the next step down makes sense. `recap` (nodes with children) is one sentence read after the
children, tying them back to the node. The program checks every text: each node once, each child named, the recap,
the lengths. A reviewer in another run (another model family in API mode) judges each node against the cards; a
revised node goes back to the writer while the review policy's repair rounds last. A node still revised after that
is written with a marker, never dropped. Host mode hands off packets like the other maintenance jobs (`sb job
advance`).

The pages (Markdown and HTML, in `[layout] articles/explain/` or `--out`) have two parts:

- the drill-down, top to bottom (the HTML folds each level); a card that is one end of a bridge says in its line
  which other domain also uses the concept and what that side says (`same_concept_as`, or `similar_to` for a close
  one: the narrow card's essence, and where the two differ when the bridge says so), and a card that another domain
  points at says so (the description stands here); a pillar that holds a concept of another domain only as a pointer
  says which card stands where. The program adds these lines from the cards and the pointer rows; the writer's text
  is not asked for them;
- the review path, bottom to top: the reviewed questions of the cards, prerequisites first, and after each group of
  children a step back up to their parent with its recap, ending at the domain. A card that a bridge or a pointer
  ties to another domain carries the same line at its step ("Across domains: ..."), so the review ties the concept
  to where else it is used.

Nothing is written into the knowledge folders.

## The review page goes back up

The daily review page (`sb today`, `sb daily`) ends with *After these cards, back up to the higher level*: for each
pillar of today's cards, what the pillar answers, the recap of its newest whole-pillar explanation (`sb explain
--pillar`), and how today's cards of that pillar connect. When one of those cards has a bridge or a pointer, a line
"Across domains" says which card of the other domain it is, how that side differs, or that the other domain only points
here; a pillar that holds a concept of another domain only as a pointer says so too.
