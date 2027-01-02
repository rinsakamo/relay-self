# E7 — participant-scoped dialogue continuity and remembered self-reports

Private E6 follow-on, not a new cognitive module. Implements CT08/CT11 and
ME07 using existing Continuity, Context, Memory, Execution and L2. One Self;
no additional model call, fixed name parser, or independent dialogue DB.

## Roles and current conversation

- Perception records an accepted external speech on an explicitly shared
  dialogue Body with route, opaque actor,
  original session/sequence, event id, time and text. Old contact events with
  no text remain valid historical encounters, not invented dialogue.
- Execution records `SPEECH_SENT` only after an independently matched
  successful Body delivery (`CHAT_SENT`/`CHAT_PLAYED`); a model answer alone,
  timeout, rejection or unmatched receipt is not a sent event. Viewer and
  Self roles are different; repeating the Self's own output is not evidence
  of an external fact. No autonomous open-floor output is attributed to a viewer.
- L2 shared replies can consume up to 3 recent exact participant/route/session
  exchanges selected from the bounded Continuity tail. Current input is not
  repeated, orphaned or duplicate output cannot enter a pair. A previous
  unanswered viewer utterance may appear on its own. Whole exchanges are
  selected newest-first by existing character budget, projected in time order.
  L1 retains only its existing current compact stimulus; no new L1 Memory access.
- Same-session Recent can be used with no durable relationship grant, but
  names/claims never cross actor/route. Shared reply schema supplies only this
  audience's own dialogue and explicitly authorized independent shared facts,
  not private Understanding, Will, other people or raw registry IDs. Routine
  Console overview/timeline retains event metadata, not raw dialogue or actor/route.

## Optional persistent participant claim

When an exact accepted current speech is in an explicitly relationship-granted
route, shared L2 can return one optional `dialogue_claim` alongside the normal
reply. It supplies an arbitrary short `attribute`, exact `value` and exact
contiguous `quote` from current speech; the host owns the subject, source,
identity, scope, time and epistemic status. The L2 may select important
self-reports and corrections; no claim is required to speak. Invalid candidates
are rejected independently of the reply, not inflated into an observation or
used as authority to modify Soul/Will/other records. Lexical grounding is a
necessary check, not a guarantee of model semantic attribution; e.g. an LLM may
misread a quoted third-person statement or a denial. The exact heard quote
is carried alongside the attribute/value as an **UNVERIFIED interpretation**;
the model is instructed to check the quote, not blindly adopt the extracted
attribute/value. Such outputs never become verified world/identity authority.
The structured claim caps attribute/value/quote at 20/32/64 characters,
and ordinary speech at 96 characters only when this optional claim channel
is enabled; the ordinary THINK token/time profile is unchanged.

Memory validates the exact accepted contact evidence and registers the
attributed `KNOWLEDGE` record in its existing SQLite store. The current speaker
and route are opaque stable Body identity, not display name. Retrieval occurs
only for an exact current accepted same-participant speech, not every L1, and
returns at most four recent semantic attributes. The latest same-attribute
statement supersedes the earlier one for projection; original records and
provenance remain. Repeated information can strengthen confidence and time
weakens applicability (30-day half-life); this is confidence in the report,
not evidence the reported statement is true. Scope is checked across sessions,
other participants remain isolated, and unshared relationship routes cannot
submit or retrieve these facts. The normal Memory writer records newly retained scoped dialogue as EXPERIENCE,
not physical evidence that the speech content is true. The existing bounded
Continuity Save Point retains near events; new unscoped contact/sent text is
not additionally copied into long-term SQLite experience records.

## Existing DREAM and limits

Ordinary REST/SLEEP DREAM still reviews its configured physical experiences
and Understanding. A CHAT-only Studio Body does not expose a REST or SLEEP
operation. We do not introduce a new schedule or expose private participant
claims to unrelated physical DREAM/global Understanding. The persistent HEARD
records survive save/restore, ordinary DREAM on another Body and later return
of the same viewer. A future scope-qualified social DREAM can select and
consolidate these existing Memory records without a new store; this patch does
not claim that active social DREAM or actual-model semantic extraction is
verified.

## CPU verification

Actual in-process authenticated Studio phone HTTP interface with CPU proxy
LLM: two viewers of the same display name, remembered name, correction,
separate speaker, prior reply and DEFER with missing reply, reopening the same
Self after physical DREAM, private disclosure isolation. Typed claim source,
replay, bounds, decay, retrieval and save/restore tested separately. Real
Gemma, actual Android/WSL and physical media are not started by these tests.

Related: RelaySelf #1156 CT08/CT11, #1159 ME07; RelayLM v1
`src/relaylm/context.py::_select_working_context`; historical v0.1 #828 §15.
