## Task: independently review a pillar regrouping plan

Review the proposed `regroup` plan in `candidate` against the frozen pillar evidence in `input`.
Check that:
- For `split_pillars`, each proposed pillar answers a distinct, meaningful question, avoids catch-all names
  ("其他"/"Other"/"Misc"), and places every member (including cross-domain pointers) in a coherent pillar.
- For `new_domain`, the carved-out concept cluster genuinely warrants its own domain boundary.
- For `keep`, the argument is grounded in the member cards and `revisit_when` names concrete future evidence.

Return `{"items": [{"id": "regroup", "decision": "accept" | "revise", "reason": "..."}]}`.
