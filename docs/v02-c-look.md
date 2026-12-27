# C LOOK: bounded directional Perception profile

LOOK remains opt-in in an isolated Minecraft 1.21.8 DEV body, in the explicit
operation list. The ordinary all-directions, 16-block, 16-entity read and
normal threat/actions remain in service. LOOK sends no movement, control or
orientation packet, and does not turn that ordinary read off.

A stationary, grounded current body can offer a weak LOOK alongside ordinary
SELECT choices and DEFER, even with no nearby trunk, chest, or other entity.
The option reuses the same exact-body request, before snapshot, and WAL. A
forced pose correction, world/actor change, stale probe, or mismatched request
does not publish a LOOK result. ACK alone is not observation.

Only the matching first after-probe adds the focused profile to the ordinary
read. Entity facts use the same bounded current-registry recognition as the
nearby profile, with a 40-block maximum and a 60-degree horizontal fan (the
chosen heading ±30°). Keep the already covered 16-block ring out of the
extra result. Only current, confirmed incarnations known to that body are
eligible, and use at most the nearest 16. The focused profile reports their
presence, including through solid or unloaded intermediate space; it does
not claim the actor saw through a wall. An unreceived or unknown entity is
not declared absent.

Block and terrain categories keep their existing rules, local bounds and
loaded samples. The focused reply can carry an exact additional nearby
front-surface block already positively read by the shared terrain sampler.
It cannot certify that the surface blocks a particular entity, whether a
remote cell is loaded, or whether there is a usable route. Existing normal
features/objects aren't copied into an identical second fact, and LOOK
does not walk or load a 40-block volume looking for blocks. Empty and
surface-only samples are both legitimate one-shot results.

The bounded result enters a distinct Perception field for the matched frame.
It can appear once as a recent, optional observation in the next ordinary
SELECT context; it is not an automatic MOVE, target authority, safety
assertion, or scheduled decision. In particular the body must still verify
any short MOVE segment with its own existing proof. A directional body exposes forward, left, right, and back as separate ordinary
choices sharing the actual pose. The selected heading is virtual: the body
does not rotate. Each uses the existing bounded registry and loaded terrain
profile; only forward may include the ordinary near front-surface ray. A
settled sample retires that heading without suppressing the other unseen
headings, even when no MOVE route or neutral observation follows. The
current-cell heading set and area history suppress same-conditions repeats;
DEFER does not trigger any automatic scan. Legacy single-direction bodies
keep their original forward-only behavior.

A successful LOOK may open one ordinary LOW QUESTION about a newly observed
kind from that same run. It competes in normal SELECT; deferring, choosing
something else when offered, or failing the final eligibility check consumes
that LOOK opening. This does not change ordinary Perception QUESTION deferral.
The current opportunity is valid for at most 64 subsequent frame sequence
increments and expires on contradictory evidence or loss of scope. An
already-admitted valid QUESTION whose observation merely ages can remain
historical without current action authority. Absence from the
shorter normal observation is not evidence of disappearance. The question
grants no physical action permission.
