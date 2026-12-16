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
Self input, Paper launch/control, or live publisher is installed by this CLI.
A callback receives only plain Oracle text or returns a bounded public feed.
Recheck session validity before returning asynchronous results. Timed-out
read/send reports UNAVAILABLE/UNKNOWN; no replay or false delivery claim.

For opt-in, read-only Paper log readback on an already configured authenticated
home-LAN HTTPS Console, use:

```sh
relay console --config relay.toml --paper-chat-log /srv/paper/logs/latest.log
```

The option applies only to Console. A relative path is interpreted beside the
configuration file. Use a direct local path ending in `logs/latest.log`,
without symlinks or parent-directory (`..`) segments. No discovery,
privilege escalation, raw log download, or new server is involved. The
authenticated Console displays only the supported public chat form from
Paper’s default async chat log. Unsigned, custom-rendered, main-thread, and
unrecognized rows may be omitted. Only the most recent 50 matching records
from a bounded tail are shown. This is a rolling snapshot, not a verified
player identity, server liveness check, authoritative chat record, or input
to the Self. The
publisher remains disabled. A failed read is shown as unavailable; the rest
of Console continues. This path is covered by fixtures only; Paper's actual
log format and receipt behavior still require an exact-version DEV check.

CPU checks: `tests/test_v02_console_auth.py`, `tests/test_v02_console_login.py`,
`tests/test_v02_b4_lan.py`, `tests/test_v02_b4_console_chat.py`,
`tests/test_v02_b4_paper_chat_cli.py`, `tests/test_v02_b4_paper_chat_log.py` and
`node tests/test_v02_console_login_ui.mjs` (synthetic DOM/fetch/timers).
