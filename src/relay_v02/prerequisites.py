"""Bounded world-production facts and one-step desired inventory conditions.

Neither a recipe nor an L2 reference is physical authority or an observed
outcome. A candidate only addresses a confirmed currently missing input.
"""
import re
from collections import Counter
from dataclasses import dataclass, field
from types import MappingProxyType

_WORD = re.compile(r"[a-z][a-z0-9_]{0,63}")
_RULE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/#-]{0,127}")
_OPERATION = re.compile(r"[A-Z][A-Z_]{0,31}")
MAX_RULES = 64
MAX_REQUIREMENTS = 4
MAX_CATALOG_RULES = 4096
MAX_CARRIED_KINDS = 36


def item_name(value):
    return type(value) is str and _WORD.fullmatch(value) is not None


@dataclass(frozen=True)
class ProductionRule:
    rule_id: str
    operation: str
    product: str
    ingredients: tuple[tuple[str, int], ...]
    produced: int = 1

    def __post_init__(self):
        if (
            type(self.rule_id) is not str or not _RULE.fullmatch(self.rule_id)
            or type(self.operation) is not str or not _OPERATION.fullmatch(self.operation)
            or not item_name(self.product)
            or type(self.ingredients) is not tuple or not 1 <= len(self.ingredients) <= 8
            or not all(type(row) is tuple and len(row) == 2 and item_name(row[0])
                       and type(row[1]) is int and 1 <= row[1] <= 64 for row in self.ingredients)
            or len({row[0] for row in self.ingredients}) != len(self.ingredients)
            or any(row[0] == self.product for row in self.ingredients)
            or type(self.produced) is not int or not 1 <= self.produced <= 64
        ):
            raise ValueError("invalid production knowledge")


def production_delta_matches(before, after, ingredients, product, produced):
    """Shared full recipe-delta comparison for authenticated inventory views.

    Callers must establish the same actor, authority, observed recipe and
    window/scope first. Names or registry IDs are both valid identity keys.
    """
    if any(type(n) is not int or n < 0 for n in (*before.values(), *after.values())):
        return False
    if any(before.get(item, 0) < count for item, count in ingredients):
        return False
    expected = Counter({product: produced})
    for item, count in ingredients:
        expected[item] -= count
    actual = Counter(after)
    actual.subtract(before)
    return actual == expected


def sufficient_ingredients(rule, inventory):
    return all(type(n := inventory(name)) is int and n >= minimum
               for name, minimum in rule.ingredients)


def valid_production_rules(rows):
    return (
        type(rows) is tuple and len(rows) <= MAX_RULES
        and all(type(row) is ProductionRule for row in rows)
        and len({row.rule_id for row in rows}) == len(rows)
    )


@dataclass(frozen=True)
class ProductionCatalog:
    """Bounded immutable Body knowledge; not action availability or permissions."""
    rules: tuple[ProductionRule, ...]
    by_rule: frozenset = field(init=False, repr=False, compare=False)
    by_product: MappingProxyType = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if (type(self.rules) is not tuple or len(self.rules) > MAX_CATALOG_RULES
                or not all(type(r) is ProductionRule for r in self.rules)
                or len({r.rule_id for r in self.rules}) != len(self.rules)):
            raise ValueError("invalid production catalog")
        object.__setattr__(self, "by_rule", frozenset(self.rules))
        index = {}
        for rule in self.rules:
            index.setdefault(rule.product, []).append(rule)
        object.__setattr__(self, "by_product", MappingProxyType({k:tuple(v) for k,v in index.items()}))

    def contains(self, rule):
        return rule in self.by_rule

    def for_products(self, products):
        return tuple(rule for name in sorted(products) for rule in self.by_product.get(name, ()))


@dataclass(frozen=True)
class CarriedStock:
    """Complete current 36-slot carry sample, with individually unknown quantities."""
    rows: tuple[tuple[str, int | None], ...]

    def __post_init__(self):
        if (type(self.rows) is not tuple or len(self.rows) > MAX_CARRIED_KINDS
                or not all(type(r) is tuple and len(r) == 2 and item_name(r[0])
                           and (r[1] is None or type(r[1]) is int and 1 <= r[1] <= 36 * 64)
                           for r in self.rows)
                or len({r[0] for r in self.rows}) != len(self.rows)
                or sum(r[1] for r in self.rows if r[1] is not None) > 36 * 64):
            raise ValueError("invalid carried stock")

    def count(self, name):
        return next((amount for kind, amount in self.rows if kind == name), 0)


@dataclass(frozen=True)
class RequirementOption:
    rule: ProductionRule
    item: str
    minimum: int
    observed: int
    # Self/session/Body generation/world scope; hidden in the model view.
    scope: tuple | None = None

    def __post_init__(self):
        if (
            type(self.rule) is not ProductionRule
            or not item_name(self.item) or type(self.minimum) is not int
            or (self.item, self.minimum) not in self.rule.ingredients
            or type(self.observed) is not int or not 0 <= self.observed < self.minimum
        ):
            raise ValueError("invalid prerequisite option")

    def view(self):
        return dict(
            basis=self.rule.rule_id, product=self.rule.product, operation=self.rule.operation,
            requires={"item": self.item, "at_least": self.minimum},
            observed=self.observed, missing=self.minimum-self.observed,
        )


def requirements_for(rules, desired, current_count, operations, scope=None, catalog=None, products=None):
    """Enumerate unmet *known* requirements for matching desired outcomes.

    An unread count is not a shortage. No recursive planning or scheduling:
    each known recipe is just a possible next condition under the current goal.
    """
    if not valid_production_rules(rules):
        return ()
    rows = []
    catalog_rules = (() if type(catalog) is not ProductionCatalog else catalog.rules if products is None
                     else catalog.for_products(products))
    all_rules = (*rules, *catalog_rules)
    for rule in all_rules:
        if rule.operation not in operations or not desired(rule.product):
            continue
        counts = tuple((item, need, current_count(item)) for item, need in rule.ingredients)
        if any(type(count) is not int or count < 0 for _, _, count in counts):
            continue
        rows.extend(RequirementOption(rule, item, need, count, scope)
                    for item, need, count in counts if count < need)
    # Different recipes can establish the same desired condition. Present one
    # exact supporting rule for each condition; no unbounded duplicate options.
    options = {}
    for row in sorted(rows, key=lambda v: (v.minimum-v.observed, v.rule.rule_id, v.item)):
        options.setdefault((row.item, row.minimum), row)
    return tuple(options.values())[:MAX_REQUIREMENTS]
