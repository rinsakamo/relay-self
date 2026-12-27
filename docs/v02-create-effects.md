# v0.2 C: first Minecraft CREATE skills

The CREATE family (#1152 CP14) exposes ordinary `CRAFT` and `PLACE` options.
This slice supplies one vanilla player-inventory recipe (`oak_log` ×1 →
`oak_planks` ×4) when no oak planks are carried and one placement of a carried
oak plank at a known adjacent site. The site must be empty and above an
observed solid full block, with clearance and no nearby entity occupying it.
The site is an observed cell in the current level epoch, not a proposed
coordinate or proof of a shelter.

The adapter negotiates only the operations named in the existing
`minecraft_dev.operations` list (`["CRAFT", "PLACE"]` for both). They remain
off for existing configurations. Use the usual explicitly budgeted Backend and
`--arm-isolated-dev` for localhost Minecraft 1.21.8 DEV on a non-default port.
The ordinary L1 options include DEFER. A L1 or L2 response supplies neither
coordinates nor commands nor a recipe substitution.

The existing NativeChannel reserves the SQLite effect record before dispatch.
Both operations match a current same-body before-probe and a correlated
after-probe. A successful craft requires the exact pair of source/ingredient
and product inventory deltas from a full server window update, not the
completion of a client craft promise. Placement additionally requires a server
block update and confirmed oak plank at that same cell and one fewer carried
plank. Unknown or contradictory evidence cannot settle the record and retains
the existing HOLD/recovery rule. An unsettled craft cannot feed another CREATE
operation. A valid native shutdown takes precedence over command waiters,
revokes authority immediately, and closes the outgoing transport. Previously
issued effects without current evidence are kept unresolved, not retried.

The scripted CPU tests cover selection, DEFER, proof and HOLD. They do not
constitute a Paper/Gemma trial or demonstrate general recipes, crafting
tables, planning, building, or the HOME/SLEEP path.

A definite pre-reservation `STALE_TARGET` can leave the same work intent
available. CRAFT and PLACE may return to SELECT only after a newer Body
frame qualifies the same recipe or same scoped placement that lost
qualification. Unknown or already issued effects are not covered by this
rule and still respect HOLD.

A food target also may disappear in the final preflight before any
reservation. A `STALE_TARGET` with a confirmed inventory loss may be
reconsidered when a newer frame positively contains the same usable food,
even at its prior quantity. This is a fresh ordinary candidate, not a
replayed action. Unknown food, an issued-effect failure, and HOLD are not
such a requalification.

## Bounded adjacent construction extension

An observed full-collision supported wooden plank adjacent to the Self may
provide one additional PLACE site in the empty cell directly over it, one
level above the Self's current feet. The target and the cell above it must
be loaded and empty, the body grounded and clear, and the same material
and support rechecked before issuing any mutation. The existing top-face
ray, independently applied server block update, exact inventory decrement,
and scoped effect journal remain required. A crafting table remains an
ordinary ground-level placement only. Each material placement is separately
selected and settled; the adapter neither stacks automatically nor asserts
that a wall constitutes a roof, a safe shelter, or HOME. This vertical extension alone supplies no overhang or arbitrary Structure plan authority.

A current three-block-high full plank wall may also provide one side-face
attachment for a canopy at two blocks above the Self's current feet. This
bounded option requires actual loaded support, clear foot/head/target cells,
a sufficiently short grounded and almost stationary body, current sightline,
and at least one loaded standing exit. The side face and support are rechecked
before placement. The same scoped server update and inventory delta are
required as for every other PLACE. It does not autonomously build the three
levels, plan a house, or certify safe shelter, and does not register HOME.
