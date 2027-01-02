# Private viewer identity across Studio restarts

A production private Studio startup now restores its owner-admitted synthetic
viewer registry, only after the exact Self disclosure and exclusive launcher
lock have been validated. The registry belongs to the exact resolved Self
directory, Self identity and World. Its random viewer handles and distinct
internal actor IDs are unchanged on a fresh Studio process for the same scope,
so existing separately scoped Relationship experience can apply again.
Display names are never identity evidence. Same-name admissions remain distinct
and a revoked handle cannot be restored from a Self save.

The private owner-side store is a mode-0700 sibling directory of the Self
directory, with a derived scoped name, not a new Memory database. This keeps
viewer admission and revocation authority outside the Self backup/restore
lifecycle: restoring an older Self Save Point does not resurrect a revoked
viewer. It contains 64 or fewer admitted handles, actor IDs and display names;
no speech text, prompts, Self cognition or platform credentials. The existing
owner authenticated Studio can list admitted viewers and revoke an identity.
A fresh scope (e.g. another World, copied Self directory, or different Self
identity) does not inherit these handles.

Version, scope, size, ownership, file/directory mode, no symlink/hardlink,
unique keys and distinct random identity fields are checked. Writes compare
the expected current record under a nonblocking private directory lock, then
replace an fsynced mode-0600 file atomically and fsync the directory. Malformed
or unreadable saved authority prevents startup; a failed or uncertain ongoing
write invalidates that in-memory registry rather than permitting stale viewer
authority. The owner can recover separately after resolving storage issues.
No automatic repair or reoccupation by name is performed. In-process fixtures
that explicitly construct a new StudioWorld continue to have an ephemeral
registry by default. Actual AITuberKit v2 remains anonymous; this is not
platform account verification, public ingestion, or a renderer change.

Queue, offer, session and reply references remain transient and cannot be
replayed across restart. Existing Relationship permission remains required to
expose prior experience. Voice, face, renderer and other Worlds are unchanged.
