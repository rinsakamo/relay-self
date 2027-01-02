# C: explore toward an unexamined area

Runtime automatically enables this policy on a Body that explicitly supports
frontier MOVE. Ordinary CLI and combined physical Studio startup use the same
automatic policy. Set `explore_regions=false` in the launch TOML to retain
legacy exploration-off operation; the separate explicit quiet-waiting profile
(`idle_explore_seconds`) retains its own policy. A presentation-only Body never
acquires physical exploration authority.

* **Schema / Goal.** The existing `OPEN_VIEW` motive means “I want to examine
  an unexamined area.” It arises from an accepted position and the estimated
  coverage of current and past observations, not from a walk grant. It remains
  in the Goal store when nothing is bindable. Estimated coverage is not a map
  of actually seen terrain or a route.
* **Capability / L1.** Each currently qualified Native direction can supply its own frontier option (up to four).
  A missing initial authority or a confirmed local danger does not authorize a
  move; an unchecked route beyond the lane or a covered first step is not a
  reason to withhold it. Projected novelty can raise the option's rank within
  ordinary weak strength; L1 still selects normally among its eligible Skills
  and DEFER. Existing observed fixed points and the separate animal approach
  retain their bindings. A same-lane animal approach is not duplicated as a
  second exploration MOVE. A new sequence alone cannot wake another L1.
* **Skill / World Body.** `frontier:<footing-source>:<control>:16` (legacy one-lane Bodies: `frontier:<footing-source>:16`) names a current independently qualified
  Body-owned axis and a distance cap, not a coordinate from L1 or an observed
  entity. The bridge still revalidates the actor/session, current witness and
  starting lane before the sole START. One run progresses toward the admitted direction
  with the same bounded local driver as other destination moves. The admitted
  direction guides progress; the path can turn or climb a qualified +1 step
  when currently observed geometry permits it. It can stop early for an
  obstruction, missing observation, interruption or deadline. Directional
  arrival requires settled forward projection of at least 15.35 blocks and
  actual horizontal distance from the start no greater than 16 blocks. The
  fixed-place tolerance is unchanged. Motion progress does not prove that
  its projected cells were seen.
* **Result.** A matched, settled Run gives the observed distance and the
  Native terminal reason. Missing STOP/settlement proof stays HOLD, not
  arrival. Trials reaching the cap retire the attempted origin/direction; an
  observed blocked, unconfirmed, limited or no-progress attempt also retires
  its last observed viewpoint/direction under the same local evidence. Other independently qualified directions remain choices.
  An unchosen option or DEFER is not consumed. Changes to observed local
  terrain/presence, heading, site or Body scope can make a new attempt eligible.
  No timer, extra executor, repeat L1 loop or new persistent store. A confirmed
  stop closes the previous offer; a different safe direction must qualify
  from a fresh ordinary observation. A stop reason never makes an unobserved
  lane valid.

Coverage proxies and available lanes are deliberately limited: the Body's
bounded local route is not a global map or complete terrain coverage. CPU tests and subagent judgment
simulation do not establish normal-World survival or Minecraft performance.
