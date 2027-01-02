# Private Studio speech projection

A successful mock Studio SEND adds one event after ordinary delivery admission
for either a selected response or a selected autonomous opening. The event is
not a microphone observation, an actual sound receipt, or a new cognition
action. Comments, prompts, DEFER and rejected/duplicate/stale sends add none.

Authenticated same-origin GET /api/studio/speech-events projects only:

    {active, epoch, head, events: [{sequence, text, expression}]}

Each connected Body has a fresh random opaque epoch separate from Self,
session, request, and actor IDs. Head starts at zero and advances once per
successful SEND. The latest 32 contiguous events are retained. STOP and close
clear authority and all event data; inactive is epoch=null, head=0, events=[].
Reconnect uses a new epoch. There is no persistence or public channel.

The generic SpeechFeed module accepts snapshots from a host and hands one
frozen event at a time to an async sink, with an AbortSignal. First snapshot
and epoch changes only baseline; no previous captions are sent to the sink.
Same-epoch reordered/duplicate snapshots are ignored. Missed events (gap),
malformed/offline snapshots, and queue overflow invalidate pending speech
rather than replaying backlogs. The sink must cooperatively honor abort.
The host must reset on page/auth/transport loss and poll serially; the module
does not fetch, open TTS, access physical audio, or add any external provider.
