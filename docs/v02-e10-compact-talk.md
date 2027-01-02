# E10 — compact AUTOMATIC TALK wire

Current follow-up: [E14 assertion-scope and opt-in cache contract](v02-e14-talk-assertion-cache.md). Statements below document the earlier stage, not E14 runtime defaults.

This candidate keeps `cache_prompt=false` for SELECT and all THINK paths. No prompt-cache/prefix ordering changes. Non-TALK REPLY/QUESTION/IMAGINE/DREAM and SELECT retain their exact prior wire contract, including formal profile calibration inputs.

AUTOMATIC TALK's LLM wire replaces multiple always-null fields with a discriminated envelope:

- `{"next":"WAIT"}`: no output and no write.
- `{"next":"RECALL","query":{...}}`: one optional read from the existing typed owner granted memory; query retains all six exact fields documented in E9, with null omitted selectors represented explicitly as `null`. No speech, claim or Understanding mutation.
- `{"next":"END"|"CONTINUE","say":{"purpose":...,"basis":...,"language":...,"refs":[],"speech":...[,"expression":...]},["claim":...]}`: existing exact evidence-preserving speech schema. Claim is included only when the existing first-segment write eligibility permits it and is null or the existing exact one-candidate shape. Expression is included only when the Body declares expressions. CONTINUE remains bounded by existing segment limit.

The single `say` structure retains basis-specific schema variants without repeating common claim grammar. The strict parser rejects old/mixed TALK wires, unexpected fields, duplicate keys, a write on WAIT/RECALL, disallowed claims, unshared references and protocol echoes. Internally `ReplyResult`, speech audits, memory, Body traffic, selection and continuity are unchanged. No compatibility fallback for the old TALK wire; non-TALK legacy behavior is preserved instead.

Shorter instructions separate common rules (Soul, source, evidence, audience, natural speech) from case-specific Relationship/dialogue/claim/expression/recall guidance. When answering a past-memory question needs missing evidence and the corresponding authorized category exists, choose RECALL before speaking rather than treat absent initial projection as absent history. Ordinary greetings/current feelings or already sufficient evidence need no recall. There is no mandatory phrase or forced lookup. Model-written free speech remains semantically unverified; the previous provenance, access and physical experience boundaries still apply.

CPU wire tests verify schema/parser structure and character lengths; actual Gemma tokenizer, grammar compilation latency, generation speed and propensity to choose RECALL are not yet measured. The old real trial telemetry's compact wire must be updated before any future explicitly authorized real test; the original formal 14-sample profile does not certify the new TALK grammar.
