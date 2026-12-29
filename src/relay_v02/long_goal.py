"""Bounded L2 intention book. Facts advance conditions; this never runs a Skill."""
import re
from dataclasses import asdict, dataclass, field

from .agro import AGRO_EFFECTS, CROPS, HOES, agro_views, valid_cell
from .observations import observed_block_name
from .prerequisites import item_name
from .walk import WalkDestination

MAX_PLANS = 3
MAX_CONDITIONS = 12
KINDS = frozenset(("inventory", "fixture", "terrain", "tilled", "sown", "harvested", "location"))
_AGRO = {"tilled": "TILL", "sown": "SOW", "harvested": "HARVEST"}
_SCOPE_LEVEL = re.compile(r"[a-z0-9_.:/-]{1,128}")
_ID = re.compile(r"lg:[1-9][0-9]{0,11}")
_STATES = frozenset(("ACTIVE", "WAITING_OBSERVATION", "REVIEW_REQUIRED", "COMPLETED", "PURPOSE_ONLY"))
WILL_STRENGTH = {"LOW": .20, "MID": .35, "HIGH": .50}


def valid_scope(scope):
    return (type(scope) is tuple and len(scope) == 4
            and type(scope[0]) is str and 0 < len(scope[0]) <= 128
            and type(scope[1]) is int and 0 <= scope[1] < 2**53
            and type(scope[2]) is str and _SCOPE_LEVEL.fullmatch(scope[2]) is not None
            and type(scope[3]) is int and 0 < scope[3] < 2**53)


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
        if not valid_scope(scope) or frame.session_id != scope[0] or frame.body_change == "DIED":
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


@dataclass(frozen=True)
class LongGoalProposal:
    purpose: str
    conditions: tuple[LongGoalCondition, ...]
    maintain: tuple[str, ...] = ()
    replace_id: str | None = None
    reason: str | None = None
    importance: str | None = None
    will_mode: str | None = None

    def __post_init__(self):
        if (type(self.purpose) is not str or not self.purpose.strip() or len(self.purpose) > 128
                or type(self.conditions) is not tuple or not 0 <= len(self.conditions) <= MAX_CONDITIONS
                or not self.conditions and self.replace_id is None and self.will_mode != "PURPOSE"
                or (self.will_mode is None and (self.reason is not None or self.importance is not None))
                or (self.will_mode is not None and (
                    type(self.will_mode) is not str or self.will_mode not in {"PURPOSE", "PLAN", "WITHDRAW", "COMPLETE"}
                    or type(self.reason) is not str or not self.reason.strip() or len(self.reason) > 128
                    or type(self.importance) is not str or self.importance not in WILL_STRENGTH
                    or (self.will_mode == "PLAN") != bool(self.conditions)
                    or self.will_mode in ("WITHDRAW", "COMPLETE") and self.replace_id is None))
                or any(type(c) is not LongGoalCondition for c in self.conditions)
                or type(self.maintain) is not tuple or len(self.maintain) > 3
                or any(type(s) is not str or not s.strip() or len(s) > 64 for s in self.maintain)
                or len(set(self.maintain)) != len(self.maintain)
                or (self.replace_id is not None and (type(self.replace_id) is not str
                    or _ID.fullmatch(self.replace_id) is None))):
            raise ValueError("invalid long goal proposal")

    def view(self):
        result = {"purpose": self.purpose, "conditions": [c.view() for c in self.conditions],
                  "maintain": list(self.maintain), "replace_id": self.replace_id}
        if self.will_mode is not None:
            result.update(reason=self.reason, importance=self.importance, will_mode=self.will_mode)
        return result

    @property
    def strength(self):
        return WILL_STRENGTH.get(self.importance, .35)


@dataclass
class _Plan:
    id: str
    proposal: LongGoalProposal
    scope: tuple
    index: int = 0
    state: str = "WAITING_OBSERVATION"
    last_sequence: int = -1
    used_proofs: set = field(default_factory=set)

    @property
    def current(self):
        return self.proposal.conditions[self.index] if self.index < len(self.proposal.conditions) else None


