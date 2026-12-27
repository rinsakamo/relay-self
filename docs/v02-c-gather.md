# One observed oak log (C, isolated Minecraft DEV)

The initial ATTACK-family `DIG` and ACQUIRE-family `PICKUP` concern one
material, oak logs. They both form ordinary SELECT options from currently
accepted WorldBody observations only. They do not introduce a goal for more
than one log, a general pruning policy, a new action scheduler or a different
movement authority. Goal weights are provisional, not balance evidence.

For an isolated 1.21.8 `minecraft_dev` with normal profile/budgets, add
`"DIG"` and/or `"ACQUIRE"` to its existing explicit operations list. That
selects the appropriate native gathering mode; the historical modes do not
automatically gain this capability. Create the normal per-Self physical
journal through the existing owner. The configuration does not authorize or
launch a real server or trial by itself.

* **DIG** selects one loaded, currently ray-observed oak-log cell, within
  bounded reach. The native owner rechecks the exact probe, current actor,
  survival mode, grounded stance, current hand, and the same visible block.
  It admits at most one bounded Mineflayer dig for that witness. The existing
  SQLite `effects` row is durable before send and shares HOLD with MOVE and
  the other checked effects. No settle/retry on rejection, lost response or
  unconfirmed result. A target-local timeout, body loss or context cancellation
  stops only the bound active dig; its STOP is not mistaken for successful
  removal or replay authority. An authoritative replacement with a different
  non-air block state cancels a pending dig before its delayed FINISH can
  apply to the replacement. Target/actor column unload and forced relocation
  revoke only the active dig without waiting for a future physics tick.
* Success means a matching native acknowledgment and an accepted post-action
  probe containing a newer **server** block update of the exact cell to air
  in the same native level/epoch/body. Mineflayer 4.39.0 predicts air locally,
  so neither its completion promise nor a local air read can prove this
  outcome. This reports the observed transition after the attempt, not sole
  server attribution or that a drop exists.
* **PICKUP** watches one eligible, already-near typed oak-log drop under
  vanilla collision rules. It sends **no game action** and creates no
  unresolved game-effect WAL row. Only a fresh native collection of that
  exact drop incarnation by this actor plus the corresponding inventory
  increase can confirm it. An earlier pickup, same-name inventory change
  alone, another player, ID reuse and disappearance alone do not confirm it.
  Timeout is unconfirmed, not a new action or a pickup retry. This slice
  **does not approach drops**; ordinary routes do not get a new exemption or
  a second movement authority. Passive inventory updates outside a selected
  operation can be used as inventory facts, never as a credited earlier run.

The test suite uses mock cognition/transport, real local SQLite, the native
owner logic and synthetic server packets. No Paper, model, or real-world
qualification is claimed. No generic mining, ores, tool selection, loot
plans, Resource Goal tuning or acquiring distant drops is inferred.
