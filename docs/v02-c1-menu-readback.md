# C1 menu proof (opt-in, not an ordinary physical Skill yet)

The previous single-screen chest proof could not bind the menu's numeric ID
to the actual server-side selected block. The new **read-only** Paper companion
compiles against the already pinned Paper 1.21.8 build60 server jars. It has no
socket, commands, inventory writes, privilege changes, forced chunk loads,
automatic installation or player-name lookup. Configuration must be an isolated
loopback Paper port, one explicit actor UUID. The actual current
`CraftPlayer.getHandle().containerMenu` object and `containerId` /
`getStateId()` are the evidence, not a generic window title. Current Bukkit view
identity, reachability, same actor/world, actual loaded source, cursor and all
menu slots are checked. A new open/close/object gets a new generation even if
the numeric menu ID repeats.

- Single chest: ChestMenu's actual ChestBlockEntity equals the existing loaded
  block in the actor's world, not a generic fake inventory or double chest.
- Workbench: CraftingMenu's actual ContainerLevelAccess points to a loaded
  crafting table within reach; empty access is not evidence.
- Merchant: current actual AbstractVillager and its trading player equals
  this ServerPlayer. Read its bounded first 16 current adjusted quotes (costA,
  optional costB, result, uses, out-of-stock), not base prices or guessed trades.
- Closure: a matching server InventoryCloseEvent for the previously proven
  menu followed by a query of actual current inventoryMenu. A local close
  event/ACK is never sufficient.

The existing Minecraft connection carries a fixed versioned bounded read-only
receipt. No caller-supplied cell or entity can instruct the plugin to fetch
another world object. Node's opt-in `menuReadback` checks the current window
object and its local generation, exact server UUID/id/holder/world, slot
layout, local post-application inventory, raw stateID, current scope, nonce
and server generation. It handles the pinned initial merchant window_items
before open_window, once in the same actor/scope. Stale, missing, replacement,
foreign, unqualified item and cursor, or conflicting state all invalidate.
A future physical owner must call only after the corresponding raw opening
and applied inventory, not from an early windowOpen callback.

`witnessedChestTransfer` and `witnessedWorkbenchCraft` compare exact
before/after server receipts for one whole-stack passage or one registered
recipe extraction. These are evidence predicates, not Action/WAL permission
or proof of attribution by themselves. Require execution correlation,
reservation, exact target and no intervening operation, same server holder
and positively attested closure when integrated. Trade quote is read-only:
actual price and inventory result/counterparty operations remain to connect.
Do not treat these predicates as a way to authorize direct clicks or bypass
current physical HOLD/no-effect rules.

Validation: compile exact pinned inner/outer Paper SHA with
`adapters/paper_container/build.py ... --verify` (same offline compiler as
home companion). Java-generated wire vectors are consumed by actual pinned
prismarine-windows layouts in `v02_menu_receipt.test.mjs`; CPU before/after,
closure, early order and negative controls. The exact JVM methods were
independently checked from the pinned class bytecode. No Paper server, game
or network was started. The original companion and decoder are a testable foundation. Current isolated CPU integrations of OPEN/CLOSE/DEPOSIT/WITHDRAW and extended 3x3 TABLE_CRAFT are documented in [menu profile](v02-c1-menu-profile.md). Villager EXCHANGE remains read-only/unimplemented. None is live-qualified by the offline codec tests alone.
