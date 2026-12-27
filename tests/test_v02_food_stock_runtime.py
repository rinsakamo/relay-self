"""Ordinary CPU Runtime: no injected Goal or selection, only observed typed offers."""
import asyncio

import pytest

from relay_v02.classification_profiles import minecraft_food_profile
from relay_v02.decision import FOOD_RESERVE_GOAL
from relay_v02.menu import MENU_REASONS
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody, ObservedReceipt
from relay_v02.prerequisites import ProductionRule
from relay_v02.storage import create
from relay_v02.survival import HUNGER_GOAL
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_menu_core import SelectMenu


class FoodMenu(MockWorldBody):
    native_session = "food-menu-provenance-fixture"

    def __init__(self, action, stock, hunger, owned, *, unknown=False, enough=True):
        super().__init__()
        self.action = action
        self.hunger = hunger
        self.owned = owned
        self.stock = stock
        self.unknown = unknown
        self.wheat = 3 if enough else 2
        self.done = False
        self.calls = []
        self.handlers = {"EAT": True, action: True}
        self.rule = ProductionRule("table:bread", "TABLE_CRAFT", "bread", (("wheat", 3),))
        self.target = {"TABLE_CRAFT": "craft:1:2:7:5:bread",
                       "DEPOSIT": "deposit:1:2:7:5:27:13:4:bread",
                       "WITHDRAW": "withdraw:1:2:7:5:0:13:4:bread"}[action]

    def publish(self, probe=None, proof=None):
        self.sequence += 1
        counts = {kind: self.stock if kind == "bread" else 0 for kind in minecraft_food_profile()["edible"]}
        if self.unknown:
            counts["mutton"] = None
        states = (
            State("BodyHealth", 20), State("BodyHunger", self.hunger), State("Stationary", 1),
            State("Threat", 0), State("NearbyReady", 1), State("HandReady", None),
            State("Resting", 0), State("Sleeping", 0), State("MenuStock", 1, "extended"),
            State("MenuStock", self.wheat, "wheat"),
            *(State("MenuStock", count, kind) for kind, count in counts.items() if count is not None),
        )
        if self.owned:
            states += (State("MenuOwned", 1),)
        if not self.done:
            states += (State("MenuOffer", 1, self.target),)
        if proof:
            states += (State("MenuProof", 1, proof),)
        frame = Frame(*self.identity, self.sequence, self.sequence, states, native_probe=probe,
                      production_rules=(self.rule,) if self.action == "TABLE_CRAFT" else ())
        self.frames.put_nowait(frame)
        return self.sequence

    async def operate(self, operation, target, ref):
        assert operation == self.action and target == self.target
        self.calls.append((operation, target))
        before = self.publish(f"{ref.request_id}:before")
        ack = self.publish()
        self.done = True
        if operation == "TABLE_CRAFT":
            self.wheat -= 3
            self.stock += 1
        elif operation == "DEPOSIT":
            self.stock -= 4
        else:
            self.stock += 4
        after = self.publish(f"{ref.request_id}:after:0", f"{ref.request_id}:after|{target}")
        return ObservedReceipt(ref, after, MENU_REASONS[operation], operation, target,
                               self.native_session, before, ack, None, "SUCCESS")


@pytest.mark.parametrize("action,stock,hunger,owned,unknown,enough,expected,goal", [
    ("TABLE_CRAFT", 0, 12, False, False, True, 1, HUNGER_GOAL),
    ("TABLE_CRAFT", 2, 20, False, False, True, 1, FOOD_RESERVE_GOAL),
    ("TABLE_CRAFT", 0, 12, False, False, False, 0, None),
    ("TABLE_CRAFT", 4, 20, False, False, True, 0, None),
    ("TABLE_CRAFT", 0, 12, False, True, True, 0, None),
    ("DEPOSIT", 8, 20, True, False, True, 1, "creation:STORE:self"),
    ("DEPOSIT", 7, 20, True, False, True, 0, None),
    ("DEPOSIT", 8, 20, False, False, True, 0, None),
    ("DEPOSIT", 8, 20, True, True, True, 0, None),
    ("WITHDRAW", 0, 20, True, False, True, 1, "acquisition:WITHDRAW:self"),
    ("WITHDRAW", 0, 20, False, False, True, 0, None),
])
def test_food_runtime(tmp_path, action, stock, hunger, owned, unknown, enough, expected, goal):
    async def scenario():
        root = tmp_path / "self"
        create(root, "見聞きした食料を活用して生きたい。", [], world="minecraft")
        body = FoodMenu(action, stock, hunger, owned, unknown=unknown, enough=enough)
        model = SelectMenu()
        stop, worker, session = await started(root, model, body)
        try:
            if expected:
                await until(lambda: any(e["skill_id"] == action for e in events(session, "RUN_ENDED")))
                row = next(e for e in events(session, "RUN_ENDED") if e["skill_id"] == action)
                assert row["goal_id"] == goal and row["outcome"] == "SUCCESS"
            for _ in range(5):
                await session.perception.wait_through(body.publish())
                await asyncio.sleep(0)
            assert len(body.calls) == expected
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
