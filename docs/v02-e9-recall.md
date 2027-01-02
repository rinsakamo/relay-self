# E9 — bounded, audience-authorized L2 recall

## Scope

One Self retains Memory, Understanding and Will when Worlds/Bodies change. This candidate connects those stores to closed Studio AUTOMATIC TALK without introducing another memory store, a new cognitive lane, vector search, or game-specific word lists. Existing single-segment REPLY and L1 keep their prior contracts. It is not a merged Minecraft/AITuber release. The world/body currently bound to the Self remains the only source of current physical state.

## Flow

1. Perception supplies original viewer speech/identity; Topic and Audience bind the existing TALK choice. L1 selects an intention without searching world memories.
2. L2 receives Soul, Current, Topic, Audience and bounded dialogue context. If an appropriate category has an owner grant, it may request a typed `RECALL` rather than speak. This is optional, at most once per TALK episode. The six exact query fields are `kind`, `topic`, `subject`, `skill`, `world`, `outcome` (unused selectors are `null`). `EXPERIENCE` and `KNOWLEDGE` require a positive selector; `UNDERSTANDING` and `WILL` allow a category-only request. Skill/outcome selectors are experience-only. All selectors present must match; a miss does not widen or fall back to unrelated records. The legacy event grant alone does not permit a world/level selector.
3. The same Memory API projects authorized evidence, with up to 32 granted records per category searched before limiting the result to two. Recent matching observations precede older ones, with a stable tie break. Experience projection is an observed result, while external knowledge retains its unverified provenance, Understanding retains its epistemic state, and Will is an active purpose, not proof of attainment. State grants bind the exact authorized contents. No raw internal IDs, private coordinates or unrelated viewer history are exposed.
4. A second L2 input for the same pinned talk episode includes the result; this is not another L1 decision or a spoken segment. Core input takes priority, then the matched memory before optional same-viewer history. The prompt distinguishes `NOT_REQUESTED`, `MATCHED`, `NO_MATCH`, and `OMITTED`; budget omission is not evidence that no memory exists. A second recall request is invalid. Only L2's viewer-facing utterance is eligible for Body output; existing scope, stop, interruption and acknowledgement fences remain in force.
5. Conversation receipts remain separate from empirical experience. Free-form semantic accuracy is a model property, not mechanically certified by inspecting a correct record reference; uncertainty may be expressed naturally or with a question. There are no mandatory fixed uncertainty phrases.

## Owner grants

Closed Studio configuration retains `experience_refs` (existing ordered event-reference pairs) and adds opt-in fields; defaults authorize nothing new. `automatic_talk = true` is required for the added fields.

- `experience_context = true` additionally permits the observed event's remembered/observed time and observed level, where source evidence exists. Old event grants do **not** grant that metadata retroactively. A level is not a global World instance ID or proof of present Body state.
- `knowledge_refs`: explicit external-knowledge record IDs (`external:` plus a 64-digit lowercase hex digest), not arbitrary viewer text.
- `understanding_refs`: pairs of Understanding entry ID and `grant_digest({"id":..., "text":..., "lenses":..., "epistemic_status":...})`.
- `will_refs`: pairs of active long-goal plan ID (`lg:...`) and `grant_digest({"plan_id":..., "purpose":...})`. No plan internals, conditions or purported execution outcome are exposed. Only currently active non-completed goals match.

`grant_digest` uses SHA-256 of UTF-8 canonical JSON (`ensure_ascii=False`, sorted keys, `separators=(",", ":")`, `allow_nan=False`). This grants a particular projection, not future changes under the same ID. Owner-configured references are separate from a viewer's request, Relationship, model-generated claims, and the currently addressed Audience. Invalid or mismatched grants fail closed. No grants are created by this feature.

## Deliberate limits

- Selection is typed and exact, not a claim of learned semantic/entity resolution. The LLM still has to formulate a valid query; aliases and new language/models need evaluation.
- This is bounded recall over explicit grants (not unrestricted history browsing). Raw combat events without an existing source-valid public projection remain unavailable. Only strictly witnessed death/recovery lifecycle events can be projected; no event is fabricated. Exact coordinates are not exposed.
- A matched grant can be omitted by a small context budget. The existing adapter calibration/profile must be refreshed for the changed TALK grammar before real inference.
- No actual Gemma, physical Body, public stream, GPU, or timing measurement is performed in CPU mock tests. Future common-Core integration must retest Minecraft against the then-current main.
