# B2: restore the original correlated native observation protocol

Source: RelaySelf Draft #1080, exact head
`d8d7f1d9337d4a4e1937009ce9230f386f0e4716`.
The older MOVE issuer uses a single native session, strictly increasing
sequence numbers and a unique probe request ID. An unsolicited observation
is not a substitute for a start/STOP readback.

This slice ports only the B2 read-only probe wire contract from that head:
`observe` optionally carries a request ID, the bridge accepts it once per
native session and echoes it only on the corresponding `probe` observation.
Ordinary push and uncorrelated probe formats remain compatible. IDs are
bounded ASCII in both languages. This does not enable MOVE, reserve a WAL
row, authorize an effect, or claim that a correlated probe proves settling.

When an `observe` with a fresh request ID is refused at a positively observed
body-death fence, `retired_observe` may identify its Native session, sequence,
request ID, old actor incarnation and death sequence. Its capture distinguishes
an admitted old-body queue entry from a read decoded without a live body in
the same known death scope. The host consumes a refusal only once, for an
exact already-pending or timed-out old read recorded at that actor's death;
there is no body sample, current grant, effect result, control release or WAL
settlement. A late refusal cannot complete a concurrent new-body read. Unknown,
duplicate, contradictory, uncorrelated and non-read replies remain strict
faults; a new body or elapsed time alone never authorizes a refusal.

The legacy `PhysicalActionJournal` and `PhysicalIssueAdmission` with verified
canonical MOVE source/proof requirements are not present on current main.
The bounded DEV issuer uses a single explicitly provisioned ledger only
for an isolated fresh owner (see [MOVE](v02-b2-move-transaction.md)). Never
open it alongside an existing owner or migrate an unresolved physical
journal. A fresh probe alone never clears an unresolved effect.

The v0.2 NativeChannel stamps correlated reads and effects with the exact
admitted `body_actor` (entity ID and spawn sequence). Legacy unbound local
commands do not acquire authority from that new optional field. An explicitly
bound old command can be decoded after its observed death, including after a
scope change or a freshly admitted respawn. It still cannot enter the new
body's command handler. The Node queue retains bounded, positive death records
and returns `retired_observe` or `retired_effect` with exact old incarnation,
death sequence and request/action identity (`WIRE_BOUND`). The host consumes
a refusal only against a pending or late command tombstoned at that body's
observed death, once. This is negative transport correlation only: an effect
refusal does not settle an unresolved journal, certify STOP, or authorize a
new body; the existing retirement/authority evidence remains necessary.
Unknown deaths, scope-only transitions, duplicate IDs, ordinary effect replies
and uncorrelated command errors retain the fail-closed behavior.
