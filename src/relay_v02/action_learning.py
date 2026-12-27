"""One experimental, scoped inventory prediction about an ordinary action.

These references encode positively observed offers, never physical permission.
Only Action can witness the exact selected run's independent before/after counts.
"""
from dataclasses import asdict, dataclass
from typing import TypeAlias

from .observations import observed_entity_kind

ActionScope: TypeAlias = tuple[str, str, int, tuple[str, int]]
ACTION_ALIASES = ("act:1", "act:2", "act:3")
_ACTION_SKILLS = {"ACQUIRE": "PICKUP", "CRAFT": "CRAFT", "PLACE": "PLACE",
                  "TABLE_CRAFT": "TABLE_CRAFT", "WITHDRAW": "WITHDRAW", "DEPOSIT": "DEPOSIT"}
ACTION_OPERATIONS = frozenset(_ACTION_SKILLS)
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
    return type(value) is int and 0 <= value <= 64


@dataclass(frozen=True)
class ActionProbe:
    operation: str
    target: str
    subject: str
    before: int
    scope: ActionScope

    def __post_init__(self):
        if (self.operation not in _ACTION_SKILLS or not _text(self.target)
                or not observed_entity_kind(self.subject) or not _count(self.before)
                or not valid_scope(self.scope)):
            raise ValueError("invalid action observation offer")

    @property
    def skill_id(self):
        return _ACTION_SKILLS[self.operation]

    @property
    def transfer_role(self):
        if self.operation == "DEPOSIT":
            role = self.target.split(":")[-1]
            return role if role in {"input", "fuel"} and len(self.target.split(":")) == 10 else "storage"
        return None

    def view(self):
        # No opaque execution reference, actor, position or assumed effect.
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
                or not _count(self.probe.before + self.expected_delta)):
            raise ValueError("invalid action prediction")

    def record_view(self):
        return asdict(self)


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
