# Optional AITuberKit v2.85.0 server-to-server E5 authentication

This is a **private installation runbook, not a vendor patch or an installation**.
It is independent of the Keshin2D model, AITuberKit UI, Self and microphone. The
main E5 path remains the authenticated private browser feed and the local PCM
provider. Only use the following compatibility route if the owner continues to
run the separate AITuberKit application.

## Browser PCM mount (main E5 path)

The existing E4 trusted renderer provider interface stays unchanged:
`provider(event, signal) -> Promise<AudioBuffer>`. An owner-installed local
config can import `createChibiProvider` from the new
`adapters/chibi_tts/client_provider.mjs` and return the created function.
The existing model, renderer page and its link/cancel logic are not modified.
The provider sends only `{epoch, sequence, text, language:"ja"}` to
`POST /relay-tts/synthesize` using a same-origin **relative** URL,
`credentials:"omit"`, `redirect:"error"` and a bounded abort deadline.

Mount that path at the already configured private renderer origin
(e.g. `http://localhost:<approved port>`, distinct from the authenticated
Console's `http://127.0.0.1:<port>`). A trusted local host proxy must inject
the separate server-side bridge Bearer; the browser never receives or sends
that credential. Keep exact configured Host/Origin, JSON-only and no-forwarded
boundary validation, and bind only to loopback. The optional browser route at
the Python bridge is disabled unless the exact expected renderer origin is
explicitly configured. Do not make a direct CORS request to the Chibi or bridge
port, share authentication cookies, expose a generic forwarding route, or
enable browser credentials.

The success wire is raw 24 kHz mono signed PCM16 little-endian, up to 60
seconds, HTTP 200 `application/octet-stream` with exact `X-Sample-Rate: 24000`,
`X-Relay-Epoch` and decimal `X-Relay-Sequence`. Correlation mismatch,
invalid/oversized/odd PCM, cancelled/late request, redirect or service error
rejects the provider promise; the existing renderer link emits FAILED or
CANCELLED and never plays another voice. The fixed Japanese model is the
only authorized profile for now: one worker, two CPU threads, no queued
requests (`queue_size=0`). Keep >400 codepoint texts as rejected, never
silently truncate, split or replace them.

## Exact previous local route

The previously prepared E1 route helper generated a loopback-only
`src/pages/api/openAITTS.ts` in the owner's existing AITuberKit checkout. The
upstream pin was release v2.85.0 / commit
`4725a236b133367c6ae89a281eeb3c220ff27631` / original route Git blob
`46f782ab81171b716e1e5c77bdfd056e9daf5744`. The upstream import section and
access-policy wrapper were retained by that helper. The pre-existing helper
expected no Authorization header. Do not rerun it over an E1 modified file,
reset the owner's branch, copy proprietary vendor files into Relay, or install
another AITuberKit instance.

Before editing, require a separately owner-authorized exact local installation,
compare its HEAD/tag and original blob, and compare the current working-file
bytes to the known E1 helper-generated result (reproduce into memory or an
isolated file); if anything differs, leave it untouched. Back up the exact
current route for rollback. Make only the two local route changes below plus the
aligned length guard. Retain all E1 boundary checks, timeout, access policy and
same-machine transport. Never open a LAN listener.

## Local server-only delta

The E5 compatibility endpoint `/v1/audio/speech` requires a separate Bearer
credential. It is **not** the upstream Chibi server's private API key and is
never sent to the renderer, browser, user messages or a public endpoint.

1. At handler initialization, read `process.env.RELAY_LOCAL_TTS_TOKEN || ''`
   into a local variable (for example, `ttsToken`). Fail with the existing
   sanitized configuration 503 if it is missing/invalid (at least 32 printable
   non-space ASCII characters), as for invalid local endpoint/model/voice.
2. In the existing outgoing server-side fetch to the **exact IPv4 loopback**
   `/v1/audio/speech` endpoint, add the single header
   `Authorization: 'Bearer ' + ttsToken` to the existing Content-Type.
   Keep `redirect: 'error'` and the existing cancellation signal. No incoming
   credential is forwarded, no endpoint/voice override from browser requests,
   no cloud provider and no retry/fallback.
3. Align the existing incoming message bound with Chibi's 1–400 Unicode
   codepoint API (`Array.from(message).length <= 400` and nonblank). Reject
   too-long messages instead of truncating, splitting, or changing speech.

Set `RELAY_LOCAL_TTS_URL` to the exact E5 IPv4 loopback compatibility endpoint,
`RELAY_LOCAL_TTS_MODEL` and `RELAY_LOCAL_TTS_VOICE` to its configured local
profile aliases, and inject `RELAY_LOCAL_TTS_TOKEN` only into the separate
server process from the owner-controlled runtime secret. Do not prefix it with
`NEXT_PUBLIC_`, print it, include it in a URL, put it in browser-side JSON, or use
the old Chibi upstream token for this purpose. Keep private config untracked
with owner-only permissions. The E5 browser PCM route uses its existing
same-origin boundary, not this token.

## Acceptance before use

Use CPU mocks first: valid server-to-server Bearer returns the expected local
PCM/MP3 wire; missing or incorrect Bearer, invalid alias, non-loopback URL,
redirect and oversized/invalid response fail closed; browser `apiKey` fields
are rejected; abort cancels the local request; no remote call is attempted.
Check the complete local diff, Next.js typecheck and relevant E1 route tests
(updated old no-Bearer assumptions only). Ensure no secret appears in
client-side bundle, responses, stdout or logs. Roll back the saved route if
installation validation fails. An actual local TTS process, speech generation,
browser, OBS or live stream remains separately scheduled; this runbook does
not authorize any of those operations.
