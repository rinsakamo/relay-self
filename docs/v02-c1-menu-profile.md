# Menu capability opt-in (isolated DEV)

Menus remain disabled by default. Configure an explicit isolated
`minecraft_dev` section and include all five operations
(`OPEN`, `CLOSE`, `WITHDRAW`, `DEPOSIT`, `TABLE_CRAFT`) in its ordinary
operations list with `"menu_view": "paper_container_v1"`. The existing
budgeted llama.cpp, dedicated loopback port, journal initialization and
start-arm requirements remain unchanged; no new environment is provisioned
by this setting. Partial or implicit menu operation profiles are rejected.

Before a separate approved live trial, deploy and configure the pinned
Paper container companion described in [the proof contract](v02-c1-menu-readback.md)
for the actual actor UUID and port. Nothing in this profile installs a plugin
or guesses its availability. Without exact server-backed current readback,
the relevant operation remains unavailable or HOLD, not a locally assumed
effect.

The runtime selects only currently witnessed exact offers. The historical
v1 prefilled-grid/dirt receipt format is retained for decoding, but a chest
transfer without current ownership proof is not admitted. There is no
special fixed dirt transfer or fixed stock quota in the Body.

## Extended menu proof (separate explicit DEV opt-in)

Use the same five operations and set `"menu_view": "paper_container_v2"`.
Extended capability is never enabled by ordinary trial defaults.
The v2 Paper companion verifies the same numeric menu/state/generation and
actual holder, including the server-carried stack. It is read-only and is
compiled against the same pinned Paper 1.21.8 build 60 archives.

Body transfer offers are exact current registry-backed item/slot/quantity
observations with current holder, ownership (for a chest) and capacity
checks. The Self's ordinary reserve preference or explicit outstanding
material quantity determines whether to present a particular observed
transfer. Neither a nearby chest nor an absent inventory record establishes
ownership, need, future retrieval or a zero current quantity. Furnace
input/fuel/output are role-qualified production transfers, not storage
preferences.

For a positively empty workbench grid, a fully observed input inventory
and an exact supported registry recipe, TABLE_CRAFT may load a single
recipe and extract the correlated output. The click sequence owns a
single normal physical reservation, uses the actual server menu and
state at each click, checks exact cursor, slots and holder after each
mutation, and requires the selected recipe's exact output plus complete
before/after player inventory deltas. After any first write, a partial,
cancelled, or unknown result is unresolved and cannot be called a confirmed
no-effect or replayed. The v2 proof is not a confirmation that actual
Paper/WSL interaction succeeded. No villager trade is issued: the pinned
select_trade packet lacks the menu ID/state correlation required to safely
arm a one-trade execution. Read-only merchant receipt remains separate.
