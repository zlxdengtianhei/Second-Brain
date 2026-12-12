## Task: independently review a regrouping plan for one map page

Review the proposed `regroup` plan in `candidate` against the frozen page evidence in `input`.
Check that:
- The decision is the cheapest that brings the page within its lines (`input.page.over_line`, `input.page.lines`):
  `section` before `split_pillars` or `new_domain`, which are only for a page sections cannot hold
  (`input.page.sections_can_fit` false).
- For `section`, each heading names a distinct, recognisable group of the cards (or pillars) under it, avoids
  catch-all names ("其他"/"Other"/"Misc"), and the order reads well for a learner.
- For `split_pillars`, each new pillar answers a distinct, meaningful question and places every member (including
  cross-domain pointers) coherently.
- For `new_domain`, the carved-out cards genuinely form a subject that can be learned on its own.
- For `keep`, the argument is grounded in the member cards and `revisit_when` names concrete future evidence.

Return `{"items": [{"id": "regroup", "decision": "accept" | "revise", "reason": "..."}]}`.