class LongGoalBook:
    def __init__(self, max_plans=MAX_PLANS):
        if type(max_plans) is not int or not 1 <= max_plans <= MAX_PLANS:
            raise ValueError("invalid long goal limit")
        self.max_plans = max_plans
        self._plans = {}
        self._next = 1

    def accept(self, proposal, scope):
        if type(proposal) is not LongGoalProposal or not valid_scope(scope):
            return None
        # Replacing explicitly is a new L2 proposal; old milestones never carry
        # forward into an unobserved body or world, nor does merely restoring.
        if proposal.replace_id is not None:
            if proposal.replace_id not in self._plans:
                return None
            key = proposal.replace_id
            old = self._plans[key]
            previous = old.proposal
            # Ordinary QUESTION cannot silently erase a Will or its motivation.
            # A Will revision is explicit and bound to a presented plan ID.
            if previous.will_mode is not None and proposal.will_mode is None:
                return None
            if previous.will_mode is None and proposal.will_mode is not None:
                return None
            if proposal.will_mode == "COMPLETE":
                # A thought may conclude the purpose was achieved only after
                # all facts of the same qualified plan have been observed.
                if (old.scope != scope or old.state != "REVIEW_REQUIRED"
                        or previous.will_mode != "PLAN" or old.index != len(previous.conditions)
                        or old.last_sequence < 0 or previous.purpose != proposal.purpose):
                    return None
                old.state = "COMPLETED"
                return key
            if proposal.will_mode == "WITHDRAW" or proposal.will_mode is None and not proposal.conditions:
                del self._plans[key]
                return key
        else:
            if proposal.will_mode is not None:
                same = next((p for p in self._plans.values()
                             if p.proposal.will_mode is not None and p.state != "COMPLETED"
                             and p.proposal.purpose.strip().casefold() == proposal.purpose.strip().casefold()), None)
                if same is not None:
                    return same.id if same.scope == scope and same.proposal == proposal else None
            existing = next((p for p in self._plans.values() if p.scope == scope
                 and p.proposal.purpose == proposal.purpose and p.proposal.conditions == proposal.conditions
                 and p.proposal.maintain == proposal.maintain
                 and p.proposal.will_mode == proposal.will_mode and p.proposal.reason == proposal.reason
                 and p.proposal.importance == proposal.importance
                 and p.state in ("ACTIVE","WAITING_OBSERVATION","PURPOSE_ONLY")), None)
            if existing:
                return existing.id
            if len(self._plans) >= self.max_plans:
                finished = next((p.id for p in self._plans.values() if p.state == "COMPLETED"),None)
                if finished is None:
                    return None
                del self._plans[finished]
            key = f"lg:{self._next}"
            self._next += 1
        if proposal.replace_id is not None:
            old = self._plans[key]
            same_plan = (proposal.will_mode == old.proposal.will_mode == "PLAN"
                         and proposal.purpose == old.proposal.purpose
                         and proposal.conditions == old.proposal.conditions
                         and proposal.maintain == old.proposal.maintain)
            if (proposal.will_mode is not None and old.scope == scope
                    and (old.proposal.view() == proposal.view() or same_plan)):
                # A reason/importance revision changes motivation, not the
                # already witnessed conditions. The replacement ID is routing,
                # not part of the condition sequence. A different scope,
                # purpose, condition sequence or maintain policy still rebinds.
                old.proposal = proposal
                if old.state == "REVIEW_REQUIRED" and old.current is not None:
                    # Explicitly requalified aliases: resume the still unmet
                    # step, not all previously observed milestones.
                    old.state = "WAITING_OBSERVATION"
                return key
        state = "PURPOSE_ONLY" if proposal.will_mode == "PURPOSE" else "WAITING_OBSERVATION"
        self._plans[key] = _Plan(key, proposal, scope, state=state)
        return key

    def reconsider(self, plan_id):
        plan = self._plans.get(plan_id)
        if plan is None or plan.state in ("REVIEW_REQUIRED", "COMPLETED"):
            return False
        plan.state = "REVIEW_REQUIRED"
        return True

    def observe(self, frame, scope):
        changed = False
        for plan in self._plans.values():
            before = (plan.index,plan.state)
            if plan.state in ("REVIEW_REQUIRED", "COMPLETED"):
                continue
            # A scope was not supplied/verified this frame; pause, never guess.
            if not valid_scope(scope):
                if plan.state == "ACTIVE":
                    plan.state = "WAITING_OBSERVATION"
                changed |= before != (plan.index,plan.state)
                continue
            if scope != plan.scope or frame.session_id != scope[0]:
                plan.state = "REVIEW_REQUIRED"
                changed |= before != (plan.index,plan.state)
                continue
            if plan.state == "PURPOSE_ONLY":
                continue  # Having no known method is not completion.
            if frame.sequence <= plan.last_sequence:
                continue
            plan.last_sequence = frame.sequence
            # Death/transition only: no implicit negative inventory inference.
            if frame.body_change is not None:
                if frame.body_change == "DIED":
                    plan.state = "REVIEW_REQUIRED"
                changed |= before != (plan.index,plan.state)
                continue
            if not frame.percepts:
                continue
            if plan.state != "COMPLETED":
                # Multiple simultaneous already satisfied facts may advance, but a
                # single observed event never satisfies successive identical events.
                observations = set()
                while (condition := plan.current) is not None:
                    truth = condition.truth(frame, scope)
                    event = condition.kind in _AGRO and frame.agro is not None and frame.agro.readback
                    identity = (event.witness, event.effect, event.cell) if event else None
                    if truth is True and condition not in observations and (
                            identity is None or identity not in plan.used_proofs):
                        if identity is not None:
                            plan.used_proofs.add(identity)
                        observations.add(condition)
                        plan.index += 1
                        continue
                    plan.state = "ACTIVE" if truth is False else "WAITING_OBSERVATION"
                    break
                if plan.current is None:
                    # An observed intermediate sequence is evidence for
                    # reflection, not necessarily the end of an open-ended
                    # Will. Ordinary legacy Long Goals keep their contract.
                    plan.state = "REVIEW_REQUIRED" if plan.proposal.will_mode == "PLAN" else "COMPLETED"
            # Free-text maintain hints are never machine conditions. Completed
            # intentions do not revive solely because an intermediate was consumed.
            changed |= before != (plan.index,plan.state)
        return changed

    def active_conditions(self, scope=None):
        return tuple(dict.fromkeys(p.current for p in self._plans.values()
                                   if p.state == "ACTIVE" and p.current is not None
                                   and (scope is None or p.scope == scope)))

    def pending_conditions(self, scope):
        """Unmet purposes survive unreadable observations, not authority changes."""
        if not valid_scope(scope):
            return ()
        return tuple(dict.fromkeys(p.current for p in self._plans.values()
                                   if p.scope == scope and p.current is not None
                                   and p.state in ("ACTIVE", "WAITING_OBSERVATION")))

    def condition_strength(self, condition, scope):
        return max((p.proposal.strength for p in self._plans.values()
                    if p.current == condition and p.scope == scope
                    and p.state in ("ACTIVE", "WAITING_OBSERVATION")), default=0)

    def view(self):
        rows = []
        for p in self._plans.values():
            row = {"plan_id":p.id,"purpose":p.proposal.purpose,"state":p.state,
                   "index":p.index,"total":len(p.proposal.conditions),
                   "current":p.current.view() if p.current else None,
                   "maintain":list(p.proposal.maintain)}
            if p.proposal.will_mode is not None:
                row.update(reason=p.proposal.reason, importance=p.proposal.importance,
                           will_mode=p.proposal.will_mode, strength=0 if p.state == "COMPLETED" else p.proposal.strength)
                if p.index and p.proposal.will_mode == "PLAN":
                    row["last_completed_condition"] = p.proposal.conditions[p.index-1].view()
                    if p.last_sequence >= 0:
                        row["last_observed_sequence"] = p.last_sequence
            rows.append(row)
        return tuple(rows)

    def export(self):
        def saved(proposal):
            data = asdict(proposal)
            if proposal.will_mode is None:
                for key in ("reason", "importance", "will_mode"):
                    data.pop(key)
            return data
        return {"format":1,"next":self._next,"max_plans":self.max_plans,
                "plans":[{"id":p.id,"proposal":saved(p.proposal),"scope":p.scope,
                          "index":p.index,"state":p.state} for p in self._plans.values()]}

    @classmethod
    def restore(cls, payload):
        if (type(payload) is not dict or set(payload) != {"format","next","max_plans","plans"}
                or payload["format"] != 1 or type(payload["next"]) is not int
                or not 1 <= payload["next"] < 10**12 or type(payload["plans"]) not in (list,tuple)):
            raise ValueError("invalid long goal snapshot")
        book = cls(payload["max_plans"])
        if len(payload["plans"]) > book.max_plans:
            raise ValueError("invalid long goal snapshot count")
        for row in payload["plans"]:
            if (type(row) is not dict or set(row) != {"id","proposal","scope","index","state"}
                    or type(row["id"]) is not str or _ID.fullmatch(row["id"]) is None
                    or row["id"] in book._plans or int(row["id"][3:]) >= payload["next"]
                    or row["state"] not in _STATES or type(row["scope"]) not in (list,tuple)
                    or not valid_scope(tuple(row["scope"]))):
                raise ValueError("invalid saved plan")
            data = row["proposal"]
            fields = {"purpose","conditions","maintain","replace_id"}
            if type(data) is not dict or set(data) not in (fields, fields | {"reason","importance","will_mode"}):
                raise ValueError("invalid saved proposal")
            conditions = tuple(LongGoalCondition(**(c | {"cell":tuple(c["cell"]) if c["cell"] is not None else None}))
                               for c in data["conditions"])
            proposal = LongGoalProposal(data["purpose"], conditions, tuple(data["maintain"]), data["replace_id"],
                                        data.get("reason"), data.get("importance"), data.get("will_mode"))
            if (proposal.will_mode in ("WITHDRAW", "COMPLETE")
                    or row["state"] == "PURPOSE_ONLY" and proposal.will_mode != "PURPOSE"
                    or proposal.will_mode == "PURPOSE" and row["state"] not in ("PURPOSE_ONLY", "REVIEW_REQUIRED")):
                raise ValueError("invalid saved Will")
            if (type(row["index"]) is not int or not 0 <= row["index"] <= len(conditions)
                    or row["state"] == "COMPLETED" and row["index"] != len(conditions)
                    or row["state"] in ("ACTIVE","WAITING_OBSERVATION") and row["index"] == len(conditions)):
                raise ValueError("invalid saved step")
            state = "COMPLETED" if row["state"] == "COMPLETED" else "REVIEW_REQUIRED"
            book._plans[row["id"]] = _Plan(row["id"],proposal,tuple(row["scope"]),row["index"],state)
        book._next = payload["next"]
        return book
