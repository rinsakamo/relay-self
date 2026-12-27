# C1: local observation and independently witnessed return (DEV)

## Read-only production entry

In the explicitly isolated Minecraft 1.21.8 DEV configuration,
`life_view = "v1"` under `[minecraft_observe]` or `[minecraft_dev]`
enables two facts through the existing single Mineflayer reader and Perception.
Omission leaves the B stream unchanged. This switch does not grant any effect.

- **Daylight** is unavailable at each new body until a qualified server clock
  arrives. Native emits a time observation on phase or coarse time change
  (200 ticks), rather than causing a decision on every tick.
- **BedReachable** concerns only an unoccupied head of the bed on the current
  loaded three-block sightline. The locked Mineflayer ray must not skip
  unavailable cells. Changing to a different level of the same dimension
  type invalidates previously loaded columns; both the eye and the hit
  column must be freshly loaded. No sighting proves neither global absence
  nor sleep eligibility. A bed is deliberately not a saved home.

## Optional Paper readback

`life_view = "paper_home_v1"` retains the two facts above and consumes one
private, fixed readback on the same Mineflayer connection. Run only in a
separately prepared, disposable, IPv4-loopback Paper 1.21.8 build 60 world
on a non-default port. Do not install the plugin in the normal game world.
No new listener, command, permission, automatic installation or World write
is provided.

Build (offline with Java 21 compiler, the exact paperclip and its expanded
server archive; no server startup by this command):

```sh
python adapters/paper_c1/build.py PAPERCLIP_JAR EXPANDED_SERVER_JAR OUTPUT_JAR --verify
```

For a trial, place an oak-plank block below the designated pad in that isolated
world and provide the full feet cell rather than the block's location.
The manually installed plugin JAR uses the following isolated Paper
`plugins/RelayC1HomeReadback/config.yml`:

```yaml
player: "<canonical UUID of the dedicated bot on this server>"
level: "minecraft:overworld"
feet: [X, Y, Z]
```

Use the current Paper level's resource key. The coordinates are scope for a
server-side read, not data sent to the decision model, a known travel route,
or an action grant. No working config means no readback. Enable the same
mode on the explicitly isolated Relay configuration; a regular bed, spawn
on the pad, teleport or an old visit cannot establish it. Walk into the pad
normally. Paper must see that visit, then confirm actual current actor/body
and standing geometry in a MARK read and a separate CURRENT read. Leaving the
cell or invalidating the body/visit withdraws that readback. The adapter
binds the expected native actor and the most recent one-shot read to the
returned player UUID, entity ID and feet cell. Missing, stale, mismatched,
unusable or unavailable evidence is UNKNOWN. An accepted reply only
attests the current pad on that observation; subsequent frames may
withdraw it. It does not certify a roof, absence of enemies, future safety,
or return capability. This mode is not an independent movement source.

The existing local `inspect perception` readout reports `current.at_shelter`
from the latest accepted body observation for that Self and session. It is
`null` if the body or its current evidence is unavailable; it does not
alter selection or authorize movement.

## Read-only adjacent pad probes

In an isolated `minecraft_observe` world, `paper_home_return_v1` uses the
same actor-bound Paper CURRENT receipt to remember one pad for that Native
body. The existing Native observation/probe snapshot re-reads local loaded
columns and a standable pad; a forward estimate additionally needs matched
heading, normal standing gait, and a clear source, pad and overrun. A body,
level or forced-position change invalidates registration. Missing chunks
or changed support cannot reuse the old pad observation. No coordinates
alone, movement ACK, or STOP establish presence. The old `paper_home_v1`
remains unchanged.

`native_probe_return` feeds the current readback and the separate measured
time into the sole `ShelterReturn` source. A DEV trial owner can pass the
same Self's scoped settled-MOVE record as `NativeReturnBinding` to the
existing `cli.config` / `cli.launch` path. TOML alone is not authorization:
the isolated arm, normal model budget, same Self's journal, current probe
and native STOP still apply. This return-only binding permits only MOVE, not
ordinary adjacent exploration or chat. A real test still needs a genuine
same-body visit and a subsequent outside stance in the scoped World. Old
travel records, spawn, and teleport do not provide those observations.

## Return authority

The injected return-only route seam is separate from the configured B
`adjacent_once` operation. The Python adapter accepts the exact same
world, level, native session, current actor incarnation, observation sequence
and (on a probe) request ID. An independently read, registered **currently
usable** destination and an actual current presence judgment are mandatory.
A planner's remaining distance, guessed coordinate, prior visit, bed,
ordinary spawn or forced position never stamps arrival. Missing/revoked or
inapplicable evidence is UNKNOWN without carrying a result forward.

Travel time is independently supported by observed travel on the same route.
For an observed outside position, a qualified current clock and this travel
estimate produce the existing projected ReturnMargin (0–20). The producer
supplies one dusk boundary and time unit; dusk is rounded down and travel
up. ReturnMargin is an estimate, not presence or a successful move. Without
it no return is issued. With it, the normal Goal/Skill and the existing
MOVE preflight, journal, STOP and settling still apply. A return whose
distance shrank may have made progress, not arrived.

