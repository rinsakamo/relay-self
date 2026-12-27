# B2 first slice: receive-only Minecraft WorldBody

Provides a v0.2 WorldBody adapter at
`adapters.mineflayer.v02_observe.MineflayerObservationBody` for repository-local
isolated DEV use. It uses the existing, pinned Mineflayer bridge and JSONL
decoder. It does not enable any physical operation or qualify the installed package
for this adapter.

- The caller must supply a dedicated isolated Paper world on IPv4 loopback.
  Loopback is a network constraint, not proof that the world is isolated.
- READY follows the first health-synchronized spawn from the attested native
  process. Its first frame reaches Runtime without polling or generating any
  action. The decoder retains native source-session and monotonicity checks;
  output is bound to the current Self and Runtime session.
- The adapter projects only current health, food and the two supported food
  targets. Health rounds down for the integer meter; out-of-domain values map
  to UNKNOWN, not an estimate. A missing bread/apple entry in a valid full
  snapshot means zero, without carrying old inventory forward. Other state,
  including threat and movement, remains UNKNOWN.
- Empty capabilities are intentional. The Launcher enables the bounded
  [same-connection recovery fence](v02-b3-body-epoch.md); the raw adapter
  defaults to refusing respawn. Unknown disconnects, malformed messages and
  unconfirmed release do not grant reconnect. Shutdown addresses only the
  owned child, with bounded TERM and KILL waits.
- For a normal stop, Runtime joins the observation reader before the
  process session reads the terminal JSONL. It sends one shutdown command,
  closes its input after the same stream's ACK, and checks native connection
  end, stdout EOF and exit 0 separately. The stderr `native_stop` record
  does not assert a Paper save or a Self save. Leave stdout to this reader;
  do not attach a second trial-only drainer. Failed attachments are retired
  without treating that cleanup as a normal stop.

Before MOVE or another physical operation, retain the existing §8/WB11
pre-dispatch WAL, receipt/observation correlation and STOP/release/settling.
Do not connect a real world just to test this projection. Tests drive the
normal Runtime with synthetic native JSONL; a separate isolated Paper/Mineflayer
DEV run is still required.

## Start the observe-only body from the repository

The launcher selection is explicit and uses the mock cognition backend; this
path does not need a GPU or load a model. It does not create or start Paper.
Start a disposable local/offline Paper 1.21.8 world on a separate port first,
with its own world directory and bot account. Configure only that target:

```toml
directory = "observe-dev-self"
world = "minecraft_observe"
backend = "mock"
soul = "Observe only."
backup_daily = false

[minecraft_observe]
isolated_dev = true
port = 25579
username = "RelayObserve"
```

Run from the repository root after installing the pinned Mineflayer adapter
dependencies. The adapter is still repository-local, not an installed-wheel
feature:

```sh
PYTHONPATH=src:. python -m relay_v02.cli create --config observe-dev.toml
PYTHONPATH=src:. python -m relay_v02.cli start --config observe-dev.toml
```

READY requires a native spawn. Healthy activation shows an empty
`supported_operations`. A launcher restart creates a new child, with no
reuse of earlier frames. Unsupported settings fail instead of falling back
to a mock world. No write-capable opcode is exposed.

## Separate opt-in DEV adapter

`world = "minecraft_dev"` requires exactly `[minecraft_dev]` with
`isolated_dev = true`, a dedicated non-default `port`, a dedicated `username`,
an explicit `operations` list, and `chat` set to `"off"`, `"receive"` or
`"reply_public"`. The list accepts `EAT`, `ATTACK` and `REST`. To include
`MOVE`, and only then, choose `move = "observed_steps"` or the original
`"adjacent_once"` fixture (see below).
Empty operations require a non-off chat mode. A start additionally requires
`--arm-isolated-dev` on the local CLI; Console cannot start/restart it,
and transport loss never retries this grant. Configuration is not permission
to use an existing world. No server or account is provisioned here.

- Receiving alone grants no reply route. Any enabled physical operation or
  public reply requires the explicit llama.cpp profile and observed budgets.
  Replies are visible to everyone on the isolated server; see
  [chat constraints](v02-b4-chat-binding.md).
- Physical mode provisions `world.sqlite3` only during explicit creation,
  bound to that individual. Opening never creates, resets or clears a
  missing, foreign or unresolved ledger. STOP, uncertain EOF, cancellation,
  or an acknowledgment alone cannot authorize a retry.
- EAT requires the currently selected hand to be known and the same food
  count and hunger through equip. A single-item decrease and observed hunger
  increase must corroborate the consume acknowledgment.
- ATTACK is limited to a current, in-reach game zombie, never a player.
  The observed entity ID **and** generation must still be bound. A separately
  observed post-acknowledgment hurt event needs the same actor, target and
  probe witness; this is scoped observation, not server-proved causality.
- REST issues no control. It requires a stationary, clear site; the measured
  interval may complete without recovery. Movement, injury, threat, loss of
  evidence or an admitted competing operation interrupts the wait.
- Each [observed forward step](v02-b2-move-transaction.md) requires a
  currently witnessed clear lane, a normal L1 choice and a fresh probe. No
  home, general path or successful movement is inferred from coordinates
  or an acknowledgment.

### Ordinary observed steps (DEV)

`move = "observed_steps"` opts into repeatable forward strides on confirmed flat
footing in the isolated World Body. `adjacent_once` still offers only one
source for the original fixture; the prepared home routes are unchanged.

Each stride is its own ordinary L1 choice (or DEFER), not a queued route or
an automatic retry. A stride is bound to the actual observed start pose, not
an assumed cell centre. The native checks keep the three-cell forward lane
and, where the player's footprint spans it, the trailing support clear. A
settled stride may progress without entering the adjoining cell; only
confirmed entry within the endpoint tolerance counts as arrival. The
existing 200 ms watchdog, before/START witness, durable reservation, explicit
STOP and quiet settlement apply independently to each stride.

Only after a committed settlement with at least 0.30 blocks of forward
progress does the current Body issue one read-only correlated observation
naming the previous, consumed step. The native owner requires its matched
STOP, the same live actor and local world, and new quiet, safe footing. It
allocates a different observation source, never rearms the consumed one.
Runtime publishes that source after the prior Body operation is released.
No fresh source, wrong correlation, or an unresolved stop does not grant
another MOVE. This is flat local movement, not general pathfinding, mining,
or a real-world qualification.
