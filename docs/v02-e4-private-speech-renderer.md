# E4 — private speech presentation / Keshin2D adapter

The optional E4 renderer consumes only the actual delivered Studio SEND events,
not the latest subtitle, user comments, Memory, Self IDs or a forced utterance.
See the original bounded speech-event API in the E4 speech feed specifications.
New events are numbered, first read is a baseline, and gap, STOP, logout,
network loss and page exit cancel rather than replay. Display transport does
not add Goals, Skills, Soul, observations, playback receipts or new authority.

## Opt-in local renderer

Use an authenticated closed local HTTP Studio at **127.0.0.1** (already its
canonical local HTTP Host). Set e.g.:

```toml
[studio_private.presentation]
name = "ReLM / リルム"
renderer_origin = "http://localhost:18781"
```

The **distinct hostname** is intentional: HTTP cookies are host-scoped, not
port-scoped. The renderer origin is strictly localhost, a high port, no path,
credentials or wildcard. All authenticated Console requests stay on
127.0.0.1. Leave the renderer unset to preserve the E3 static presentation.
Use the dedicated owner-only `/studio/speaker` page, open the configured
loopback renderer and explicitly arm speech. Its only permitted frame origin
is the configured renderer; no external connections, inferred device output
or token forwarding. A fresh frame must be opened after STOP/logout/loss. Only one cooperating browser tab may arm at a time (origin-scoped Web Locks); unsupported browsers refuse rather than duplicating speech. STOP/auth/network is detected on the 500 ms poll and 3 s request deadline, not instant device mute.

The renderer serves its locally installed `relay-speech.html` and receives a
dedicated MessagePort transferred only to the known frame origin. The child
pins the parent origin in its local config and accepts only the actual parent
window. No arbitrary JS, URI or expression cue is accepted. Typed expression
names are neutral/happy/angry/sad/relaxed/surprised, with unspecified expression
rendered neutral; actual expression/PCM tracking belongs to the renderer.
Correlation is epoch and sequence, a single graph at a time; new epoch
cancels retired authority and rejecting/aborting is not evidence of speech.

Install the small private adapter files from `adapters/keshin2d` into the
separately maintained MIT Keshin2D forked *working copy* (not vendor code in
Relay). Apply the pinned, optional renderer hook patch from the separate
E4 kit to exact Keshin2D revision ff2cfd99816e11b31e4f81f14c95241a310e6765,
preserving ReLM V2 model and source art. Configure `relay-speech-local-config.mjs`
by copying the example and editing only owner-approved local origin, model and
trusted PCM provider. Serve only on localhost/loopback, no LAN or public cue.
The default provider refuses all speech. The sample-config fixture accepts
only the exact approved utterance and SHA-256 of the pre-existing local WAV,
with muted gain; it is strictly a smoke test, not a TTS implementation.
Real arbitrary utterance synthesis needs the separately trained or configured
local PCM provider and explicit owner audio unlock. No microphone or speakers
are needed for the muted graph test.

PCM uses one AudioBuffer source and its clock: source → analyser → optional
gain → destination. Keshin2D createLipCore reads that same source; no
background microphone or synthetic kana timeline. Graph completion, cancellation
and displayed expressions are not acoustic device proof. The actual renderer
is independently tested against the fixed voice; full Studio/browser/TTS/OBS
production integration remains a later test. No public stream is opened.
