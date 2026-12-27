"""Decision context, never a source of physical authority.

Current requirements, predicted/observed action expenses, and risk facts are
independent. Unknown facts cannot establish either satisfaction or shortage.
The caller binds an assessment to the candidate's current observed scope.
"""
from dataclasses import dataclass
from math import isfinite


def _label(value):
    return type(value) is str and 0 < len(value) <= 128


def _amount(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


@dataclass(frozen=True)
class ResourceRequirement:
    resource: str
    minimum: int | float
    observed: int | float | None

    def __post_init__(self):
        if (not _label(self.resource) or not _amount(self.minimum)
                or (self.observed is not None and not _amount(self.observed))):
            raise ValueError("invalid current resource requirement")

    @property
    def status(self):
        if self.observed is None:
            return "UNKNOWN"
        return "MISSING" if self.observed < self.minimum else "SATISFIED"

    @property
    def missing(self):
        return self.minimum - self.observed if self.status == "MISSING" else None

    def view(self):
        return dict(resource=self.resource, minimum=self.minimum,
                    observed=self.observed, status=self.status)


@dataclass(frozen=True)
class ResourceCost:
    """Expense of choosing an action, not a proof that it is impossible."""
    resource: str
    amount: int | float | None

    def __post_init__(self):
        if not _label(self.resource) or (self.amount is not None and not _amount(self.amount)):
            raise ValueError("invalid resource cost")

    def view(self):
        return dict(resource=self.resource, amount=self.amount)


@dataclass(frozen=True)
class RiskFact:
    """A world-provided risk fact; no implied loss formula or safety judgment."""
    kind: str
    value: str | int | float | bool | None
    unit: str | None = None

    def __post_init__(self):
        if (not _label(self.kind) or (self.unit is not None and not _label(self.unit))
                or (self.value is not None and type(self.value) not in (str, int, float, bool))
                or (type(self.value) is str and not _label(self.value))
                or (type(self.value) in (int, float) and not isfinite(self.value))):
            raise ValueError("invalid risk fact")

    def view(self):
        row = dict(kind=self.kind, value=self.value)
        if self.unit is not None:
            row["unit"] = self.unit
        return row


@dataclass(frozen=True)
class ActionAssessment:
    """Additional choice context, without ranking, execution, or plan policy."""
    goal_id: str
    requirements: tuple[ResourceRequirement, ...] = ()
    costs: tuple[ResourceCost, ...] = ()
    risks: tuple[RiskFact, ...] = ()

    def __post_init__(self):
        if not _label(self.goal_id):
            raise ValueError("invalid action assessment goal")
        groups = ((self.requirements, ResourceRequirement),
                  (self.costs, ResourceCost), (self.risks, RiskFact))
        if any(type(rows) is not tuple or len(rows) > 16 or
               not all(type(row) is expected for row in rows)
               for rows, expected in groups):
            raise ValueError("invalid action assessment facts")

    @property
    def missing(self):
        return tuple(row for row in self.requirements if row.status == "MISSING")

    @property
    def feasible(self):
        """Only resource satisfaction: True does not authorize a physical action."""
        if self.missing:
            return False
        return None if any(row.status == "UNKNOWN" for row in self.requirements) else True

    def view(self):
        result = {"goal_id": self.goal_id}
        if self.requirements:
            result["resource_requirements"] = [row.view() for row in self.requirements]
        if self.costs:
            result["costs"] = [row.view() for row in self.costs]
        if self.risks:
            result["risks"] = [row.view() for row in self.risks]
        return result
