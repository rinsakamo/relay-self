# v0.2 E14 — TALK assertion authority and explicit llama.cpp cache policy

> Historical E14 contract. E15 replaces only its TALK output/projection and claim coupling; the explicit cache policy below remains applicable. See [E15](v02-e15-direct-talk.md).

Parent E13 Studio a8cef29064645079a12b0460aacb2f15b8cf17b1 remains the comparison
input. In E13 real R2 with the pinned v1.3.0+SWA fix, both cache arms supplied no
experience candidates for the unknown ocean and the ungranted potato, yet
the L2-generated speech recalled both as firsthand experiences. HEARD and
INFERRED with empty refs were structurally valid. This was an assertion/output
defect, not a retrieval grant leak or an observed cache corruption.

## Scope before speech

Use the same selected Topic/Audience, existing one-per-episode related Memory
snapshot, and single L2 inference per segment. The compact TALK voice
contract adds **one** required `say.scope` field, before the basis and
speech. The generated schema retains the existing basis/ref constraints
and allows scope as an independent declaration. The parser checks agreement
between scope and basis after generation. Forcing this agreement in the
grammar would let the grammar choose the declaration and hide a model's
inconsistent proposal.

| Assertion scope | Basis | Authority |
|---|---|---|
| SELF_PAST | OBSERVED | one or more distinct exact presented SharedObservation refs |
| REPORTED | HEARD | an actual speaker's utterance, not a firsthand event; no experience refs |
| GENERAL | GENERAL_KNOWLEDGE | knowledge/teaching, not lived history |
| POSSIBLE | INFERRED | explicitly conjectural, conditional, imagined; not an asserted event |
| SELF_NOW | FEELING | current preference/impression |
| UNASSERTED | UNKNOWN | no sufficient evidence; does NOT imply an event never occurred |
| UNASSERTED | NONE | social speech/question without factual assertion |

The Context/compiler retains the authorized typed records, world/time
provenance, uncertainty and privacy. OBSERVED is absent from the generated grammar
if there are no presented historical observations, including missing,
omitted, unavailable or grant-filtered evidence. An honest but unsupported
SELF_PAST declaration is rejected before speech. The selected alias must bind
an exact available reference; a similarity candidate is not automatically
the event asked about. Every asserted firsthand event (subject, time,
measurement, outcome) must match one of the chosen refs. The L2 instruction
makes this explicit before speech generation. Conjecture or current feeling
can remain natural, including harmless hedged subjective color and clearly
imaginary/joking speech; neither is evidence of another actual event.

Malformed or mismatched declared scopes fail the ordinary parser; the
existing TALK rejection ends that segment without a replacement sentence,
retry, new inference, or record of a delivered output. Explicit WAIT remains
valid. Legacy non-TALK REPLY wire and rendering are unchanged. No list of
world events or phrases classifies natural speech.

**Boundary:** the scope/ref check validates the declared claim authority,
not the semantic entailment of arbitrary generated prose. A model may still
mislabel an assertion as REPORTED/POSSIBLE, or supply a valid reference
while saying something contradictory. The existing audit continues to set
`model_speech_verified=false` and now records assertion_scope internally;
there is no proof from a valid envelope alone. Further actual target-model
measurement determines whether this improvement works; more restrictive
factual rendering or a separate semantic checker would be follow-up
tradeoffs, not silently introduced here.

SPEECH_SENT continues to record that these words were delivered. Existing
Experience indexing and disclosure accept witnessed RUN_ENDED or the exact
lifecycle projections, not the content of an old speech. The same prior
utterance may aid dialogue continuity, not certify its claims or become
evidence of another world event. This invariant is tested with an explicit
grant for a stored speech event. No Memory schema change.

## Cache opt-in

E13 real R2: v1.3.0+SWA fix 1 slot, same Gemma4 12B f16 KV, 8192 context.
14 identical calibration payloads were valid in each arm; ON reused cache
on all 33 trial generations. L1 p50/p95 1.040/1.084s -> .689/1.009s and L2
4.182/5.181s -> 4.009/4.468s were same-case measures, not identical dialogue
payloads. R2 did not establish output byte equality, multi-slot stability,
or improvements in semantic grounding.

The test-approved native binary marker is `b13865-f1abd29-swa0`. In a new
isolated deployment whose binary and geometry have been verified by the
operator, explicitly set the backend configuration:

```toml
[llama_cpp]
# preserve the existing private IPv4 loopback endpoint, model and profiles
# Older Studio configurations can use expected_build instead.
engine_build = "b13865-f1abd29-swa0"
cache_prompt = true
```

The backend validates the exact returned build marker, single slot, 8192 ctx
and idle slot. It shares one setting across SELECT and all THINK families
(REPLY, QUESTION, IMAGINE, DREAM), including their prepared payloads.
A mismatched or unspecified build cannot opt into cache ON. Legacy b11066
remains the default and supports OFF only. The verified build may be used
with OFF for contrast. This is not binary discovery/installation or a claim
that all upstream v1.3.0 builds are safe. Standalone diagnostic payload
builders and prior DEV tooling stay OFF by default. Effective build and flag
are included in the new backend profile identity, preventing reuse of an OFF
measurement for an ON session or vice versa; the unchanged legacy-OFF v17
profile identity remains compatible. Operator settings_sha256 still pins the
other native runtime settings. New ON deployment needs new formal calibration.

This change makes an option available; it does not modify any live TOML,
physical engine, production repository, WebBody, real Memory, or run a GPU.
