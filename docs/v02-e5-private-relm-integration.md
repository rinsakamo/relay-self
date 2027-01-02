# E5 private ReLM voice and approved avatar integration

This is the next **private CPU DEV** stage of #1200, not deployment or
a claim of a functioning public stream. Main E4 delivery still uses one Self,
owner-authorized Studio, structured replies, speech epochs and the optional
dedicated renderer MessagePort. No Soul, Will, Memory, cognition, ordinary
World Body, avatar art, 2D behavior or existing renderer UI is changed.
The model pinned here is the owner's accepted ReLM v6, and the voice pinned
here is the accepted Japanese step 111000. No second LLM, cloud TTS or
automatic voice substitution is introduced.

## Exact inputs and responsibilities

- Approved v6 ZIP SHA-256
  77bf13c86a8d31775ae0862975f0295d9942bde846851f68674bdeac7bfafbe6.
  Keshin2D revision ff2cfd99816e11b31e4f81f14c95241a310e6765,
  E4 renderer patch dee47e1a24e37d7516041f5fc15e5ea8dc5796fb51ffb5fc01a186701c500742,
  and v6 patch aa0e6100a2ec684dde07529ba27fae280bf2368fd0cba73ceb2ea3df3d27ef89.
  Private staging only; vendor runtime and approved model art are not committed
  into Relay.
- Chibi profile relm-ja-111000 (exact checked-in manifest), selected **relay**
  index 2, 24 kHz, phase noise .4, JA only, one worker, two threads, no queued
  requests. The frozen model config SHA-256 is
  0b8351f65a5379075301b8904874447797116d1ef969a1ced13e5b5befcfa8af,
  weights SHA-256 ddf0cc0912f0042f9c1b37a22536f37ce10f88c6fbfa98ba74513c833396b6d9.
  Do not use default AI Maid or select yamato/mio even though the export
  contains those speakers. The voice alias is relay, model compatibility
  aliases are tts-1 / relm-ja-111000. No EN/ZH weights or fallback are present.
