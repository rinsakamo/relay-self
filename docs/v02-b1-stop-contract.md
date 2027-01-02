# RelaySelf v0.2 B1: CPU-only inference stop contract

This is the cancellation/stop slice of Stage B1 (#1168), based on A4, independent
of the A5 benchmark (#1177 / #1178). It covers ordinary SELECT and routine PICK
in the same existing model slot. Structured THINK reuses this stop contract;
see [the adapter and calibration](v02-b1-think-wire.md).

- The adapter returns a request-local handle before dispatch. A successful reply
  carries evidence that its inference stopped; a transport exception or a cancelled
  reply does not. The handle's stop operation may request cancellation or await
  natural completion, but only returns true with positive stop evidence for that
  request. Implementations must support cooperative deadlines for their stop wait.
- A timing-out or cancelled caller invalidates only its wait for the response.
  Cognition discards all late results and holds the existing async lock during
  bounded stop confirmation. Execution still owns decision application. The
  non-streaming llama.cpp adapter cannot actively cancel a dispatched POST.
  Its unresolved handle declares that it must drain: the logical result is
  discarded immediately, and the same handle may retire by the original
  inference deadline plus the existing stop-confirmation allowance. An unsent
  or cancel-capable handle still uses only the ordinary confirmation window.
  No wake, second cancellation or waiting SELECT renews that absolute bound.
  The adapter returns no cancelled content, even after a matched terminal and
  idle observation. Normal Runtime shutdown invalidates the in-progress
  decision and waits for the same stop path before closing the adapter.
- Missing, ambiguous, or failed stop evidence raises the existing Runtime task
  fault path and latches the slot as unusable, including if a late answer arrives.
  There is no automatic inference retry, backend restart or external process
  termination. The in-process mock can prove stop by joining its own task; an
  external adapter must not use local task cancellation as proof of server stop.
- With positive stop evidence (SELECT TIMEOUT), or a completed SELECT with
  INVALID_IDENTIFIER, the idle reusable recognition slot may request one fresh
  ordinary DECISION when a current fitted choice still exists. Repeated failure
  in the same material candidate/meter situation waits; DEFER, PICK and
  STOP_UNKNOWN never trigger this recovery. This neither resends a previous
  prompt nor changes the existing deadline or backend outage contract.
- The CPU tests exercise the Runtime entry point. They drive separate stop and
  reply signals, check that Perception, Reflex and checkpointing continue during
  stop confirmation, and verify that a later SELECT compiles fresh observations
  and that cancelling a PICK cannot start an action from its late response.

Run: `python -m pytest tests/test_v02_b1_stop.py`. Real model, transport and
Launcher/Profile validation remain open in B1; a CPU fixture cannot
establish measured performance. No Minecraft or GPU is used by these tests.
