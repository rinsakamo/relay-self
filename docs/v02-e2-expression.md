# E2: optional shared-dialogue expression

A closed Body can declare a bounded tuple `chat_expressions` (finite
presentation choices: neutral, happy, angry, sad, relaxed, surprised).
No choices means the old reply wire and dispatcher remain unchanged.
For AITuberKit v2.85.0, explicitly configure `"chat_expressions":
["neutral","happy","angry","sad","relaxed","surprised"]` on the private
AITuber Body descriptor only if its renderer supports them. No standalone
gesture or motion ability is claimed.

The existing one-shot shared L2 reply then includes a separate nullable
`expression` field, constrained both by JSON schema and strict parser
to the actual offered choices. Null does not choose any expression.
Shared facts/subjective wording, scope and grants are unchanged.
Expression is not a fact about the Self or audience. It is not added
to the spoken text, and no extra LLM request or fixed emotion policy is
introduced. The Action rechecks the Body's choice list before dispatch.

The adapter maps a deliberate choice onto v2 `chat.delta.payload.emotion`.
A current-session/request matching assistant message-rendered callback
with the exact text and emotion is reported separately as
`expression_reported` (true means at least one correlated callback,
not animation, felt emotion or actual sound). Missing or mismatched
report is false; unsupported or malformed choice is rejected before
output. Null or no advertised capability keeps legacy delivery unchanged.
Acoustic success remains unconfirmed; old request/session events do not
attest current expression. The existing owner-only structured audit
indicates proposed expression separately from actual utterance.

CPU verification uses the pinned v2 ASGI simulator, not an installed
renderer or real audio system. It exercises all six options and null,
invalid/unoffered choices, metadata separation, legacy fixtures and
same/different/omitted callback emotion under stale correlation.
Real model grammar, avatar motion, playback and natural expression
quality require separately authorized private real trials.
