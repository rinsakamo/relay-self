# B1: structured THINK replies on the shared llama.cpp backend

This slice implements the frozen CG03/CG05/CG08 reply contract in
[#1161](https://github.com/rinsakamo/relay-self/issues/1161). The ordinary
Launcher and Runtime use one Backend for both stages. Neither the synthetic
tests nor an existing A5 report qualify this build against a live model.

- SELECT/PICK and THINK_REPLY use the same single-slot completion
  lifecycle. THINK_REPLY reserves a provisional DEV cap of 256 output
  tokens against the rendered input (8192 context); it is not a measured
  production budget. L1's output and label checks are unchanged.
- The exact bound Context is sent without adapter routes, run IDs, or
  hidden Understanding entries. Schema-constrained JSON contains a
  primary reply and optional ADD/MODIFY proposals. MODIFY is limited to
  presented IDs. The existing parser and Execution still validate the
  reply, optional changes, request/session, and current revision.
- Truncated output is invalid even if it happens to parse. A matching
  terminal completion and a separate idle observation are required
  before dispatch ownership releases the slot; after a lost or
  mismatched completion it is not safe to infer idle from transport.
- A body invalidation or Runtime task failure can cancel the caller's wait,
  not the request-owned bounded stop proof. Join that single proof before
  releasing the cognition slot, including on a repeated caller cancellation.
  A confirmed stop discards the obsolete answer and still propagates the
  original caller failure; it never converts a failed Runtime into a normal
  save or admits a new request in the failed session. An absent or negative
  proof remains STOP_UNKNOWN under the same terminal-plus-idle contract.
- Tests run both levels through the same Runtime adapter with fixture
  responses, including accepted and rejected updates, invalid optional
  output, truncation, token capacity, and failure to confirm stop.

Next verify exact HEAD with the pinned local build and real Gemma.
This patch does not enable a Minecraft connection, establish a measured
THINK budget, or declare B1/QUAL complete.

## Profile and review follow-up

Profile measurement is opt-in with the local llama.cpp DEV configuration.
The rig manifest must describe the actual, independently checked deployment;
runtime confirms the configured alias, build, slot count and context, not the
GGUF digest or GPU identity. Use a dedicated loopback instance with no other
client or Launcher attached. The per-adapter stop latch does not implement
ownership across launchers or external clients. After stop becomes unknown,
do not start a fresh Launcher against that server until its exclusive owner
has resolved the old request or recycled the dedicated process.

```toml
[llama_cpp.profile]
directory = "profiles" # Shared absolute path or path relative to this configuration.
force = false          # true repeats measurement on each activation; reset afterward.

[llama_cpp.profile.rig]
cpu = "verified CPU"
gpu = "verified GPU"
vram_bytes = 12884901888
gpu_layers = 49
model_sha256 = "<verified 64-digit GGUF sha256>"
quantization = "Q4_K_M"
tokenizer_revision = "<verified tokenizer revision>"
template_revision = "<verified template revision>"
settings_sha256 = "<verified effective backend settings sha256>"
```

A canceled preparation does not start any further HTTP calls; the one
in-flight metadata or tokenization request can still finish. No completion
is dispatched and no calibration profile is saved after incomplete probes.

The B-only calibration key includes `llama-profile-b-only-v5-question-intent`, the output
reservation used by the probe and the effective settings digest. The earlier
probe revisions, including the previous B-only v4 and separate experience-aware v3, never grant
reuse. They are not deleted or silently rewritten. Misses issue three
SELECT (DECISION, PICK, DECISION) and four structured REPLY requests before
WorldBody connection. Hits issue none. The fixed multilingual fixtures go
through the ordinary serializer with 2, 6, 14 and 20 presented Understanding
notes; no live Memory, World, Self files or retrieval service is read. The new
QUESTION intent wire has a separate profile revision to avoid old cache reuse;
these fixed probes do not measure QUESTION generation quality.

The largest observed input plus actual generated output is not a hardware
capacity claim. It may not even cover that prompt plus the full reserved
output. Only an explicit `[llama_cpp.budget]` derives session ceilings from
measured prefixes that fit *both* latency and capacity constraints; see
[observed budgets](v02-b1-observed-budgets.md). No larger size is inferred.
The actual rig, coverage and terminal-stop behavior still require DEV checks.

Chat proposals cannot label the speaker's claim as a Self observation. The
wire schema excludes OBSERVED, and Execution rejects such a delta atomically
without discarding an independently valid reply. A THINK reply requires a
bounded reported token count and cannot contain a function call, tool call,
reasoning or refusal field. Literal special-token-like dialogue still needs
an exact-build template-boundary check in GPU DEV.
