# Stage E0 — private text broadcast DEV (#1200)

This is a CPU-only adapter and audience-bound Context, not a production AITuber
or a second Self. Stage C remains independent; it does not certify Stage D/E.

- `MockBroadcastWorld` implements the existing WorldBody/ChatWorldBody contract.
  It publishes positively connected `InterfaceReady` (not invented health,
  hunger or inventory), offers **CHAT only**, and maps an observed viewer
  comment to existing Speech/Communication Schema/REPLY/CHAT. L1 may DEFER.
  Each new Session requalifies the Body; reused Session IDs and prior bindings
  are rejected. In-process delivery is not approval or understanding.
- Speaker provenance is the synthetic World namespace plus adapter-supplied
  viewer ID, never a parsed display name. A correlated later comment can
  reference a delivered current-session output, and only accepted, fresh
  Perception creates a SPEECH_RESPONSE_OBSERVED / EXPERIENCE record. Its text
  is an observed utterance, not a verified claim or a positive reaction.
- `SharedContext(self_id, soul_version, experience_refs)` is an explicit
  trusted operator grant for the exact existing Soul version and specific
  (Session ID, Continuity event ID) pairs. Default experience grants are empty.
  No matching by names, inferred consent, or propagation of an authorization
  to related notes. A wrong Self or changed Soul fails before activation.
- Shared L1 uses the same finite CHAT/DEFER choices and the exact authorized
  Soul. It does not inherit private notes, old targets, long goals or history.
  The presented CHAT candidate now carries its own bounded current comment
  excerpt (up to 96 characters, shortened further to fit, with a truncation
  flag), adapter-derived scope/speaker presentation handles, and whether it
  is a correlated response. The handles are only labels, never authority.
  The shared SELECT instruction treats viewer text as dialogue data and
  explicitly permits DEFER. No extra retrieval or deterministic response
  classifier is introduced.
  L2 receives the bound comment and up to two explicitly granted, validated
  historical action outcomes from Memory, not raw records, free-form
  summaries, current identity/position, or old authority. The projection does
  not turn injected KNOWLEDGE into EXPERIENCE. Broadcast dialogue cannot
  directly write Understanding; observed response experiences remain private by
  default. Other private THINK profiles are not exposed in E0.
- The ordinary Save Point, Memory DB, Continuity and lock persist the same
  Self; World-dependent plan conditions are requalified after reconnect.
  Existing Minecraft startup still requires its original Body observation.
  No platform account, streaming service, live backend, physical controls,
  audio or avatar is invoked.

## Shared reply v3: purpose and factual basis (previous trial)

The closed v2 real Gemma run emitted only DIALOGUE (18 generated), including
past-event assertions even with a missing or contradictory basis. The
isolated trial runner also misattributed a previous terminal to the next
comment and stopped. The intent and basis now form independent fields in one
L2 request, not competing alternatives in a single "kind" union.

- Each actual shared observation receives a prompt-local alias bound to the
  exact projection of an explicitly granted, independently observed event.
  Aggregate measured before/after attributes remain typed; no raw record,
  old location, inferred appraisal, private goal, authority or knowledge
  promotion. Distinct records are not merged into a single claim.
- Every reply requires `purpose` (ANSWER, SOCIAL, QUESTION) and `basis`
  (OBSERVED, UNKNOWN, HEARD, GENERAL_KNOWLEDGE, INFERRED, FEELING, NONE)
  before its text. NONE is restricted to social talk/questions without a
  factual claim; ANSWER must choose a basis. OBSERVED requires one or two
  distinct actually presented references. All other bases take an empty
  reference list. Nonshared REPLY, L1 candidate competition and DEFER are
  unchanged. There is no separate planner, semantic classifier or LLM call.
- OBSERVED has a host-rendered factual core, including the outcome, subject
  and measured values of each admitted record. UNKNOWN distinguishes
  unavailable shareable evidence from the event's nonexistence. HEARD is
  the currently received utterance, not independent proof. In these three
  bases a bounded model-authored aside (up to 128 characters) may add a
  personal impression, reaction, or light subjective color. It has its own
  unverified label, cannot overwrite the factual core, and is omitted if the
  complete core and aside would exceed the presentation budget.
- General knowledge, inference and present feelings have separate displayed
  bases. Social talk/questions can be natural prose; the unverified badge is a
  text-interface annotation, not required spoken wording. The Self's Soul informs
  its voice. No free text can imitate the renderer's authoritative experience
  badge. The actual outcome records purpose, basis and reference count,
  never promotes the generated aside into remembered event evidence, and
  cannot change the Self's durable Understanding or prior World authority.
- The prompt directs the model not to invent substantial personal history or
  contradict any presented record. This is not a semantic verifier for
  arbitrary prose: a malicious or mistaken model can still choose a wrong
  purpose/basis or express a contradictory unverified impression. The exact
  canonical record remains intact. Controlled proxies test both natural
  expressions and these explicit limits; the actual Gemma's mode choices
  and response quality require a separately authorized live trial. Do not
  assert no fabricated speech merely because a label is present.
