# Resume from a stopped Self and the same Minecraft World

The existing `start` / `studio` entry point resumes the latest valid
Self Save Point. It always creates a new Runtime session, fresh Perception,
Capability, Execution and Native session. The physical ledger must already
be ready. An unmatched prior `RUN_STARTED` is retained as history, not
restored as an active command, nor artificially completed. A saved Will
may rebind only through fresh qualified observation. No new cognition or
recovery module is necessary.

A Self Save Point and a Paper game save are **different**. The normal daily
Self backup does not include the Paper worlds or physical journal; restoring
only a Self backup and mixing it with an arbitrary game save is not this
operation. The previous integrated trial's return phase used a fresh
Paper world, not the original Minecraft world. A future resumed trial must
use the saved world from the selected stopped phase.

## 1. Disarmed preparation, original remains untouched

First verify the original's actual Native disconnect, Paper graceful save
and exit, model/port/process release, matching Self/World pairing, and
absence of another owner. If the previous run ended abnormally, do not
claim a normal final shutdown. A successful periodic checkpoint and a
settled journal may still be eligible for an explicitly authorized new
session. If physical control, a journal reservation or World save is
unknown, remain HOLD; do not repair the journal or reset the world.

The following command is an offline preparation only. All sources must
be stopped and consolidated. The destination must not exist. Use the
new exact source checkout and the existing Python environment.

```sh
PYTHONPATH="$SOURCE/src:$SOURCE" "$PYTHON" -B -m tools.v02_prepare_minecraft_resume \
  --self "$ORIGINAL/shared-self" \
  --paper "$ORIGINAL/RETURN/paper" \
  --destination "$NEW_RESUME" \
  --username C3DevWindow --generation 13 \
  --studio-world relm-native-sequential
```

The final four values above select the example integrated trial's **last**
Minecraft phase. For another trial, explicitly use its actual configured
bot username, Save Point generation, Paper path and (if applicable) Studio
world ID. Omit `--studio-world` only for a trial without a viewer registry.
Do not call `create`, `provision` or the earlier fresh-Paper helper.

The preparation acquires the source Self read lease and the stopped
Paper directory/Java level-file read leases, verifies the existing
checkpoint's complete Memory prefix, retained events, SQLite identities
and integrity. It copies both valid Save Point slots, Memory, Soul, Self
identity and the consolidated physical journal. It requires the
`EffectJournal.ready()` contract on the isolated copy without closing,
replaying, or editing any prior reservation. It copies the saved world(s),
including region/entity/POI data, level metadata, offline player's NBT
and existing prepared Paper inputs. It verifies their original/copy
SHA-256s before/after copying, including the world UID, level.dat and
playerdata. It never starts or rewrites Paper. The check validates
compressed NBT availability and identity, not live body readings.

The Studio viewer registry is private and path-scoped. When requested,
it is copied to the new correctly derived namespace, preserving the
actual viewer identities. Old login sessions, cookies, passwords, live
sockets, Java leases, old owner records, logs and in-flight requests are
not moved. The private `resume-manifest.json` lists the evidence hashes
and disarmed preparation result. An interrupted preparation has the
existing restore-incomplete startup fence or no published output. Never
use an incomplete output. The manifest is not a live action grant or
formal retrospective owner proof.

## 2. Next explicitly armed Native trial

- Pin the newly selected exact product source, Paper assets, Java,
  Node/Mineflayer, engine and model as before. Check the copied persistent
  bytes against the manifest before starting. Use the original isolated
  offline UUID/username and world directory. Never start the original or
  two copies of the same Self simultaneously.
- Start Paper only in `$NEW_RESUME/paper` with the existing local owned
  Paper launch path (see [Local Paper in the PC Console](v02-console-local-paper.md)),
  or the prior owned Native harness adapted to open a prepared existing
  directory. The harness's fresh-world asset/config/bootstrap branch
  and any worldspawn, seed, teleport, gamerule, block or inventory
  initialization are **not** run. The existing pinned Paper/Java launch,
  listener ownership, orderly STOP, save and release checks still apply.
- The new Relay config's `directory` is `$NEW_RESUME/self`. Retain the
  same active Minecraft operations, same Studio world ID if used, same
  Self/Soul and separately approved disclosure references from the
  copied Memory. Re-read the current accepted grants and viewer handles;
  use new local Console authentication. L2's post-stop state does not
  carry an old pending utterance or old action authority.
- Use the ordinary explicit `relay start --config ... --arm-isolated-dev`
  or, for physical activity + local Studio, the existing explicit
  `relay studio --config ... --arm-isolated-dev --arm-private-aituber --local-console-http`.
  Do not re-run the original MC/VT/RETURN one-sequence runner (it creates
  or verifies a different starting save and prepares a fresh world).
- At first Body READY, independently compare the new logged-in bot's
  UUID/dimension, loaded position, inventory, HP/hunger and observed
  world identity against the retained save wherever observable. If they
  differ, report the actual observation (e.g. physics or respawn), not a
  fictitious match or old state. Do not force the remembered values.
  Confirm same Self, Memory/Understanding/Will, new Runtime/Native
  session IDs, no pending old RUN or physical request replay. Then let
  ordinary fresh cognition proceed; checkpoint and orderly retire at
  the normal stop. Verify Paper save and ownership release, and preserve
  the untouched original separately.

## 3. What CPU tests measure

The tests create a real Runtime QUESTION checkpoint during in-flight
inference and preserve that published cut as a stopped fixture. The
disarmed CLI copies a synthetic Paper save with three world directories
and offline player NBT. The real DevStartup factory validates the
same physical ledger, and the existing Runtime entry point is exercised
with a synthetic fresh Body. Old Frame/action references are rejected,
no old unfinished question runs again, new save generation increases,
viewer IDs and original files remain unchanged. Negative controls cover
active owners, incomplete prefixes, wrong generation/identity, unresolved
physical operations, missing player/world data, linked files and existing
destination. This is not a real Paper/NBT physics confirmation; that is
the next explicitly armed Native trial.
