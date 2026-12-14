# CPU-only B4: structured THINK reply and optional Understanding delta

Implements the normal chat slice of CG05–07 (#1161), UD11–15 (#1157) and
SE13–14 (#1154) in the existing L1 → THINK → CHAT path. #1168 A5/B1/B4
integration with a real model or world is not part of this slice.

- Under the same model Slot, Context compiles the selected utterance, current
  observations, Soul, and short whole Understanding entries. It keeps the
  exact included IDs and input Store Revision with the original Run/Session
  request; a hidden or budget-omitted ID is not a valid MODIFY target.
- Cognition strictly parses the JSON envelope. Invalid framing or primary
  reply discards the entire result. A valid reply is usable even if the
  optional delta is missing, null, empty, or rejected. No text extraction
  from invalid output, automatic repair, or speculative model calls.
- Execution checks the original request and routes the delta to
  Understanding separately from sending the reply. Normal THINK may ADD a
  description or MODIFY a presented existing description. It cannot DELETE
  or change existing Lens/goal tags, or assign GENERAL on ADD. Semantic
  validity is not decided by the CPU; the original Run, Session and speech
  sequence are assigned by the runtime as provenance, not accepted from
  model-supplied references. Checking truth still belongs to the ordinary
  cognitive and perception path.
- Any invalid operation, stale revision, invalid request or hidden ID
  prevents a batch from changing the Store. All actual changes advance
  Revision once and keep accepted before/after values in the existing Run
  experience and SQLite Memory path. No change does not increment Revision.
  Save/restore continues through the existing Self Save Point.
- Routine overview/runtime/cognition inspection uses the limited Goal view,
  rather than serializing the raw selected speech or opaque chat route.

Run `python -m pytest tests/test_v02_b4_think.py`. The format and size
bounds are CPU fixture contracts, not an A5-measured backend budget. No
real Gemma, Minecraft, live chat, public memory-disclosure policy, DREAM,
or independent semantic correction quality is verified.
