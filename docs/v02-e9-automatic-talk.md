# E9: private Studio AUTOMATIC TALK (DEV)

Current follow-up: [E14 assertion-scope and opt-in cache contract](v02-e14-talk-assertion-cache.md). Statements below document the earlier stage, not E14 runtime defaults.

Design: #1202, extending the E0–E8 closed Studio. This is opt-in. Existing
Studio configurations and Minecraft Body/CHAT retain their prior paths.

```toml
[studio_private]
# Existing world_id, self_id, soul_version, optional relationship/voice config...
automatic_talk = true
talk_max_segments = 3
```

The segment limit is an explicit adjustable DEV bound (1–8), not a desired
conversation length. For optional CPU semantic memory retrieval after
selected TALK, see the [E13 Studio setup](v02-e13-semantic-recall.md#optional-local-cpu-model).
L2 can END after one segment, WAIT without speech, or
CONTINUE only within the remaining bound. A Body episode has a bounded lifetime
(default 120s). No additional cognition owner, model, memory or LLM scheduler.

* Perception retains original words and adapter-proven speaker. Dictionary-free
  lexical surface spans with original character offsets (not Japanese
  morphological or semantic resolution) are available for Topic candidates.
  Ambiguous references and negation remain in the original text; surface terms
  are not proof of an entity, shared experience or semantic equality. OPEN
  floor uses an unresolved open Topic. Better language analysis is independent of
  delivery authority and not a prerequisite for this DEV integration.
* Studio batches actual received inputs within one scheduling turn, with distinct
  source sequences, current-admission checks, expiry and bounded queue. Comments
  are not instructions. Communication/Social Schema produces ordinary Goals;
  Relationship only contributes bounded same-actor prior-contact familiarity at
  a new input, not a forced reply or recurring L1 search. The shared TALK menu
  has at most four Goals plus DEFER and fits the existing finite SELECT budget.
  DEFER retires only fitted opportunities, including individual floor choices.
* Audience is a stable source actor or explicit current participant set, ALL
  in the current Studio, or SELF. Owner Studio floor control can observe an
  open floor with zero viewers (SELF), all admitted viewers, or an explicit
  selected 1–8 viewer handle set; L1 chooses whether and whom to address.
  The Body checks actual membership on every segment. All speech here uses the
  same existing **closed shared Studio route**; Audience is not a private
  transport grant. No external/private messaging, platform integration or
  public stream is enabled. Phone audio remains actor-specific for individual
  speech; group, all and self speech are available on the owner PC stage, not
  implicitly delivered to individual phone routes.
* Selected TALK consumes the original input once at episode admission.
  Execution uses the existing recognition lock, THINK_REPLY profile and
  shared structured factual/HEARD/uncertain utterance contract, extended by
  talk_next. Each segment uses a unique request UUID + parent Run UUID and
  monotonically increasing ordinal. A single Body episode owns output. Actual
  send receipts alone become accepted speech events. A distinct higher-priority
  new Goal, clear Body invalidation, STOP, expired lease, unknown delivery,
  repeated output or inference invalidity prevents further segments; no auto
  replay. L2 receives only same-scope evidence plus positively accepted earlier
  segments. An authenticated explicit group is recorded separately from its
  shared route; no group claim overwrites personal Relationship.
* The Body's SENT receipt remains text delivery acceptance, not actual PCM
  playback, acoustic proof, or audience agreement. The PC speech-event stream
  retains each bounded segment; the E9 private phone view selects the earliest
  retained compatible segment after its cursor, waits for previous playback,
  and keeps the exact session/actor/epoch/speech final-issue verification.
  Audio ON anchors to the actor's latest actual delivery even if unsupported.
  Failed/expired audio is not automatically replayed. Legacy E8 latest-event
  mode is unchanged. Cursor requests are authenticated same-actor reads, not a
  proof of one-use security against a manual authorized cursor rewind. Bridge
  cache/TTL/overload and output loss remain explicit limitations. There is no
  actual server acoustic or playback ACK used to advance L2.
* Accepted individual speech is kept in the existing Continuity and Memory
  store, with exact episode/source/ordinal and bounded same-actor recent context;
  never infer trust from delivery. Older REPLY records remain readable. A long
  accepted multi-segment reply is truncated in Recent rather than erased.
  Model dialogue claims are still current exact viewer-source HEARD/UNVERIFIED;
  no claim learning from an autonomous floor. Private/foreign route facts are
  not copied merely because the addressee matches.

CPU tests use actual Runtime, Studio ASGI and synthetic backend/PCM/browser mocks.
No real Gemma inference, morphology precision, conversation naturalness,
acoustic playback, external stream, WSL, ASR, VLM, schedule, singing or
new public delivery is qualified. Real-system performance remains a separately
authorized trial. Revert the private candidate to the E8 parent to roll back;
new E9 continuity records should not be opened using an older runtime.

## Conversation repair after CPU large-scenario comparison

The following changes are private E9 continuation, not a new Body or planner.

- **Fit evidence, not more candidates:** TALK uses the bounded 96-character
  literal current message excerpt (respecting a late lexical surface span where
  practical). When a page does not fit, reduce candidates rather than cut their
  source to a single character. An isolated last candidate may compact
  duplicate topic/display-name metadata and finally use a 48-character
  bound; a short message still stays intact. If this cannot fit, do not claim
  an admissible input. L2 retains the full original speech and may choose
  WAIT before any segment, including after a tentative L1 choice. No
  language keyword or automatic no-response classification is installed.
- **Natural speech, independent evidence:** TALK speaks the L2-generated
  nonempty segment verbatim, without host-added disclaimers, qualifiers,
  fixed wording or tone-selection codes. The same rule applies to HEARD,
  UNKNOWN and OBSERVED. Purpose, basis, authorized observation refs, typed
  observed facts and existing viewer-memory provenance/confidence remain
  internal. L2 can recall a sufficiently supported self-report normally,
  express uncertainty in its own words, ask if memory is unclear or choose
  WAIT; no mandatory wording. A reported/uncertain fact cannot be promoted
  to a verified observation by the wire or by an utterance. The parser
  validates the structure and scope, not semantic truth of arbitrary prose;
  the audit explicitly retains `model_speech_verified=false`. An OBSERVED
  ref authorizes the underlying typed record, not automatic verification of
  model-written speech. Legacy REPLY retains its existing factual rendering.
  Real-model calibration is still required before an authorized live trial.
- **Read vs claim:** earlier viewer facts remain eligible for retrieval on each
  continuing L2 segment, under the same accepted current source, route, Self
  and actor grant. `dialogue_read_enabled` represents that E9 positive read
  projection; `dialogue_claim_enabled` additionally restricts a new write to
  the first segment. The existing exact source, older-only fact predicate and
  database unique source key remain. Non-individual/open-floor audiences
  do not acquire a viewer identity or receive individual viewer facts.
  Legacy REPLY retains its original contract; minimum budget fallback still
  omits optional memory. All durable write rules, shared disclosure, STOP,
  current Body lease, and one-use segment acceptance remain unchanged.

The CPU regression compares the exact prior E8 and E9 runs with the same
adopted private Soul/seed/input; fixture output is not real language-model
quality. No real Gemma, audio, public streaming or Minecraft integration
is authorized by this repair.
