## Task: regroup one oversize pillar of a knowledge vault

You are given a single batch packet containing every member of one pillar (both home cards and cross-domain
pointer members, each marked with `via: "home"` or `via: "pointer"`), their titles, essences, internal relations,
and Louvain hint groups (`louvain_hints`).

Decide one of three outcomes:
1. `split_pillars`: split the pillar into 2 or more sibling pillars in the same domain.
   - Every proposed pillar needs a concise `name` (2–48 chars; NEVER use catch-all names like "其他", "其它", "杂项",
     "Other", "Misc") and a `why` stating what question it answers.
   - Assign **every** member id in `members` (both `home` cards and `pointer` members) to **exactly one** pillar.
   - Treat `louvain_hints` only as structural hints; decide semantic grouping yourself.
2. `new_domain`: carve out a cohesive subset (or all) of the pillar into a new domain (`slug`, `moc`, `question`,
   `pillars`).
3. `keep`: keep the pillar whole when splitting would harm coherence. Provide both `argument` and `revisit_when`
   (the concrete new evidence that should trigger a future regroup).

Return strict JSON matching the provided schema.
