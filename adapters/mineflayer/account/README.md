# Prepare a locally owned Java account (separate from Relay execution)

This helper uses the already-pinned Mineflayer 4.39.0, minecraft-protocol
1.68.0 and prismarine-auth 3.1.1. It does not alter the default offline
isolated trial bridge, World/save, Self, existing Minecraft identity, or
Relay runtime. It installs no new dependency, reads no passwords, and does
not authenticate or connect unless the owner manually invokes a command.

## 1. Set the Java profile name

Sign in to [Minecraft My Games](https://www.minecraft.net/ja-jp/msaprofile/mygames)
using the intended Microsoft account that has acquired the PC Java edition.
Set the **Java Edition** profile name, not just the Xbox gamertag. Choose the
owner's actual available name: see
[official profile-name instructions](https://help.minecraft.net/hc/en-us/articles/4408950195341).
Do not use a different person's account. A desired name is not confirmed
available until the official profile page accepts it.

## 2. Confirm the account, without joining a game

Use a separate source checkout or staged copy on the **owner's existing WSL**
Linux filesystem, not the active real-world trial's source. From that root
with the pinned dependencies installed (`npm ci --ignore-scripts --prefix
adapters/mineflayer`):

```sh
node adapters/mineflayer/account/local_auth.mjs profile YOUR_JAVA_PROFILE_NAME
```

Run manually in your own interactive local WSL terminal. Do not run this
via a recorded tool, agent shell, CI, redirected output, or an untrusted
remote session. The CLI refuses noninteractive mode. If authentication is
needed, it presents the provider's short-lived user code directly in the
owner's controlling terminal. Independently open **https://www.microsoft.com/link**
in your own browser. Sign into the intended account and review the Microsoft
consent prompt; the underlying Prismarine flow uses the upstream
minecraft-protocol default Microsoft client title. Cancel if the account or
consent is not what you intend. Do not share the code or screen with anyone,
paste it into chat, or give it to a third party.

The device-code method is documented by
[Mineflayer](https://github.com/PrismarineJS/mineflayer) and
[node-minecraft-protocol](https://github.com/PrismarineJS/node-minecraft-protocol/blob/master/docs/API.md).
The account's Java profile comes from the actual auth result; an existing
verified identity must match both name and UUID. No password is passed to
Mineflayer, and the profile operation does **not** connect to a game server.

Expected result: `PROFILE_VERIFIED YOUR_JAVA_PROFILE_NAME`. Report only
that status, never any token, cache content, code, login URL with a secret
query, or password. A valid profile and token are the login identity;
they do not independently prove the specific purchase transaction.

The dedicated cache is inside the local Linux home:
`~/.local/state/relay-self/minecraft-auth/YOUR_JAVA_PROFILE_NAME/`.
The helper verifies ownership, private modes, and no symbolic links, and
uses exclusive locking. This is a secret-bearing directory: do not copy it
to Windows shared paths, repository, Drive/Library, evidence bundles,
logs, or another computer, and do not include it in any project export.

The only credential-free metadata produced in that directory is
`verified-java-profile.json` (name + UUID). It is not proof of a
successful game join and remains local. An incorrect account/profile or a
mismatched prior UUID fails rather than overwriting the verified receipt.
If the wrong account was selected, stop; consult the owner before moving
the dedicated cache aside and repeating login. Do not erase unrelated
Minecraft credentials. If a forced stop leaves the lock, first prove there
is no preparation/probe process using that cache before addressing it.

## 3. One explicit disposable online-mode server probe (separate approval)

Do not turn an existing test world into an online world or reuse its saves:
offline and authenticated Java UUIDs differ, so player data and ownership
may differ. The old offline experiment remains untouched.

Prepare a **new** disposable Paper 1.21.8 directory, local loopback only,
different non-default port, `online-mode=true`, `white-list=true`, and a
whitelist containing only the verified Java name and UUID. Use a separate
server instance, no retained World/save, no other user, and no public/LAN
listener. Use the already authorized server/EULA setup, do not alter
firewall or open ports. Explicitly confirm the intended process/port, and
only then run, using that actual server.properties file path:

```sh
node adapters/mineflayer/account/local_auth.mjs probe YOUR_JAVA_PROFILE_NAME 25587 /absolute/disposable/paper/server.properties
```

The port above is an **example**, not an assigned target. The helper checks
the supplied local properties + whitelist, uses the existing isolated
auth cache, requires an exact authenticated Java identity *before* opening
the game socket, and requires encryption plus the same server-reported
profile at spawn, followed by the bot's terminal end. Re-authentication
is not silently triggered by this command: return to the owner's manual
profile step if required. No move, attack, chat, inventory command, or
Relay execution is requested; only ordinary Mineflayer login/connection
and disconnect. No GPU, no cognition. The check is not a proof that
arbitrary online servers allow this bot or that an old save migrates.

Expected result: `AUTHENTICATED_LOCAL_JOIN_AND_END YOUR_JAVA_PROFILE_NAME`.
A separate owner-controlled/runner check of the disposable Paper join /
quit and cleanup is required before any normal authorized integrated trial.
The real authenticated Body must later be explicitly integrated with
profile binding and new-world or carefully migrated save handling. This
preparation command intentionally does not grant that authority.

## Offline verification

```sh
node --test adapters/mineflayer/account/local_auth.test.mjs
```

Tests use synthetic identities and mocked transport, not a real Microsoft
account or game server. The real dependency loading check verifies the
existing locked package versions without any sign-in. The actual profile
and online-mode connection require the owner's own account, actual
Microsoft authorization, and a separately approved test.

## 4. Explicit authenticated Relay Native WorldBody

The normal observation and armed Minecraft DEV launchers now accept an
optional authentication field. Omitting it continues the original offline
protocol and existing isolated test workflow byte-for-byte on the wire.
For example, the **receive-only** local test configuration is:

```toml
world = "minecraft_observe"
backend = "mock"

[minecraft_observe]
isolated_dev = true
port = 25587
username = "YOUR_JAVA_PROFILE_NAME"
auth = "microsoft"
life_view = "v1"
```

The same authentication option is available in an explicitly armed
minecraft_dev configuration (including the physical activity body in
Studio). The usual operation, policy, WAL and capability requirements still
apply; authentication never grants an operation. The old offline native
return binding is not accepted in authenticated mode.

After manually verifying the Java profile and preparing a dedicated
**online-mode** Paper instance as above, set the local process binding
for that exact owned instance before starting the ordinary authorized
Relay command:

```sh
export RELAY_MINECRAFT_AUTH_SERVER_PROPERTIES=/absolute/disposable/paper/server.properties
export RELAY_MINECRAFT_AUTH_SERVER_PID=THE_OWNED_PAPER_JAVA_PID
```

These two local environment values are not emitted to Perception or the
startup attestation. The Native child checks the known Paper directory,
Java PID and precise IPv4 listener inode before authentication and again
before opening the socket. It checks the explicit online/secure-profile,
one-player whitelist and same verified account. Other listeners, unknown
processes and foreign playerdata make this launch ineligible. No public or
LAN server, default game port or old offline save migration. The example
port/PID/path are not auto-discovered, opened or changed by Relay.

The existing private profile receipt/cache is reused unchanged in its
owner-local Linux directory; the exclusive cache lease spans the Native
process lifetime. The upstream login must resolve the exact verified Java
profile before the game socket is opened. The actual encrypted server
connection must report that same identity before existing spawn/Perception
and Body incarnation admission. The game UUID is internal evidence, not a
new Self identity, JSONL field, config value, prompt or log. An expired
cache fails with MICROSOFT_AUTH_REQUIRED; the Native bridge never prints a
device code, asks for a password or retries interactive login. The owner
runs the manual profile command again if required.

For an external disposable Paper, start the explicit receive-only Native
Body with a separate temporary Self or probe; do not point it at the
existing offline world or rewrite its player data. Actual integration of
a persistent Self with a newly authenticated World is a separate authorized
save/world decision. Console-managed Paper does not yet bind its new
authenticated process generations automatically; that management mode
is rejected rather than guessed. Ordinary externally owned local
authenticated starts and explicit Studio physical activity can use this
mode; authenticated sessions are not automatically restarted.
