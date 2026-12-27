# v0.2 C: bounded personal USE and UNUSE

[CP14](https://github.com/rinsakamo/relay-self/issues/1152) separates the
USE/UNUSE families from body Actions. This DEV slice implements normal
`EQUIP` and `UNEQUIP` decisions for plain leather and iron headgear only.
It does not reuse EAT's internal held-item operation or open a container.

Enable both `"USE"` and `"UNUSE"` in the existing isolated
`minecraft_dev.operations` list, with the normal armed localhost 1.21.8
configuration. Old configurations remain unchanged. Only an empty head slot
offers EQUIP (iron before leather). UNEQUIP needs worn plain leather,
a carried plain iron replacement and a distinct confirmed empty storage slot.
It never removes iron or special headgear. Moving from leather to iron takes
two ordinary decisions; either decision can be deferred, and no follow-up
is queued. The adapter only targets the head and main storage slots 9–35.
Hotbar clicks (which can internally wait after digging) remain read-only, and
there is no drop command.

The one native owner binds the exact source and destination to its current
before-probe. Each of the two standard Mineflayer inventory clicks is fenced
by the accepted body/window; a changed slot, cancelled current request or
native shutdown cannot start the next click. A full authoritative player
window confirms the same count-one item at the destination, absent from the
source and no cursor item. Runtime cancellation sends one exact before-probe
release ahead of the terminal shutdown. Once received, the owner aborts
its pending full-window read and sends no further click. A click sent
earlier may already have changed the cursor; cancellation does not undo or
replay it. The shared player-window reader's no-op query and deadline are
cleared locally on reply, native end, or cancellation. The WAL is reserved before dispatch;
missing or contradictory proof stays unknown/HOLD, without replay. Fixtures
exercise the pinned 1.21.8 inventory code via a dummy packet transport and
the normal Python SELECT/DEFER and journal. Paper and Gemma are not run here.

## General player armor profile (Stage C)

The normal equipment opt-in now uses a full player-window armor view rather
than head-only codes. Minecraft's four known armor slots and plain vanilla
leather, golden, chainmail, iron, diamond and netherite items are defined once
in the shared Minecraft profile (the material order is a conservative
provisional upgrade preference, not a combat optimization claim).
Capability's existing USE/UNUSE Skills expose one exact role/item/storage-slot
target, with the same deterministic typed offer checked against Native's
witness. No item-specific Skill or dynamic schema. The body uses a distinct
generic armor effect and validates the exact registry item, current same
player window and full readback for both clicks. Other roles require no new
handler; existing legacy head-only observation/receipt forms remain decodable.
Main storage slots9–35 only. No hotbar writes, occupied destination swaps,
degrading/removing arbitrary decorated or modified equipment, tools, shield,
elytra, enchanted equipment, external containers, or cross-window actions.
A complete exact two-slot response is the only success condition; after first
dispatch no-effect cannot be inferred from later failure.

CPU witnesses cover all four roles with pinned inventory plugin, malicious
or stale input, ACK-only effects, typed role/item/slot proof, and actual
ordinary Runtime/WAL multiple equipment choices. Live game qualification
is not implied.