For one forward cell, the C1 owner can build its existing read function with
`adjacent_readback`. It joins a fresh registered-site read and independently
observed matching forward clearance with the same scoped starting stance
and pad in one earlier settled MOVE. `settled_adjacent_timing` reads the
existing per-Self journal without rewriting it; its owner supplies that
recording's verified World and level scope. A later attachment in the same
World may reuse the **duration estimate only**. It still needs the current
actor's own readback. The before-to-settled game tick difference includes
settling. Missing, mismatched or out-of-scope samples do not supply a return
duration. A change within the
same return-risk band does not renew a failed move.

An isolated C1 regular-entry exercise can additionally use
`move = "home_corridor"` with the same `paper_home_return_v1` view.
Only an explicit `NativeCorridorBinding` in the armed DEV launcher can use it.
The previous return-only binding and the B2 `adjacent_once` modes remain
exclusive and unchanged. The corridor is one straight line of four currently
loaded and unchanged flat cells, including overrun on both ends; no target
coordinates or yaw commands are accepted. The single Native pulse and the
same owner, WAL, STOP and quiet-settlement proof are used for all three legs.

1. An ordinary bounded forward step is offered to the front. Spawn in the
   destination, a failed move, a teleport, bed or old receipt cannot advance.
2. After the MOVE settles and the same actor really registers the pad via
   Paper MARK/CURRENT, offer one ordinary step backward to the traversed cell.
3. After that independent current outside position and known pad are observed
   and the backward MOVE settles, use its measured time as the estimate for
   the reciprocal step, pending a fresh current actor, clock and lane read.
   An ordinary return candidate still needs an applicable ReturnMargin.
   Only current registered pad presence corroborates return arrival.

Rechecks bind the action to the appropriate leg, exact probe and current
actor. Each leg uses the existing 200 ms timed WALK cap with the same STOP
and settling; the departure and return use a reciprocal corridor rather than
the near-center-only estimates from the earlier readback. Losing the geometry
or live scope invalidates this one-scene exercise without retry. A positive
settled result cannot rearm another leg after return.
A real run from scratch with all three decisions made by the model takes
at least three genuine SELECT calls, not the prior two-call trial scope.

This addition is CPU-tested with fixtures, not a qualified live trip. The
ordinary local footing search is planning only. Independent current site
evidence distinguishes arrival, progress while outside and UNKNOWN when
evidence is withdrawn. An exploratory `MOVE` into a pad can witness presence
but is not a return-goal action. Sleep and general navigation remain unverified.


## Bounded ordinary-World return from a locally observed sleep

The normal `observed_steps` + `sleep = observed` path remembers one local
bed-area standing cell only after the authorized same-actor sleep has been
observed at its bed and wake has subsequently been observed. A sighted bed
or a successful request alone does not register this anchor. The original
standing cell must have had full, loaded support and head/foot clearance;
the bed head/foot, occupation, support and body/world/level/epoch scope
are reread before offering any return. A lost/replaced/unknown bed or floor
does not qualify, and death, respawn or attachment close clears the anchor.

At dusk/night (current game time 11000..23458) a currently usable previously
slept-at place within 16 horizontal blocks and one height level can expose an
ordinary low-strength return motive (0.25), using the existing fixed-place
MOVE and CPU navigation, with an exact destination standing cell.
No model-supplied coordinates or new effect exist. The qualified home occupies the primary fixed route, and ordinary same-subject
approaches independently expose observed food/material drops and animals in
the same frame. Their Goal and selection priority remain in Self,
not a stock or hunger decision in the adapter.
L1 may defer; threat and the existing body/witness/WAL/STOP conditions all
remain in force. Path failure/unknown does not assert arrival. A lost bed also withdraws
any success between the physical arrival and the final linked read; unloaded
observations withhold any grant without forgetting the local witness. The bounded
local memory is not a roof/protection assertion, independent travel-time
measurement, cross-session persistent HOME, or autonomous base construction.
Far/unloaded return, durable world identity and food stock/storage
need separate work. The Paper return margin witness is unchanged.


### Historical sleep-site knowledge

A correlated normal SLEEP success (current matched bed, actual sleep and
later wake, same owner/level scope before and after) contributes a typed
`shelter` experience to the existing Memory index. The owner-only runtime
inspection `home_history` returns at most two previous-session bed
locations for the same Self and level-name hint. They are labelled
`PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN`; the level name is not a stable
World identifier. This is historical knowledge only, not a walk target,
shelter assertion or permission. No saved old route is sent to Native;
the current local HOME still requires a presently witnessed sleep and wake.
If scope evidence is missing, no indexed location is invented, but the
original Continuity experience remains saved as before. Old unscoped
records are not backfilled.

If a currently safe, exactly observed ordinary SLEEP candidate has the
same bed cell as one of those remembered sites, its normal SELECT option
may carry a remembered-bed hint. This is a match to present bed geometry
and current Body eligibility only; the historical World identity is still
unknown. A missing, unsafe or different current bed carries no hint.
The existing sleep need, strength, physical permission and rechecks are
unchanged. No remembered coordinates create a MOVE or RETURN_HOME target;
fresh witnessed SLEEP and wake establish the local home again.
