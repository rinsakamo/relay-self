# B4 / RC14 · local Console route contract (CPU only)

No World routes are installed by default. Only the in-process app factory
accepts an explicitly supplied `PaperWorld` for a local, authenticated HTTPS
Console. Its fixed target and its rights come from the injected authority,
not from a request or a discovered process. A status reader cannot create
control rights. The routes are independent of the Self and public chat APIs.

- `GET /api/paper/status`: verified state, player count or unknown, available
  operations, and (only for the current owned process) the opaque shutdown
  confirmation and whether another confirmation is required.
- `POST /api/paper/start`: an empty JSON object. Only a freshly verified
  stopped slot can launch; a running server is not adopted.
- `POST /api/paper/shutdown`: exactly `confirmation` (32 lowercase hexadecimal
  characters), `confirmed` and `players_confirmed` (booleans). Confirmation is
  mandatory. Others present or unknown participation require both affirmative
  answers. If the generation, target, participants or Relay binding change,
  stop and ask again using the latest status.

All three require a verified Console login, HTTPS, a direct IPv4 loopback
peer and the configured Host. Queries, noncanonical paths and ambiguous
session cookies are rejected. Mutations also require the matching Origin,
JSON and the management header. After probing, the controller re-verifies
the same request's authority. A deferred adapter must recheck it immediately
before the final compare-and-issue step as documented in
[Paper control](v02-b4-paper-world.md). No authenticated response or
Cookie renewal survives loss of authority during the operation.

Acceptance is not completion. On a disconnect, timeout or loss of access,
get current status after authenticating; never replay automatically.
No Console-managed launcher, listener, live credentials, LAN grant, RCON,
command input, participant warning UI or combined World/Self workflow is
installed here. This does not qualify a real Paper process, its independence
across Console restart, or RC-D6.