- ChibiTinyEngine pin [00266a2d](https://github.com/uezo/chibi-tiny-engine/tree/00266a2db566cfd335278b7a91e7ea3b7fd276a2);
  trainer [3434ee5d](https://github.com/simulacra-inc/chibi-tts/tree/3434ee5d6ce0ce844a524ae7e73387c321b34867).
  The installed packages remain external. Use the existing approved local CPU
  dependencies and local Japanese reader; do not download or pick defaults.
- AITuberKit v2.85.0 remains an optional separate external app with its own
  upstream license. Do not redistribute that app or merge vendor code.
  The compatibility runbook is v02-e5-aituberkit-local-tts-auth.md.
- Owner-admitted viewer identifiers now persist privately by Self/world
  outside rollbackable Self backups. This preserves known-person Relationship
  across Studio restarts; actual external platform identity is **not** inferred
  from display names or implemented by these private tools.

## Prepare a later isolated trial without starting anything

Use the existing WSL environment, a new private directory, a verified pinned
Keshin2D checkout, the approved model ZIP and the exact E4 patch. The helper
creates only a new destination, applies the two approved patches to isolated
official source bytes and emits bundle-manifest.json last. Example:

    python adapters/chibi_tts/relm_bundle.py --engine "$ENGINE" \
      --model-zip "$MODEL_ZIP" --e4-patch "$E4_PATCH" \
      --destination "$NEW_PRIVATE_STAGE" \
      --renderer-origin http://localhost:18781 --parent-origin http://127.0.0.1:8765

This stage is muted by default; no live voice or public network is implied.
Do not add the --audible option until the owner explicitly authorizes audible
output. Verify the stage with private_host.load_stage. Exact model manifest
and files, engine patch output, voice profile and the generated no-secret
local renderer config are verified again. The HTTP host only serves the
validated in-memory static allowlist, not a workspace or upstream repo.
The model archive itself and weights are never placed in a public repository.

Prepare the voice, without mutating the approved export:

    PYTHONPATH=adapters/chibi_tts python -c 'from pathlib import Path; from voice_profile import VoiceProfile; import sys; p=VoiceProfile.load(Path(sys.argv[1])); print(p.stage_voice(Path(sys.argv[2]), Path(sys.argv[3])))' "$PROFILE" "$APPROVED_EXPORT" "$NEW_VOICE_DIR"

PROFILE is adapters/chibi_tts/relm-ja-111000.json; APPROVED_EXPORT is the
owner's existing step111000 local CPU export and NEW_VOICE_DIR is nonexistent
inside a separate private directory, not the original export. The verified
start argv is available without executing the command from
VoiceProfile.startup_argv(server, voice_dir=..., token_file=..., yomi=..., port=...).
Use an explicitly pinned local server executable and verify the installed
engine/trainer commit and local reader config/model/words; no automatic
package installation or downloads.

## Later owner-authorized closed startup (not performed)

Only after a separate real trial instruction: verify ports free, one local
instance only, exact files, existing Chibi processes stopped, existing Self
exclusive grant. Prepare three distinct locally generated mode-0600 token
files: upstream, server compatibility API, and browser host mount. Never log
them, put them in argv values, send them to the browser, use public URLs,
or place them in a repository. Launch Chibi with the exact staged voice
directory and selected speaker (CPU-only, explicit local yomi path),
127.0.0.1:8765 is a common upstream example but may conflict with Console;
use an unused different local port, e.g. 18782. Check the real owned process
argv and exact verified model folder, authenticated health, and no fallback.
Profile disk hashes and authenticated runtime alias/CPU health are distinct
checks; health alone cannot prove the loaded weight bytes or speaker audio.

Bridge and host default to **verify-only** unless --serve is explicitly set.
Example using upstream port18782, bridge18783, private renderer18781 and
Console8765 (adjust verified ports only):

    python adapters/chibi_tts/local_bridge.py --profile "$PROFILE" \
      --voice-dir "$NEW_VOICE_DIR" --upstream-port 18782 --api-port 18783 \
      --upstream-token-file "$UPSTREAM_TOKEN" --api-token-file "$API_TOKEN" \
      --renderer-origin http://localhost:18781 --mount-token-file "$MOUNT_TOKEN"

    python adapters/chibi_tts/private_host.py --stage "$NEW_PRIVATE_STAGE" \
      --bridge-origin http://127.0.0.1:18783 --mount-token-file "$MOUNT_TOKEN"

These commands as written do not listen. A later authorized launch runs the
same verified configuration with --serve and opens only the authenticated
private Studio owner Speaker page. Set the existing presentation renderer
origin to http://localhost:18781 (the parent Console remains 127.0.0.1:8765).
The stage uses the exact ReLM v6 model and generic local Chibi provider.

The local static host is a dedicated loopback origin whose exact static
files are verified against an independent static pin set (44 immutable files plus the exact
generated loopback/mute configuration), not a stage-supplied self-declared hash. Its trusted proxy injects the browser mount bearer
server-side. It accepts same-origin JSON only, no CORS, no forwarded headers,
no arbitrary routes, and never serves a secret. Inline original script uses
its hash in CSP, parent iframe origin exact, microphone/camera denied.
Local OS processes are trusted; this is not isolation from a malicious local
process with access to the machine. Public/LAN access, streaming account
or OBS integration requires separate explicit work.

## Audio lifecycle and limitations

The existing E4 renderer link handles presentation authority, MessagePort
correlation and real graph cancellation. The provider only requests the
exact payload: epoch, sequence, text, Japanese locale. It never receives
Memory or cognition metadata. The bridge requires separate server-side
Bearer authorization, checks actual authenticated upstream health **before
each utterance**, admits one utterance/no queue, validates exact PCM rate,
size, duration and correlation. More than 400 Unicode codepoints is rejected
without splitting, truncating or switching voices. A Kit server may use the
authenticated /v1/audio/speech compatibility route, PCM24k or buffered
locally encoded MP3 48k. That legacy route does not supply stable speech IDs;
it does not claim event-level exactly-once.

Browser STOP/abandon retires the E4 presentation graph and aborts the fetch.
After submission, the provider also attempts one independent bounded
exact-event /relay-tts/cancel request, even if cancel races delayed admission.
The bridge tombstones the old sequence without blocking a later fresh sequence
or cancelling unrelated active speech. This notice is best effort (e.g.
browser destruction may prevent delivery); no late audio is presented by E4.
The additional authenticated /relay-tts/stop endpoint can explicitly
tombstone an entire epoch even before its first request is admitted. STOP does not
assert physical speaker mute or that a running upstream worker has ceased;
upstream in_flight may survive transport cancellation. Do not admit future
synthesis until authenticated upstream idle is observed. Exact repeated/
old browser event IDs are rejected. No fallback or automatic retry.

## Evidence and next trial

The CPU integration tests use the approved staged model/config bytes,
existing SpeechFeed and MessagePort, exact local provider, same-origin host,
bridge and synthetic Chibi HTTP PCM fixture. The resulting AudioBuffer and
renderer graph are mocks, not actual model synthesis or browser/device
playback. Existing approved avatar v6 and Japanese voice evidence remain
independent. User should authorize a separate closed real-browser/TTS trial
before evaluating speech onset, actual voice quality, timing and STOP.
No Gemma, game, GPU, native WSL, public service or actual speech was started
by these CPU changes.
