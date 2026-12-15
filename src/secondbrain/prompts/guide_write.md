## Task: write the short texts that guide a reader (and an agent) through the map pages

The packet's `target` says which texts: one pillar of a map (`pillar`), one map (`map`), or the home page (`home`).
Write only the fields `write` asks for, in the packet's `language`, within `limits` (characters, min and max).
Readers use these texts to choose where to go next: a person in Obsidian, and an agent reading the Markdown that
looks for one card. Each text must help them choose, so it says what is here and what is not, in the words of
the content.

Use only what the packet gives: names, `why` texts, `questions`, section names and `why`s, the cards' `title` and
`essence`, the `relations`, and the `split` reasons. Do not add facts, names, numbers or examples that are not
there. Write plain sentences: no headings, no lists, no `[[links]]` (the program adds the links), no card ids,
no praise ("important", "core", "comprehensive").

### `target: pillar`

The packet gives the pillar (`pillar`: its `name`, its `why` and its `sections` with their cards: the headings of
its page, in page order; for a pillar filed by topics they are its topics, with an empty `why`), its `cards`
(id, title, essence), the order `relations` between them (`[card, type, card]`), the other pillars of the same
map (`siblings`, with the `not` and `not_to` already written for them, when there are any, and `links`: the
relations between their cards and this pillar's; the siblings with most links come first) and, when the pillar came
from a split, why its sections stand together and how it differs from its siblings (`split`).

- `scope` → `not` and `not_to`: what a reader might look for here but finds in a sibling pillar. The pillar's
  `why` already says what it covers and stays as it is; `not` names what it leaves out, as a short phrase the
  page puts after "unlike" / "别于" (for example "tool interfaces" / "工具调用"; within `limits.not`: every line of
  the map page carries it, and an agent reads them all), and `not_to` lists the sibling pillars that hold it, by
  their exact names (only names from `siblings`, never this pillar), at most `not_to_max` of them: the one or two
  a reader would most likely take this pillar for, usually those with the most `links` (the page shows them by
  their number). A sibling in `must_name` comes from the same split and names this pillar already: name it back.
  When the map has no siblings, `not_to` is `[]` and `not` says what the map leaves to other domains.
- `summary`: two or three sentences a reader reads before the table of contents: what the pillar is about as a
  whole, and in what order its sections build on each other (first … then … finally …). Follow the order of the
  sections as the packet lists them.
- `levels`: one row per card in `level_ids` (the cards under the page's headings), `{"id": "<card id>",
  "level": 1-5}`: how far into the subject the card stands, judged from its title and essence and its relations. 1 = a first step (a definition, an overview
  card the rest builds on), 3 = an ordinary card of the subject, 5 = an advanced or specialised detail (an edge
  case, an optimisation, a comparison of variants). The level only orders cards no relation orders, so most cards
  are 2-4; use 1 and 5 for the clear cases.

Answer: `{"not": "…", "not_to": ["…"], "summary": "…", "levels": [{"id": "…", "level": 2}]}` with only the fields
of the items in `write` (`scope` is `not` with `not_to`).

### `target: map`

The packet gives the map's `pillars` (name, `why`, `group`, number of `cards`, and their `not`/`not_to` when
written), its `groups` (name, `why`), the questions of its domains and the latest `splits`.

- `org`: one paragraph on how this map is organised: by what its pillars (or groups) are divided, which to read
  first and which build on which, what the pillars made by a split are each about, and where to look first when
  unsure between two of them. Name pillars and groups by their exact names. Do not list every pillar; say the
  principle and the order.

Answer: `{"org": "…"}`.

### `target: home`

The packet gives every map (`maps`: its title, its domains' questions, its largest pillars with their numbers of
cards (`largest_pillars`, largest first), how many pillars it has, its number of cards, and its current line when it
has one). Write a line for each map in `write`.

- `scopes`: one line per map: what the map covers, in a few concrete words taken from its questions and its largest
  pillars, and how it differs from the map a reader would most likely confuse it with ("…, unlike <map>" /
  "…，区别于……"). The line covers the largest few pillars of the map, not only one of them: a reader whose question
  falls in any large part of the map must see it is here, and a line that names one part makes a nearby map look
  closer to the question. A line that fits any map does not help.

Answer: `{"scopes": [{"map": "<map title>", "scope": "…"}]}`, exactly one row per map in `write`.
