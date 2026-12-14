# Relay Console: local, opt-in LAN and typed public chat

Default Console startup stays loopback HTTP. The LAN option requires
`[console]` with exactly `access = "lan"`, a specific private IPv4 interface
`address` with home subnet prefix, and `cert`, `key`, `ca` paths. No wildcard
listener, proxy trust, certificate installation or router changes are made.
Validate the server IP SAN and chain against the local CA and require the
matching private key before enabling the endpoint. Real phone/browser trust
and LAN access have not been qualified.

Use trusted local `console-password` and `console-revoke-all` with the
matching configuration. Password rotation revokes all sessions. The private
state directory is scoped to both resolved config and individual directory,
outside the individual and its backups. It contains a salted verifier plus
hashed session IDs and timestamps, never cookies or plain passwords. An
invalid store fails closed. Atomic replacement and a directory lock serialize
updates; live sessions are not silently evicted at the 16-device cap.
Last-use updates coalesce at five minutes.

Login and logout are same-origin JSON POSTs. The `__Host-` browser cookie is
Secure, HttpOnly and SameSite=Strict. Auth loss clears displayed data, drops
unsent drafts and prevents late responses from repopulating the page.
A normal panel close/reopen retains the same-page draft. Japanese IME
composition cannot submit. The keyed feed starts at 50 lines, retains at
most 200 and never forces a scroll while reading older lines.

Paper chat is **unavailable by default**. An authenticated Console can receive
separate typed read and publish callbacks, with explicit public-send
permission and independent LAN scope. No RCON, arbitrary command, special
Self input, Paper launch/control, or live callbacks are installed by this CLI.
A callback receives only plain Oracle text or returns a bounded public feed.
Recheck session validity before returning asynchronous results. Timed-out
read/send reports UNAVAILABLE/UNKNOWN; no replay or false delivery claim.

CPU checks: `tests/test_v02_console_auth.py`, `tests/test_v02_console_login.py`,
`tests/test_v02_b4_lan.py`, `tests/test_v02_b4_console_chat.py` and
`node tests/test_v02_console_login_ui.mjs` (synthetic DOM/fetch/timers).
