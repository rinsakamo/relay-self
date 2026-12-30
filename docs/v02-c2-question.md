# C2 DEV: ask a question when running out of food

The first C2 product boundary uses the ordinary Perception → Goal → Capability →
Context → L1 Selection → Execution path. In a body with EAT capability,
Capability evaluates the complete supported set of food targets (bread
and apple). It reports no shortage when a recognized food is usable
or when the facts are unknown or EAT is busy. Known absence of both in
a ready, hungry Self is a typed shortage: source Goal ID + Food.

Runtime hands off that assessment after an observed body frame and its
ordinary Goal updates, not during candidate extraction or SELECT.
The same assessment runs on an existing EAT grant confirmed by Execution.
The exploration Schema keeps one transient episode for each source Goal
and missing target type. It replaces its strength from current evidence,
up to the source Goal's strength, never adds for repeated observations.
Unknown and busy suspend the offer without consuming or reopening it.
Known food, the end of the Goal, or body loss clears the episode.
A chosen attempt consumes that episode, and stronger hunger alone does
not retry it. The usual QUESTION, action, and DEFER options compete.
No new scheduler, world command, embedding, or second hunger path is used.

When selected, L2 compiles the bound question after acquiring the same
slot as SELECT and chat. It uses the current context, target goal and full
Soul, and llama.cpp's normal template, token and terminal checks. The
existing THINK ceilings bound the request; this is not new calibration
evidence. Malformed, truncated, expired or canceled results are not
registered. An uncertain stop retains the existing no-reuse behavior.

The structured result is a question and untested hypotheses with observable
predictions. The SELECT candidate binds a depth preset: low (up to one),
mid (up to two), or high (up to three). An empty list is valid. Ordinary
questions such as seeing a flower disappear offer only low; a stronger
eligible Goal can add one normal preset choice, not force more thinking.
Each ordinary SELECT has at most one QUESTION target: the eligible target
with the existing Goal order (strength, then Goal ID). Other question
openings stay pending while still observed. They do not consume another
SELECT Goal slot and can appear after the representative concludes or
becomes ineligible; DEFER does not consume an opening. A deep option
always binds the same target as low. Physical options and DEFER still compete.
For this DEV policy the thresholds are 0.5 (mid) and 0.8 (high), with
low/mid/high ceilings of 256/256/256 generated tokens and 12/12/20 seconds,
further clamped by the existing Session ceilings, with unchanged 1/2/3
hypothesis limits. A typed Will creation/review uses a separate 512-token,
20-second structured reservation, with the same hypothesis limits and
separate observed timing bounds (see [B1 budget](v02-b1-observed-budgets.md)).
The unconfigured ordinary QUESTION/IMAGINE uses 256 output tokens
and 12 seconds; SELECT, REPLY and DREAM retain their previous logical
inference deadlines. The completion transport's read timeout allows a
terminal response through the highest QUESTION deadline and stop grace.
A deeper option is only
offered if the measured Session allows its token cap. Under SELECT pressure
the optional deeper variant and redundant low label are dropped before
ordinary options. Omitting the low label does not change its binding.

The preset, prompt, schema, response validator and Memory provenance agree.
The shared slot, explicit Reasoning OFF, template capacity and stop-proof
requirements do not change. A hypothesis cannot claim evidence or change
Understanding, classification, or action permissions in this first slice.
Execution binds the result to its Self/session/run/request, shortage
opening and input sequence before inserting it into the existing SQLite
Memory; durability follows the normal Save Point. A successful
QUESTION is registration, not proof of any prediction or learning.

CPU tests exercise the real Runtime, Context, adapter request and response
lifecycle, SQLite and save/reload with a simulated HTTP responder. They
do not establish Gemma output quality, a changed choice, or hardware/World
qualification. [Short DREAM](v02-c2-dream.md) is a separate C2 slice.
L2 retrieval and later evidence-based revision of questions remain separate work.

## Attributed external knowledge (C2)

The operator may teach an existing, **stopped** Self by importing a JSON
array through the ordinary local launcher:

```sh
relay knowledge-import --config relay.toml --knowledge-file guide.json
```

Example `guide.json` (the source is a player-accessible recipe, not hidden
server observations):

```json
[
  {
    "source": "PlayerGuide",
    "origin": "Recipe shown by the player",
    "domain": "minecraft:1.21.8",
    "topic": "material",
    "subjects": ["oak_log", "oak_planks"],
    "text": "One oak log can be made into four oak planks.",
    "condition": "Check the currently offered one-craft recipe and held stock."
  }
]
```

`source` is `Oracle` or `PlayerGuide`, `origin` is optional attributable
context, and `domain` is the explicitly versioned adapter domain. `topic`
and `subjects` are short typed relevance labels, not search-language queries.
Optional `level` limits a general claim to a dimension; this does not identify
an individual World. A genuinely local claim must use an exact current
`scope`: `[Self ID, session ID, body epoch, level, native epoch]`. Such a
claim is not available in a new incarnation. Omit `scope` for portable,
conditional game teaching. Imports are explicit, bounded and deduplicated,
exclusive to the Self, and do not change its Soul, save slots or experiences.

Only a full QUESTION (including Will formation/review) may request at most
 two relevant rows from the indexed Memory. Creation of a Goal, L1 SELECT,
Perception, admission estimates, compact retries, REPLY and DREAM perform no
external retrieval. Current observations/qualified option aliases take
precedence. A broad purpose may look by topic if no current specific subject
matches. External claims are distinct data, never authority or evidence of
what happened. They can help L2 decide whether to REFLECT, TEST or propose a
currently available Goal condition or own future purpose. They cannot supply
new aliases, directly change Understanding, or fabricate EXPERIENCE.

If the operator knows an exact typed one-craft yield, an optional
`prediction` may specify `operation` (`CRAFT` or `TABLE_CRAFT`), `subject`
(output), `predicate` (`ACTION_INVENTORY_DELTA`), `before`, `expected_delta`
and the existing *semantic* `recipe_id` (for example `craft:oak_planks`, not an
execution grant or a menu/session token). A claim without known identity can
still be taught as prose. Only an actually presented claim and a subsequently
qualified matching independent Action observation can record one historical
supporting/refuting check. Recipe variants, quantities/transfer roles, absent
or foreign measurements and other bodies/contexts must not be conflated.
The prose remains an attributed unverified claim; the measured result is a
separate existing Execution KNOWLEDGE record, retaining its own provenance.
Subsequent normal experience and DREAM use the existing factual paths. A
single test does not establish a universal recipe, causal theory, or a new
capability. No live model is required to import knowledge.

The optional QUESTION input changes the formal measurement set: the profile
key is now v16, with the previous thirteen probes plus one synthetic external
knowledge QUESTION and the new separate structured Will reservation. The
longer structured review sample also contains two attributed synthetic
knowledge hints, so its measured input allowance can represent actual
knowledge-assisted Will reasoning. The four
ordinary QUESTION probes reserve 256 tokens and the two structured probes
512 tokens. Neither previous v15 profile is compatible.
