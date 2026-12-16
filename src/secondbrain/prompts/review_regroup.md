## Task: independently review a regrouping plan for one map page

Review the proposed `regroup` plan in `candidate` against the frozen page evidence in `input`.
Check that:
- The decision is the cheapest that brings the page within its lines (`input.page.over_line`, `input.page.lines`):
  `section` before `split_pillars` or `new_domain`. `split_pillars` is open when `input.page.split_allowed` is true
  (a sectioned pillar of more than `lines.pillar_split_from` cards: a split by content, although sections could
  hold the page) or `input.page.sections_can_fit` is false; `new_domain` only when `input.page.sections_can_fit` is
  false. Do not revise a `split_pillars` plan for being open while sections could hold the page when
  `split_allowed` is true; judge its cut.
- For `section`, each heading names a distinct, recognisable group of the cards (or pillars) under it, avoids
  catch-all names ("其他"/"Other"/"Misc"), and the order reads well for a learner. A section only changes how the
  page reads (no card file moves) and the next regroup can move a card again, so judge the headings, not every card:
  a few cards that would sit a little better under another heading, or a few left unsectioned (they are listed
  last), are not a reason to revise; name them in `reason` and accept. Revise a `section` plan only when a heading
  does not describe most of its cards, two headings cannot be told apart, or the page stays past its lines.
- For `split_pillars`, each new pillar answers a distinct, meaningful question and places every member (including
  cross-domain pointers) coherently. A split only has to leave each new pillar within `input.page.lines.grouped_capacity`
  items: a section of a new pillar still past `group_items` is sectioned in a later round of its own (the cheaper
  step), so do not send a split back for that; judge whether the cut between the new pillars is right.
  Each new pillar's `apart` must say how its content differs from its sibling pillars (what question it answers, by
  what method, at which level), not "it was too large, so it was split". When it cannot, or when the new pillars are
  parts of one thing (one long proof, the steps of one process), answer `revise` with a reason that says
  "one piece" (in a Chinese vault "内容一体"): the program then keeps the cards in one pillar and sections it.
- For `new_domain`, the carved-out cards genuinely form a subject that can be learned on its own.
- When `input.owner_hints` has hints, they are the owner's own view of how this content divides; the program has
  checked that the cut does not break them. Judge the rest of the cut as above; do not revise a plan for following a
  hint, and where a hint and the relations pull apart, the hint stands.
- For `keep`, the argument is grounded in the member cards and `revisit_when` names concrete future evidence.
- On the home page (`input.page.kind` is `home`), each group names a kind of subject a reader recognises, its domains
  belong to it, and two groups can be told apart.

Return `{"items": [{"id": "regroup", "decision": "accept" | "revise", "reason": "..."}]}`.
