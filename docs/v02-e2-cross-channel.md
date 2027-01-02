# Stage E2 Cross Channel — closed CPU implementation

Design: #1204 (Cross Channel), #1202 (AUTOMATIC TALK), #1168. This is an
increment to the merged R2 core refactor. One Self, one cognitive slot, one
ordinary TALK episode, independently controlled activity and communication.

- `ChannelRef` binds the positive route, its current connection generation,
  WORLD/EXTERNAL, and actual PUBLIC/PRIVATE visibility. Visibility is the
  adapter's configured scope, not the selected Audience. Existing single
  Body routes without explicit ChannelRef keep the prior wire. Existing
  public Native chat is enabled only with `reply_public`; it uses an
  AUTOMATIC TALK with one segment over the already single-use native chat
  pipe. Closed Studio retains its finite multi-segment episode.
- Two independent read streams keep their own source sequence. Source
  occurrence keys include session, route, generation and source sequence;
  on actual accepted contact, Continuity supplies the total-order reference
  for TALK interruptions. No contact sequence becomes a movement/effect
  receipt. The Body still independently validates its exact offer, writes
  once, reports SENT/REJECTED/UNKNOWN, and does not replay unknown delivery.
- Delivery selects its actual route owner. Public World output uses a
  separate positive minimal Self/Soul grant by default (no Studio
  experience/understanding/Will, live activity, private dialogue or
  expressions); an explicit trusted World disclosure callback may supply a
  grant for the exact destination. Shared TALK never borrows internal
  cognition authority. Source-relative replies remain source-bound; another
  route requires a separate observed floor/input and ordinary L1 selection.
- Studio owner stop/observed link failure retires the communication
  generation independently of native physical activity. Explicit
  `OutdoorStudioWorld.reconnect_communication(new_adapter)` accepts only a
  retired old owner, same logical route/disclosure/actual visibility and a
  fresh adapter generation. No automatic reconnect or external account
  connection. Physical death still interrupts activity through existing
  cancellation/STOP and allows the independent presentation route and new
  TALK. Stable provider event IDs are deduplicated across generations in the
  bounded in-session Perception history; same text and same local sequence
  alone are never duplicate-event evidence.
- An adapter-proven `ActorRef(namespace, account)`, optionally bound by a
  trusted explicitly supplied `ActorLink`, allows bounded Relationship
  contact counts from confirmed accounts to be shared when the current
  route's Relationship projection is authorized. The prior route-local
  identity is preserved when an account is not attested (native sender
  UUID does not by itself assert a cross-provider account). A name, text,
  donation, claimed identity or successful dispatch cannot create a link or
  a reaction. Names/claims/raw Recent remain separately route-scoped and
  generation-safe. The existing single SQLite Memory and Continuity remain
  the source; no relationship store or additional LLM.
- Existing closed Studio/Native adapters are the implemented endpoints.
  Public platform services, automatic account linking, external account
  management UI, media/streaming, ASR/VLM, acoustic playback and new
  physical capability are out of scope. Initial combined startup still
  requires both explicitly configured owners to establish readiness.

CPU entrance: use ordinary `relay_v02.runtime.start` through the existing
Studio and real Python Native adapter with a scripted (non-server)
Mineflayer child. `tests/test_v02_e2_cross_channel.py` asserts exact
same-number input on both routes, private granted memory never entering
World output, one LLM, independent reconnect during Native activity,
verified-actor contacts without cross-route name disclosing, source
generation retirement and provider-ID dedup. Real World/LLM/public
operation is not executed by these tests. Run the existing outdoor,
automatic TALK, relationship/dialogue, native chat, grounding and studio
regressions alongside these tests.

```sh
python -m pytest -o addopts='' -q tests/test_v02_e2_cross_channel.py \
  tests/test_v02_outdoor_studio.py tests/test_v02_e9_automatic_talk.py \
  tests/test_v02_e6_dialogue_memory.py tests/test_v02_e0_relationship.py \
  tests/test_v02_b4_native_chat.py tests/test_v02_e7_dialogue_context.py \
  tests/test_v02_shared_reply_grounding.py tests/test_v02_e13_studio_integration.py
```

C1 owns related understanding retrieval/meaning/topic formation and C2
owns Understanding/Will growth and condition evidence. E2 provides
`SpeechBinding.channel`, `SpeechBinding.source_key`, `accepted_order`,
`Perception.channel_current(binding)` and actual SPEECH_SENT/observed
response fields (`route`, `speech_sequence`, `channel_generation`,
`channel_kind`, `channel_visibility`). A SEND does not establish social
success. Subscribe to observed evidence; do not add a separate authority.