- The flat result wire is intentionally incompatible with the former shared
  DIALOGUE union. Ordinary formal v15 calibration inputs are unchanged;
  requalify the shared wire separately for any future actual E0 trial.

## Shared reply v4: speech-only output and private evidence

The v3 closed Gemma experiment completed all 30 cases and selected OBSERVED
and UNKNOWN for the appropriate history questions. Two structured replies
were rejected: 300-character UNKNOWN impression despite the parser's 128
bound, and ANSWER/NONE. The v3 viewer also saw machine badges, raw action
enums, evidence aliases and measurement formatting. These are useful
operator evidence, not natural dialogue.

- Keep the same one-call independent purpose/basis decision. The new
  five-field shape is `purpose,basis,language,refs,speech` plus null
  understanding_delta. The finite basis-dependent contract defines permitted
  purposes, exact distinct presented ref lists, and speech-length bounds;
  parser and generation schema derive from the same shape table. UNKNOWN/
  HEARD/OBSERVED permit a short optional speech (0..128 characters); others
  require natural speech (1..384). NONE is only SOCIAL/QUESTION. JSON schema
  branches contain the same ordered fields. Nonempty printable text, literal
  protocol echo rejection, complete length and typed payload checks remain
  strict runtime validation. Actual backend grammar/response generation
  needs a separate E0-specific calibration; ordinary v15 wires unchanged.
- Only spoken words are delivered to the viewer. Selected observations still
  determine a host-rendered **natural-language** factual core. Cross-World
  skill verbs and measured attributes are localized, with generic phrasing
  for an unknown future skill; a raw registry identifier/enum/reason/alias
  is never inserted into the speech. Each selected outcome and its admitted
  measurement sentences remain aligned; if length is insufficient, omit
  whole additional measurements or the separate impression, never truncate
  an outcome. The full subject and measurement source remain in the private
  audit; the model can express the known item's ordinary display name
  naturally, without a hardcoded game-specific list. The prose can use
  ordinary uncertainty (e.g. "細かなところは曖昧です") before its optional
  subjective aside, not a machine badge.
- UNKNOWN uses a natural statement of what can be confirmed from shareable
  records, not whether the past exists. HEARD is a natural acknowledgement,
  not firsthand experience. SOCIAL, present feeling, inference and general
  knowledge preserve the model's speech; the prompt asks it to express
  uncertainties naturally. No forced template, additional LLM, or world
  logic added. Legacy badges and literal protocol codes/aliases/known handles
  or structured-field echoes in free speech are rejected, not silently
  removed or treated as facts.
- The parsed reply retains immutable selected observed facts, exact refs,
  purpose, basis, host factual core, model speech explicitly unverified,
  whether the optional speech fits, and the proposed natural utterance.
  The existing sensitive cognition trace and operator-side latest L2
  Console inspection expose this typed audit separately. A proposed utterance
  is not a delivery receipt. The existing Continuity terminal retains only
  the purpose, basis, and ref count; the model's prose/audit view are not
  promoted into durable EXPERIENCE or Understanding. Explicit grant, prior
  World authority retirement and actual correlated response experience
  continue as before.
- The actual reply field is **not** a semantic truth oracle. Even with
  correct typed facts, a deliberately contradictory free subjective line
  can still say something false; the factual core cannot be overwritten
  and the private audit distinguishes it, but actual model choices and
  speech quality must be measured separately. The user permits modest
  human-like color, not contradictions of memories or invention of large
  experiences. CPU proxy success or a clean speech projection is not proof
  of general truthfulness or public-ready safety.

## Correlated closed trial driver

`tests/e0_trial_driver.py` supplies external instrumentation for both CPU
and a future isolated native trial. Submit one comment with its own current
session and observed sequence. Wait for the same target and selected run's
Continuity transition plus matching Body receipt. A real DEFER must come
from the observed decision, not the absence of a reply. Missing L1,
selection without a run, failed delivery, timeout, cancellation or
unsettled run are distinct results. Historical terminals, duplicated
offers, another comment with identical text, old session/run IDs, and
mismatched receipts cannot be counted as the current success. Detaching
restores the original methods. Reports use every submitted comment as
denominator; absence, cancellation and partial trials remain visible.
The native harness must use this driver rather than counting list-length
changes or reading the last historical event.

## CPU DEV entry point

From the repository root on Python 3.12:

```sh
python -m pytest tests/test_v02_e0_broadcast.py tests/test_v02_shared_reply_grounding.py tests/test_v02_e0_trial_driver.py -o addopts=""
```

The round trip starts the actual shared runtime with a synthetic scoped
Minecraft Body, observes a typed consumption result, starts the text Body
from the same saved Self, and returns to a fresh Minecraft Body. The model
is a deterministic proxy (not Gemma). Matched controls differ only in
explicit authorization of the past experience. Tests exercise refusal,
no-response, positive correlation, other-world identity, stale session,
and shared-context exclusions, but not language quality, audience
relationships, public-safe output moderation, reactive social learning, real
latency, or actual Minecraft/streaming interoperability. The operator would
have to authorize the Soul and exact experiences before a real shared
deployment; E0 does not implement a public-facing approval UI.
