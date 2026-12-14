# B1 observed budget adapter (DEV, opt-in)

The caller supplies explicit SELECT/THINK response targets and a generated
THINK output reservation. No production numbers are inferred. For each mode,
use the smaller of independently observed capacity and timing cutoffs. A
known miss (including a different probe at the same length) blocks larger
observed cutoffs. Insufficient evidence rejects the requested policy; nothing
extrapolates characters from tokens or claims the largest observed span as
the hardware's full context capacity.

To opt in through the normal `relay start --config` Launcher, configure
the llama.cpp Backend and a matching `[llama_cpp.profile]` (including its
rig manifest), then set exactly three operator-supplied values under
`[llama_cpp.budget]`:

- `select_seconds`: positive finite SELECT/PICK inference deadline, in seconds.
- `think_seconds`: positive finite THINK_REPLY inference deadline, in seconds.
- `think_output_tokens`: positive integer THINK_REPLY output-token reservation.

There are no recommended/default values in this opt-in. On each Session
startup, the Runtime loads or measures the existing Profile and fixes both
resolved budgets before connecting WorldBody. Missing evidence fails startup
instead of falling back. The Launcher ACTIVE JSON includes the effective
`cognition_budgets` only when opted in. Omitting the table preserves the
previous DEV behavior, even with Profile caching enabled. Changing targets
does not require remeasuring a matching Profile.

DREAM has no dispatch or budget here. Adapter templated capacity checks,
one-token generated SELECT, and stop confirmation are unchanged; Slot wait
and Context compilation are not part of the inference deadline. For this
adapter implementation, the deadline also covers in-request preparation and
terminal reply observation, so it is not an exact backend-prefill timer
or a production latency guarantee. Current calibration probe spans may be
too small for ordinary required prompts; the Context rejects an oversized
prompt without sending it. Real-model representative probe results,
effective prompt coverage, and measured timing remain DEV validation items.

**When the last result is too large for SELECT:** optional repeated meter
snapshots and verbose transport details can be left out of Recent. For one
DIRECT choice and DEFER, with no active run, a smaller view keeps the offered
Goal ID and score, exact skill/version/target, current readings (including
UNKNOWN), complete Soul and latest result. Its `at` is the Continuity
Session and sequence, `run` is the source and Run ID. If the compact view
still overflows, drop only that optional Recent result, not a current reading,
active run, choice or the Soul. If the essential prompt still cannot fit,
send no inference. Nothing rewrites the original events, receipt, journal
or evidence used for repeat suppression; there is no larger budget.
