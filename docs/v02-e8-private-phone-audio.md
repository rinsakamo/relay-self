# E8 — Private Studio phone audio

A phone is another authenticated presentation sink, not another Self or an
external TTS gateway. E7 dialogue memory, Soul, Body and the existing PC
speaker/renderer remain unchanged. The existing approved ReLM Japanese
Chibi profile supplies mono signed 16-bit little-endian PCM at 24 kHz.
The phone neither needs a microphone nor receives a renderer or TTS token.

## Owner opt-in

Keep the existing E6 closed LAN configuration: exact private subnet, HTTPS,
separate owner auth, and explicitly armed `--studio-lan-port`. The default
remains text-only. Opt in on the Studio side only when the E8 loopback
Chibi bridge and the approved voice/profile are ready:

```toml
[studio_private.phone_audio]
bridge_port = 18782 # Example: the existing private Chibi bridge API port
api_token_file = "private-bridge-api.token" # Existing API token file, not browser token
```

Use the actual owner-configured loopback bridge port and its existing API
credential file. The credential must be a locally owned regular private file
(mode 0600 or stricter), outside the Self directory and backups. A path is
resolved relative to the owner configuration, never from a browser request.
The bridge port cannot be the Studio LAN/local or renderer port. The optional
feature requires the Console `aiohttp` dependency (verified CPU tests used
3.14.5 from the previous approved local offline wheel set). No new public
listener, firewall rule, cloud TTS, model or renderer asset is required.

After login, select a registered viewer and tap **音声 OFF（聞く）**. Only
new delivered replies for that same admitted viewer are eligible; earlier
conversation is not replayed. Tap again to stop phone playback. PC speaker
arming is separate, and both devices may be ON intentionally. A compatible
browser's Web Locks prevents two phone tabs in the same origin playing at
once. The phone does not play autonomous open-floor or other viewer speech.

## Authority and lifecycle

- The existing Body records the speaker feed from actual successful SEND,
  then associates the internal viewer actor on viewer-targeted reply events.
  PC's prior speech-events schema is preserved. The phone gets only the
  newest authorized matching reply's epoch and sequence; 32 existing events
  plus a 150-second age limit. No viewer-supplied text, name, model, endpoint,
  speaker or credentials may enter synthesis. The phone sends a session,
  admitted handle, epoch and sequence only.
- The existing private LAN auth/HTTPS/host/subnet/path/origin/CSRF gates apply.
  The server rechecks current auth, same active session, handle, actor and
  exact still-latest event after waiting for the bridge **before** issuing PCM.
  Revocation, STOP, stale replies or timeout fail closed. The credential is
  held only server-side; the fixed bridge route stays on IPv4 loopback.
- The existing bridge owns synthesis. PC and phone use the same exact
  epoch/sequence and spoken text, with shared in-flight/short in-memory PCM
  retention (4 PCM clips/90 s, 16 waiters/event). A bounded exact-event
  tombstone ledger (4096/epoch) and independent PC cursor prevent the phone
  suppressing a not-yet-consumed PC reply. The trusted Studio checks each
  phone viewer independently, not a global phone cursor. One active engine
  request and at most one pending per sink, PC priority and 65 s total bound;
  same-sink PC overlap retains the old busy behavior. Same speech cannot
  be independently re-generated after an
  error, expiry, cache overflow or retirement; no disk audio cache.
- Audio is initially OFF. An explicit user tap resumes Web Audio; the first
  successful status read is a baseline, not a playback event. A newer
  authorization can displace stale pending PCM; a currently authorized clip
  may finish before the latest new one. A bounded status poll runs separately
  from synthesis/download, and STOP/inactive/epoch change, viewer change,
  logout, auth failure, transport failure, hidden page or OFF stop browser
  playback. Phone OFF/unload does not cancel other clients' generation.
  The established PC exact-event cancellation retires the shared pending
  event, so a waiting phone request may fail rather than retry it. A competing
  phone job can add bounded latency before the PC's next request; not a
  guarantee of lossless real-time playback. Whole-Studio shutdown retires the exact audio epoch through the trusted
  API. This is a transport/graph lifecycle, not proof of audible device stop.
  Bytes already delivered to a trusted browser cannot be recalled; the UI
  stops at its scope/STOP poll (normally about 600 ms, bounded request timeout
  4 s). No claim of hard realtime or physical speaker cancellation.

## Verification and next trial

CPU-only tests exercise the actual authenticated ASGI phone entry, real
loopback aiohttp bridge with synthetic PCM, same-event sharing with the PC
mount, stale/auth/session/viewer/expiry gates, and browser equivalents using
mock WebAudio. No Chibi model, Gemma, WSL, actual mobile device or speaker is
started by the tests. A separately authorized real trial is needed: the
phone's existing trusted LAN CA/firewall and Studio auth, E8 source and
compatible local Chibi bridge, first tap then short conversation, PCM event
correlation, audible output, OFF and whole-Studio STOP, PC independent ON,
logout/cleanup. No public streaming or internal port opening.
