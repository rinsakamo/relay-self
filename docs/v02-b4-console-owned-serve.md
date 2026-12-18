# B4: explicit Paper owner at the existing Console server entrypoint

`serve_console(..., lan=approved_endpoint, owned_paper=world)` allows a
trusted local caller to supply the exact existing `PaperWorld` controller.
The server derives only its typed Oracle publish capability, along with any
explicitly configured read-only feed, and uses existing Console HTTPS,
password/session, the same private IPv4 bind check as CLI configuration,
and existing network/request checks. It does not enable Paper
lifecycle routes on the HTTPS endpoint. Local HTTP cannot accept this
capability, and prebuilt arbitrary publish callbacks are not accepted by
this server entrypoint.

This is a disabled-by-default composition boundary. Nothing in the CLI,
including its normal startup flags or the optional read-only Paper log,
constructs or supplies an owner. A Console without an owner stays read-only
or unavailable; possessing a log, a port, or network access cannot send.
There is no new listener, command API, launch option, or certificate policy.

Real activation still needs an operator-approved Java/Paper configuration,
an owned and detached live Paper generation, a separately authenticated
same-generation local transport, and backed receipt evidence for the fixed
message. No real transport or credentials are created by this code.
Tests invoke the actual server composition with Uvicorn intercepted and
synthetic ASGI requests; they are not device, certificate, LAN or RCON proof.
