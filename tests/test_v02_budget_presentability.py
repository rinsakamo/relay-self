"""Ordinary Runtime keeps representable choices without relying on diagnostics."""

import asyncio
import json

import pytest

from relay_v02 import dev_trace as trace
from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.chat import Speech
from relay_v02.decision import CHAT_GOAL, Candidate, Skill, fit_select_view
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b4_chat import ChatBody, TraceChat, events

SOUL = (
    "体調を整える。食べ物があれば確保する。周囲の存在に好奇心を向ける。"
    "間違いは認めて、初めて会った相手には丁寧に話す。危険を感じたら距離を置く。"
    "誰かが困っていれば可能な範囲で助ける。自分の経験から学ぶ。"
)


def test_no_unrepresentable_goal_spends_one_of_the_two_slots():
    choices = (
        Candidate(Skill("REPLY", "CHAT", "Speech", "1", profile="THINK_REPLY"), "chat", .6),
        Candidate(Skill("QUESTION", "THINK", "Question", "review", profile="THINK"), "review", .55),
        Candidate(Skill("EAT", "EAT", "BodyHunger", "bread"), "hunger", .4),
    )
    goals = [
        dict(goal_id="chat", description="context " * 300),
        dict(goal_id="review", description="context " * 300),
        dict(goal_id="hunger", description="食べたい"),
    ]
    body = dict(current={"hunger": 12, "bread": 1}, soul="安全に行動する。", profile="DECISION",
                goals=goals, active=[], recent=[], understanding=[])
    view, fit = fit_select_view(body, choices, 487, ranked=("chat", "review", "hunger"))
    assert set(view["options"]) == {"A", "B"} and fit == {"A": choices[-1], "B": None}
    assert view["options"]["A"]["skill"]["target"] == "bread"
    assert view["options"]["B"] == "DEFER"
    assert body["goals"] == goals  # Fit never consumes motives.


@pytest.mark.parametrize("length", [52, 70, 86, 100])
def test_small_l1_budget_preserves_eat_with_unrepresentable_reply(tmp_path, length):
    async def scenario():
        root = tmp_path / "self"
        create(root, SOUL[:length], [])
        body, model = ChatBody(), TraceChat()
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

        def active(session):
            session.execution.cognition.configure_budgets(
                CognitionBudgets(RequestBudget(487, 1, 2), RequestBudget(4096, 128, 2)),
            )
            ready.set_result(session)

        worker = asyncio.create_task(start(root, model, body, stop, active))
        session = await asyncio.wait_for(ready, 2)
        try:
            body.hunger = 12
            utterance = Speech(1, "景色について教えて？", "synthetic", "synthetic-room")
            await session.perception.wait_through(body.say(utterance))
            await until(lambda: any(row["skill_id"] == "EAT" for row in events(session, "RUN_ENDED")))
            assert body.hunger == 20 and body.bread == 0
            assert len(model.selects) == 1 and not body.sent and not model.thinks
            shown = model.selects[0]["options"]
            assert shown["A"]["skill"]["skill_id"] == "EAT" and shown["B"] == "DEFER"
            assert len(json.dumps(model.selects[0], ensure_ascii=False, separators=(",", ":"))) <= 487
            assert session.execution.capability.goals.get(CHAT_GOAL)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ("off", "on", "io-error"))
def test_compact_trace_optional_goals_or_io_failure_cannot_stop_runtime(tmp_path, monkeypatch, mode):
    async def scenario():
        if mode == "io-error":
            def write_failed(self, _line):
                raise OSError("synthetic sink I/O failure")

            monkeypatch.setattr(trace._Trace, "_write_all", write_failed)
        folder = tmp_path / "trace"
        folder.mkdir(mode=0o700)
        sink = None if mode == "off" else trace._Trace(folder)
        root = tmp_path / "self"
        create(root, SOUL[:100], [])
        body, model = ChatBody(hunger=12), TraceChat()
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

        def active(session):
            session.execution.cognition.configure_budgets(
                CognitionBudgets(RequestBudget(487, 1, 2), RequestBudget(4096, 128, 2)),
            )
            ready.set_result(session)

        token = trace._ACTIVE.set(sink)
        worker = asyncio.create_task(start(root, model, body, stop, active))
        try:
            session = await asyncio.wait_for(ready, 2)
            await until(lambda: len(events(session, "RUN_ENDED")) == 1)
            assert len(model.selects) == 1 and body.hunger == 20
            assert "goals" not in model.selects[0] and model.selects[0]["options"]["B"] == "DEFER"
        finally:
            stop.set()
            try:
                await asyncio.wait_for(worker, 2)
            finally:
                trace._ACTIVE.reset(token)
                complete = sink.close() if sink else None
        if mode == "on":
            rows = [json.loads(line) for line in (folder / "api-trace.jsonl").read_text().splitlines()]
            (shown,) = [row["data"] for row in rows if row["event"] == "context.result"]
            assert complete and "goals" not in shown
            assert shown["presented"] == model.selects[0]["options"] and shown["basis"] == model.selects[0]["current"]
        elif mode == "io-error":
            assert not complete and sink.error == "OSError"

    asyncio.run(scenario())
