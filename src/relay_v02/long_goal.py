"""Bounded L2 intention book. Facts advance conditions; this never runs a Skill."""
import re
from copy import deepcopy
from dataclasses import asdict, dataclass, field

from .goal_conditions import (
    CONDITION_TYPES,
    TalkDeliveryCondition,
    channel_scope,
    physical_scope,
    restore_condition,
    restore_condition_view,
    valid_condition_scope,
)
from .goal_conditions import LongGoalCondition as LongGoalCondition
from .goal_conditions import valid_scope as valid_scope

MAX_PLANS = 3
MAX_CONDITIONS = 12
_ID = re.compile(r"lg:[1-9][0-9]{0,11}")
_STATES = frozenset(("ACTIVE", "WAITING_OBSERVATION", "REVIEW_REQUIRED", "COMPLETED", "PURPOSE_ONLY"))
WILL_STRENGTH = {"LOW": .20, "MID": .35, "HIGH": .50}


@dataclass(frozen=True)
class LongGoalProposal:
    purpose: str
    conditions: tuple[LongGoalCondition | TalkDeliveryCondition, ...]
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
                or any(type(c) not in CONDITION_TYPES for c in self.conditions)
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
    progress: list = field(default_factory=list)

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
        if (type(proposal) is not LongGoalProposal or not valid_scope(scope)
                or any(not valid_condition_scope(c, scope) for c in proposal.conditions)):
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
        prior = self._plans.get(key)
        progress = list(prior.progress) if prior is not None else []
        self._plans[key] = _Plan(key, proposal, scope, state=state, progress=progress)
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
            if not physical_scope(scope):
                continue  # Channel milestones require actual delivery, not a Body sample.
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
                    truth, identity, witness = condition.observed(frame, scope)
                    if truth is True and condition not in observations and (
                            identity is None or (identity not in plan.used_proofs
                                and not any(tuple(row["scope"]) == scope and row["witness"] == witness
                                            for row in plan.progress))):
                        if identity is not None:
                            plan.used_proofs.add(identity)
                        observations.add(condition)
                        self._advance(plan, condition, witness)
                        continue
                    plan.state = "ACTIVE" if truth is False else "WAITING_OBSERVATION"
                    break
                self._finish_steps(plan)
            # Free-text maintain hints are never machine conditions. Completed
            # intentions do not revive solely because an intermediate was consumed.
            changed |= before != (plan.index,plan.state)
        return changed

    @staticmethod
    def _advance(plan, condition, witness, *, episode=None):
        # Compact durable historical witness. Never reconstruct an authority
        # from these saved references. Keep a bounded tail across replanning.
        plan.progress.append(dict(scope=list(plan.scope), condition=condition.view(),
                                  witness=witness, **({"episode":episode} if episode else {})))
        plan.progress[:] = plan.progress[-MAX_CONDITIONS:]
        plan.index += 1

    @staticmethod
    def _finish_steps(plan):
        if plan.current is None:
            plan.state = "REVIEW_REQUIRED" if plan.proposal.will_mode == "PLAN" else "COMPLETED"

    def observe_channel(self, scope, available):
        """Current qualified offers prove a method, not that speech was sent."""
        if not channel_scope(scope):
            raise ValueError("invalid channel observation")
        changed = False
        for plan in self._plans.values():
            before = plan.state
            if plan.state not in ("REVIEW_REQUIRED", "COMPLETED"):
                if plan.scope != scope:
                    plan.state = "REVIEW_REQUIRED"
                elif plan.current is not None:
                    plan.state = "ACTIVE" if plan.current in available else "WAITING_OBSERVATION"
            changed |= before != plan.state
        return changed

    def observe_delivery(self, scope, condition, episode, witness, sequence):
        """Only Execution's correlated successful send reaches this path.

        Multiple segments in a TALK episode are one milestone. A later
        observation or retry cannot use a previously consumed episode.
        """
        if (not channel_scope(scope) or type(condition) is not TalkDeliveryCondition
                or type(sequence) is not int or sequence < 0
                or not all(type(value) is str and 0 < len(value) <= 128
                           for value in (episode, witness))):
            return False
        changed = False
        for plan in self._plans.values():
            if (plan.scope != scope or plan.state not in ("ACTIVE", "WAITING_OBSERVATION")
                    or plan.current != condition or episode in plan.used_proofs
                    or any(tuple(row["scope"]) == scope and
                           (row.get("episode") == episode or row["witness"] == witness)
                           for row in plan.progress)):
                continue
            plan.used_proofs.add(episode)
            plan.last_sequence = sequence
            self._advance(plan, condition, witness, episode=episode)
            self._finish_steps(plan)
            changed = True
        return changed

    def progress_history(self, plan_id):
        return tuple(deepcopy(self._plans[plan_id].progress)) if plan_id in self._plans else ()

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
        return {"format":2,"next":self._next,"max_plans":self.max_plans,
                "plans":[{"id":p.id,"proposal":saved(p.proposal),"scope":p.scope,
                          "index":p.index,"state":p.state,"progress":deepcopy(p.progress)}
                         for p in self._plans.values()]}

    @classmethod
    def restore(cls, payload):
        if (type(payload) is not dict or set(payload) != {"format","next","max_plans","plans"}
                or type(payload["format"]) is not int or payload["format"] not in (1, 2)
                or type(payload["next"]) is not int
                or not 1 <= payload["next"] < 10**12 or type(payload["plans"]) not in (list,tuple)):
            raise ValueError("invalid long goal snapshot")
        book = cls(payload["max_plans"])
        if len(payload["plans"]) > book.max_plans:
            raise ValueError("invalid long goal snapshot count")
        for row in payload["plans"]:
            if (type(row) is not dict or set(row) != ({"id","proposal","scope","index","state","progress"} if payload["format"] == 2
                                     else {"id","proposal","scope","index","state"})
                    or type(row["id"]) is not str or _ID.fullmatch(row["id"]) is None
                    or row["id"] in book._plans or int(row["id"][3:]) >= payload["next"]
                    or row["state"] not in _STATES or type(row["scope"]) not in (list,tuple)
                    or not valid_scope(tuple(row["scope"]))):
                raise ValueError("invalid saved plan")
            data = row["proposal"]
            fields = {"purpose","conditions","maintain","replace_id"}
            if type(data) is not dict or set(data) not in (fields, fields | {"reason","importance","will_mode"}):
                raise ValueError("invalid saved proposal")
            conditions = tuple(restore_condition(c) for c in data["conditions"])
            if any(not valid_condition_scope(c, tuple(row["scope"])) for c in conditions):
                raise ValueError("saved condition has wrong observation scope")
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
            progress = row.get("progress", [])
            if (type(progress) is not list or len(progress) > MAX_CONDITIONS
                    or any(type(item) is not dict
                           or set(item) not in ({"scope","condition","witness"}, {"scope","condition","witness","episode"})
                           or type(item["scope"]) is not list or not valid_scope(tuple(item["scope"]))
                           or type(item["condition"]) is not dict
                           or type(item["witness"]) is not str or not 0 < len(item["witness"]) <= 128
                           or ("episode" in item and (not channel_scope(tuple(item["scope"]))
                               or type(item["episode"]) is not str or not 0 < len(item["episode"]) <= 128))
                           for item in progress)):
                raise ValueError("invalid historical progress")
            for item in progress:
                condition = restore_condition_view(item["condition"])
                if not valid_condition_scope(condition, tuple(item["scope"])):
                    raise ValueError("invalid historical condition scope")
            book._plans[row["id"]] = _Plan(row["id"],proposal,tuple(row["scope"]),row["index"],state,
                                          progress=deepcopy(progress))
        book._next = payload["next"]
        return book
