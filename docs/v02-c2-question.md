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
hypothesis limits. The unconfigured QUESTION/IMAGINE uses 256 output tokens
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
