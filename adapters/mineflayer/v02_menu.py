"""Strict internal menu readback and correlated effect evidence; no authority on its own."""

import re
from collections import Counter
from dataclasses import dataclass

from relay_v02.menu import menu_item
from relay_v02.perception import State
from relay_v02.prerequisites import production_delta_matches

MENU_EFFECTS = {
    "OPEN": "menu_open",
    "CLOSE": "menu_close",
    "WITHDRAW": "menu_withdraw",
    "DEPOSIT": "menu_deposit",
    "TABLE_CRAFT": "menu_craft",
}
MENU_REASONS = {
    "OPEN": "OBSERVED_MENU_OPEN",
    "CLOSE": "OBSERVED_MENU_CLOSE",
    "WITHDRAW": "OBSERVED_WITHDRAWAL",
    "DEPOSIT": "OBSERVED_DEPOSIT",
    "TABLE_CRAFT": "OBSERVED_TABLE_CRAFT",
}
_PREFIX = {k: k.lower() for k in MENU_EFFECTS} | {"TABLE_CRAFT": "craft"}
_OPEN = re.compile(
    r"open:(chest|table|furnace):([a-z0-9_.-]+:[a-z0-9_./-]+)@([1-9][0-9]*):(-?\d+):(-?\d+):(-?\d+)"
)
_SLOT = re.compile(
    r"(withdraw|deposit):([1-9][0-9]*):([1-9][0-9]*):([1-9][0-9]*):(\d+):(\d+):(\d+):([1-9][0-9]*):([a-z0-9_]+)(?::(input|fuel))?"
)
_CLOSE = re.compile(r"close:([1-9][0-9]*):([1-9][0-9]*):([1-9][0-9]*)")
_CRAFT = re.compile(r"craft:([1-9][0-9]*):([1-9][0-9]*):([1-9][0-9]*):(\d+):([a-z][a-z0-9_]{0,63})(?:~([0-9]+(?:-[0-9]+){2,18}))?")


# Actual loaded-menu readback contract. Production knowledge derives from this same layout.
TABLE_LOADED_LAYOUTS = {
    "bread": {4: "wheat", 5: "wheat", 6: "wheat"},
    "chest": dict.fromkeys((1, 2, 3, 4, 6, 7, 8, 9), "plank"),
    "wooden_hoe": {1: "plank", 2: "plank", 5: "stick", 8: "stick"},
    "wooden_pickaxe": {1: "plank", 2: "plank", 3: "plank", 5: "stick", 8: "stick"},
}


def _uint(n, max=2**53 - 1):
    return type(n) is int and 0 <= n <= max


def _require(ok):
    if not ok:
        raise ValueError("invalid witnessed menu")


def _item(s):
    _require(
        type(s) is dict
        and set(s) == {"id", "count", "plain"}
        and type(s["plain"]) is bool
        and _uint(s["count"], 99)
    )
    _require(s["plain"] and (s["id"] == -1 if not s["count"] else _uint(s["id"], 2**31 - 1)))
    return s


