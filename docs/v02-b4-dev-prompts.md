# B4 / RC10 · inspection of current cognition (DEV)

The regular Cognition display reads existing state. It separates current goals,
the latest candidates and presented L1 options, current L2 validation, active
runs, reflex and recorded results. The expandable measurements are from the
corresponding decisions only: Context characters, measured slot wait when
available, request and Backend response times, reported token counts and
configured budgets. Candidate and option counts are the recorded lists
(including DEFER if presented), not a fresh extraction. Normal SELECT names
its recorded Run only when applied. For PICK, the selection Run and the
applied child's Run are separate; a declined PICK has no applied child.
The recent results carry the recorded Understanding update status, not
the proposed text or an assumption of acceptance from a valid reply.
Ordinary active Run and Overview summaries and the Launcher’s RUN_ENDED
stdout omit before/after note text;
explicit Understanding and Timeline inspection read the unmodified source.
An unavailable measurement is not zero. No inference,
tokenization, tracing pass or new candidate extraction occurs on a read.

**Input capture is off by default.** Only the local `start` command with
`--dev-prompts` and the llama.cpp backend opts the first active Session in.
Do this only on a dedicated development machine with non-sensitive test data.
The flag does not arm an isolated World or select a model. It is rejected for
LAN settings, and ordinary Console start or a Launcher restart cannot enable
it. The older local `mock_survival` + exact `MockBackend` + `SurvivalWorld`
synthetic fixture alone retains A4's `?prompt=true` inspection; that flag
never returns a real Backend request.

The actual two submitted system/user messages are captured at the ordinary
completion boundary. This is not a reconstruction from state, a display of
the preflight template or a claim about the model's exact token bytes.
No header, connection setting, credential field, tool metadata or output
is copied. Free-form user content can itself be private. A terminal response
with usage and confirmed stop must be seen for the request to be retained.
Calibration requests, unconfirmed stops and aborted preparation have no
viewer record. Only the most recent L1 and L2 records are held in memory.
A new same-level decision supersedes the previous one even if its request
fails. Session teardown or body invalidation releases both and disables
capture, even when the same Session resumes after a respawn. It takes
another explicit start to opt in again. No raw messages go to the ordinary
status, journal, profile, logs or checkpoint.

The viewer fetches a submission only when its button is explicitly opened.
It requests `/api/self/inspect/cognition?prompt=<decision_id>` from the
loopback-only Console. A stale or unretained ID returns UNAVAILABLE, never
a substitute decision. The page discards responses from replaced decisions,
a different Session or a previous view; it renders received text as text.
Pause affects the viewer only. The LAN endpoint rejects this detail operation,
including for authenticated clients pointing at the same Runtime.
