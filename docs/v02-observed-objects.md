# Relay v0.2 C: bounded object observations

Minecraft World Body reuses the current six short environment rays to emit the
nearest witnessed trunk (a log cell, not leaves or an inferred whole tree) and
chest or trapped chest, at most one of each. Emit actual block kind and cell;
unloaded cells, obstructions and looks elsewhere do not provide absence.
Existing terrain features and flower/air witnesses do not change.

The optional observed_objects body-frame field scopes these blocks and dropped
items to the World Body connection and current native level/epoch. Drops are a
subset of the existing observed entity list (distance 16, nearest 16 rows).
An item reference is entity ID plus the server-observed spawn sequence. Its
item name is confirmed only by the actual item metadata slot applied to the
current server birth. The internal birth identity also distinguishes two
spawns before the first frame advances the wire sequence. Null means unknown
item kind, not an empty stack or inventory. No line-of-sight or
area coverage is claimed for registry entries. No objects are added on a
life-cycle marker. A new session/level/epoch is a different scope.

Consumers read the latest accepted Perception body frame (sequence and time).
Block references are scoped cell/type observations, not persistent block or tree
identity. Neither a historical reference nor a missing observation on the
next body frame establishes current presence or absence. None of these facts
grants a route, Goal, Skill, pickup, MOVE, or prompt admission.
