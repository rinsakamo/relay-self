# C1 DEV: bounded physical SLEEP

Add `SLEEP` to explicitly budgeted local `minecraft_dev.operations` with
`life_view = "v1"` (or `paper_home_v1`). This opts in to the guarded native
1.21.8 operation, not public servers, non-default realms or sleep automatically.
For this initial slice, an existing nonzero health-recovery need can propose
SLEEP at night when the current observed bed is usable. L1 can choose it or
DEFER; a clock change alone does not make a healthy Self sleep.

The candidate is the currently visible loaded bed head within reach, with the
matching unoccupied foot also present. The native side checks its current
identity, actor, within reach, stationary support, ordinary Overworld with
server `bed_works`, empty confirmed hand, and a complete nearby observation
limited to known harmless entities and observed players. Generic object/entity
classes (which include explosive entities), unknown rows or lost coverage
leave the bed unavailable.
No look, move, teleport, synthetic placement or command to change world time is
issued. Re-entry while sleeping and reuse of a consumed probe are rejected.

The single physical owner reserves the existing effect journal before issuing
one bound bed interaction. The independently accepted same-actor sleeping pose
and exact bed location must be observed after the ACK. A later same-actor
standing pose is the wake witness, either natural or after one bound release if
danger is observed or the local wait expires. ACKs and occupancy by another
player are not results. Missing or incompatible evidence retains HOLD. A
successful result attests to sleep and wake, not recovery, completed dawn, or a
qualified survival behavior.

The connected Root can still observe while the action runs. The optional
[short DREAM](v02-c2-dream.md#confirmed-sleep) is a separate cognitive Root,
not part of the operation or wake cadence. Runtime tuning and real Paper
verification remain open.
