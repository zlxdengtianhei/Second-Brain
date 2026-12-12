## Task: file each card under one of the given names

You are given a list of `names`, each with a one-line `why`, and a list of `cards` (id, title, essence). The names
are the headings a reader would choose between. For every card, choose the one name a reader would open to find it.
Judge only from the names, their `why` and the card; there is no other context.

Return `{"items": [{"id": "<card id>", "name": "<one of the names, exactly as given>"}]}` with one item per card.
