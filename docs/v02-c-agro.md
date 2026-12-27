# C agriculture: sow and harvest one vanilla wheat plot

For the pinned 1.21.8 dedicated local Minecraft DEV body, explicitly add both
`SOW` and `HARVEST` to `minecraft_dev.operations`. Existing settings still
advertise neither. There is no automatic tilling, switch to a different seed,
pickup, or crop generalization.

Reproduction can offer SOW from a currently loaded, ray-checked adjacent air
cell over farmland when the Self already holds ordinary wheat seeds. Acquisition
can offer HARVEST from genuinely mature wheat when the Self has none in its
storage. Both are normal finite SELECT options and DEFER remains available.
A reachable field can be observed at rest when its crop's server update arrives.

Both effects use the normal per-Self SQLite pre-dispatch reservation and single
native action queue. SOW sends one ordinary use-on-farmland input and requires a
server-applied wheat age-0 update plus exactly one fewer seed in the same held
slot and player inventory. HARVEST sends only the instant break start for
zero-hardness mature wheat and requires server-applied air at the matching cell
with supporting farmland still present. Crop removal is not a gain in inventory.
A local prediction or receipt alone cannot settle either effect.

The original preflight position, body, level epoch, and exact cell remain bound.
Cancellation, loss of scope, ambiguous/contradictory transitions and incomplete
readback cannot prove a physical outcome or authorize retries. Soil type and
crop identity cannot disappear and reappear during the attempt. Valid subsequent
wheat growth does not invalidate a witnessed sow.

Verified with CPU Runtime/SQLite fixtures and pinned protocol/data with a
scripted transport. A live isolated Paper test is still needed.
