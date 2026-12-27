# C: three evidence-bound cognitive motives

All three enter the same ordinary SELECT path. There is no new executor,
schedule, inference timer, automatic replay, or extension to Body authority.

- **Resolve a WORLD mismatch.** A small session-local part of Understanding
  retains a typed expectation only after two positive readings of the same
  box or log at the same location from distinct Self positions. A later
  positive reading of a different supported block at that exact scope and cell
  may offer one ordinary low QUESTION. The expectation and new observation
  each retain their respective sequence. Silence, a missing object or an
  unknown reading is not a mismatch. Ordinary flower disappearance/Causal is
  separate. This first version does not semantically compare free-form
  Understanding or Memory, scan Memory, rewrite the expectation or assert a
  new fact from a model answer. Context sends block kinds and evidence sequence
  numbers only, with no handles to request physical verification.
- **Resume an unfinished Goal.** When L1 actually selected a fixed MOVE
  toward a currently observed chest or trunk and a new confirmed danger
  prevents dispatch, retain a short, volatile reminder of the stable target
  and original Goal/Skill. A fresh, positively safe ordinary choice in the
  same Self/session, Body generation and World, to the very same observed
  static target, can carry one RESUME motive. Original priority, candidacy,
  Target permission, WAL and stopping remain unchanged. The old grant is
  never replayed, and DEFER, unknown or HOLD, a post-START interruption,
  explicit cancellation/STOP, scope change or target loss do not grant a
  replay. If a reminder is presented, any selection settles the reminder.
- **Reconsider repeated failure.** Two distinct, matched physical MOVE
  attempts within 128 observation sequences, on the same current body/World
  and recipe, may open one low QUESTION. The initial recipes are the same
  fixed observed destination or the same observed stance/control of a short
  step. A settled observed block or lack of progress counts, not rejection
  before transmission, HOLD or UNKNOWN. An intervening success or unverified
  result cuts the chain. The review is bounded and does not remove the ordinary
  repeat guard or grant a new Action. Later review is possible only with two
  more confirmed attempts.

A selected observed QUESTION carries its own immutable evidence in the existing
Run, not the latest opening for that motive. New contradictory observations
may become normal candidates without changing the source of the selected Run.
Evidence loss, known danger, and scope/expiry still invalidate it. Existing
Memory may store the original method and evidence as an untested hypothesis.
Save format, physical effects and free-form belief interpretation are unchanged.

## CPU verification

Run from an isolated checkout using the existing Python 3.12 test environment:

    PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:.:tests python -m pytest \
      tests/test_v02_world_expectations.py tests/test_v02_resume_motive.py \
      tests/test_v02_failure_review.py tests/test_v02_cognitive_motives_runtime.py

The integration uses the normal Runtime and SQLite. The movement cases use
the actual LiveBody, protocol codec and journal with a scripted Native
transport. Model results in all cases are controlled fixtures; no actual
Minecraft/Paper or Gemma process or network request is launched.
