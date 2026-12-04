## Task: re-judge all disputed cards of this source against the existing cards in one batch

You previously accepted the cards listed in `items` and judged each `extends` an existing card in `with`. The merge check could not compose those additions (`dispute` says why: nothing to carry, or what would be carried answers another question). Re-judge every card in `items` together against `candidate_cards`, using the same scale:

<!-- overlap.definition -->

Answer with one JSON object `{"items": [{"slug": ..., "overlap": ..., "with": [...], "reason": "...", "home": null | "<domain>", "home_reason": null | "..."}]}` containing one entry for every card in `items`: `with` names existing cards by id (`candidate_cards` shows them). `extends` again sends the card back to the merge check; `distinct` writes it as a card of its own; `same` does not write it (cross-domain `same` writes a pointer). For a cross-domain match, optionally set `home` to the more relevant canonical domain.
