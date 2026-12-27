# C exploration: approach a passively observed animal

Perception is evidence; it does not create a Skill or a goal. A Native-backed
ordinary walk offer may include the optional `destination.subject` for a sheep,
pig, cow, chicken, horse, rabbit, or donkey. The fields are a received Native
entity ID and its server birth sequence. They never add coordinates, commands,
an operation, or targeting authority. They do not enter the model's input;
the usual fixed point and species can be displayed. Other animals, players,
untyped entities, and block goals do not acquire this motive.

The same-world, same-body stationary start already requires a verified short,
dry, collision-free lane. The original positive nearby or correlated LOOK fact
must still match the same Native incarnation and observed cell before first
START; at most 64 Native sequence advances and 20 monotonic seconds before
START. A stale proposal is retired, not repaired in place. A model-supplied ID
or coordinate does not create this proof. Within the existing two-block
arrival area there is no approach offer. Unreadiness or threat suppresses it,
including current damage without a known attacker.

Schema adds `exploration:APPROACH_ENTITY:self` at the existing normal walking
strength (0.06), without a hunger requirement. Capability admits it only with
the matching currently usable Body MOVE; it replaces the duplicate ordinary
MOVE toward that subject, not a second movement candidate. A bounded
observed-change VERIFY keeps its existing precedence. Regional OPEN_VIEW can
still provide its usual distinct LOOK and independent exploration. Neither
the L1 selector nor the Body must choose or execute an approach. Only a
settled, observed arrival at the fixed point marks the subject as approached
for this Body generation and server incarnation. DEFER, another choice,
withdrawal and incomplete movement do not mark it. The ledger saturates at
256 without evicting previously approached subjects during that life.
Other real observations and normal exploration remain valid.

After selection the ordinary EXECUTION/LIVE MOVE revalidates its binding.
If the pre-execution check loses a candidate, one normal re-selection may
use a currently eligible alternative. The same invalid target is excluded
from that one re-selection, even if its observation token was refreshed.
For approach this excludes the same animal or the same fixed destination.
Another failed check cannot chain this recovery; without an alternative it
does not create a new inference or modify an independent observation wake.
A fresh token updates the binding but is not alone a new approach motive.
Once the first START is accepted, it is **one fixed observed point**, not
continuous pursuit. The Native drive keeps walking only while each short
forward strip remains safe, without stopping at every strip boundary.
A single STOP and stationary readback establish arrival near the same point,
not that the animal is still there or that an interaction succeeded.
Withdrawal at the read-only first probe produces neither a START nor a MOVE
reservation. A later invalidation cannot turn an already prepared WAL record
into success; the ordinary release and settlement rules still apply.
There is no new executor, pursuit, path planner, unsafe step, timer-driven
inference, or network command type.
A near-static water/plant/terrain or hazard guard is not relaxed by the
subject tag. Unbranded legacy points and old WAL representations are unchanged.

## CPU reproduction

Run the Python tests with the Python 3.12 test environment and the expected
Node 22 + locked Mineflayer 4.39.0 modules already installed in an isolated
checkout.

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:.:tests python -m pytest \
      tests/test_v02_c_approach.py tests/test_v02_c_move_destination_runtime.py \
      tests/test_v02_destination_move_wire.py tests/test_v02_c_walk_runtime.py \
      tests/test_v02_c_explore_runtime.py tests/test_v02_look_question.py
    cd adapters/mineflayer
    node --test v02_destination_walk.test.mjs v02_walking_clearance.test.mjs

The Python integration uses the real Runtime, Native message codec, LiveBody,
and SQLite with a deterministic transport/model. The Node cases independently
exercise the actual geometry and iteration logic. No Paper, physical PC,
or real Gemma inference is used.
