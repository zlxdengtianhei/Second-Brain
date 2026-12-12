## Task: independently review a regrouping plan for one map page

Review the proposed `regroup` plan in `candidate` against the frozen page evidence in `input`.
Check that:
- The decision is the cheapest that brings the page within its lines (`input.page.over_line`, `input.page.lines`):
  `section` before `split_pillars` or `new_domain`, which are only for a page sections cannot hold
  (`input.page.sections_can_fit` false).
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
- For `new_domain`, the carved-out cards genuinely form a subject that can be learned on its own.
- For `keep`, the argument is grounded in the member cards and `revisit_when` names concrete future evidence.

Return `{"items": [{"id": "regroup", "decision": "accept" | "revise", "reason": "..."}]}`.
