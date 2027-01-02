# E2 — Closed Studio: four independent, integrated non-audio features

The same Self (Soul, Understanding, Memory, Will, Continuity) and ordinary
L0/L1/L2 Runtime are used throughout. This is a private text development
Body, not an external live streaming service.

## Features

1. A server-issued private synthetic viewer registry and bounded queue.
   The owner admits two synthetic viewers even with equal display names.
   Only the currently offered comment reaches the common Communication
   Schema. Explicit reaction evidence is attributed to the matching viewer
   and delivered current-session response. See
   [viewer contract](v02-e2-private-studio-viewers.md).
2. Optional typed expression, negotiated from Body support and selected by
   the existing shared REPLY in the same L2 result. The utterance text and
   factual provenance are independent. Studio records the chosen expression,
   and the separately configured E1 renderer can report matching expression
   via AITuberKit v2 emotion; neither implies actual avatar movement or audio
   playback. See [expression contract](v02-e2-expression.md).
3. A typed open floor (audience present and an available chance to speak),
   not fabricated viewer speech. In the closed Studio the owner reports
   that observation. The ordinary Social Schema offers a low-strength
   endogenous communication Goal, with L1 free to DEFER and no fixed talk
   interval, topics, separate Planner or forced output. Shared L2 may speak
   naturally from Soul and only explicitly shared evidence, or ask a
   question, without revealing unshared Will/Memory. The result has no
   directed viewer-response authority. A new paid/external renderer
   connection is not inferred. Actual external autonomous egress remains a
   later adapter task; the existing AITuberKit v2 request/reply stays intact.
4. Responsive closed Studio owner UI with authenticated viewer admission,
   comments, feedback, captions, expression, active/open-floor state and
   exact-session STOP. The page is owner-only; no public audience login,
   platform identity, LAN binding, microphone, speaker or external TTS URL.

The Studio and E1 production renderer are separate Body adapters, not
separate Self implementations. Anonymous vendor input is still anonymous.
The in-process synthetic viewer registry can be reused by a fresh Body of
that Self and World, but new processes receive new IDs. Autonomous outputs
currently have no per-viewer response binding, so individual feedback on
a general stream utterance is not claimed.

## Explicit closed entry point

Create a disposable **separate test Self** with the ordinary `relay create`
workflow first. Use its exact Self id and Soul version. Provide a separate
Studio TOML:

```toml
directory = "existing-test-self"
world = "studio_private"
backend = "mock"

[studio_private]
world_id = "closed-rehearsal"
self_id = "<exact UUID from the Self>"
soul_version = "<exact 64 hex Soul version>"
relationships = true
experience_refs = []  # only explicit authorized [session UUID,event UUID] pairs
```

Set the owner's existing Console credential with
`relay console-password --config studio.toml --local-console-http`.
For a *future, explicitly approved* local launch run
`relay studio --config studio.toml --arm-private-aituber --local-console-http --port 8765`.
Open `http://127.0.0.1:8765/studio`. This is loopback-only. It uses one
actual Runtime and one exact Studio Body attached in process to the
Console, not a separate data-only fake UI. It will not launch from the
ordinary Console background-process start/restart paths. STOP closes intake
and requests the ordinary Runtime shutdown/cleanup. A failed bind retires
the Runtime; no automatic restart or replay.

A local Llama backend is a later explicitly authorized run, requiring the
ordinary configured measured budget/profiles. Do not start it for these
CPU/mock tests. LAN/mobile browser access, external platform comments,
true renderer/voice operation, same synthetic registry across process
restart, multilingual rendering and real expression quality are not
qualified by this software-only increment. The local mock script is not
a public deployment guide.

## Validation scope

Use the existing E0, E1, normal profile, Memory, Console regression tests
plus the E2 suites. The integrated Studio test drives the actual authenticated
ASGI routes, real Runtime and mock cognition with two same-name viewers,
12 comments, one correlated feedback, separate expressions, a self-initiated
utterance and a declined opening, then STOP. In the cloud where AF_UNIX is
not permitted, the control-window fixture is replaced only in this test;
real listening sockets, device and external APIs are not exercised.

An optional E3 read-only stage with owner-supplied static portrait and current
caption, expression and comments is documented in
[v02-e3-private-presentation.md](v02-e3-private-presentation.md). It is still
silent and private; it is not an acoustic or external renderer result.
