# Local Minecraft first-person preview (optional DEV)

This is a passive browser view of the existing admitted Mineflayer bot. It
adds no second player, game commands, Self/Perception input, LLM request,
recording, encoding process, external account or automatic broadcast. The
World Body remains the only game-action authority. The browser is not an
additional game client. It receives the native bot's nearby loaded terrain
and pose for display, not a claim that Self has perceived every displayed
block or entity.

## Run on the existing local development machine

After the currently running real-world trial has finished and the next trial
is authorized, use the usual local checkout, Node >=22 and (optional install was approximately 930 MiB locally):

```sh
npm ci --ignore-scripts --prefix adapters/mineflayer/preview
```

Start the **next** ordinary Relay Minecraft DEV invocation with the following
environment variable inherited by its Mineflayer process:

```sh
export RELAY_MINECRAFT_VIEWER_PORT=8877
# then run your usual approved local Minecraft DEV command
```

For the owner-approved Microsoft-authenticated Native mode, follow
[local Java account setup](../account/README.md); the viewer does not change
that authentication, identity or owned-Paper eligibility. No second account,
login or credential is used. For either auth mode, after successful Native
spawn publication, open **http://127.0.0.1:8877/** in the browser
on the PC. A local first-person camera follows that bot's actual position,
yaw and pitch. No need to log another player into the game. The preview must
be enabled before the bridge starts; do not restart or modify a live trial to
attach it. For the existing Windows + WSL mirrored setup, try Windows
localhost first. If it cannot reach the WSL listener, keep the viewer in WSL
or troubleshoot with approval; do not change firewall or networking from
this integration. Unset the variable on the next start to disable preview.

Only an eligible isolated Minecraft 1.21.8 bridge (literal loopback server,
non-default game port) may enable the preview; the HTTP/socket service
binds only 127.0.0.1 on the distinct configured preview port. No LAN or
external binding option exists. One browser/OBS source at a time, view
distance three chunks, outgoing-only observation, camera updates at most
10 Hz. Host/origin checks reject cross-site access. No proxy, NAT or
automatic OBS/public livestream is configured. This is **not** an
authenticated LAN or internet service. Local processes with network access
to loopback may view it while it is enabled.

Death, respawn and identity loss retire the client until another accepted
spawn. A changed entity/world/dimension or no health stops outgoing
observations even before the normal lifecycle retirement reaches the viewer. The status indicator distinguishes the connected view from a retired body or stopped service. Reload the browser after re-admission. Ending the bridge, stopping
it or losing its parent closes the service; an optional preview failure
does not prevent the ordinary game from running. Game diagnostics remain
JSONL-only stdout; preview diagnostics go to stderr.

## Windows / WSL localhost preflight

A successful Linux HTTP reply, a Windows TCP/HTTP reply, a connected
browser socket and a rendered image are separate checks. While the preview
is **live**, first check the same loopback URL from WSL and from the
Windows host. For example, use direct IPv4 requests without a proxy:

```sh
# WSL terminal (preview already running)
curl --noproxy '*' -4 --max-time 3 http://127.0.0.1:8877/preview-status
```

```powershell
# Windows PowerShell / command prompt (same running preview)
curl.exe --noproxy "*" -4 --max-time 3 http://127.0.0.1:8877/preview-status
```

A ready preview reports `live:true`; `connected:true` confirms a viewer
socket, not WebGL pixels. Only open the normal browser after the Native
spawn and live status have been confirmed. A timeout after the game has
already stopped is not evidence of a network fault.

If the WSL reply works but the Windows reply fails, test a small synthetic
loopback-only HTTP listener and a synthetic viewer, without starting
Minecraft, authentication, or the LLM. Separate a port conflict from
general host-to-WSL reachability. If only one port is occupied, choose
another unused distinct preview port before the next launch; use that
same port in the browser URL. Do not weaken the viewer's loopback
binding or Host/Origin checks to compensate for a TCP routing failure.

In [WSL mirrored networking](https://learn.microsoft.com/en-us/windows/wsl/networking),
IPv4 localhost is normally available without extra host-IP routing.
[hostAddressLoopback](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)
is for additional host IP addresses, not a requirement for 127.0.0.1.
If basic loopback transport still fails, an administrator can inspect
[the applied Hyper-V loopback policy](https://learn.microsoft.com/windows/security/operating-system-security/network-security/windows-firewall/hyper-v-firewall)
without modifying it. Any firewall/WSL change is a separate owner decision;
do not expose the preview to LAN or the internet as a workaround.

## Renderer and assets

Prismarine Viewer 1.33.0 renders its latest supported 1.21.4 model set for
this 1.21.8 target. State IDs are version-specific; the preview maps block
names and compatible state properties through the pinned Prismarine
registries before sending chunks or updates. An unsupported state falls
back to the same named block's default model; a block absent in 1.21.4
shows a magenta placeholder. Block-entity NBT is excluded. This mapping is
display-only and does not change native blocks, observations or action
results.

The renderer has its own limitations (not the vanilla client; geometry,
entity models, shading and vertical range can differ). No held-item view,
inventory/HUD, sound, weather overlay or exact Minecraft shader fidelity
is guaranteed. First-person display does not show ReLM's own online skin; the
authenticated in-game profile and its uploaded skin remain separate from
this renderer. Do not mistake the viewer's model for a Java-client capture. First-person networking, version projection and renderer geometry are tested
against synthetic chunks; actual browser pixels, sustained gameplay
rendering and native CPU/GPU load still require a local real-world trial.
A browser renderer consumes local graphics/CPU resources even though there
is no server-side encoder.

The optional dependency is pinned in its separate lockfile. The repository
and evidence kits do not vendor `node_modules`, viewer bundles, textures
or Minecraft asset binaries. The dependency's installed license notices
must be retained, and game assets remain subject to their own rights:
see [Third-party notices](../../../THIRD_PARTY_NOTICES.md) and
[Minecraft Usage Guidelines](https://www.minecraft.net/en-us/usage-guidelines).
Distribution of packaged viewer assets or public/commercial broadcasting
is a separate rights and configuration decision. OBS Browser Source can
use the same local URL instead of the PC browser later, but is not installed,
configured or linked to an account by this adapter.

## Verification

```sh
node --test adapters/mineflayer/preview/local_viewer.test.mjs
```

The two dependency-free boundary checks still run without optional
installation. The real dependency projection, geometry and localhost HTTP/socket
tests require the separately installed package and will otherwise skip.
This verification uses no Minecraft server and no new bot or real world.
