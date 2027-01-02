# E13: bounded semantic and associative retrieval after selected TALK

E13 expands E12's same selected Topic/Audience snapshot. It neither replaces
Memory nor adds a planner or L1 inference. An owner-supplied disclosure
remains the sole permission; the normal TALK lookup stays bounded to at most
32 experience + 32 knowledge + 32 understanding + 32 Will exact references.
The experience bound includes any explicitly authorized same-session
completed physical experiences (see below).
No global scan, model call, or knowledge injection on every L1. The result
can contain at most two projections and is reused throughout one TALK episode.

1. Normalize orthography (NFKC, case, kana). Complete observed/canonical
   names and typed selectors take precedence. Search scope is applied before
   approximate ranking. A known name inside a larger phrase may have an
   unknown modifier: mark that retrieval as a lexical candidate rather than
   proven identity (including when the more specific name is not granted).
2. Pre-index the current session's authorized typed candidate projections
   before the ordinary cognition loop, then incrementally encode only newly
   accepted permitted projections on the existing Memory writer. A versioned digest-keyed vector index
   resides in the same SQLite Memory; no raw record changes or new permission.
   Ineligible rows are not encoded as search input. The cached vector is
   reusable only when a freshly verified projection yields the same text.
3. In the approximate fallback, compute at most one query vector on CPU
   using selected Topic + its originating Perception speech. Same-viewer
   correlated recent words retain their lexical tie-only purpose. Search
   candidates by cosine similarity with a bounded scarcity-weighted Unicode
   2/3-gram supplement. One bounded association neighbor may
   outrank the second semantic seed only when separately relevant, and its
   supporting source and target both are granted. No second hop, identity
   inference, same-world assertion, or unapproved data disclosure.
4. On a successfully validated existing DREAM review, an independently
   measured material-consumption/product-gain pair contributes one directed
   type-level link with its original record ID/time/level. Opposite-direction
   navigation may find a related candidate, not reverse causality. The
   evidence is immutable, derived and reviewed once; repeated independent
   observations strengthen the link and its recall weight weakens lazily
   with a 30-day half-life. These are **reviewed observable typed links**, not
   an invented taxonomy or LLM-generated world law. An ordinary DREAM
   completion may also include up to three short recall cues per presented
   experience. The same transaction binds them to the exact original
   projection digest. If direct lexical/semantic candidates are absent, use
   cue similarity only with positive original-content similarity. Never
   expose cue text to L2 or make it a new fact or disclosure grant.
   Unpublished DREAM review recovery removes the derived links and cues atomically. Different session/world
   details remain historical/unknown; level is not persistent world identity.
5. Context Compiler emits the original approved projection with an optional
   LEXICAL / SEMANTIC / ASSOCIATIVE / DREAM_CUE_CANDIDATE retrieval hint, never the
   vector, raw ID, rank, weight or a new truth claim. Epistemic status remains
   unchanged (experience and external knowledge differ). Same Self/Soul and
   speaker/audience remain separate. L2 should hedge when the candidate does
   not corroborate exact question identity. This is not a mechanical proof
   of arbitrary natural-language L2 speech.

## Optional local CPU model

The candidate is off by default without an explicit local model directory.
Install the isolated `semantic-recall` extra and provide the pinned,
MIT-licensed public Bekko release (hotchpotch/bekko-embedding-v1-a8m,
commit c721113d59a1d91b447450324f51c4b3332c924a) using its official
OpenVINO artifact and tokenizer:

- `openvino/openvino_model.xml`
- `openvino/openvino_model.bin`
- `tokenizer.json`

Use the verified model already installed on the same computer; the directory
is the parent of `tokenizer.json` and `openvino/`. In a Studio test environment
that lacks the optional CPU dependencies, install `.[console,semantic-recall]`
in its isolated venv, not the live environment.

In the existing closed Studio configuration, opt in with:

```toml
[studio_private]
# Retain the existing world, Self, Soul and explicit disclosure grants.
automatic_talk = true
semantic_recall_model_dir = "/path/to/verified/bekko"
```

The path is local to the Relay process; a relative path is relative to this
TOML, not the shell working directory. No changes to the normal `relay studio`
command, grants, or L1/L2 configuration are needed. The explicit Studio entry
takes precedence over the existing DEV `RELAY_BEKKO_MODEL_DIR` environment
opt-in. A non-TALK Studio cannot configure the model. Omit the key and unset
that environment variable to stay lexical-only. With a configured local
model, the current explicit grant is pre-indexed at startup; the first
selected TALK does not wait for document embedding. If the model fails its
pinned SHA-256 checks, or files/dependencies are missing, the local Runtime
warns and stays lexical. It never installs dependencies or fetches a model at
startup. Grant changes are still managed through the ordinary Studio launch
configuration, not by model configuration or search.

