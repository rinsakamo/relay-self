# E15 — Direct TALK, readable context, independent dialogue claims

The first E14 native trial returned 5 of 16 public responses and declined 11.
The retained declarations showed nine ordinary-speech scope/basis disagreements
and two SELF_PAST proposals with no experience reference. The rejected prose
was not retained, so no claim is made about its semantic correctness.
Retire the redundant declarations instead of adding a classifier or retry.

## One TALK proposal, two authority lanes

- L1's already selected Topic/Audience/route are fixed; L2 does not select them
  again. One existing TALK L2 proposal per segment may END, CONTINUE or WAIT.
- END/CONTINUE emits `say={kind,refs,speech}` (plus an expression if offered).
  `kind=PAST_SELF` asserts one's historical experience and requires one or more
  exact distinct presented SharedObservation aliases. `kind=OPEN` has no
  historical observation attribution and requires an empty ref list. It covers
  ordinary dialogue, current feelings/identity, teaching, quoted reports,
  uncertainty and imagination. It must not assert unsupported personal history.
- The schema and parser use the same finite reference choices. Only actual
  SharedObservation entries, not knowledge/search similarity, are eligible.
  Missing/withheld evidence, old Self speech, stale origins and unknown aliases
  do not grant experience authority. Speech must be a nonempty natural segment
  up to 96 characters. WAIT remains explicit. No host-synthesized replacement
  sentence, extra LLM judge, retry or retrieval is introduced.
- The exact selected references and INTERNAL audit kind remain recorded.
  `model_speech_verified=false` applies: a generated `OPEN` utterance can still
  misuse first-person history, and an admissible PAST_SELF ref can still be
  semantically unrelated to the words. The structural contract does not prove
  arbitrary Japanese/English prose. This is an intentional limitation to measure
  with the actual target model, not a new phrase classifier.
- Legacy non-TALK REPLY fields, validation and rendering remain unchanged.

## Present the existing context, not a second model of it

The llama.cpp adapter retains the common fixed rules/Soul prefix across shared
L1/L2. Dynamic prompt values, types and authorization are unchanged; TALK L2
renders selected talk and speaker/audience relationship before current interface,
viewer facts with exact quotations/correction, recent dialogue, recall evidence,
historical observations with subject/action/outcome/measurements, sourced
knowledge/understanding/Will, then current actual utterance. No memory grants,
new provenance or body measurements are inferred. The current interface is not
the previous world's Body. Unknown/omitted/unavailable evidence does not prove
that an event never happened. A source's authority remains in context, not in a
second redundant model classification. The E14 verified native build opt-in,
single-slot geometry and cache policy are unchanged. Actual cache reuse and
speed of the new prompt are not measured by CPU tests.

## Validate speech and viewer facts independently

On a valid current first-segment TALK envelope the optional dialogue claim is
still checked against its exact current accepted utterance, authenticated viewer
and authorized dialogue scope. Valid claim processing need not depend on speech
delivery: if speech is malformed the runtime may record the grounded candidate
and end NO_TALK_REPLY, never send or continue it. Conversely an invalid claim
does not poison valid speech. Existing quote/attribute/revision validation,
origin binding, visibility and no-claim on WAIT or later segments remain.
A model-suggested interpretation is still HEARD/unverified, not identity proof,
Self memory of a world event or authority to disclose private information.

## Verification

`tests/test_v02_e15_grounded_talk.py` and updated previous TALK tests cover
schema/parser agreement, exact refs, natural speech, current vs historical
scope, correction and same-name viewer isolation, independent claim acceptance
and rejection, WAIT/CONTINUE, protocol/ID leakage and prompt value preservation.
A separate CPU panel compares the 16 saved E14 declarations only and exercises
the existing Runtime with real CPU Bekko and deterministic LLM fixture proposals.
It is not a Gemma inference experiment. Use a later explicitly authorized
native test to evaluate answer coverage, actual semantic errors, privacy,
continuity, latency and cache reuse.