def _receipt(r):
    if r is None:
        return None
    _require(
        type(r) is dict
        and set(r) - {"furnace_roles"}
        == {
            "ticket",
            "actor",
            "identity",
            "window",
            "generation",
            "state",
            "shape",
            "target",
            "cursor_empty",
            "slots",
            "total_quotes",
            "quotes",
            "local_generation",
            "scope",
        }
    )
    _require(
        all(
            _uint(r[k]) and r[k] > 0
            for k in ("ticket", "actor", "window", "generation", "local_generation")
        )
        and r["window"] <= 255
        and r["ticket"] <= 2**32 - 1
        and _uint(r["state"], 32767)
    )
    _require(
        type(r["scope"]) is str
        and 0 < len(r["scope"]) <= 220
        and type(r["identity"]) is str
        and re.fullmatch("[0-9a-f]{32}", r["identity"])
        and r["cursor_empty"] is True
    )
    t = r["target"]
    shape = r["shape"]
    kind = t.get("kind") if type(t) is dict else None
    _require(
        kind in ("chest", "table", "furnace")
        and shape
        == (
            {"kind": "chest", "type": "minecraft:generic_9x3", "top": 27, "size": 63}
            if kind == "chest"
            else {"kind": "table", "type": "minecraft:crafting", "top": 10, "size": 46} if kind == "table"
            else {"kind": "furnace", "type": "minecraft:furnace", "top": 3, "size": 39}
        )
    )
    _require(
        set(t) == {"kind", "level", "cell"}
        and type(t["level"]) is str
        and 0 < len(t["level"]) <= 128
        and re.fullmatch("[a-z0-9_.-]+:[a-z0-9_./-]+", t["level"])
    )
    _require(
        type(t["cell"]) is list
        and len(t["cell"]) == 3
        and all(
            type(n) is int and abs(n) <= lim
            for n, lim in zip(t["cell"], (29999984, 2048, 29999984), strict=True)
        )
    )
    _require(
        type(r["slots"]) is list
        and len(r["slots"]) == shape["size"]
        and r["total_quotes"] == 0
        and r["quotes"] == []
    )
    for slot in r["slots"]:
        _item(slot)
    if kind == "furnace":
        roles = r.get("furnace_roles")
        _require(type(roles) is list and len(roles) <= 36 and all(
            type(v) is dict and set(v) in ({"slot","input","fuel"}, {"slot","input","fuel","output_id","output_count"})
            and type(v["slot"]) is int and 3 <= v["slot"] < 39
            and type(v["input"]) is bool and type(v["fuel"]) is bool
            and ("output_id" not in v or v["input"] and _uint(v["output_id"], 2**31-1)
                 and v["output_id"] > 0 and type(v["output_count"]) is int
                 and 0 < v["output_count"] <= 64) for v in roles
        ) and len({v["slot"] for v in roles}) == len(roles))
    else:
        _require("furnace_roles" not in r)
    return r


def _same(a, b):
    return (
        a is not None
        and b is not None
        and all(
            a[k] == b[k]
            for k in (
                "scope",
                "actor",
                "identity",
                "window",
                "generation",
                "local_generation",
                "target",
                "shape",
            )
        )
    )


def _binding(target, r, stock_ids=None):
    m = _CLOSE.fullmatch(target) or _SLOT.fullmatch(target) or _CRAFT.fullmatch(target)
    if m is None or r is None:
        return False
    offset = 1 if target.startswith(("withdraw:", "deposit:")) else 0
    groups = m.groups()[offset:]
    if tuple(map(int, groups[:3])) != (r["local_generation"], r["generation"], r["window"]):
        return False
    if target.startswith("close:"):
        return True
    if int(groups[3]) != r["state"]:
        return False
    if target.startswith("craft:"):
        return r["shape"]["kind"] == "table" and (m[5] == "wooden_hoe" or stock_ids is not None) and (
            r["slots"][0]["count"] == 1
            or stock_ids is not None and all(s["count"] == 0 for s in r["slots"][:10])
        )
    slot, id, count = map(int, groups[4:7])
    role = groups[8]
    if r["shape"]["kind"] == "furnace":
        allowed = (slot == 2 and m[1] == "withdraw" and role is None
                   or 3 <= slot < 39 and m[1] == "deposit" and role in ("input", "fuel")
                   and any(v["slot"] == slot and v[role] for v in r["furnace_roles"]))
        return bool(allowed and 0 < count <= 64 and (id,count) ==
                    (r["slots"][slot]["id"],r["slots"][slot]["count"])
                    and stock_ids is not None and stock_ids.get(groups[7]) == id)
    return (role is None and
        r["shape"]["kind"] == "chest"
        and 0 <= slot < 63
        and 1 <= count <= 64 and 0 < id <= 2**31-1
        and (slot < 27) == target.startswith("withdraw:")
        and (id, count) == (r["slots"][slot]["id"], r["slots"][slot]["count"])
        and (stock_ids is None or stock_ids.get(groups[7]) == id)
    )


@dataclass(frozen=True)
class MenuView:
    offers: tuple
    lease: dict | None
    proof: dict | None
    window_open: bool
    dirt_id: int | None = None
    stock_ids: dict | None = None
    owned_container: bool = False
    recipe_offers: tuple | None = None
    open_states: dict | None = None


