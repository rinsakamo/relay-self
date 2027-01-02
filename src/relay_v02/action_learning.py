"""One experimental, scoped inventory prediction about an ordinary action.

These references encode positively observed offers, never physical permission.
Only Action can witness the exact selected run's independent before/after counts.
"""
from dataclasses import asdict, dataclass
from typing import TypeAlias

from .observations import LIMITS, observed_entity_kind

ActionScope: TypeAlias = tuple[str, str, int, tuple[str, int]]
ACTION_ALIASES = ("act:1", "act:2", "act:3")
_ACTION_SKILLS = {"ACQUIRE": "PICKUP", "CRAFT": "CRAFT", "PLACE": "PLACE",
                  "TABLE_CRAFT": "TABLE_CRAFT", "WITHDRAW": "WITHDRAW", "DEPOSIT": "DEPOSIT"}
OUTCOME_OPERATIONS = frozenset({"DIG", "PLACE", "MOVE"})
ACTION_OPERATIONS = frozenset(_ACTION_SKILLS) | OUTCOME_OPERATIONS
MENU_ACTION_OPERATIONS = frozenset({"TABLE_CRAFT", "WITHDRAW", "DEPOSIT"})


def action_count(frame, operation, subject):
    """Count only the linked frame's measurement; never carry over menu stock."""
    if frame is None:
        return None
    values = {(row.type, row.subject): row.value for row in frame.percepts}
    inventory = values.get(("Inventory", subject))
    if operation in MENU_ACTION_OPERATIONS:
        if values.get(("MenuStock", "extended")) != 1:
            return None
        observed = values.get(("MenuStock", subject))
        if not _count(observed) or (inventory is not None and inventory != observed):
            return None
        return observed
    return inventory if _count(inventory) else None


def _text(s):
    return type(s) is str and bool(s) and len(s) <= 256 and s == s.strip()


def valid_scope(scope):
    return (
        type(scope) is tuple and len(scope) == 4
        and _text(scope[0]) and _text(scope[1])
        and type(scope[2]) is int and scope[2] >= 0
        and type(scope[3]) is tuple and len(scope[3]) == 2 and _text(scope[3][0])
        and type(scope[3][1]) is int and scope[3][1] >= 1
    )


def _count(value):
    return type(value) is int and 0 <= value <= LIMITS["Inventory"]


@dataclass(frozen=True)
class ActionProbe:
    operation: str
    target: str
    subject: str
    before: int
    scope: ActionScope
    predicate: str = "ACTION_INVENTORY_DELTA"
    cell: tuple[int, int, int] | None = None
    basis: str | None = None
    heading: tuple[int, int] | None = None

    def __post_init__(self):
        if self.predicate == "ACTION_OBSERVED_OUTCOME":
            if (self.operation not in OUTCOME_OPERATIONS or type(self.before) is not int or self.before != 0
                    or not _text(self.target) or not observed_entity_kind(self.subject)
                    or not valid_scope(self.scope)
                    or self.operation == "MOVE" and (not _text(self.basis)
                        or type(self.heading) is not tuple or len(self.heading) != 2
                        or not all(type(v) is int for v in self.heading))
                    or self.operation != "MOVE" and (self.basis is not None or self.heading is not None)
                    or type(self.cell) is not tuple or len(self.cell) != 3
                    or not all(type(v) is int for v in self.cell)):
                raise ValueError("invalid observed outcome offer")
            return
        if (self.predicate != "ACTION_INVENTORY_DELTA" or self.cell is not None or self.basis is not None or self.heading is not None
                or self.operation not in _ACTION_SKILLS or not _text(self.target)
                or not observed_entity_kind(self.subject) or not _count(self.before)
                or not valid_scope(self.scope)):
            raise ValueError("invalid action observation offer")

    @property
    def skill_id(self):
        return self.operation if self.predicate == "ACTION_OBSERVED_OUTCOME" else _ACTION_SKILLS[self.operation]

    @property
    def transfer_role(self):
        if self.operation == "DEPOSIT":
            role = self.target.split(":")[-1]
            return role if role in {"input", "fuel"} and len(self.target.split(":")) == 10 else "storage"
        return None

    def view(self):
        # No opaque execution reference, actor, position or assumed effect.
        if self.predicate == "ACTION_OBSERVED_OUTCOME":
            result = dict(skill=self.skill_id, operation=self.operation, subject=self.subject,
                          predicate=self.predicate, expected_outcomes=["SUCCESS", "FAILED"])
            if self.cell is not None:
                result["cell"] = list(self.cell)
            if self.heading is not None:
                result["heading"] = list(self.heading)
            return result
        view = dict(skill=self.skill_id, operation=self.operation, subject=self.subject,
                    observed_count=self.before)
        if self.transfer_role is not None:
            view["transfer_role"] = self.transfer_role
        return view


