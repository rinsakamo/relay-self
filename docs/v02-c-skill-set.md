# C ordinary Minecraft skills, isolated DEV

This setting adds the C path to the existing local isolated World Body, not a
new execution mode. It still needs the regular explicit CLI arm, a verified
llama.cpp profile/budget, and a dedicated local Paper instance. For example,
the capability part of an otherwise complete DEV configuration is:

```toml
world = "minecraft_dev"

[minecraft_dev]
isolated_dev = true
port = 25579
username = "RelayC"
chat = "off"
move = "observed_steps"
life_view = "v1"
operations = ["MOVE", "DIG", "ACQUIRE", "CRAFT", "PLACE", "SLEEP"]
```

MOVE offers repeatable observed forward strides, not general navigation. DIG
works on a current scoped oak log, ACQUIRE's concrete PICKUP only observes
Minecraft's automatic same-item collection nearby, CRAFT produces one
four-plank recipe and PLACE uses one supported observed site. SLEEP requires
a currently accepted safe bed and separate sleep and standing observations.
The local capability does not silently add missing amounts, rearm a stale
step, pick up a distant item or build a house. An observed quiet opportunity can
offer [IMAGINE](v02-c-imagine.md). Trusted sleep in the current SLEEP Run can
offer a bounded [DREAM](v02-c2-dream.md); it cannot delay waking.

There is no automatic recipe or six-operation macro. Current choices use
ordinary SELECT/DEFER. The shared native owner stays exclusive until its
current physical proof is complete; other C body choices wait without a new
queue, while observation/cognition continue. Existing REST remains
interruptible. A validated shutdown stops admission immediately. An
outstanding DIG can receive only its already scoped release; an unresolved
transaction remains unresolved, never successful from shutdown or ACK alone.

`tests/test_v02_c_skill_set.py` verifies joint registration, MOVE/DIG
co-offer and the six distinct ordinary runs in a single CPU Runtime with
the real SQLite journal and a scripted native transport. The native modules
and command ordering have their own CPU tests. This is not evidence that
Paper/Gemma complete the same chain in a normal playable world.

## Optional residual skills

The same isolated DEV configuration accepts three independently authorized
extensions: `LOOK`, `DROP`, and the pair `USE` and `UNUSE`. It also accepts
the separately opted-in `SOW`/`HARVEST` pair for [vanilla wheat](v02-c-agro.md)
on an existing adjacent plot, without tilling or pickup. LOOK lowers pitch
on an existing observed block without writing a movement control or changing
heading. DROP can release one ordinary dirt item from a main storage slot when
all 36 carry slots are occupied. Equipment handles only positively witnessed leather/iron headwear
and immediate main-storage sources; removing a worn item needs an observed
upgrade and space. None is a macro or an unconditional automatic action.

Creation, DROP, and equipment share a bounded, cancellable full player-window
readback. It certifies applied same-body inventory, not the return of an
optimistic client promise. The confirmed readback wait does not qualify the
shutdown time of other pinned Mineflayer internals during an actual craft.
`tests/test_v02_c_residual_slots.py` shows simultaneous eligibility through one
ordinary Runtime, top candidates plus DEFER, and zero native sends on DEFER;
the lane suites separately exercise one bound issue and observed completion.
These are CPU results. DEPOSIT and EXCHANGE are not callable skills here, and
no live Paper/Gemma qualification or general play-balance claim is implied.
