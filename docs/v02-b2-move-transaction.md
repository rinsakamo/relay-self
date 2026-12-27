# B2 bounded MOVE transaction (DEV)

`LiveBody` integrates the low-level transaction with ordinary selection,
Execution and Perception through a single native reader. The only configured
source is the opt-in, one-use adjacent footing below. An injected
[C1 shelter source](v02-c1-return-margin.md) needs independently witnessed
current destination evidence and cannot be combined with it.
Never connect a second transport reader or issuer.

1. An exclusive native owner obtains the current correlated observation for the
   same Self and native attachment. It commits a SQLite `PREPARED_UNRESOLVED`
   row using FULL synchronous writes before a 200 ms pulse is sent.
2. The new optional directional pulse is self-releasing in the Mineflayer child.
   Existing unbounded legacy command formats are unchanged. Timed control only
   accepts an alive synchronized spawn; a raw respawn is not permission. The
   timer is a Node event-loop safeguard, not a hard-time guarantee if the child
   stalls. It never establishes STOP confirmation by itself.
3. Send STOP once even if the START acknowledgement is lost. Closure requires
   matching native start/STOP acknowledgements and correlated 3D observations
   spanning two windows of both eight reported World ticks and 400 ms local
   monotonic elapsed time. Frozen World time fails closed; time jumps cannot
   shortcut the elapsed-time fence. This is not a direct physics-tick attestation.
   After START ACK, the host requests release after 100, 150 or 200 ms,
   depending on observed distance; cancellation skips the wait. Very near
   the target, the child also requests sneak. These are CPU-tested requests,
   not measured gait, duration or accuracy guarantees. A movement amount
   is not proof of arrival or Paper-level causality.
4. Unknown, missing/repeated identity, foreign frame or failed persistence
   remains held across process restart. Motion during settling normally holds,
   except when an independent correlated current Native observation with all
   movement controls released, no queued jump and no active pulse proves
   cessation for the exact applied STOP. The original reservation is archived
   as UNKNOWN (`CONTROL_RELEASED`), not settled arrival. A later linked read
   retires the old grant even if the body is still displaced; only a subsequent
   independently qualified stance may admit another ordinary MOVE.
   The journal is provisioned explicitly and never recreated in its open path.
   Do not place a second issuer on a World with a possibly unresolved legacy
   owner. This slice provides no automatic reconciliation or retry.

CPU tests use a synthetic transport and real journal readback, including a
separate DB read before START, cancellation, replay, wrong acknowledgements
and drift. Node fixtures verify timer expiry and explicit release. Actual
Paper integration on this revision, an isolated DEV grant, waypoint
arrival and the other operations are not qualified here.

Progress is relative to the last matching preflight, not the stale selection.
After the STOP acknowledgment, a bounded transition admits up to 0.40 blocks
of coast in 500 ms, followed by at most 0.06 blocks cumulative drift. Any
movement resets both quiet windows. Settling is capped by 60 correlated
probes and a 3.5 s deadline; uncertainty never causes a new issuance.

## One adjacent step on ordinary startup

This is an isolated, opt-in DEV capability, not permission to launch a server.
Use a new disposable Self with an explicitly approved loopback world, a
dedicated bot and an independently verified [llama.cpp profile](v02-b1-think-wire.md)
plus [observed budgets](v02-b1-observed-budgets.md). The minimal WorldBody
part of that configuration is:

```toml
world = "minecraft_dev" # top level, before any sections
backend = "llama_cpp"

[minecraft_dev]
isolated_dev = true
port = 25579
username = "RelayTrial"
operations = ["MOVE"]
move = "adjacent_once"
chat = "off"
```

Provision the journal only at normal Self creation. The local Launcher
requires `--arm-isolated-dev` at start. Neither a config file nor Console can
arm a session by itself. No previous displacement or teleport is required.
There may be **no offer**: the observed player must be alive, grounded, still,
facing a cardinal direction and within 0.1 blocks of its cell center on each
horizontal axis. A loaded ordinary floor, clear feet and head in that cell,
the forward cell and one overrun cell, and an empty bounded nearby view are
required. Mode, movement modifiers, dimension, actor generation and lane are
rechecked. This is a small flat-lane check, not proof of safety.