def decode_menu(row, *, extended=False):
    if row is None:
        return None
    _require(
        type(row) is dict
        and {"offers", "lease", "proof", "window_open"} <= set(row)
        and set(row) <= {"offers", "lease", "proof", "window_open", "dirt_id"} | ({"stock_ids", "owned_container", "recipe_offers", "open_states"} if extended else set())
        and type(row["window_open"]) is bool
    )
    r = _receipt(row["lease"])
    stock_ids = row.get("stock_ids")
    if extended:
        _require("stock_ids" in row and (r is None and stock_ids is None or r is not None
                 and type(stock_ids) is dict and len(stock_ids) <= 96 and all(re.fullmatch(r"[a-z][a-z0-9_]{0,63}", k) for k in stock_ids)
                 and all(_uint(i, 2**31-1) and i > 0 for i in stock_ids.values())
                 and len(set(stock_ids.values())) == len(stock_ids)))
    owned = row.get("owned_container", False)
    _require(type(owned) is bool and (not owned or extended and r is not None
             and r["shape"]["kind"] == "chest" and r["cursor_empty"]))
    recipes = row.get("recipe_offers")
    if recipes is not None:
        _require(type(recipes) is list and len(recipes) <= 64 and all(
            _generic_recipe(v, stock_ids) for v in recipes
        ) and len({(v["name"], v.get("variant")) for v in recipes}) == len(recipes))
    offers = row["offers"]
    _require(
        type(offers) is list
        and len(offers) <= 64
        and all(type(x) is str and len(x) <= 220 for x in offers)
        and len(set(offers)) == len(offers)
    )
    for x in offers:
        m = _OPEN.fullmatch(x)
        if m:
            _require(
                r is None
                and len(m[2]) <= 128
                and _uint(int(m[3]))
                and all(
                    abs(int(n)) <= bound
                    for n, bound in zip(m.groups()[3:], (29999984, 2048, 29999984), strict=True)
                )
            )
        else:
            _require(_binding(x, r, stock_ids))
            if recipes is not None and x.startswith("craft:"):
                _require(any(_recipe_bound(v, x) for v in recipes))
    open_states = row.get("open_states")
    if open_states is not None:
        _require(type(open_states) is dict and len(open_states) <= 8
                 and not row["window_open"] and all(
                     key in offers and _OPEN.fullmatch(key) is not None
                     and _uint(value, 2**31-1) for key, value in open_states.items()))
    p = row["proof"]
    if p is not None:
        _require(
            type(p) is dict
            and set(p)
            in (
                {"witness", "effect", "target", "before", "after", "closed"},
                {"witness", "effect", "target", "before", "after", "closed", "recipe"},
            )
        )
        _require(
            type(p["witness"]) is str
            and re.fullmatch("[A-Za-z0-9][A-Za-z0-9._:-]{0,120}:before", p["witness"])
            and p["effect"] in MENU_EFFECTS.values()
            and type(p["target"]) is str
        )
        _receipt(p["before"])
        _receipt(p["after"])
        _require(proof_valid(p, r, stock_ids, generic=recipes is not None))
    _require(
        (r is None or row["window_open"])
        and (not row["window_open"] or not any(x.startswith("open:") for x in offers))
    )
    dirt_id = row.get("dirt_id")
    _require(dirt_id is None or (r is not None and _uint(dirt_id, 2**31-1) and dirt_id > 0
             and all(slot["count"] <= 64 for slot in r["slots"][r["shape"]["top"]:])))
    return MenuView(tuple(offers), r, p, row["window_open"], dirt_id, stock_ids, owned, None if recipes is None else tuple(recipes), open_states)


