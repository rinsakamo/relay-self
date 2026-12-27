"""CPU Runtime: no REPLY when its required L2 input cannot fit."""

import asyncio
import json

from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.chat import Speech
from relay_v02.decision import CHAT_GOAL
from relay_v02.perception import State
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, events, seen


class ChangingBody(ChatBody):
    def __init__(self):
        super().__init__(hunger=20)
        self.daylight = 1

    def states(self):
        return (*super().states(), State("Daylight", self.daylight))


class ChoosingChat(TraceChat):
    """Prefer a feasible ordinary conversation, otherwise eat, otherwise DEFER."""

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        if self.select_gate and len(self.selects) == 1:
            await self.select_gate.wait()
        for op in ("CHAT", "EAT"):
            for key, value in data["options"].items():
                if value != "DEFER" and value["skill"]["operation"] == op:
                    return key
        return next(key for key, value in data["options"].items() if value == "DEFER")


SPEECH = Speech(1, "近くの景色を教えて？" * 25, "fixture-player", "fixture-route")


async def running(root, backend, world, *, budget_delta=0, think_seconds=2):
    create(root, "体調を整えて、必要なら会話をする。", [])
    stop = asyncio.Event()
    ready = asyncio.get_running_loop().create_future()

    def active(session):
        cognition = session.execution.cognition
        # Exact mandatory input at the observed initial body; no optional entries.
        required = json.dumps(dict(
            profile="THINK_REPLY", speech=SPEECH.text, current=cognition.context.capability.current(),
            soul=cognition.context.state.soul.text, understanding=[],
        ), ensure_ascii=False, separators=(",", ":"))
        cognition.configure_budgets(CognitionBudgets(
            RequestBudget(4096, 1, 2),
            RequestBudget(len(required) + budget_delta, 128, think_seconds),
        ))
        ready.set_result(session)

    task = asyncio.create_task(start(root, backend, world, stop, active, interval=60))
    return stop, task, await asyncio.wait_for(ready, 2)


async def steady(session, world):
    for _ in range(20):
        await session.perception.wait_through(world.publish())
    await asyncio.sleep(.02)


def offered(backend):
    return [
        [value["skill"]["operation"] for value in view["options"].values() if value != "DEFER"]
        for view in backend.selects
    ]


def test_prefilter_minimum_unfit_reply_does_not_starve_eat_and_new_speech_fits(tmp_path):
    async def case():
        world, backend = ChangingBody(), ChoosingChat()
        stop, task, session = await running(tmp_path / "self", backend, world, budget_delta=-1)
        try:
            world.hunger = 12
            await seen(session, world, SPEECH)
            await until(lambda: world.bread == 0)
            await steady(session, world)
            cap = session.execution.capability
            assert offered(backend) == [["EAT"]]
            assert cap.goals[CHAT_GOAL].speech.speech == SPEECH
            assert not backend.thinks and not world.sent
            shorter = Speech(2, "景色は？", "fixture-player", "fixture-route")
            await seen(session, world, shorter)
            await until(lambda: len(world.sent) == 1)
            assert [b.speech.sequence for b in backend.thinks] == [2]
            assert [entry[0].speech for entry in world.sent] == [shorter]
            await steady(session, world)
            assert offered(backend) == [["EAT"], ["CHAT"]]
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(case())


def test_latest_body_budget_loss_after_select_is_not_submission_and_recovers(tmp_path):
    async def case():
        world, backend = ChangingBody(), ChoosingChat()
        backend.select_gate = asyncio.Event()
        stop, task, session = await running(tmp_path / "self", backend, world)
        try:
            world.hunger = 12
            await seen(session, world, SPEECH)
            await until(lambda: len(backend.selects) == 1)
            assert "CHAT" in offered(backend)[0]
            world.daylight = None  # "null" is larger than 1 in mandatory JSON.
            await session.perception.wait_through(world.publish())
            backend.select_gate.set()
            await until(lambda: world.bread == 0)
            await steady(session, world)
            assert not backend.thinks and not world.sent
            assert [r["reason"] for r in events(session, "RUN_ENDED")][0] == "CHAT_INPUT_BUDGET"
            assert session.execution.capability.goals[CHAT_GOAL].speech.speech == SPEECH
            assert offered(backend) == [["EAT", "CHAT"], ["EAT"]]
            world.daylight = 1
            await session.perception.wait_through(world.publish())
            await until(lambda: len(world.sent) == 1)
            assert [b.speech for b in backend.thinks] == [SPEECH]
            await steady(session, world)
            assert offered(backend) == [["EAT", "CHAT"], ["EAT"], ["CHAT"]]
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(case())



def test_timeout_after_backend_begin_does_not_use_no_submission_recovery(tmp_path):
    async def case():
        world, backend = ChangingBody(), ChoosingChat()
        backend.think_gate = asyncio.Event()
        stop, task, session = await running(
            tmp_path / "self", backend, world, think_seconds=.04
        )
        try:
            world.hunger = 12
            await seen(session, world, SPEECH)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            await steady(session, world)
            assert offered(backend) == [["EAT", "CHAT"]]
            assert [b.speech for b in backend.thinks] == [SPEECH]
            assert [r["reason"] for r in events(session, "RUN_ENDED")] == ["NO_CHAT_REPLY"]
            assert not world.sent and world.bread == 1
            assert not session.execution.pending.is_set()
        finally:
            stop.set()
            await asyncio.wait_for(task, 2)

    asyncio.run(case())