@dataclass(frozen=True)
class ActionPrediction:
    hypothesis_index: int
    probe: ActionProbe
    expected_delta: int

    def __post_init__(self):
        if (type(self.hypothesis_index) is not int or not 0 <= self.hypothesis_index < 3
                or type(self.probe) is not ActionProbe or type(self.expected_delta) is not int
                or not _count(self.probe.before + self.expected_delta)
                or self.probe.predicate == "ACTION_OBSERVED_OUTCOME" and self.expected_delta not in (0, 1)):
            raise ValueError("invalid action prediction")

    def record_view(self):
        row = asdict(self)
        if self.probe.predicate == "ACTION_INVENTORY_DELTA":
            row["probe"].pop("predicate")
            row["probe"].pop("cell")
            row["probe"].pop("basis")
            row["probe"].pop("heading")
        return row


def equivalent_action_probe(recorded: ActionProbe, current: ActionProbe) -> bool:
    """The same testable condition, never evidence of current permission.

    Inventory offers retain exact operation/subject/count and target identity
    (including item birth or menu session). Outcome aliases may be renewed
    only for the same scoped cell, block or route basis and direction.
    """
    if type(recorded) is not ActionProbe or type(current) is not ActionProbe:
        return False
    if recorded.predicate != "ACTION_OBSERVED_OUTCOME":
        return recorded == current
    return (
        recorded.operation, recorded.subject, recorded.before, recorded.scope,
        recorded.predicate, recorded.cell, recorded.basis, recorded.heading,
    ) == (
        current.operation, current.subject, current.before, current.scope,
        current.predicate, current.cell, current.basis, current.heading,
    )


def action_prediction_from_record(row):
    """Decode a persisted typed hypothesis; reject malformed/foreign shapes."""
    if type(row) is not dict or set(row) != {"hypothesis_index", "probe", "expected_delta"}:
        raise ValueError("invalid action prediction record")
    raw = row["probe"]
    if type(raw) is not dict:
        raise ValueError("invalid action probe record")
    probe = dict(raw)
    scope = probe.get("scope")
    if (type(scope) is not list or len(scope) != 4 or type(scope[3]) is not list
            or len(scope[3]) != 2):
        raise ValueError("invalid stored scope")
    probe["scope"] = (*scope[:3], tuple(scope[3]))
    for key in ("cell", "heading"):
        if probe.get(key) is not None:
            if type(probe[key]) is not list:
                raise ValueError("invalid stored geometry")
            probe[key] = tuple(probe[key])
    return ActionPrediction(row["hypothesis_index"], ActionProbe(**probe), row["expected_delta"])


@dataclass(frozen=True)
class ActionExperiment:
    question_id: str
    input_sequence: int
    prediction: ActionPrediction

    def __post_init__(self):
        if (not _text(self.question_id) or type(self.input_sequence) is not int
                or self.input_sequence < 1 or type(self.prediction) is not ActionPrediction):
            raise ValueError("invalid scoped action experiment")

    @property
    def probe(self):
        return self.prediction.probe


@dataclass(frozen=True)
class ActionWitness:
    scope: ActionScope
    issued_sequence: int
    before_sequence: int
    after_sequence: int
    before_count: int
    after_count: int

    def __post_init__(self):
        if (not valid_scope(self.scope)
                or not all(type(value) is int for value in
                           (self.issued_sequence, self.before_sequence, self.after_sequence))
                or not 0 <= self.issued_sequence < self.before_sequence < self.after_sequence
                or not _count(self.before_count) or not _count(self.after_count)):
            raise ValueError("invalid action observation evidence")

    @property
    def delta(self):
        return self.after_count - self.before_count


@dataclass(frozen=True)
class OutcomeWitness:
    """A matched independently observed terminal, not inference from an ACK."""
    scope: ActionScope
    issued_sequence: int
    after_sequence: int
    observed_success: int

    def __post_init__(self):
        if (not valid_scope(self.scope) or type(self.issued_sequence) is not int
                or type(self.after_sequence) is not int or not 0 <= self.issued_sequence < self.after_sequence
                or type(self.observed_success) is not int or self.observed_success not in (0, 1)):
            raise ValueError("invalid terminal observation evidence")

    @property
    def delta(self):
        return self.observed_success


def observed_outcome(probe, result, ref, current_scope):
    """The actual Action terminal is its own predicate, not another Skill's result.

    A failed MOVE can refute a prediction of *this execution's arrival*.
    Its separate movement assessment can still be a bounded search, not
    proof of physical impossibility; the historical outcome stays unchanged.
    """
    if (probe.predicate != "ACTION_OBSERVED_OUTCOME"
            or result.ref != ref or not result.terminal_observed or current_scope != probe.scope):
        return None
    reason = result.reason
    known = (result.outcome == "SUCCESS" and reason == {
        "DIG": "OBSERVED_BLOCK_REMOVAL", "PLACE": "OBSERVED_PLACEMENT",
        "MOVE": "DESTINATION_ARRIVED",
    }.get(probe.operation) or probe.operation == "MOVE" and result.outcome == "FAILED"
             and reason in {"DESTINATION_BLOCKED", "DESTINATION_NO_PROGRESS"})
    after = (result.evidence or {}).get("after")
    if (not known or type(after) is not int or not 0 <= result.issued_sequence < after
            or probe.operation == "MOVE" and (result.settled_frame is None
                or result.settled_frame.sequence != after)):
        return None
    return OutcomeWitness(probe.scope, result.issued_sequence, after, int(result.outcome == "SUCCESS"))
