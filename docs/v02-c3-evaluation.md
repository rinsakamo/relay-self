# C3: retained-window census

[Stage C3](https://github.com/rinsakamo/relay-self/issues/1168) measures what a
Self does in a longer ordinary survival run. This first slice restores the
offline half of the C3 evaluator on the B base. It has no startup, World,
inference, Stop, data repair, or restore capability.

## Read a stopped copy

On Linux, from the repository root:

```sh
PYTHONPATH=src python tools/v02_stage_c.py /path/to/stopped-self-copy
PYTHONPATH=src python tools/v02_stage_c.py /path/to/stopped-self-copy --backups /path/to/copied-backups
```

Prepare a separate, stopped and consolidated Self directory and, optionally,
the directory that **contains** its copied backup-identity directory. Do not
use the live Self, a mounted live backup, or a working copy that somebody
else is changing. This reader refuses active locks, restore markers,
runtime/launcher sockets, Memory sidecars, and linked source files. It uses
normal saved-generation selection and read-only SQLite. A rejected sample
produces no JSON result. It also accepts a stopped copy without a lock file;
it does not create one. Never use the report to decide that an arbitrary
directory is safe to run.

- Session windows summarize retained Continuity only. A death before the
  first retained event is unknown; no observed death is not proof of
  survival. Clock rollback invalidates elapsed seconds but not retained event
  counts. Startup and shutdown, absent events, and time across Sessions are
  not inferred.
- Per-Skill counts are terminal outcomes **as recorded**. The physical
  subset reports the concrete supported B action Runs; PICK and its parent
  Routine do not count again. UNKNOWN remains separate. A MOVE or a later
  snapshot is not proof of arrival. The report does not yet attribute
  a C1 return to a usable shelter.
- The separate current-C `body_terminals_by_skill` census counts concrete
  Body operations, including opt-in menus, by recorded outcome.
  `home_return_terminal_reasons` distinguishes recorded ordinary HOME
  destination outcomes without asserting the shelter was usable.
  `max_retained_selected_interval_s` measures only adjacent retained
  SELECTED timestamps, not actual L1 availability, inference delay, or uptime.
- The supplementary `return_terminal_reasons` of a retained Session count
  only MOVE Runs whose Goal and target are the ordinary return-to-shelter
  pair. They keep recorded progress, arrival and blocked/invalidated travel
  distinct. `question_terminal_reasons` counts retained QUESTION/THINK Run
  labels, including registration and rejection. Unrecognized labels are
  counted as `OTHER`; neither output contains prompt text. These are saved
  labels, not a new proof of a usable destination or of learning. Registered
  questions and untested hypotheses are not recalled experience. The separate
  `dream_terminal_reasons` counts retained DREAM/THINK labels: accepted changes,
  unchanged review, no dispatch, and incomplete/rejected results remain
  distinguishable. It includes neither review subjects nor change text and does
  not attest model execution, later recall, or behavior change.
- The Memory census matches retained Experience keys and payloads to
  Continuity. Missing and mismatched records are different from events
  legitimately aged out of Continuity. The latest by-ID sample does not
  measure C2 indexed retrieval quality or latency. Separately, the reader
  checks the named persisted SQLite indexes and picks one existing attributed
  index key, when available. It verifies the exact and historical query plans
  use the corresponding index without a raw-table scan or temporary sort and
  measures both bounded lookups. No raw experience or scope is output. A
  missing index/scope is reported as unavailable; an empty historical result
  is normal. This offline timing is not a measure of relevance, model use or
  live latency. The stopped-copy restore read time is measured separately
  from the actual save cadence and backup restore test.
- `memory_checkpoint_session_prefix` records the current Session's accepted FIFO
  prefix and confirmed processed count, and queue overflow count. The same
  saver waits for only the captured prefix, including in-flight I/O, before
  the existing transaction commit and bundle publication. Timeout fails the
  save; overflow preserves Continuity but marks the snapshot and operation
  INCOMPLETE. Older saves have unknown prefix metadata. The retained-window
  census independently checks all retained records across sessions. This does
  not prove exact transaction-time atomicity of later Memory events.
- Daily and manual backups share the same retention limit. No directory
  supplied, a missing or ambiguous inventory, and an empty valid directory
  report different statuses. A backup count is not a successful restore.
- The checkpoint digest identifies the selected saved cognition and retained
  event body for an independent same-checkpoint comparison. It is not an
  attestation of a live World or of uninterrupted time.

## What remains for the first five minutes

The CPU regression exercises the existing Runtime, four ordinary saver cycles
and final save on a fixture, then reads it and explicitly restores a daily
bundle to a different disposable copy. The 300-second fixture clock does not
measure a 300-second host run. C2's separate actual-runtime indexed-retrieval witness is still needed to
demonstrate that recall was projected to L2 and not merely that an offline
lookup returned a row.

### Inputs for a later owner review

Before combining C1 and C2 with a first C3 window, the normal runtime owner
uses one exact integrated source tree (including executable modes). Keep the
C1 and C2 evidence for their own runs; do not needlessly share a world or
Self between them. Each record must name that tree and link the actual
input/terminal witnesses and independently observed cleanup. A different
tree, an earlier synthetic result, a copy's census, or a success string in
a JSON report is not a substitute.

- **C1:** a registered currently usable site, current-body observations and
  ordinary candidate/Action evidence, with progress kept separate from
  arrival. A bed sighting alone supplies none of that destination authority.
- **C2:** the actual qualified model input/terminal result and its persisted
  effect, DREAM and restored experience as applicable. A registered QUESTION
  alone does not demonstrate retrieval, reuse, or changed behavior.

The cross-stage CPU regression uses the existing synthetic Mineflayer and
model-response fixtures, the ordinary Runtime/save path, and the same
stopped-copy reader. Their C1/C2 attempts can now be separated in the census;
this prepares the shared readback, not a new loader for live evidence or a
start command. Missing evidence leaves the real-window evaluation on HOLD.

After both prerequisites are verified, the normal runtime owner must
independently witness the right process/session, the 300-second new-action
cutoff, graceful exit, resource cleanup, and an exact stopped-copy/daily
restore readback. The qualified five-minute window cannot be synthesized from
retained JSON or authorized by this tool. Prefer a short normal isolated run
before changing duration or using scenario-specific settings; include valuable
activity, repeated failures, deaths/respawns, and user interventions, rather
than a universal pass/fail from merely staying alive. Console overlap and
longer runs remain unmeasured; Android/LAN remains Stage D.

## Bounded long-trial trace
The existing isolated diagnostic entry `start_traced_trial` defaults to the
same 64 MiB owner-only trace. A trusted test supervisor may pass an explicit
integer `trace_max_bytes` from 64 MiB to 768 MiB for a 30-minute trial after
checking available storage, memory/IO and observed trace growth. The 768 MiB
limit is explicit and the 64 MiB default is unchanged. The actual limit
is recorded in `trace.open`. All existing privacy, queue, per-row, overflow
and incomplete-trace rules are unchanged; this is not an ordinary Runtime
setting and does not alter model budgets or new-action deadlines. The
supervisor must assess completeness and stop/cleanup as before. Larger or
much longer windows need a separately validated recording strategy.
