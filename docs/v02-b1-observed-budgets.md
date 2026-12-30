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

## Typed Will output reservation

Ordinary QUESTION retains its 256-token/12–20-second depth policy and the
existing operator-derived THINK ceiling. A QUESTION whose actually presented
typed contract includes Will creation or revision may have to express a
purpose, reason, condition sequence and optional hypotheses in one strict
JSON result. It has a separate provisional DEV reservation of 512 generated
tokens and 20 seconds, not a change to normal THINK_REPLY or to the
1/2/3 hypothesis depth presets. This distinct bound is not the operator's
ordinary `think_output_tokens`/`think_seconds` target.

Profile v16 (combined external knowledge and structured QUESTION) explicitly
probes both contracts with their respective output limits, including one
representative structured review with knowledge. The physical successful QUESTION span is shared, but ordinary and
structured sample latencies and character cutoffs are derived independently.
Lack of qualifying structured evidence fails resolution; neither earlier
v15 profile key may be reused, and no time or token extrapolation is made.
The actual typed compiled request determines the reservation. If optional
Will references change its contract, fit to the matching measured ceiling
before dispatch; any predispatch compact retry stays within the original
deadline. A truncated or invalid result remains rejected without automatic
generation retry. Actual timing and adequate representative prompt coverage
must still be tested on the intended model.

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

An ordinary SELECT only spends its two Goal slots on candidates whose view
actually fits. When the preferred menu is too large, fit candidates in the
same priority order, keep their canonical labels and bindings, and omit
optional variants before sacrificing ordinary choices. An unrepresentable
candidate does not delete its Goal or hide a smaller alternative. The
private trace reflects the chosen compact view: an omitted Goals field is
not a trace failure or authority to stop the Self.

## Unsubmitted L2 inputs in ordinary selection

Context checks the minimum required input for REPLY, QUESTION, IMAGINE and
DREAM before reserving an ordinary SELECT option. DREAM needs at least one
actual eligible subject; optional Understanding, retrieved experiences and
other optional material do not decide this minimum check. The strongest
representable QUESTION can occupy the ordinary QUESTION slot; a live motive
does not disappear because its current input cannot be represented.

Recheck after selection: if valid required input has become too large, the
L2 is known not to have started. Invalid or expired evidence is not a budget
refusal. A llama.cpp template/token capacity rejection has the same meaning
only when explicitly proven before generation and its stop is confirmed.
An ordinary overflow, an ambiguous reply or timeout is not that proof.
Session budget and stop requirements are unchanged.

A refusal retires neither the Goal nor its scoped opening. Context excludes
the same rejected input; other fitted options, including a materially
changed input, can request one ordinary SELECT through the existing terminal
path. There is no timer or automatic re-send. An expired REST/SLEEP opening
cannot reappear, and no unsent L2 registers a hypothesis or reviews a note.

## Exact token capacity and L1 opportunity

If the adapter proves a DECISION or PICK could not enter generation because
the rendered token sequence exceeds capacity, and confirms stop, Context
may rebuild a smaller view **once** from the current facts. This uses the
same inference slot and remaining original timeout. The smaller view keeps
Soul, current evidence and active-run safety, omits optional history and
recall, and retains DEFER. Ordinary DECISION can retain the best locally
representable candidate; PICK keeps its actual target choices. The adapter
checks the exact tokens again. If the reduced view is unchanged or still
cannot fit, there is no further retry. A generic overflow, timeout, and
unconfirmed stop are not pre-generation proof.

An explicit PICK DEFER is a neutral outcome, not missing target or failure.
It opens no immediate retry. Later valid SELECTs can still present that
Goal if its target is available. When an offered opening expires, Context
compares the fitted choice set and wakes once only if it newly exposes a
choice that was not offered. Same-menu DEFER and the normal safety gates
are unchanged.
