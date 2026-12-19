# Local Paper in the PC Console

This is the opt-in, authenticated PC-only entry point. In WSL/Linux, use a
separate prepared Paper 1.21.8 directory with `paper.jar`, an already accepted
`eula.txt` and the standard `server.properties`. These files and the world
are never provisioned or edited by the Console. Put it on the Linux
filesystem, not in the Self, backup or shared world directory. Use Java 21
at `/usr/bin/java`. Choose a dedicated Minecraft port in the matching Relay
observation or DEV configuration; the controller starts Paper on that
127.0.0.1 port, with a 1.5 GiB heap limit. RCON, query, JMX and the separate
management listener must be disabled. Do not use unreviewed plugins.

```sh
relay console-password --config relay.toml --local-console-http
relay console --config relay.toml --local-console-http --paper-directory ./paper
```

Open `http://127.0.0.1:8765` in the ordinary PC browser and log in. Use the
World controls on the Runtime page to start or stop Paper and the Chat panel
to send. The normal stop confirmation applies; there is no participant
confirmation for this local mode. The password and sessions are separate
from the HTTPS mode. Use the same `--local-console-http` flag for
`relay console-revoke-all`. No LAN listener, authenticated HTTPS change,
or Android is part of this setup. Without opting in, the ordinary Console
does not manage Paper.

Paper, Self and the Console have separate lifecycles. Starting Paper does
not start Self. Stopping Self or closing the Console does not stop Paper.
For orderly combined shutdown today, stop Self normally, then stop Paper.
World-only stop does not promise a final Self save. A fresh Console may
manage the same still-running Paper only if its exact process, directory
lease and per-launch input still match; a log or external listener is not
ownership. Do not remove the private `.relay-paper` controls while it runs.
A corrupt or ambiguous owner record is not a reason to retry or kill a
server. Check the Paper log and process, then handle it locally.

The Console sends only a fixed plain Oracle line or a fixed normal stop on
the owned input. Successful command write is **not** proof of delivery or
save. Check the actual Self observation for speech delivery. For shutdown,
check Paper's save/exit log and re-read world status; `STOPPED` on its own
only means there is no live lease/listener. No automatic replay or forced
termination. A log read is display-only; it does not prove identity, server
health or that anyone heard the line.
