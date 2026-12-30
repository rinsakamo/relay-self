"""B1 measured SELECT cutoffs must not turn the first B2 result into permanent idle."""

import asyncio
import json
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from relay_v02.budget import BudgetTargets
from relay_v02.llama_profile import llama_profile_preparation
from relay_v02.plugins import MockBackend
from relay_v02.profile import Measurements, Sample
from relay_v02.runtime import start
from relay_v02.storage import restore
from test_v02_a2 import until
from test_v02_b1_llama_profile import RIG
from test_v02_b1_stop import events
from test_v02_b2_live_effects import records, setup


class Recording(MockBackend):
    def __init__(self):
        self.inputs = []

    async def select(self, prompt, identifiers):
        self.inputs.append(prompt)
        return await super().select(prompt, identifiers)


def observed():
    # Deliberately synthetic historical measured lengths, usage and timing.
    # This preserves the original 487-character narrow-profile challenge
    # after optional choice context grows. Actual calibration has its own tests.
    samples = tuple(
        Sample("SELECT", length, 100 + i * 100, ms)
        for i, (length, ms) in enumerate(zip((487, 975, 2141), (100, 300, 600), strict=True))
    )
    # Keep SELECT and ordinary THINK/QUESTION fixture cutoffs identical. The
    # new profile explicitly requires a successful structured QUESTION witness;
    # a 512-token reservation needs a separate observed span. Synthetic, not
    # a loosening of the real profile precondition.
    return Measurements(500, ("A", "B", "C"), (*samples, Sample("THINK", 532, 150, 100),
                         Sample("QUESTION", 1000, 150, 100),
                         Sample("STRUCTURED_QUESTION", 1000, 150, 100)), 800)


@pytest.mark.parametrize("seconds,limit", [(0.2, 487), (0.4, 975), (1, 2141)])
def test_second_native_food_opportunity_survives_ordinary_profile_budget(
    tmp_path, monkeypatch, seconds, limit
):
    root = tmp_path / "self"
    body, child = setup(root, monkeypatch, "eat", ["EAT"])
    backend = Recording()
    profile = replace(
        llama_profile_preparation(tmp_path / "profiles", RIG),
        measure=AsyncMock(return_value=observed()),
    )

    async def equip(key, *, witness, item_name):
        assert item_name == "bread" and witness == child.probes[-1]
        assert sum(row[2] == "PREPARED_UNRESOLVED" for row in records(body.journal)) == 1
        child.sent.append("equip")
        child.ack(key, "equip_item")

    async def consume(key, *, witness):
        assert child.sent[-1] == "equip" and witness == child.probes[-1]
        child.sent.append("consume")
        child.ack(key, "consume_held")
        child.bread, child.food = 0, 15

    child.send_equip_item, child.send_consume_held = equip, consume

    async def case():
        ready = asyncio.get_running_loop().create_future()
        stop = asyncio.Event()
        worker = asyncio.create_task(
            start(
                root,
                backend,
                body,
                stop,
                ready.set_result,
                profile_preparation=profile,
                budget_targets=BudgetTargets(seconds, 1, 256),
            )
        )
        try:
            session = await asyncio.wait_for(ready, 2)
            assert session.budgets.select.max_input_chars == limit
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            first = session.individual.continuity.recent()[0]
            payload = first["payload"]
            assert payload["reason"] == "OBSERVED_CONSUMPTION"
            child.bread, child.food = 1, 10
            child.emit("inventory")
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            assert [row[2] for row in records(body.journal)] == ["OBSERVED", "OBSERVED"]
            assert child.sent == ["equip", "consume"] * 2
            assert len(backend.inputs) == 2 and all(len(q) <= limit for q in backend.inputs)
            prompt = json.loads(backend.inputs[1])
            assert prompt["current"]["hunger"] == 10
            assert prompt["current"]["stationary"] is None
            assert prompt["soul"] == "fixture"
            offer, defer = prompt["options"].values()
            assert offer["skill"]["target"] == "bread" and offer["skill"]["version"] == 1
            assert offer["goal_id"] == payload["goal_id"] and defer == "DEFER"
            (recent,) = prompt["recent"]
            if limit == 487:
                assert recent["at"] == f"{first['session_id']}#{first['sequence']}"
                assert recent["run"] == "Execution:" + payload["run_id"]
            else:
                assert recent["session_id"] == first["session_id"]
                assert recent["event_id"] == first["event_id"]
                recent = recent["payload"]
                assert recent["run_id"] == payload["run_id"]
            assert recent["outcome"] == "SUCCESS" and recent["reason"] == payload["reason"]
            assert payload["before"]["bread"] == 1 and payload["after"]["bread"] == 0
            assert payload["native_evidence"]["before"] < payload["native_evidence"]["after"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert restore(root).continuity.recent()[1] == first

    asyncio.run(case())


def test_profile_growth_compacts_only_zero_food_in_prompt_not_inventory_evidence():
    from relay_v02.decision import compact_select

    inventory = [["carrot", 2], ["potato", None], ["beetroot", 0], ["beef", 0]]
    current = {"health": 20, "hunger": 8, "carrot": 2, "potato": None,
               "beetroot": 0, "beef": 0, "food_inventory": inventory}
    body = {
        "current": current, "recent": [], "active": [], "goals": [],
        "understanding": [], "profile": "DECISION",
        "options": {"A": {"skill": {"skill_id": "EAT", "target": "carrot",
                                  "version": 1, "profile": "DIRECT"}}, "B": "DEFER"},
    }
    compact_select(body, 487, minimum=True)
    assert body["current"]["food_inventory"] == [["carrot", 2], ["potato", None]]
    assert body["current"]["observed_zero_food_count"] == 2
    assert body["current"]["health"] == 20 and body["current"]["hunger"] == 8
    assert body["options"]["A"]["skill"]["target"] == "carrot"
    assert current["food_inventory"] == inventory and current["beetroot"] == 0
