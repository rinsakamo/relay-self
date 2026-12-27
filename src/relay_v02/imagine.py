"""A scoped subject of idle thought, never a new capability or sighting."""

from dataclasses import asdict, dataclass

from .observations import ObservedBlock, ObservedDrop, observed_entity_kind

IMAGINE_GOAL = "exploration:IMAGINE:self"
IMAGINE_STRENGTH = 0.025  # DEV: ordinary options/DEFER, not an idle fallback.
IMAGINE_MAX_HYPOTHESES = 1


@dataclass(frozen=True)
class IdleLandmark:
    scope: tuple[str, int]
    block: ObservedBlock | None = None
    entity: tuple[int, int, str] | None = None
    drop: ObservedDrop | None = None

    @property
    def kind(self):
        if self.block is not None:
            return self.block.kind
        if self.entity is not None:
            return "entity:" + self.entity[2]
        return "drop:" + (self.drop.item or "unknown")

    @property
    def label(self):
        if self.block is not None:
            return self.block.block
        if self.entity is not None:
            return self.entity[2]
        return self.drop.item or "未分類の落下物"

    def view(self):
        row = {"scope": self.scope}
        if self.block is not None:
            row["block"] = asdict(self.block)
        elif self.entity is not None:
            row["entity"] = {"entity_id": self.entity[0], "born_seq": self.entity[1], "kind": self.entity[2]}
        else:
            row["drop"] = asdict(self.drop)
        return row


def idle_landmarks(frame, operations, *, danger=..., body_epoch=0):
    if frame is None or frame.damage is not None or frame.body_change == "DIED":
        return ()
    # These facts must come from this same observed body snapshot. In
    # particular "Threat not reported" is not the same as calm.
    facts = {row.type: row.value for row in frame.percepts if row.subject == "self"}
    objects = frame.observed_objects
    if (
        (facts.get("BodyHealth") or 0) <= 0
        or facts.get("Stationary") != 1 or facts.get("NearbyReady") != 1
        or (facts.get("Threat") if danger is ... else danger) != 0
        or any(
            facts.get(state, None if operation in operations else 0) != 0
            for operation, state in (("REST", "Resting"), ("SLEEP", "Sleeping"))
        )
    ):
        return ()
    blocks = tuple(IdleLandmark(objects.scope, block) for block in objects.blocks) if objects else ()
    drops = tuple(IdleLandmark(objects.scope, drop=drop) for drop in objects.drops) if objects else ()
    # Only a current received individual with witnessed incarnation, not a
    # species name from historical coverage or a player's identity.
    entities = tuple(
        IdleLandmark((frame.session_id, body_epoch), entity=(row.entity_id, row.born_seq, row.kind))
        for row in frame.nearby_subjects or ()
        if row.born_seq is not None and observed_entity_kind(row.kind) and row.kind != "item"
    )
    return (*blocks, *drops, *entities)
