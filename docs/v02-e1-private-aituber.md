# Stage E1 — Private AITuberKit presentation Body (CPU DEV, #1200)

This is a separate external renderer adapter for the same Self, not an
AITuberKit fork, a second LLM, or a provider of game/stream objectives.
It consumes existing CHAT decisions and sends only the E0 natural speech.
It requires the explicit owner disclosure from E0, never reuses the private
world state or capabilities, and does not treat a comment as a command.

## Interfaces

| Component | Owner |
|---|---|
| Relay Runtime, Soul, Will, Schema, Memory, L1/L2, Continuity | Existing Self |
| Scoped CHAT input + correlated presentation terminal | `AituberWorld` |
| Avatar, display, lip sync, audio playback | External AITuberKit v2.85.0 |
| Local TTS (optional separately configured process) | irodori-cpu v0.2.1 |

The version-pinned [v2 protocol](https://github.com/tegnike/aituber-kit/blob/v2.85.0/src/features/externalLinkage/externalLinkageProtocol.ts)
and [receiver](https://github.com/tegnike/aituber-kit/blob/v2.85.0/src/features/chat/externalLinkageReceiver.ts)
have distinct ACK, generation and presentation lifecycle. The adapter
requires v2 hello and lifecycle capabilities before advertising `CHAT`.
Only loopback WebSocket listener, exact owner-configured localhost Origin,
random path capability, one browser and one bounded request are supported.
There is no platform account, public stream, file/image input, remote
network listener or server-initiated speech in this E1 step.

One accepted comment becomes a scoped anonymous Speech observation. The
wire protocol does not establish a stable viewer identity: displayed names,
embedded actor IDs and ratings from input are not Relationship evidence.
The existing E0 shared L1/L2 and explicit scope grants are unchanged.
Output is one nonempty chat.delta (exact selected natural speech, role
assistant) followed by an empty chat.done. The [pinned receiver](https://github.com/tegnike/aituber-kit/blob/v2.85.0/src/features/chat/externalLinkageReceiver.ts)
allocates a new speech session per delta, so multiple rapid deltas would not
be a safe general audio streaming abstraction. The renderer can animate
speech and apply its default expression; independent model-chosen voice
style, gestures, and avatar-state receipts are not implemented in E1.
No speech symbols, factual basis, evidence aliases, audit fields, old
Body permissions or private memory are transferred to TTS or the renderer.

## Completion, silence and authority

The existing ordinary CHAT still uses its 2-second dispatch receipt.
An optional generic typed presentation contract allows a longer bounded
wait when a Body owns presentation. Acceptance/ACK, generation end or a
rendered text notification is never an audio completion. The adapter
requires an exact current request ID and browser session, exactly one
matching segment start/done and whole-response terminal. Text and segment
identity must match the transmitted utterance. Display evidence is separate.
Observed reported retirement allows a new comment; duplicate, stale and wrong
correlation cannot authorize new speech. The finite session request-ID bound
requires a new explicitly started private session after 4096 offers.

**Important:** In the pinned [speakCharacter](https://github.com/tegnike/aituber-kit/blob/v2.85.0/src/features/messages/speakCharacter.ts)
and [speakQueue](https://github.com/tegnike/aituber-kit/blob/v2.85.0/src/features/messages/speakQueue.ts)
implementations, reported speech start occurs before synthesis, and
completion callbacks occur after disposal/error as well as successful
playback. Thus even a perfectly correlated lifecycle is reported as
`CHAT_PRESENTATION_REPORTED / UNKNOWN`, with separate rendered indicator,
observed segment count and playback_confirmed=false. This is not a
success claim about the acoustic output. It is also not a permanent
authority failure simply because acoustic effect cannot be certified:
the renderer reported that its response lifecycle ended. A future proven
Body can return the same typed presentation contract with a stronger
explicit playback receipt. No fake positive receipt is derived from v2.

An acknowledged L1 DEFER retires only its exact offered transport input,
not a global Schema/Goal class. Undispatched terminal replies close silently.
The outgoing start/end controls contain zero speakable content; no forced
apology or diagnostic is spoken. The browser can still show an empty UI
bubble (not tested). Old input ID cannot replay. A pending offer is bounded
at 60 seconds; explicit DEFER remains distinct from failed/no response.

Observed cancellation before sending a nonempty delta retires without
speech. After possible dispatch, cancel/timeout/disconnection/mismatched
completion or explicit speech error leaves the effect UNKNOWN and denies
further output in that Body. ACK and chat.done(cancelled) are not physical
STOP proof. UI stop/clean-up must be verified separately before another
manually authorized launch; the launcher never restarts this private Body.
The app does not claim to stop a disconnected sound device.

## Closed CPU Developer verification

```sh
python -m pytest tests/test_v02_e1_aituber.py tests/test_v02_e0_broadcast.py tests/test_v02_b4_chat.py tests/test_v02_b4_receipt.py
```

These tests simulate the external frontend at the ASGI boundary and run the
existing Runtime (not Gemma) with the real Connection/Memory/Continuity and
scoped reply parser. The same Self can return to the synthetic Minecraft
Body. They do not start a TCP listener, install AITuberKit, synthesize
audio, operate OBS, make an external service request or stream.

## Future explicit local setup (not executed by this implementation)

Keep the AITuberKit v2.85.0 code and irodori-cpu v0.2.1 separately
installed, with local assets and authorized original/reference voice. The
user-applied local endpoint preparation is provided separately; no vendor
source or model is redistributed. AITuberKit v2 licensing is
[custom](https://github.com/tegnike/aituber-kit/blob/v2.85.0/docs/license.md)
(non-commercial personal use); model/voice/asset permissions are distinct.
Keep Node24 for AITuberKit isolated from the Minecraft Node22 environment.

Use a separate explicit configuration for an existing Self (the original
config and saves are not edited). The user supplies their exact Self ID and
the persisted Soul version; `experience_refs` is optional, empty by default.
Read the existing identity and Soul version locally using the same Relay
environment and the documented saved Self directory:

```sh
python -c 'from pathlib import Path; from relay_v02.storage import restore; import sys; s=restore(Path(sys.argv[1])); print(s.self_id, s.soul.version)' /existing/self-directory
```

Generate a new random path nonce for **every** authorized launch (for
example, Python secrets.token_urlsafe(32)). Do not share the nonce or put
it in Git. A new launch requires a fresh/no-pending
renderer tab and confirmed prior output stopped. Use the same local host
namespace for Next/TTS/Relay, then display the UI via the local desktop
browser. Do not expose the ports, enable external cameras/comments, or
connect a live account. Browser operating system/WSL loopback forwarding
must be verified in the later local trial.

```toml
directory = "/existing/self-directory"
world = "aituber_private"
backend = "mock"
[aituber_private]
world_id = "closed-studio"
self_id = "<exact existing Self ID>"
soul_version = "<exact existing Soul version hash>"
nonce = "<new 32+ character random URL-safe capability>"
origin = "http://localhost:3000"
port = 8000
experience_refs = []
```

For a real model, use the existing explicitly calibrated and budgeted
`llama_cpp` settings; shared E0 wire has separate validation still pending.
The mock backend is only a wiring fixture; natural dialogue quality is
not expected without a suitable reply backend. The additional listener
dependency is the optional Relay package extra `aituber` (Uvicorn and
WebSockets); it is not installed in this CPU-only verification.

Only after explicit authorization and prerequisites have been verified:

```sh
relay start --config /path/to/isolated-private.toml --arm-private-aituber
```

Open the isolated AITuberKit browser at the exact configured Origin and
set its external linkage URL to `ws://127.0.0.1:8000/ws/<nonce>`. The
startup wait is bounded (120 seconds including profile preparation).
Stop and clear the renderer/its queue if Relay reports incomplete output.
The CLI rejects mixed Minecraft/Console sections in the private renderer
configuration, refuses Self creation via it, and requires separate explicit
arming. The launcher cannot automatically restart this Body. Actual WebSocket
listener handshake, audio/voice, display/emotions, stop and CPU load
remain acceptance items for a later authorized closed trial.
