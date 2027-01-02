# Core ownership boundaries (post-R2 refactor)

The integrated Self retains its existing State, Memory, Continuity, Soul, Will,
and one inference slot. This is a structural change, not a new phase or a new
World/Channel capability.

- `body_facts` projects observed Body facts, `schema` derives Goals and their
  supporting evidence, `capability` builds eligible Skill/Target candidates,
  `context` compiles the bounded input, and `cognition` owns the actual single
  inference slot. `decision` re-exports the same objects for older imports;
  none of these modules creates another Self.
- `action` owns the correlated operation/effect contract; `execution`
  owns the skill episode, repeated action, interruption and stop lifecycle.
  The older Action/Result imports from `execution` resolve to the same objects.
- The existing composite Outdoor Studio exposes immutable activity and
  communication bindings. The Runtime, Execution, Action and Reflex callers
  choose the owning endpoint by responsibility, not by a list of method names.
  A standalone World Body supplies both bindings itself. The composite still
  owns the existing connection/observation/close lifecycle and the existing
  CHAT vs physical operation dispatch. World/Body changes remain explicit,
  exclusive, saved and stopped; this does not implement Cross Channel.
- Ordinary AUTOMATIC TALK has one audience-authorized related-memory snapshot
  before the first generation, shared by later segments. Only CONTINUE, END
  and WAIT can occur on the TALK wire. Memory's diagnostic typed lookup
  remains a CPU-only direct lookup; it does not reinstate a model request.
  Existing retrieval-result field names, positive evidence checks, provenance,
  scope and budget handling are preserved. No grants or model calls are added.

No on-disk format, World/Body protocol, public CLI configuration, or model
backend cache setting has changed. Historical E9 designs describe the
superseded model-requested RECALL path; E12 onwards describe the active path.
