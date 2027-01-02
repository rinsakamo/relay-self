# E12: selected-topic shared TALK retrieval and perspective

This supersedes the *normal automatic TALK* model-selected RECALL loop
described in E9–E11. No new LLM stage, planner, memory owner or World-specific
dictionary is introduced.

- Perception still supplies the original accepted Speech. L1 chooses the exact
  Topic/Audience/route, with no world-memory lookup. After TALK begins and the
  source is current, Context reads permitted typed candidates once, before the
  first L2. Unselected/DEFER opportunities never do this read.
- Existing Memory projections and SharedContext grant checks remain the
  disclosure boundary: at most 32 granted IDs per kind, independently validated
  facts from Understanding/Will, no unrestricted history search. The selected
  Topic and current source surface words are normalized and deduplicated;
  a proven same-viewer, same-route reply correlation can only help around a
  current matching anchor. No other viewer or unrelated prior topic is searched.
- The shortlist matches exact positive typed selectors and normalized surface
  terms. A concrete subject match is preferred; a corroborated prose overlap
  or typed action/state selector can find relevant non-item evidence. Colliding
  learned labels are not a reliable alias. No fallback to arbitrary latest
  records. Different kinds, provenance, past level/time when explicitly
  authorized, and certainty remain distinct. At most two records in total fit
  into the existing L2 budget. The snapshot is bound to this accepted source
  and grant, reused on subsequent segments, and never confers action or write
  authority. A retrieval error is UNAVAILABLE, an empty result is NO_MATCH;
  budget omissions are OMITTED, none of which proves that an event never occurred.
- The TALK L2 prompt receives explicit Self / Speaker / Audience positions.
  Existing owner Soul is the only Self name/persona/first-person source.
  Viewer speech remains in the viewer's own perspective; do not mirror it as
  Self. The same E11 fixed common Soul prefix is retained. No fixed answers or
  pronoun replacement; actual model adherence needs a separate real trial.
- The explicit typed lookup in Memory remains for isolated diagnostics.
  The obsolete model-requested RECALL alternative and its Context path have
  been removed. Ordinary TALK performs one generation per speech segment,
  not an extra recall inference.

## Lexical labels from authorized data

This is **surface matching**, not unrestricted multilingual semantic search.
An old English ID such as a subject/action cannot be translated reliably from
a Japanese word without naming evidence. The ordinary stopped-Self
`knowledge-import` contract now accepts optional `labels` in an attributed
Oracle/PlayerGuide record, e.g. for the exact concepts that a player can see:

```json
{
  "source": "PlayerGuide",
  "domain": "example:1",
  "topic": "materials",
  "subjects": ["material_id"],
  "text": "A player-facing name supplied by the source.",
  "condition": "Display labels; not verified experience.",
  "labels": {
    "subject": {"material_id": ["表示名"]},
    "skill": {"DIG": ["掘る"]},
    "kind": {"EXPERIENCE": ["経験"]}
  }
}
```

Allowed typed fields: subject, skill, topic, kind, outcome, world.
Subject/topic/world labels must correspond to their source record's declared
selectors; kinds and outcomes use existing enums. Labels are bounded
(maximum 32 total, 8 per canonical key), deduplicated and included in the
record identity. They help search only when that exact record is authorized;
no private/ungranted label or ID creates a candidate. An explicit level limits
a label to that level. Namespace/level checks do not establish World identity.
No raw labels are added to the LLM evidence projection. Existing imports
without labels are unchanged. A World can add its actual observed naming data
through the same general contract; no automatic Minecraft translation table
or new language model was bundled. Missing naming data and unknown topics
remain uncertain.

Existing E11 production backend/cache configuration is unchanged. Its pinned
live observer/probes/kit must be re-staged for this new source. CPU tests and
synthetic conversation do not prove live Gemma semantics, pronunciation,
streaming audio, or production cache behavior.
