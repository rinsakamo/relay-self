# RC14: local Paper control boundary (B4, CPU fixtures)

`PaperWorld()` is unavailable by default. This module does not install a route,
launch a process, connect to Paper or grant a command interface. The existing
Console and its independent chat permission are unchanged.

A trusted, nonblocking local adapter must attest the **same configured target
object** on every fresh read. A status ping or a matching port/name alone is
insufficient. Use a unique generation for each verified empty launch slot
and each process. An already-running server can be displayed, never adopted.
At final compare-and-issue, compare the original `PaperSample` with a fresh
one after all waits. Equality checks target **object identity** and all other
witness fields by value. Rebuilding an equal configuration is not the same
grant; never normalize a replacement target back to the expected one.
`launch_if_stopped` must compare the expected slot at issue, return a new
`OwnedPaper` only for its own detached process, or `None` for a definite refusal.
The same empty observation never rearms an uncertain or accepted launch.

Use an exact set of connection IDs (up to 256) and identify Relay only from
verified session evidence. A partial roster is unknown, not empty. Show the
participant count and request normal confirmation; require extra confirmation
for others or unknown participation. Return the single-use confirmation with
the explicit answers. A change of process, roster or Relay attribution requires
fresh confirmation. The owned `stop_if_current` must recheck that same witness
at graceful dispatch. Only `False` means definite refusal before issue.
No timeout, disconnect or Console shutdown authorizes retry or process kill.

Each request gets one two-second cooperative I/O budget; operations do not
queue. Both mutation callbacks receive the same absolute `PaperDeadline` as
the initial read budget. A trusted adapter must call `deadline.check()` on
the originating loop immediately before its fixed effect, **after** all
deferral and witness checks, with no intervening await. Factories must not
issue synchronously. The controller alone cannot prove timely physical
dispatch. A late reply is UNKNOWN; never automatically repeat it.
Acceptance is **not** completion: poll for a verified new state.
Control is intentionally lost on Console restart or uncertain ownership.

An authenticated Console **must** pass a request-scoped async `authorize`
guard to each mutation. Omitting it is for direct trusted fixtures only.
Only literal True after the probe and within budget admits handoff. If the
adapter defers, it must also `await deadline.authorize_issue()` before the
final synchronous witness/deadline checks. Let any denial propagate before
issue; never classify a post-issue error as a refusal. Neither callback nor
deadline belongs in the response, logs or a retained process handle.

Live Paper 1.21.8 adapter verification, authentication/route wiring, browser
warnings, combined World/Self sequencing and physical RC-D6 are still pending.
See `tests/test_v02_b4_paper_world.py` for deterministic synthetic coverage.
