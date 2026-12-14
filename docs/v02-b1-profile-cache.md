# RelaySelf v0.2 B1: CPU-only performance Profile reuse

Scope: the persistence and startup-reuse parts of CB02 / CB-D1 (#1163)
and RT05 / RT07 / RT-D6 (#1166). This is not the A5 benchmark (#1177/#1178)
or evidence of a live Backend run.

- Provide one shared Profile directory outside individual Save Points. The
  filename is a digest of canonical configuration JSON, and the file's
  embedded configuration must independently match. The adapter must
  identify the connected rig and model before lookup: CPU/GPU/VRAM, Backend
  version, exact model digest, quantization, tokenizer and Chat Template
  revisions, configured capacity, offload, and the explicit SELECT mode.
  The key also carries the digest of the remaining effective performance
  settings (e.g. batch/thread settings and KV/attention options), not
  authentication or person/individual metadata.
- The Runtime runs the injected preparation after Backend.connect and
  before WorldBody.connect, under the normal startup deadline. A valid
  exact match is reused. Missing, malformed, incompatible or explicitly
  bypassed Profiles go to bounded calibration. Unavailable measurements,
  I/O errors, or timeout abort startup; there is no invented default or
  fallback to a Profile from a different configuration.
- The provisional CPU fixture format verifies stable context capacity,
  the supported SELECT identifiers, and measured sample inputs and times
  for SELECT and THINK. New measurements are validated and atomically
  published from a temporary file in the same directory. Returning to a
  previous configuration can reuse its own file; no cache is saved with
  an individual or restored from a Self Save Point.
- Injected mock measurements are only used in tests. The default CPU
  startup path is unchanged. The normal Launcher can opt into the llama.cpp
  [measurement](v02-b1-think-wire.md) and [budget](v02-b1-observed-budgets.md)
  paths. Rig identity still requires operator verification; a model alias
  alone cannot prove hardware, GGUF, tokenizer or template identity.

Run `python -m pytest tests/test_v02_b1_profile.py` for deterministic
configuration-variation, corruption, failed publication and Runtime startup tests.
