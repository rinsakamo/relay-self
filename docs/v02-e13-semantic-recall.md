# E13: bounded semantic and associative retrieval after selected TALK

E13 expands E12's same selected Topic/Audience snapshot. It neither replaces
Memory nor adds a planner or L1 inference. An owner-supplied disclosure
remains the sole permission; the normal TALK lookup stays bounded to at most
32 experience + 32 knowledge + 32 understanding + 32 Will exact references.
No global scan, model call, or knowledge injection on every L1. The result
can contain at most two projections and is reused throughout one TALK episode.

1. Normalize orthography (NFKC, case, kana). Complete observed/canonical
   names and typed selectors take precedence. Search scope is applied before
   approximate ranking. A known name inside a larger phrase may have an
   unknown modifier: mark that retrieval as a lexical candidate rather than
   proven identity (including when the more specific name is not granted).
2. Pre-index the current session's authorized typed candidate projections
   before the ordinary cognition loop. A versioned digest-keyed vector index
   resides in the same SQLite Memory; no raw record changes or new permission.
   Ineligible rows are not encoded as search input. The cached vector is
   reusable only when a freshly verified projection yields the same text.
3. In the approximate fallback, compute at most one query vector on CPU
   using selected Topic + its originating Perception speech. Same-viewer
   correlated recent words retain their lexical tie-only purpose. Search
   candidates by cosine similarity; one bounded association neighbor may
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
   an invented taxonomy or LLM-generated world law. Unpublished DREAM review
   recovery removes its derived links atomically. Different session/world
   details remain historical/unknown; level is not persistent world identity.
5. Context Compiler emits the original approved projection with an optional
   LEXICAL / SEMANTIC / ASSOCIATIVE_CANDIDATE retrieval hint, never the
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

This candidate only pre-indexes currently granted rows at session startup.
It does not yet implement a DB-wide authorized ANN index, a hierarchical
taxonomy learned from arbitrary DREAM prose, or automatic whole-Memory
permission; these would require separate design. Synthetic thresholds
are provisional. A known false semantic result must remain uncertain.

Run isolated tests with:
```bash
export OPENVINO_TELEMETRY_OPTOUT=1 HF_HUB_DISABLE_TELEMETRY=1
export RELAY_E13_TEST_MODEL=/path/to/verified/local/bekko
PYTHONPATH=src:. python -m pytest tests/test_v02_e13_semantic_recall.py tests/test_v02_e13_studio_integration.py
OPENBLAS_NUM_THREADS=2 OMP_NUM_THREADS=2 PYTHONPATH=src:. python \
  experiments/e13_semantic_recall_bench.py --model "$RELAY_E13_TEST_MODEL" --out e13-bench.json
```
