## Task: review the guide texts against the map they describe

Another model wrote short texts for the map pages (`candidate`) from the material in `input` (see `input.target`:
one pillar, one map, or the home page, and `input.write`: the items written). Judge each written item:

- a pillar (`target: pillar`): `scope` (the `not` and `not_to` fields), `summary` (the `summary` and `order`
  fields), `levels`;
- a map (`target: map`): `org`;
- the home page (`target: home`): one item per map title in `write` (its row in `candidate.scopes`).

Decide for each item:
- `accept`: everything it says is supported by the input (paraphrase is fine), nothing contradicts it, and it does
  its job: `not` names what a reader would look for here but finds in the siblings it lists, and those siblings
  hold it (by their `why` and the cards' content), and they are the siblings a reader would most likely take this
  pillar for (at most `input.not_to_max`; `links` in `input.siblings` counts the relations to each); a `summary` describes the pillar as a whole and the order its
  sections build on each other in, as the input lists them, and its `order` puts each card after the cards it builds
  on, a comparison of several cards after them, and agrees with what the summary says comes first and last; `levels` put first steps low and advanced details
  high, with no card clearly placed the wrong way; `org` states how the map is divided and in what order to read
  it, with pillar and group names as the input has them; a home line says what the map covers and how it differs
  from a map near it, and covers the largest few of its pillars (`largest_pillars`), not only one of them.
- `revise`: a statement the input does not support (an added fact, name, relation or example; a relation between
  two pillars or mechanisms stated wrongly); `not` sends a reader to a sibling that does not hold that content, or
  names a far sibling and leaves out the one a reader would clearly confuse with this pillar; a text so general it
  would fit any pillar or map; a home line that speaks of only one of the map's largest pillars while the others
  are as large; a level that clearly puts an advanced detail before the basics it builds on (or the reverse) for several
  cards; an `order` whose cards come in another sequence than the summary says, or that puts several cards before
  the cards they build on.

Reason: for `revise`, quote the words at fault and say what the input says instead. For `accept`, one short
sentence. Do not ask for style changes, or for content the input does not have.

Answer: `{"items": [{"id": "<item>", "decision": "accept" | "revise", "reason": "…"}]}` with exactly one item per
written item (`scope`, `summary`, `levels`, `org`, or the map title).
