"""World-owned condition semantics; no planning, Goal selection or execution."""
import json
import re
from dataclasses import dataclass
from hashlib import sha256

from .agro import AGRO_EFFECTS, CROPS, HOES, agro_views, valid_cell
from .observations import observed_block_name
from .prerequisites import item_name
from .walk import WalkDestination

KINDS = frozenset(("inventory", "fixture", "terrain", "tilled", "sown", "harvested", "location"))
_AGRO = {"tilled": "TILL", "sown": "SOW", "harvested": "HARVEST"}
_SCOPE_LEVEL = re.compile(r"[a-z0-9_.:/-]{1,128}")
_HASH = re.compile(r"[a-f0-9]{24}")

def physical_scope(scope):
    return (type(scope) is tuple and len(scope) == 4
            and type(scope[0]) is str and 0 < len(scope[0]) <= 128
            and type(scope[1]) is int and 0 <= scope[1] < 2**53
            and type(scope[2]) is str and _SCOPE_LEVEL.fullmatch(scope[2]) is not None
            and type(scope[3]) is int and 0 < scope[3] < 2**53)

def channel_scope(scope):
    return (type(scope) is tuple and len(scope) == 4 and scope[1] == "CHANNEL"
            and type(scope[0]) is str and 0 < len(scope[0]) <= 128
            and type(scope[2]) is str and 0 < len(scope[2]) <= 512
            and type(scope[3]) is str and 0 < len(scope[3]) <= 128
            and all(value.isprintable() for value in (scope[0], scope[2], scope[3])))

def valid_scope(scope):
    return physical_scope(scope) or channel_scope(scope)

@dataclass(frozen=True)
class LongGoalCondition:
    kind: str
    subject: str
    minimum: int | None = None
    cell: tuple[int, int, int] | None = None

    def __post_init__(self):
        if (self.kind not in KINDS or not item_name(self.subject)
                or self.subject in {"unknown", "entity", "player"}
                or self.kind == "location" and self.subject == "descent"
                or (self.kind == "inventory" and (
                    type(self.minimum) is not int or not 1 <= self.minimum <= 36 * 64 or self.cell is not None))
                or (self.kind != "inventory" and self.minimum is not None)
                or (self.kind not in {"inventory", "fixture"} and not valid_cell(self.cell))
                or (self.cell is not None and not valid_cell(self.cell))
                or (self.kind == "terrain" and self.subject != "air" and not observed_block_name(self.subject))
                or (self.kind in _AGRO and self.subject not in CROPS)):
            raise ValueError("invalid long goal condition")

    def view(self):
        result = {"kind": self.kind, "subject": self.subject}
        if self.minimum is not None:
            result["minimum"] = self.minimum
        if self.cell is not None:
            result["cell"] = list(self.cell)
        return result

    def _inventory(self, frame):
        # Complete carried stock gives true zero if absent. A partial frame or
        # a cached old observation never does. Conflicting witnesses stay unknown.
        values = [s.value for s in frame.percepts
                  if s.type == "Inventory" and s.subject == self.subject]
        if frame.carried_stock is not None:
            values.append(frame.carried_stock.count(self.subject))
        if not values or any(v is None or type(v) is not int for v in values) or len(set(values)) != 1:
            return None
        return values[0] >= self.minimum

    def truth(self, frame, scope):
        """Only current positive evidence proves completion. None means unreadable."""
        if not physical_scope(scope) or frame.session_id != scope[0] or frame.body_change == "DIED":
            return None
        if self.kind == "inventory":
            return self._inventory(frame)
        raw_scope = scope[2:]
        objects = frame.observed_objects
        if objects is not None and objects.scope != raw_scope:
            return None
        readback = frame.terrain_readback
        if readback is not None and readback.key[:2] != raw_scope:
            return None
        if self.kind == "fixture":
            if (readback is not None and readback.kind == self.subject
                    and (self.cell is None or readback.key[2:] == self.cell)):
                return True
            seen = [r.block for r in objects.blocks
                    if self.cell is None or (r.x, r.y, r.z) == self.cell] if objects else []
            geom = frame.shelter_geometry
            if geom is not None and geom.scope == raw_scope:
                seen.extend(block for cell, _, block in geom.fixtures
                            if self.cell is None or cell == self.cell)
            if self.subject in seen:
                return True
            # A positively observed placement at the requested cell may establish
            # availability, never an inference that an unseen fixture vanished.
            for fact in frame.percepts:
                if fact.type != "PlaceCell" or fact.value != 0:
                    continue
                base, _, material = fact.subject.partition("#")
                if material != self.subject:
                    continue
                if self.cell is None or base == f"{raw_scope[0]}@{raw_scope[1]}:" + ":".join(map(str, self.cell)):
                    return False
            return False if self.cell is not None and seen else None
        if self.kind == "location":
            # The accepted cell is an intention, not a safety/route claim.
            # Current body position alone may witness arrival in the already
            # attributed scope using the same fixed-destination radius.
            if not any(s.type == "PositionX" and s.subject == "self" for s in frame.percepts):
                return None
            position = tuple(next((s.value for s in frame.percepts
                                   if s.type == "Position" + axis and s.subject == "self"), None)
                             for axis in "XYZ")
            if not all(type(value) is int for value in position):
                return None
            return WalkDestination(frame.sequence, *self.cell, "nearby", self.subject).reached(position)
        if self.kind == "terrain":
            if readback is not None and readback.key[2:] == self.cell:
                return readback.kind == self.subject
            for r in objects.current_blocks if objects else ():
                if (r.x, r.y, r.z) == self.cell:
                    return r.block == self.subject
            for row in frame.environment_cells:
                if row.key == (*raw_scope, *self.cell):
                    return row.kind == self.subject if row.kind == "air" or self.subject == "air" else None
            # A current PLACE cell is an explicit position observation, not a
            # proof that a particular block already occupies it.
            base = f"{raw_scope[0]}@{raw_scope[1]}:" + ":".join(map(str,self.cell))
            if any(s.type == "PlaceCell" and s.value == 0 and s.subject.split("#")[0] == base
                   for s in frame.percepts):
                return self.subject == "air"
            return None
        # Agriculture event milestones use the accepted native readback tied
        # to its probe. A mature crop is not evidence of past harvest, and an
        # offered sow is not evidence of sowing.
        for row in agro_views(frame.agro):
            if row.scope != raw_scope or row.crop != self.subject:
                continue
            proof = row.readback
            operation = _AGRO[self.kind]
            if (proof is not None and proof.effect == AGRO_EFFECTS[operation]
                    and proof.cell == self.cell and proof.crop == self.subject
                    and frame.native_probe is not None and frame.native_probe.startswith(proof.witness[:-7] + ":after:")):
                return True
            if row.cell(operation) == self.cell:
                return False
            # Body.prepare is produced only from a currently seen reachable
            # soil/seed plot. It proves the requested operation is still a
            # prerequisite when the tool/seed is present but not selected.
            prepare = row.prepare
            if prepare is not None and prepare.cell == self.cell and (
                    operation == "TILL" and prepare.item in HOES or
                    operation == "SOW" and prepare.item == CROPS[row.crop]["seed"]):
                return False
        return None

    def observed(self, frame, scope):
        truth = self.truth(frame, scope)
        if truth is not True:
            return truth, None, None
        # Independent event identity only for one-shot milestones.
        event = frame.agro.readback if self.kind in _AGRO and frame.agro is not None else None
        identity = (event.witness, event.effect, event.cell) if event else None
        witness = event.witness if event else str(frame.sequence)
        return True, identity, witness