def proof_valid(p, lease, stock_ids=None, *, generic=False):
    effect, target, a, b, c = p["effect"], p["target"], p["before"], p["after"], p["closed"]
    if effect == "menu_open":
        m = _OPEN.fullmatch(target)
        return (
            m is not None
            and a is None
            and b is not None
            and lease == b
            and c is None
            and b["target"] == {"kind": m[1], "level": m[2], "cell": list(map(int, m.groups()[3:]))}
        )
    if not _binding(target, a, stock_ids):
        return False
    if effect == "menu_close":
        return (
            target.startswith("close:")
            and b is None
            and lease is None
            and type(c) is dict
            and set(c)
            == {"ticket", "actor", "identity", "window", "generation", "local_generation", "scope"}
            and _uint(c["ticket"], 2**32-1)
            and c["ticket"] > a["ticket"]
            and all(
                c[k] == a[k]
                for k in ("actor", "identity", "window", "generation", "local_generation", "scope")
            )
        )
    if (
        not _same(a, b)
        or b["ticket"] <= a["ticket"]
        or b["state"] == a["state"]
        or lease != b
        or c is not None
    ):
        return False
    before, after = a["slots"], b["slots"]
    if effect in {"menu_withdraw", "menu_deposit"}:
        m = _SLOT.fullmatch(target)
        if not m or m[1] != effect.removeprefix("menu_"):
            return False
        i = int(m[6])
        source = before[i]
        count = source["count"]
        received = 0
        top = a["shape"]["top"]
        role = m[10]
        destination = {"input": 0, "fuel": 1}.get(role)
        if a["shape"]["kind"] == "furnace" and effect == "menu_deposit" and destination is None:
            return False
        if not count or after[i]["count"] != 0:
            return False
        for j, (x, y) in enumerate(zip(before, after, strict=True)):
            if j == i or x == y:
                continue
            if (
                (j >= top) != (i < top)
                or destination is not None and j != destination
                or y["id"] != source["id"]
                or x["count"]
                and x["id"] != source["id"]
                or y["count"] <= x["count"]
            ):
                return False
            received += y["count"] - x["count"]
        return received == count
    if effect != "menu_craft" or not target.startswith("craft:"):
        return False
    recipe = p.get("recipe")
    if type(recipe) is dict and recipe.get("loaded") is True:
        return _generic_loaded_craft(recipe, target, before, after, stock_ids) if generic else _loaded_craft(recipe, target, before, after, stock_ids)
    if (
        type(recipe) is not dict
        or set(recipe) != {"name", "inputs", "output_id", "produced"}
        or recipe["name"] != "wooden_hoe"
        or recipe["produced"] != 1
    ):
        return False
    if type(recipe["inputs"]) is not list or len(recipe["inputs"]) != 4:
        return False
    expected = {}
    for part in recipe["inputs"]:
        if (
            type(part) is not dict
            or set(part) != {"slot", "id", "count"}
            or part["slot"] not in (1, 2, 5, 8)
            or part["count"] != 1
            or not _uint(part["id"])
        ):
            return False
        expected[part["slot"]] = part["id"]
    if (
        set(expected) != {1, 2, 5, 8}
        or expected[1] != expected[2]
        or expected[5] != expected[8]
        or expected[1] == expected[5]
    ):
        return False
    if before[0]["id"] != recipe["output_id"] or before[0]["count"] != 1 or after[0]["count"] != 0:
        return False
    for i in range(1, 10):
        if (
            (i in expected and (before[i]["id"], before[i]["count"]) != (expected[i], 1))
            or (i not in expected and before[i]["count"])
            or after[i]["count"]
        ):
            return False
    return sum(
        y["count"] - x["count"]
        for x, y in zip(before[10:], after[10:], strict=True)
        if x != y
        and y["id"] == recipe["output_id"]
        and (x["count"] == 0 or x["id"] == y["id"])
        and y["count"] > x["count"]
    ) == 1 and all(
        x == y
        or (
            y["id"] == recipe["output_id"]
            and (x["count"] == 0 or x["id"] == y["id"])
            and y["count"] > x["count"]
        )
        for x, y in zip(before[10:], after[10:], strict=True)
    )