The adapter uses OpenVINO CPU, two inference threads, mask-mean pooling, 128
dimensions and L2 normalization; token truncation is 128.
OpenVINO/Hugging Face telemetry is explicitly opted out process-locally
before runtime import. No weights, game resources, or executable remote
code are packaged in Relay. There is no ordinary-turn uncached document
embedding. For a CPU-only check of the pinned files and encoder, using the
same isolated installation, run from the candidate source root:

```bash
PYTHONPATH=src python -B -c '
import sys
from relay_v02.semantic_recall import BekkoCPU
encoder = BekkoCPU(sys.argv[1])
assert encoder.encode(("接続確認",)).shape == (1, encoder.dimensions)
print("BEKKO_CPU_READY")
' /path/to/verified/bekko
```

## Same-day memory

Recording and recall do not wait for DREAM. The accepted Memory writer
stores each scoped event and makes its typed fields available to lexical
recall immediately after insertion; optional CPU vectors are prepared by
the same writer, not at each L1 or as a new L2. An in-flight FIFO write
does not claim persistence before completion. Names, source and current
speaker claims remain distinct; historical results do not establish
current Body state. DIG/PICKUP use exact matched gathering type observations,
HARVEST the corroborated crop, and LOOK the actual positive focus types.
Older opaque terminals without such evidence stay unknown in that field.

Exact same-session event grants now work for typed TALK recall. To allow
only this session's bounded, completed **physical** experiences to enter
a closed Studio's grant without knowing IDs in advance, an owner can
explicitly opt in:

```toml
[studio_private]
automatic_talk = true
session_experiences = true   # default false; no raw speech or other-session grant
experience_context = true   # independent permission to share time/level
```

The existing maximum of 32 experiences includes the explicitly supplied
references first, then current-session candidates if slots remain. No
public/world-local route inherits this private Studio permission. Explicit
previous-world experience grants are still required. Cue ranking additionally
requires the original's context-enabled grant; no cue text is spoken.
Knowledge is instantly typed/unverified; current DREAM reviews physical
experience and Understanding, not standalone imported Knowledge. Existing
forgetting of evidence-based association applicability is unchanged.
No fixed daily timer, second memory DB, extra LLM, DB-wide scan/embedding,
or fixed vocabulary is introduced. Light SPLADE remains unadopted.

The existing seventeen formal llama.cpp probes retain their sequence;
a new eighteenth DREAM cue probe uses the ordinary Context/wire and a new
profile key. Old saved profiles remain valid historical reports, not
measurements of the new wire. Real-model qualification is separate from
the CPU/mock suite. Synthetic thresholds are provisional.

Run isolated tests with:
```bash
export OPENVINO_TELEMETRY_OPTOUT=1 HF_HUB_DISABLE_TELEMETRY=1
export RELAY_E13_TEST_MODEL=/path/to/verified/local/bekko
PYTHONPATH=src:. python -m pytest tests/test_v02_e13_semantic_recall.py tests/test_v02_e13_studio_integration.py
OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 PYTHONPATH=src:. python \
  experiments/e13_semantic_recall_bench.py --model "$RELAY_E13_TEST_MODEL" --out e13-bench.json
```

### Audience memory: accepted speech, and isolated DREAM review

The ordinary scoped TALK L2 response records one important explicit viewer
self-report before composing the natural utterance. The bound viewer's
accepted source, exact quoted value, actor, route and time remain the
authority: a self-report is HEARD/UNVERIFIED, never Self identity or observed
world knowledge. The minimum TALK shape still permits this claim and its
highest-priority fitting viewer report. No extra recognition call is added.

Existing physical REST/SLEEP DREAM openings may instead review one previously
accepted relationship-authorized viewer input. This is an **isolated** private
review: no other viewer/experience/Understanding sources or Understanding
updates, no speech, no new permission. A missing self-report extraction can be
recovered only against the original quote; a previously accepted claim is
immutable. Up to three short search cues are bound to the claim's digest and
stored in the existing `memory_recall_cues`; cues cannot themselves supply facts.
The review marker and any generated claim/cues participate in the existing
generation-based DREAM recovery. Physical reviews and viewer reviews alternate
when both are pending. Original speech is not modified.

TALK searches only the authorized current viewer's actor and route, preserves
verified-account boundaries, and prefers the newest original accepted report
per attribute (not time of DREAM). Specific direct terms dominate cue fallback;
frequent words shared by many attributes are weaker than specific cue matches.
Cues and raw history do not enter the normal TALK viewer-fact projection.
Anonymous/unverified aliases cannot acquire verified-account memories through
DREAM. A World switch must retain the same authorized identity binding to
retrieve such records.

