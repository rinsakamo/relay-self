# B4 / RC14 · local Console route contract (CPU only)

See [the PC operator entry point](v02-console-local-paper.md) for authenticated
loopback HTTP and an opt-in managed Paper. No World routes are installed by default. Only the in-process app factory
accepts an explicitly supplied `PaperWorld`. The product CLI makes that grant
only in the local, authenticated HTTP mode. Its fixed target and its rights come from the injected authority,
not from a request or a discovered process. A status reader cannot create
control rights. The routes are independent of the Self and public chat APIs.

- `GET /api/paper/status`: verified state, player count or unknown, available
  operations, and (only for the current owned process) the opaque shutdown
  confirmation and whether another confirmation is required.
- `POST /api/paper/start`: an empty JSON object. Only a freshly verified
  stopped slot can launch; a running server is not adopted.
- `POST /api/paper/shutdown`: exactly `confirmation` (32 lowercase hexadecimal
  characters), `confirmed` and `players_confirmed` (booleans). Confirmation is
  mandatory. The local PC mode does not ask about participants; a change in
  target or generation still invalidates the confirmation. Other policy modes
  must not skip a required participant confirmation.

All three require a verified Console login, the configured scheme, a direct IPv4 loopback
peer and the configured Host. Queries, noncanonical paths and ambiguous
session cookies are rejected. Mutations also require the matching Origin,
JSON and the management header. After probing, the controller re-verifies
the same request's authority. A deferred adapter must recheck it immediately
before the final compare-and-issue step as documented in
[Paper control](v02-b4-paper-world.md). No authenticated response or
Cookie renewal survives loss of authority during the operation.

Acceptance is not completion. On a disconnect, timeout or loss of access,
get current status after authenticating; never replay automatically.
No LAN grant, RCON, arbitrary command input or combined World/Self workflow.
