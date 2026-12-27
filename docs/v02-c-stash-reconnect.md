# Requalifying a saved stash across reconnection (isolated CPU DEV)
The former positive PLACE lease is intentionally lost on unload, death and
connection change. A remembered coordinate or same dimension key cannot
identify a replaced container. The isolated Paper companion can now record
only the successful configured actor's actual single chest placement event
as non-gameplay persistent block metadata. Explicitly opt into this in the
existing companion configuration: preserve `player: "<actor UUID>"` and add
`stash_provenance: true`. Default false retains read-only behavior. This is
not an ownership/permission or inventory mutation API.
Marker validation binds actor UUID, stable world UUID, exact absolute cell,
and placement UUID. Actual current single-holder block entity and a fresh
extended receipt must match. A placement by another actor clears copied
metadata. Moving/renaming a chest's observed coordinate is not evidence;
old untagged chests are not retroactively certified. A tagged block with
copied world UUID and copied block metadata at the same coordinates is
indistinguishable from the same persisted world; arbitrary server rollback,
plugins that copy NBT, and administrative manipulation are outside this
isolated game evidence model. Metadata is written to the live block entity
only, never a snapshot inventory; it is saved by the existing world save.
The v4 chest-only receipt carries two UUIDs, checked only on current
Native receipt; v1/v3 legacy receipts remain exact. The host still sees
the ordinary MenuOwned positive observation only. No authority is
restored by memory, and stale/missing/changed current receipts do not write.
The current HOME independently has to be requalified (currently from
observed successful sleep); if it is unavailable the stash path is not
enabled. Exact physical slot, count, state, actor, generation, cursor
and WAL constraints are unchanged. Actual game restart/save and long-term
self-sufficiency remain untested. Offline pinned Paper compile, receipt
controls, and synthetic current Node menu effect tests only; no server run.
