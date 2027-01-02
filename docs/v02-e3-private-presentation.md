# E3 — Private presentation scene

This is a closed, read-only display for the **same E2 Studio Body**. It is a
small step from a prerecorded visual prototype toward a real presentation
pipeline, not another cognition loop or a new platform adapter.

- Open the owner-authenticated Studio as before using the explicit loopback
  entry point in [E2](v02-e2-private-studio.md), then choose
  **配信表示（非公開）** or open `/studio/stage` in the same logged-in browser.
- The scene reads the current active Studio Body's last delivered mock CHAT
  text, selected expression, and last eight accepted synthetic comments.
  These are read-only display fields, not promises of actual sound,
  animation, deliberate speech duration or viewer reaction. Incoming
  comments remain comments, including ones still queued for cognition.
- The stage has no mutation endpoints. It does not select speech, trigger
  L0/L1/L2, acknowledge external playback, replay past audio, or write
  Memory/Continuity. It does not expose viewer handles, session or request
  IDs, private analysis, prompts, unshared Memory or goals.
- On STOP the server's active projection is empty, even during ordinary
  Runtime retirement. Disconnect, a failed read, expired/revoked owner
  authentication and pagehide clear the display. The next complete snapshot
  replaces any previous text; only fresh Body outputs are eligible. This
  does not promise to remotely erase screenshots or data already displayed
  to the owner. Browser polling observes server retirement at the next
  successful refresh; an idle portrait is purely static.
- The game panel is explicitly disconnected; it is not capture or a rendered
  Minecraft view. No audio, mouth animation, synthesis or voice registration
  exists in this stage. E1's external AITuberKit renderer remains separate.
  No external accounts, LAN exposure, OBS or streaming are added.

## Optional local presentation artwork (owner supplied)

No particular identity or image is built into the Relay repository. Add a
nested table to the **existing** Studio configuration, using a label and
your own authorized still PNG:

```toml
[studio_private.presentation]
name = "ReLM / リルム"
portrait = "relm-portrait.png"
```

Create `studio-assets/` beside that TOML (not beneath or overlapping the
Self's data directory) and place `relm-portrait.png` there. Simple basename
only; no paths, symlinks, URLs, uploads or arbitrary file browsing. The owner
may also omit the entire table for the default static placeholder, or omit
`portrait` for a custom text label. Sizes: at most 4 MiB, at most 2048 pixels
per edge, 8-bit non-interlaced RGB/RGBA PNG, with only bounded display
metadata (no compressed metadata or animation chunks). The image is loaded and checked
once before the Self starts. Bad assets fail startup before cognitive work;
there is no cloud fallback. Changing the asset requires the next explicitly
approved Studio startup. The stage loads the exact current asset using a content version, not a
persistent stale image URL. A still image is **not** a rig or actual expression
variant; the optional selected expression is represented by text only.

The prerecorded ReLM sample demonstration is distinct from this pipeline.
Do not attach that fixed sample to arbitrary generated dialogue or report
audio success from a caption. Later work requires a compatible actual
avatar/renderer and local TTS for the *exact* dialogue, correlated
presentation receipts and measured end/interruption behavior. Voice model
training, real model runs, real Minecraft capture and actual streaming are
separate approvals.

## CPU verification

```sh
python -m pytest tests/test_v02_e3_presentation.py tests/test_v02_e2_studio_console.py tests/test_v02_e2_studio_session.py
node tests/test_v02_e3_stage_ui.mjs
node tests/test_v02_e2_studio_ui.mjs
```

ASGI and actual in-process Runtime with CPU proxy cognition are exercised;
browser behavior is checked in a DOM stand-in. No listening services,
hardware, real model, actual audio or public connection are required.