def _generic_recipe(recipe, ids):
    return bool(ids is not None and type(recipe) is dict
                and set(recipe) in ({"name","inputs","output_id","produced","loaded"},{"name","inputs","output_id","produced","loaded","variant"})
                and recipe["loaded"] is True and type(recipe["name"]) is str
                and recipe["name"] in ids and recipe["output_id"] == ids[recipe["name"]]
                and type(recipe["produced"]) is int and 1 <= recipe["produced"] <= 64
                and type(recipe["inputs"]) is list and 1 <= len(recipe["inputs"]) <= 9
                and all(type(p) is dict and set(p) == {"slot","id","count"}
                        and type(p["slot"]) is int and 1 <= p["slot"] <= 9
                        and type(p["id"]) is int and p["id"] in ids.values()
                        and type(p["count"]) is int and p["count"] == 1
                        for p in recipe["inputs"])
                and len({p["slot"] for p in recipe["inputs"]}) == len(recipe["inputs"])
                and ("variant" not in recipe or recipe["variant"] == _recipe_variant(recipe)))


def _recipe_variant(recipe):
    return "-".join(map(str, (recipe["produced"], *(v for key, n in sorted(Counter(
        p["id"] for p in recipe["inputs"]).items()) for v in (key,n)))))


def _recipe_bound(recipe, target):
    return (menu_item(target) == recipe["name"] and
            (target.rpartition("~")[2] if "~" in target else None) == recipe.get("variant"))


def _generic_loaded_craft(recipe, target, before, after, ids):
    if (not _generic_recipe(recipe, ids) or not _recipe_bound(recipe, target)
            or any(s["count"] for s in (*before[:10], *after[:10]))):
        return False
    def counts(slots):
        result = Counter()
        for slot in slots:
            if slot["count"]:
                result[slot["id"]] += slot["count"]
        return result
    return production_delta_matches(
        counts(before[10:]), counts(after[10:]),
        tuple(Counter(p["id"] for p in recipe["inputs"]).items()),
        recipe["output_id"], recipe["produced"],
    )


def _loaded_craft(recipe, target, before, after, stock_ids):
    if stock_ids is None or set(recipe) != {"name","inputs","output_id","produced","loaded"}:
        return False
    name = recipe["name"]
    if name not in TABLE_LOADED_LAYOUTS or not target.endswith(":" + name):
        return False
    if type(recipe["produced"]) is not int or recipe["produced"] != 1 or stock_ids.get(name) != recipe["output_id"]:
        return False
    parts = recipe["inputs"]
    layout = TABLE_LOADED_LAYOUTS[name]
    if type(parts) is not list or len(parts) != len(layout) or any(
        type(p) is not dict or set(p) != {"slot","id","count"} or type(p["slot"]) is not int
        or type(p["count"]) is not int or p["count"] != 1 or p["slot"] not in layout
        or type(p["id"]) is not int for p in parts):
        return False
    identity = {p["slot"]:p["id"] for p in parts}
    if set(identity) != set(layout):
        return False
    if any(identity[i] != stock_ids.get(kind) for i,kind in layout.items() if kind != "plank"):
        return False
    planks = {identity[i] for i, kind in layout.items() if kind == "plank"}
    if planks and (len(planks) != 1 or not planks <= {v for k,v in stock_ids.items() if k.endswith("_planks")}):
        return False
    if any(s["count"] for s in (*before[:10], *after[:10])):
        return False
    delta = Counter()
    for a,b in zip(before[10:], after[10:], strict=True):
        if a["count"]:
            delta[a["id"]] -= a["count"]
        if b["count"]:
            delta[b["id"]] += b["count"]
    expected = Counter({recipe["output_id"]: 1})
    expected.subtract(identity.values())
    return delta == expected


def menu_binding(row, operation, target):
    if (
        row is None
        or not target.startswith(_PREFIX[operation] + ":")
        or row.snapshot.menu is None
        or row.snapshot.actor is None
    ):
        return None
    menu = row.snapshot.menu
    if target not in menu.offers:
        return None
    lease = menu.lease
    # Access alone cannot establish authority to transfer another container's
    # contents. The same owner proof covers every observed chest resource.
    if operation in ("DEPOSIT", "WITHDRAW"):
        if lease is None or lease["actor"] != row.snapshot.actor.entity_id:
            return None
        if lease["shape"]["kind"] == "chest" and not menu.owned_container:
            return None
    if operation == "TABLE_CRAFT" and menu.recipe_offers is not None and not any(
        _recipe_bound(r, target) for r in menu.recipe_offers
    ):
        return None
    if lease is not None and lease["actor"] != row.snapshot.actor.entity_id:
        return None
    return row.snapshot.actor, target, lease


