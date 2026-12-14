# CPU review fixes: A/B Save Point read failures and chat receipt latency

This draft is stacked on #1186 and fixes the reviewed A4 and B4 behavior.
The A5 benchmark corrections are a separate amendment to the A5 branch; no
real model, Minecraft, desktop resources, merges, or existing draft refs
are changed here.

- Restore can use the valid A/B generation when reading the other slot raises
  an I/O error. Catch only an individual Save Point read, never identity
  metadata, Soul or SQLite errors. Keep failing closed if neither slot is
  valid or a parsed slot identifies another Self.
- A restored runtime does not regard the unreadable slot as safe to overwrite.
  Recheck it before committing the next Memory publication. If still unreadable,
  foreign, or a newer generation is now visible, refuse publication and leave
  the last good generation untouched. Use the existing restart path to adopt
  a now-readable newer generation; no special restore/retry manager.
- Keep the existing cognition lock through THINK correlation and application
  of the Understanding delta. Release it before awaiting outbound chat
  delivery. The existing Run stays active, and its reply and receipt remain
  request/route bound. Dispatch checks stop/cancellation again; cancellation
  after dispatch is UNKNOWN, not a reason to resend or roll back already
  accepted cognition. The future live transport owns ordering of independent
  sends; this slice does not attempt to prove external transport ordering.
- The Console speech-field redaction and ordinary-shutdown single-confirmation
  fixes reviewed previously are inherited from #1186 and #1184 respectively.

Run `python -m pytest tests/test_v02_review_fixes.py`. Local storage failures
and delayed delivery are injected deterministically into the CPU path.