@dataclass(frozen=True)
class TalkDeliveryCondition:
    """One successfully delivered TALK intent, not its truth or reception.

    The subject hashes the actual accepted Topic and Audience (not a display
    name or a model-created recipient). Route/generation lives in the scope.
    """
    subject: str
    topic_kind: str
    terms: tuple[str, ...]
    audience_kind: str
    members: tuple[str, ...]
    kind: str = "talk_sent"

    def __post_init__(self):
        if (self.kind != "talk_sent" or type(self.subject) is not str
                or _HASH.fullmatch(self.subject) is None
                or self.topic_kind not in ("SURFACE", "OPEN", "UNKNOWN")
                or type(self.terms) is not tuple or len(self.terms) > 6
                or any(type(t) is not str or not 0 < len(t) <= 32 for t in self.terms)
                or bool(self.terms) != (self.topic_kind == "SURFACE")
                or self.audience_kind not in ("INDIVIDUAL", "GROUP", "ALL", "SELF")
                or type(self.members) is not tuple or any(type(m) is not str or _HASH.fullmatch(m) is None for m in self.members)
                or len(set(self.members)) != len(self.members)
                or not ((self.audience_kind == "INDIVIDUAL" and len(self.members) == 1)
                        or (self.audience_kind == "GROUP" and 2 <= len(self.members) <= 8)
                        or (self.audience_kind in ("ALL", "SELF") and not self.members))
                or self.subject != _digest((self.topic_kind, self.terms, self.audience_kind, self.members))):
            raise ValueError("invalid TALK delivery condition")

    @classmethod
    def from_binding(cls, binding):
        target = binding.talk
        topic, audience = target.topic, target.audience
        members = tuple(_digest(actor) for actor in audience.actors)
        key = topic.kind, topic.terms, audience.kind, members
        return cls(_digest(key), *key)

    @property
    def cell(self):
        return None

    @property
    def minimum(self):
        return None

    def view(self):
        return dict(kind=self.kind, subject=self.subject,
                    topic={"kind":self.topic_kind, "surface_terms":list(self.terms)},
                    audience={"kind": self.audience_kind, "members":list(self.members)})


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()[:24]


CONDITION_TYPES = (LongGoalCondition, TalkDeliveryCondition)


def valid_condition_scope(condition, scope):
    return ((type(condition) is LongGoalCondition and physical_scope(scope))
            or (type(condition) is TalkDeliveryCondition and channel_scope(scope)))


def restore_condition(row):
    if type(row) is not dict:
        raise ValueError("invalid saved condition")
    if row.get("kind") == "talk_sent":
        return TalkDeliveryCondition(**(row | {"terms":tuple(row["terms"]), "members":tuple(row["members"])}))
    return LongGoalCondition(**(row | {"cell":tuple(row["cell"]) if row["cell"] is not None else None}))


def restore_condition_view(row):
    """Validate stored historical descriptions without restoring authority."""
    if row.get("kind") == "talk_sent":
        if set(row) != {"kind","subject","topic","audience"}:
            raise ValueError("invalid historical TALK condition")
        topic, audience = row["topic"], row["audience"]
        if type(topic) is not dict or set(topic) != {"kind","surface_terms"} or (
                type(audience) is not dict or set(audience) != {"kind","members"}):
            raise ValueError("invalid historical TALK description")
        condition = TalkDeliveryCondition(row["subject"], topic["kind"], tuple(topic["surface_terms"]),
                                          audience["kind"], tuple(audience["members"]))
    else:
        condition = LongGoalCondition(row["kind"], row["subject"], row.get("minimum"),
                                      tuple(row["cell"]) if "cell" in row else None)
    if condition.view() != row and json.loads(json.dumps(condition.view())) != row:
        raise ValueError("invalid historical condition view")
    return condition
