# E2 private Studio audience

The owner-operated mock Studio uses the E0 Runtime, Communication Schema,
SharedContext, Relationship and Memory. It does not connect to a platform
or identify a person from their name or input. Trusted owner code admits
synthetic viewers with independent random handles and separate opaque actor
IDs. Voices, chat text and equal display names cannot establish identity.
The registry remains in-process; explicitly reusing it preserves identities
across a new Body Session for the same Self and World. A fresh process/new
registry issues new identities and does not infer a match. Existing Memory
still holds separately scoped observed experience. No persistent viewer
credential store or real platform identity verification is implemented.

- Only the owner-facing authenticated API should expose viewer handles,
  status and controls. It must supply the current session on mutations.
- At most 64 admitted synthetic viewers, 32 pending comments, 128 recent
  status records, and 4096 comments per Session. Only the head becomes a
  normal speech opportunity, preserving existing single Communication Goal.
  Send, DEFER, revocation, and stop retire exact bindings; no forced reply.
- Feedback must be explicitly supplied by the admitted actor and correlate
  to that actor's earlier delivered output in the current Session. The
  system does not infer sentiment from the text or delivery success.
- A stop closes admission and retires pending authority. This private
  mock path reports delivery, not renderer action or audible playback.
  Optional expression metadata is separate from the text and is no proof
  of actual animation.
- The real vendor v2 adapter remains distinct and anonymous.

An offered comment/open floor that cannot enter cognition (including budget
failure) is bounded by 60 seconds in the Body, following the private E1
offer lifecycle. Expiry retires only the exact pending authority, makes the
next queued comment eligible, and never fabricates a reply or forces a new
action. Already retired frames not yet observed cannot re-enter perception.
