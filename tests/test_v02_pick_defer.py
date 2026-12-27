"""An explicitly deferred PICK is neutral and does not schedule another SELECT."""
import asyncio
import json

import pytest

from relay_v02.chat import Speech
from relay_v02.plugins import MockBackend
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b4_chat import ChatBody


class FoodBody(ChatBody):
    def __init__(self):
        super().__init__(hunger=12, threat=0)
        self.apple = 1
        self.calls = []

    async def operate(self, operation, target, ref):
        self.calls.append((operation, target))
        return await super().operate(operation, target, ref)


class PickModel(MockBackend):
    def __init__(self, mode, *, gate=False):
        self.mode = mode
        self.prompts = []
        self.pick_started = asyncio.Event()
        self.pick_release = asyncio.Event()
        if not gate:
            self.pick_release.set()

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.prompts.append(data)
        options = data["options"]
        assert tuple(options) == identifiers
        defer = next(key for key, item in options.items() if item == "DEFER")
        if len(self.prompts) == 1:
            return next(key for key, item in options.items()
                        if item != "DEFER" and item["skill"]["skill_id"] == "EAT_FOOD")
        if data["profile"] == "PICK":
            assert {item["skill"]["target"] for item in options.values()
                    if item != "DEFER"} == {"bread", "apple"}
            self.pick_started.set()
            await self.pick_release.wait()
            if self.mode == "invalid":
                return "?"
            if self.mode == "timeout":
                await asyncio.Event().wait()
        return defer


def skills(view):
    return {item["skill"]["skill_id"] for item in view["options"].values()
            if item != "DEFER"}


async def changed_speech(session, body):
    await session.perception.wait_through(
        body.say(Speech(1, "ここは安全？", "fixture-speaker", "fixture-route"))
    )


def food_reason(session, reason):
    ended = events(session, "RUN_ENDED")
    assert [(row["skill_id"], row["outcome"], row["reason"]) for row in ended] == [
        ("PICK", None, reason), ("EAT_FOOD", None, reason),
    ]
    pick, parent = ended
    assert pick["parent_run_id"] == parent["run_id"]


@pytest.mark.parametrize("mode", ["defer", "invalid", "timeout"])
def test_pick_defer_does_not_consume_food_motive_but_failure_is_not_defer(tmp_path, mode):
    async def scenario():
        root = tmp_path / "self"
        create(root, "必要なら食べる。会話も考える。", [])
        body, model = FoodBody(), PickModel(mode)
        stop, worker, session = await started(
            root, model, body, inference=0.05 if mode == "timeout" else 5,
        )
        try:
            await until(lambda: len(events(session, "RUN_ENDED")) == 2)
            reason = "PICK_DEFERRED" if mode == "defer" else "NO_TARGET_SELECTED"
            food_reason(session, reason)
            context = session.execution.cognition.context
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert len(model.prompts) == 2
            assert not session.execution.pending.is_set()
            assert any(c.skill.skill_id == "EAT_FOOD"
                       for c in session.execution.capability.candidates())
            assert {c.skill.skill_id for c in context.presentable()} == (
                {"EAT_FOOD"} if mode == "defer" else set()
            )
            await changed_speech(session, body)
            await until(lambda: session.execution.defers == 1)
            assert len(model.prompts) == 3
            assert skills(model.prompts[-1]) == (
                {"EAT_FOOD", "REPLY"} if mode == "defer" else {"REPLY"}
            )
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert len(model.prompts) == 3
            assert not body.calls and not body.sent
            assert (body.hunger, body.bread, body.apple) == (12, 1, 1)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
        assert restore(root).continuity.history == session.individual.continuity.history

    asyncio.run(scenario())


def test_independent_notification_during_deferred_pick_is_not_cleared(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "必要なら食べる。会話も考える。", [])
        body, model = FoodBody(), PickModel("defer", gate=True)
        stop, worker, session = await started(root, model, body)
        try:
            await asyncio.wait_for(model.pick_started.wait(), 2)
            assert session.execution.recognition.locked()
            await changed_speech(session, body)
            assert session.execution.pending.is_set()
            assert len(model.prompts) == 2
            model.pick_release.set()
            await until(lambda: session.execution.defers == 1)
            food_reason(session, "PICK_DEFERRED")
            assert len(model.prompts) == 3
            assert skills(model.prompts[-1]) == {"EAT_FOOD", "REPLY"}
            for _ in range(20):
                await session.perception.wait_through(body.publish())
            assert len(model.prompts) == 3 and not session.execution.pending.is_set()
            assert not body.calls and not body.sent
        finally:
            model.pick_release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