The first eligible native observation binds a single `step:<source sequence>`
for that attachment. It is not a shelter or ReturnMargin estimate. Ordinary
L1 can defer; it cannot choose coordinates. Only a matching current probe,
reservation and immediate native recheck allow one forward pulse. Losing
the bound site permanently retires the proposal and requests local release
if active. Local release does not substitute for STOP or journal settlement.
An independently settled stop with a lost target is UNKNOWN, not arrival.
Arrival requires final horizontal distance to center at most 0.45; progress
requires positive forward travel and less distance than the matched probe.
No automatic retry, second target or next waypoint follows.

Locked-plugin and CLI tests use synthetic events and measurements, not a
live trial. A real run still needs its own bounded authorization and evidence.

## Separate planner

`rememberFooting` in `v02_route.mjs` is a CPU-only proposal for returning to a witnessed
footing on known, loaded terrain. It limits work to 8 steps, 96 nodes and
768 block reads; it never digs, places, issues controls or accepts arbitrary
coordinates. A visit is not a safe-home assertion. There is **no** route-to-
control grant or automatic waypoint traversal in this DEV mode.

## Decision time: walking on ordinary ground

The isolated `observed_steps` setting now advertises one weak ordinary MOVE
without requiring Self to discover a floor object. Steps remain opaque local
operation handles in the existing ledger and runner, not knowledge that Self
must obtain. A readable short direction and its optional observed subject
are sufficient for the ordinary decision; LOOK and DEFER remain normal choices.
A successful LOOK returning zero entities is not absence evidence and does not
block another independently qualified MOVE.

For normal walking the Native owner checks the full short swept envelope on a
current loaded level, including feet, head, support and registry intersection.
It considers forward, left, right and back relative to actual facing. The
ordinary walk classifies registered block states by their current shapes: dry
empty shapes clear feet and head, and a full-width top face at the same height
can support the body. For example, leaf litter and one layer of snow can clear
the lane, but cannot support it. A dry top slab can support its top face; a
lower surface cannot. Different height, gaps and unreadable or inconsistent
states never grant a step. Extra exclusions cover liquids and waterlogging,
heat/contact hazards, portal or contact triggers, and blocks with special
motion such as ice, slime and climbing aids. Collision alone proves none of
these are safe. Each active pulse still rechecks its exact swept cells.

This does not change legacy route modes, the flower set used by Perception,
or the independent read/stop/settlement contract. Unknown or blocked directions
do not prevent another qualified direction. Without a concrete site, prefer
forward and demote already walked cells and the immediate reverse. In that
case one qualified short step is still the complete exploratory MOVE, and a
new step requires a new selection.

### Fixed destinations within the same MOVE

In `observed_steps`, a nearby or correlated LOOK observation of a supported
animal, trunk or chest can suggest a fixed site. L1 selects it once. The
same body checks the bound site and first lane again at START, then retains
the observed point even if the animal moves or leaves ordinary perception.
The model cannot supply arbitrary coordinates and the Body does not chase.

The destination-only Native drive keeps normal walking control active across
ticks in the initial checked direction. It rechecks the short swept corridor
from the current pose every physics tick, including dry support, feet/head,
collision/registry and current threat. It clears controls when it reaches
the arrival area, an obstruction or unknown ground is ahead, or stance,
identity or progress is lost. The independent child watchdog caps control at
15 seconds even if Host reads or ticks cease. This is continuous local
walking, not a global route planner: move requests that would require an
unsafe turn, a height change, detour, dig, swim or jump stop instead.

Read-only status probes do not replace the START witness. Native release or
a status never substitutes for the same-body STOP ACK and two stationary
windows. One Run has one START, one STOP, and one durable WAL transaction.
Arrival is confirmed only with the observed settled position at the original
height, within two cells of the fixed point along both horizontal axes.
Blocked, unknown, interruption, lack of progress and deadline are distinct.
Unconfirmed transport/STOP/settlement stays HOLD. No active drive exposes a
second MOVE to SELECT and no model request is needed to continue walking.

For targetless exploration/QUESTION inspection the existing short MOVE
still applies. Once its STOP and WAL settling are verified, the linked read
retires that exact grant even if no new direction is available yet. A later
new safe snapshot can open a normal MOVE candidate independently; an old
grant or read timeout never authorizes a retry. The legacy `adjacent_once`
and C1 return contracts remain separate. CPU tests do not certify Paper
behavior.