The changed ordinary TALK and private viewer DREAM schemas add calibration
probes 19 and 20 after the existing 18; profile signature
`llama-profile-v25-viewer-dream-contract`. Probe 19 qualifies actual
self-report extraction; probe 20 qualifies the same viewer DREAM parser with
the schema's claim/source constraints. With an existing report, claim is
always null. Without a report, null claim permits only empty cues.
Valid empty cues are a structural qualification, not evidence of a useful
tag. Bounded content-free diagnostic status distinguishes invalid JSON,
claim/source/cue rejection, a valid no-op and a nonempty cue result. Actual
retrieval improvement requires separately observing nonempty accepted cues and
answering the same questions before/after ordinary DREAM.

### Scoped viewer-memory evidence use (v28)

A stored viewer report is not a Self experience and is not a proof of current
fact. TALK presents same-viewer report projections with request-local
`viewer:N` aliases. The existing `say.kind` separates VIEWER_RECALL (exact
bound HEARD report references) and UNKNOWN_VIEWER (uncertain viewer memory)
from PAST_SELF/UNKNOWN_PAST and ordinary OPEN. A selected viewer recall must
contain each selected report's literal value in the completed speech. No
fixed answer is rendered: natural model speech is still the only speech sent.
This checks evidence binding and literal use, not arbitrary prose truth or
speaker attribution. OPEN remains available for unrelated conversation.

For new viewer claims, the model selects a bounded verbatim contiguous
excerpt of a declarative report, preserving its speaker/negation/correction
context. It need not quote a whole sentence; the exact value must occur in
the excerpt and the parser and Memory check it against the accepted original
source, including question boundaries. Question-only sources offer no claim
shape; arbitrary paraphrases and cross-question spans fail. No language-
specific name or hobby detector is used. DREAM's missing claim review uses
the same source validation and may reuse the same
viewer/route/account's prior attribute keys on correction; prior values and
foreign actor records are omitted.

A settled malformed DREAM response does not mark that source reviewed and
does not alter the raw source, claim or cues. An in-session bounded candidate
rotation moves that source behind other pending sources; after the other
sources had an opportunity, the original is eligible again. Cancellation,
pre-dispatch rejection, and timeouts do not create a false attempted-review
marker. There is no fixed wait timer or extra LLM call.

Profile v28 measures exactly 20 mandatory boot probes. All first 20
wire payloads are unchanged from v27. Viewer recall and missing-report
DREAM recovery (#21/#22) are explicitly executed as a separate synthetic
semantic study, never accessed by the runtime profile preparation path.
Its raw synthetic replies, parse/authority outcomes, and literal evidence
reference status are independent study evidence. A failed or unqualified
answer is not a positive result; it does not prevent an unrelated Minecraft
startup when the mandatory profile and backend terminal/idle safety are
established. No study reply can populate Self, Memory, or its profile.

### v29 single-source TALK grounding

A reference already specifies the evidence namespace: current viewer's
scoped prior report or Self's disclosed past observation. The new generated
TALK `say` contains a single `ground` array followed by `speech` instead of
separately selecting `kind` and `refs`. For example, `["viewer:1"]` derives
internal VIEWER_RECALL/HEARD; `["exp:1"]` derives PAST_SELF/OBSERVED.
`["UNKNOWN_VIEWER"]`, `["UNKNOWN_PAST"]` and `["OPEN"]` reference no
memory. A segment can refer to two distinct presented aliases of the same
type; another evidence type needs another existing TALK segment. There is
no free text reference, cross-subject evidence binding, post-hoc promotion
of OPEN, new LLM call, extra lookup or canned utterance.

Parser and grammar use the same finite choices. The viewer's exact value
must occur in the **completed speech** selected for delivery. Facts are
HEARD and interpreted, not proved. Internal operator-only reply inspection
resolves viewer aliases to the selected compact report projections without
raw viewer quotes or actor/route identifiers. Source quote admission,
correction order, DREAM tag-only indexing, storage and authority rules are
unchanged. The existing exact SpeechBinding continues to validate individual Audience
for viewer reads. An arbitrary model utterance may still be semantically
wrong; neither a literal value nor an alias verifies the entire prose.
Compare the separate actual-model semantic probes.

The only new formal input wire is THINK_REPLY with TALK (mandatory probes
17 and 19). Previous profile measurements remain distinct from
`llama-profile-v29-talk-ground-20-required`. Non-TALK, REPLY and DREAM
wires, the 20 formal probe count, optional quality probes 21/22,
persisted report data, internal epistemic fields and historical audit
interpretation do not change. Legacy TALK packets are not accepted as new
results; an old OPEN reply cannot become a grounded new reply.
