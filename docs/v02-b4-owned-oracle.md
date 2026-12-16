# B4 RC14/RC18: sender seam only (CPU)

No server adapter, RCON credentials, listeners or CLI defaults are added. In
particular the documented read-only log option still cannot send. Only an
explicitly installed local Paper launcher that has returned an `OwnedPaper`
for the exact new controlled process can supply its optional
`publish_if_current`. An external/unknown running server, a status probe,
a log line or a matching loopback port is not this authority.

A trusted in-process composition can explicitly opt in with
`PaperChat(publish_owned=world.publish_oracle, allow_public_send=True)` (and
`lan=True` only for an explicitly configured authenticated LAN Console). The
same instance of `PaperWorld` must handle any lifecycle operations. The
existing HTTP route supplies a fresh, request-scoped Console auth callback;
the shared Paper mutation path rechecks it after probing, and
`LoopbackOracle.owned_publisher` atomically checks the current token and issues under the existing session
store revocation lock. It uses nonblocking lock acquisition and bounded
existing state reads; no refresh, receipt wait or deferred write under the
lock. Busy/unreadable session state does not issue a send. This fence applies
to owned Oracle sends only; lifecycle and read paths retain their own gates.
The trusted adapter must bind its synchronous `current`/`issue` pair to the
same owned live process and authenticated loopback connection, with no queued
or deferred writes after that boundary. Waiting for independent evidence is
permitted; stale, missing or ambiguous evidence is UNKNOWN, never retried.
A revoked request cannot receive the result; if already issued it need not
have been undone. Shared BUSY prevents overlapping sends and graceful stop
through this controller, not activity by Minecraft players or other programs.

For real enablement still prove the configured owner, loopback authentication,
Paper 1.21.8 literal handling and request-bound acceptance, plus participant
packet/log readback while Self is stopped. A socket write, command echo,
empty RCON response or the Console's own display is not that proof. Keep
unverified receipt as UNKNOWN. Android trust and household LAN are separate.
