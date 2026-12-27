# RelaySelf v0.2 B4: CPU chat correlation slice

This implements the speech/run binding behavior already adopted in #1151
(IMP02/03/49, SIM38), #1154 and #1156 (CT08), under the B4 plan in #1168.
It does not add a conversation queue, agent, special command channel, or
persistent dialogue store. Both Chat endpoints in these tests are simulated.

- A Chat-capable adapter supplies a session-local monotonically increasing
  source event ID, exact text, and optional independently observed speaker
  identity and reply route. Perception drops old sessions, frame replays
  and repeated/stale speech IDs. Schema ignores only a reliably identified
  Self echo (and does not propose output without a route); the display text
  cannot prove the speaker's identity. The minimal L0 cue is only ordinary
  speech versus likely question; semantic parsing stays out of L0.
- Schema proposes one ordinary response goal, not a list of messages to answer.
  Only a selected L1 candidate can start THINK. L1 sees the cue and the
  opaque event ID, not the exact utterance or route. If a choice is obsolete
  before admission, reject it rather than substitute the new speaker. Once a
  Run is admitted it holds the original full speech, session and route across
  all awaits. New speech can still update the ordinary goal while that Run
  holds its independent binding.
- Reply THINK uses the existing locked inference and stop-confirmation path.
  [Structured THINK](v02-b4-structured-think.md) validates the bounded reply
  separately from an optional Understanding delta. The cognitive lock covers
  application, not waiting for the send receipt; a newer decision can proceed.
  Cancellation after send remains UNKNOWN and does not roll back an accepted
  update. No model-provided output can change the route. Finalizing the old
  Run cannot clear a newer goal.
- The existing RunTable and matching terminal Continuity experience reject
  duplicate automatic response Runs for that session/event, independent of
  the text. SEND is reported successful only for matching confirmed receipts.
  Rejections, unknown receipts, disconnections and shutdown are not retried;
  a new event with the same text is eligible. This slice records only event
  correlation and the outcome, not transcripts in ordinary Recent or logs.
- Shutdown invalidates any active inference wait once; it does not send a
  second task cancellation during that request's stop check. Active dispatched
  actions still get the ordinary cancellation and uncertainty handling.

Run `python -m pytest tests/test_v02_b4_chat.py` for CPU Runtime checks. No
real Gemma, Minecraft/Paper/Console transport, public-audience policy, or
natural dialogue quality is verified. B4 is not complete.

## Native public-chat boundary

The default is `off`. `receive` observes but never provides a reply route.
Only explicit `reply_public` can send through this adapter. Accept the
unambiguous ordinary public chat format from the pinned registry, or the
exact plain Oracle system component as anonymous dialogue, not authority.
Ignore private, team, decorated and self-reflected lines. Unicode spacing
is normalized consistently without making it a command channel.

The current attachment keeps at most 32 distinct input offers, consumed
once. Python gives a selected reply 750 ms to cross the pipe. A matching
own public echo within a separate 1 s monotonic window is required for
SENT. No echo, actor loss or ambiguous receipt yields UNKNOWN, with no
resend. Identical output text and more than 128 distinct answers in a
native session are conservatively refused: a plain echo has no request ID.
These DEV limits are not proof of audience safety or unrestricted dialogue.

An ordinary reply whose required THINK input is locally known to exceed the
active budget does not occupy a SELECT slot. If the selected input becomes
too large before Backend.begin, no inference or chat is sent. Keep the
original speech Goal, and admit a different currently fitting ordinary
choice once. The same speech may qualify again on a real change. This does
not retry input after uncertainty, a model response, or a chat dispatch
whose outcome is not confirmed.
