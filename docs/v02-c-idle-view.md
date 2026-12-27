# C opt-in: one new view after quiet waiting

The ordinary exploration Schema and the existing `OPEN_VIEW` Goal provide
the eligible LOOK / short MOVE options. When enabled, the quiet-waiting
branch of that Goal does not enter SELECT before the configured delay.
The independent, confirmed missing-food branch is unchanged. A candidate
is still optional, low-strength (0.07), and rechecked by the ordinary
Execution/WorldBody path. It cannot turn the body to invent a LOOK direction,
infer traversable ground from LOOK, or create a target that was not offered.

Add an opt-in to the existing local Relay configuration for a trial:

```toml
idle_explore_seconds = 15
```

Without the key, behavior is unchanged. The range is 1–600 seconds; 15 is an
example, not a tuned product default. This does not arm a Minecraft session,
add operations, change any safety settings, or affect the clock in the game.

DEFER does not immediately generate a new Goal. Nor is it required: a
body with no executable options can wait in the same way. The session reads
a local monotonic clock only on accepted, current body observations.
A missing observation is not proof of safety, and the feature has no
periodic inference, poller, or delayed write. Qualifying frames must describe
the same ready, stationary body without observed danger and there must be no in-flight
work. Existing availability and safety checks continue to run. Deadline
without a qualified view means no new SELECT.

The same waiting interval can present an untried view once. With a matched
DEFER the previous ordinary choice is not simply repackaged into an idle
prompt. A declined direction is remembered without using the transient
probe/target sequence as identity. For LOOK the direction is coarse; for
a short move it is the presented body axis. This can conservatively skip
similar directions; it does not schedule alternative turns. Existing
successful, positively observed work, a new observed kind, or a new
body/world starts a fresh waiting interval. Empty LOOK, rejection, DEFER,
wall-clock/tick traffic, or small movement of a tracked entity alone do not
restart the spent interval.

Deterministic CPU tests advance the separate clock rather than sleeping for
the configured duration. They drive the ordinary Runtime through inferred
choices, real admission/recheck code, mock bodies and save. No live
Minecraft, Gemma, trial rate tuning, or adoption of the separate three-offer
simulation patch is part of this change.
