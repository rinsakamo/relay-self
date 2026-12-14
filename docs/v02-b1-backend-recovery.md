# B1 explicit verified backend recovery (IMP06)

The active Runtime Session exposes an internal edge for an ordinary,
independently detected outage at an idle recognition and reusable inference
boundary. Marking the outage suspends SELECT and THINK. The existing
Runtime recovery caller may explicitly verify it using Backend.connect,
bounded by the normal short adapter verification window. Only a successful
transition requests one ordinary DECISION through the existing Context
callback and Pending Boolean. Its input is compiled afresh; no retry queue,
health polling, fallback or resending of previous input is added.

The edge is deliberately not used to clear STOP_UNKNOWN or treat routine
invalid output, timeout, DEFER, or slot release as outage/recovery signals.
The live external transport's lifecycle and detection are not implemented
here. Initial boot stays governed by the normal initial observation triggers.
