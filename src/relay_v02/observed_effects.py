"""Bounded, correlated historical effects, not current inventory or permissions."""
from .agro import AgroProof, AgroView, HandTransfer, corroborates_agro
from .creation import inventory_recipe
from .equipment import EquipmentView, equipment_confirmed, equipment_effect
from .menu import menu_amount, menu_item, menu_operation, menu_recipe_rule_id
from .observations import LIMITS
from .prerequisites import ProductionRule, item_name, production_delta_matches


def _counts(frame, names):
    rows = {(r.type, r.subject): r.value for r in frame.percepts}
    if rows.get(("MenuStock", "extended")) != 1:
        return None
    result = {}
    for name in names:
        count = rows.get(("MenuStock", name))
        if (type(count) is not int or not 0 <= count <= LIMITS["Inventory"]
                or frame.carried_stock is not None and frame.carried_stock.count(name) != count):
            return None
        result[name] = count
    return result


def _paired(rule, before, after):
    names = tuple(n for n, _ in rule.ingredients) + (rule.product,)
    if (before is None or after is None or len(before) != len(names) or len(after) != len(names)
            or not all(type(n) is int and 0 <= n <= LIMITS["Inventory"] for n in (*before, *after))):
        return None
    before, after = dict(zip(names, before, strict=True)), dict(zip(names, after, strict=True))
    if not production_delta_matches(before, after, rule.ingredients, rule.product, rule.produced):
        return None
    return dict(product=rule.product, ingredients=[list(p) for p in rule.ingredients],
                produced=rule.produced, before=before, after=after)


def measured_menu(operation, target, before, after):
    """Only called after Body's correlated terminal and scope were checked."""
    if before is None or after is None or menu_operation(target) != operation:
        return None
    item = menu_item(target)
    if operation == "TABLE_CRAFT":
        witnesses = []
        for rule in before.production_rules:
            if (rule.operation != operation or rule.product != item
                    or rule.rule_id != menu_recipe_rule_id(target)):
                continue
            names = tuple(n for n, _ in rule.ingredients) + (item,)
            prior, later = _counts(before, names), _counts(after, names)
            if prior is not None and later is not None:
                proof = _paired(rule, tuple(prior.values()), tuple(later.values()))
                if proof is not None and proof not in witnesses:
                    witnesses.append(dict(proof, recipe_id=rule.rule_id))
        return witnesses[0] if len(witnesses) == 1 else None
    if operation in {"DEPOSIT", "WITHDRAW"}:
        prior, later = _counts(before, (item,)), _counts(after, (item,))
        if prior is not None and later is not None:
            delta = menu_amount(target) * (1 if operation == "WITHDRAW" else -1)
            if later[item] - prior[item] == delta:
                role = target.split(":")[-1]
                if role not in {"input", "fuel"}:
                    role = ("output" if operation == "WITHDRAW" and any(
                        p.type == "MenuStock" and p.subject == "furnace_menu" and p.value == 1
                        for p in before.percepts) else "storage")
                return dict(item=item, before=prior[item], after=later[item], role=role)
    return None


def measured_effect(operation, target, evidence, request_id=None):
    """Replay stored measurements. No unvalidated recipe or ACK-only effects."""
    if not isinstance(evidence, dict):
        return None
    seq = tuple(evidence.get(key) for key in ("before", "ack", "after"))
    if not all(type(n) is int for n in seq) or not 0 <= seq[0] < seq[1] < seq[2]:
        return None
    if operation == "CRAFT":
        rule = inventory_recipe(target) if type(target) is str else None
        rows = evidence.get("craft_quantities")
        if rule is not None and type(rows) is list and len(rows) == 2 and all(type(r) is list for r in rows):
            return _paired(rule, *rows)
    elif operation == "TABLE_CRAFT" and menu_operation(target) == operation:
        row = evidence.get("menu_measurement")
        try:
            if (not isinstance(row, dict) or row.get("product") != menu_item(target)
                    or row.get("recipe_id", "table:" + row.get("product","")) != menu_recipe_rule_id(target)):
                return None
            rule = ProductionRule("observed", operation, row["product"], tuple(map(tuple, row["ingredients"])),
                                  row["produced"])
            names = tuple(n for n, _ in rule.ingredients) + (rule.product,)
            if set(row["before"]) != set(names) or set(row["after"]) != set(names):
                return None
            return _paired(rule, [row["before"][n] for n in names], [row["after"][n] for n in names])
        except (KeyError, ValueError, TypeError):
            return None
    elif operation in {"DEPOSIT", "WITHDRAW"} and menu_operation(target) == operation:
        row = evidence.get("menu_measurement")
        if not isinstance(row, dict) or row.get("item") != menu_item(target):
            return None
        before, after, role = (row.get(k) for k in ("before", "after", "role"))
        if (all(type(n) is int and 0 <= n <= LIMITS["Inventory"] for n in (before, after))
                and after - before == menu_amount(target) * (1 if operation == "WITHDRAW" else -1)
                and role in ({"storage", "output"} if operation == "WITHDRAW" else {"storage", "input", "fuel"})
                and (operation == "WITHDRAW" or role == (target.split(":")[-1]
                     if target.endswith((":input", ":fuel")) else "storage"))):
            return dict(item=row["item"], before=before, after=after, role=role)
    elif operation == "PREPARE_HAND":
        row = evidence.get("hand_measurement")
        if not isinstance(row, dict) or not isinstance(request_id, str):
            return None
        try:
            def transfer(raw):
                return HandTransfer(**dict(raw, cell=tuple(raw["cell"])))
            prior, later = transfer(row["transfer"]), transfer(row["readback"])
            level, epoch, crop = row["level"], row["epoch"], row["crop"]
            before = AgroView(level, epoch, *row["before"], None, None, crop=crop, prepare=prior)
            proof = AgroProof(row["witness"], row["effect"], later.cell, crop, transfer=later)
            after = AgroView(level, epoch, *row["after"], None, None, proof, crop=crop)
            if corroborates_agro(operation, target, before, after, f"{request_id}:before"):
                return dict(item=later.item, count=later.count, hand_slot=later.hand,
                            source_slot=later.source, returned=later.carried,
                            returned_count=later.carried_count)
        except (KeyError, ValueError, TypeError):
            return None
    elif operation in {"USE", "UNUSE"}:
        slots, final = evidence.get("equipment_before"), evidence.get("equipment_slots")
        try:
            if not (type(request_id) is str and type(slots) is list and type(final) is list):
                return None
            before = EquipmentView(tuple(slots))
            after = EquipmentView(tuple(final), evidence.get("equipment_proof"))
            if equipment_confirmed(operation, target, before, after,
                                   f"{request_id}:{equipment_effect(operation, before)}"):
                parts = target.split(":")
                item, role = (parts[2], parts[1]) if len(parts) == 4 else (parts[1], "head")
                if item_name(item):
                    return dict(item=item, role=role, equipped=operation == "USE")
        except (ValueError, TypeError, IndexError):
            return None
    return None