def menu_evidence(operation, target, before, after):
    origin = menu_binding(before, operation, target)
    view = after.snapshot.menu
    if origin is None or view is None or view.proof is None or after.snapshot.actor != origin[0]:
        return None
    p = view.proof
    if (
        p["effect"] != MENU_EFFECTS[operation]
        or p["target"] != target
        or p["witness"] != before.request_id
        or p["before"] is not None
        and not (
            _same(p["before"], origin[2])
            and (operation == "CLOSE" or (p["before"]["state"] == origin[2]["state"]
                 and p["before"]["slots"] == origin[2]["slots"]
                 and p["before"].get("furnace_roles") == origin[2].get("furnace_roles")))
            and p["before"]["ticket"] > origin[2]["ticket"]
        )
    ):
        return None
    original = before.snapshot.menu
    if operation == "TABLE_CRAFT" and original.recipe_offers is not None:
        if p.get("recipe") not in original.recipe_offers:
            return None
    actor = p["after"] or p["before"]
    if actor is None or actor["actor"] != origin[0].entity_id or not proof_valid(p, view.lease, view.stock_ids, generic=view.recipe_offers is not None):
        return None
    return dict(
        witness=p["witness"],
        target=target,
        before=p["before"],
        after=p["after"],
        closed=p["closed"],
        **({"recipe": p["recipe"]} if "recipe" in p else {}),
    )


def menu_states(row):
    view = row.snapshot.menu
    if view is None or row.snapshot.actor is None:
        return
    if view.lease is not None and view.lease["actor"] != row.snapshot.actor.entity_id:
        return
    if view.owned_container:
        yield State("MenuOwned", 1)
    for target in view.offers:
        yield State("MenuOffer", 1, target)
    for target, state in (view.open_states or {}).items():
        yield State("MenuState", state, target)
    proof = view.proof
    observed_terminal = (
        proof is not None and row.request_id
        and row.request_id.startswith(proof["witness"].removesuffix(":before") + ":after:")
        and proof_valid(proof, view.lease, view.stock_ids, generic=view.recipe_offers is not None)
        and (proof["after"] or proof["before"])["actor"] == row.snapshot.actor.entity_id
    )
    if (view.lease is not None and view.stock_ids is not None
            and (observed_terminal or any(not target.startswith("close:") for target in view.offers))):
        yield State("MenuStock", 1, "extended")
        if view.recipe_offers is not None:
            yield State("MenuStock", 1, "generic_menu")
            if view.lease["shape"]["kind"] == "furnace":
                yield State("MenuStock", 1, "furnace_menu")
        carried = view.lease["slots"][view.lease["shape"]["top"]:]
        if all(not slot["count"] or (slot["plain"] and slot["id"] in view.stock_ids.values()) for slot in carried):
            yield State("MenuStock", 1, "complete_stock")
        for name,id in view.stock_ids.items():
            yield State("MenuStock", sum(slot["count"] for slot in view.lease["slots"][view.lease["shape"]["top"]:]
                                        if slot["id"] == id), name)
    elif view.lease is not None and view.dirt_id is not None:
        count = sum(slot["count"] for slot in view.lease["slots"][view.lease["shape"]["top"]:]
                    if slot["id"] == view.dirt_id)
        yield State("MenuStock", count, "dirt")
    p = view.proof
    if (
        p is not None
        and row.request_id
        and row.request_id.startswith(p["witness"].removesuffix(":before") + ":after:")
        and proof_valid(p, view.lease, view.stock_ids, generic=view.recipe_offers is not None)
        and (p["after"] or p["before"])["actor"] == row.snapshot.actor.entity_id
    ):
        yield State("MenuProof", 1, p["witness"].removesuffix(":before") + ":after|" + p["target"])
