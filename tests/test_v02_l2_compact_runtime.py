"""Real Runtime and CompletionInference must trim optional L2 before rejection."""

import asyncio
import json
from dataclasses import replace
from threading import Event

import pytest

from relay_v02.chat import Speech
from relay_v02.llama_backend import CONTEXT
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.plugins import SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events
from test_v02_b4_chat import ChatBody, seen
from test_v02_c2_question import MODEL, QuestionBackend
from test_v02_think_input_recovery import opened, scene

SOUL = "実際に見たことを大切にし、無理せず考える。"
NOTE = "確かめたことと想像したことを区別する。" * 6
PROFILE = {"REPLY": "THINK_REPLY", "QUESTION": "THINK_QUESTION", "IMAGINE": "THINK_IMAGINE", "DREAM": "DREAM"}
REASON = {"REPLY": "CHAT_SENT", "QUESTION": "QUESTION_REGISTERED", "IMAGINE": "IMAGINE_REGISTERED", "DREAM": "DREAM_UNCHANGED"}


class Capacity(QuestionBackend):
    """The actual rendered payload's optional contents determine overflow."""

    def __init__(self, skill, *, always=False, fallback=None):
        super().__init__()
        self.skill, self.always, self.fallback = skill, always, fallback
        self.prefix = ""
        self.prepared = []
        self.think_prefixes = []
        self.think_posts = []
        self.chosen = False

    def _http(self, path, payload=None):
        if path == "/apply-template":
            self.calls.append(path)
            self.prefix = payload["messages"][1]["content"]
            self.prepared.append(json.loads(self.prefix))
            return {"prompt": self.prefix}
        if path == "/tokenize":
            self.calls.append(path)
            text = payload["content"]
            view = self.prepared[-1]
            if text == self.prefix and view["profile"] == PROFILE[self.skill]:
                self.think_prefixes.append(view)
                optional = (bool(view.get("understanding")) or bool(view.get("observed_objects"))
                            or len(view.get("subjects", [])) > 1)
                if self.always or optional:
                    return {"tokens": [{"id": 0}] * CONTEXT}
            return {"tokens": [{"id": ord(c), "piece": c} for c in text]}
        if path != "/v1/chat/completions":
            return super()._http(path, payload)
        self.calls.append(path)
        view = json.loads(payload["messages"][1]["content"])
        assert view == self.prepared[-1]
        if "grammar" in payload:
            self.selects.append(view)
            choices = {row["skill"]["skill_id"]: k for k, row in view["options"].items() if row != "DEFER"}
            if not self.chosen and self.skill in choices:
                content = choices[self.skill]
                self.chosen = True
            else:
                content = choices.get(self.fallback) or next(k for k, row in view["options"].items() if row == "DEFER")
            finish, tokens = "length", 1
        else:
            assert view["profile"] == PROFILE[self.skill]
            self.think_posts.append((view, payload))
            if self.skill == "REPLY":
                value = {"result": {"reply": "現在の観測に脅威はありません。"}, "understanding_delta": None}
            elif self.skill == "DREAM":
                value = {"result": {"evaluated_ids": [row["id"] for row in view["subjects"]], "changes": []}}
            else:
                value = {"result": {"question": "次の観測で新しい手がかりを確認できるだろうか？", "hypotheses": []}}
            content = json.dumps(value, ensure_ascii=False)
            finish, tokens = "stop", 40
        return {"model": MODEL, "choices": [{"finish_reason": finish, "message": {
            "role": "assistant", "content": content}}], "usage": {"prompt_tokens": 3, "completion_tokens": tokens}}


class QuestionBody(SurvivalWorld):
    def __init__(self):
        super().__init__(health=20, hunger=12, bread=0, apple=0, threat=0)
        self.calls = []

    async def observe(self):
        frame = await super().observe()
        return replace(frame, observed_objects=ObservedObjects(
            "minecraft:overworld", 1, (ObservedBlock(1, 64, 0, "chest"),), (),
        ))

    async def operate(self, operation, target, ref):
        self.calls.append((operation, target))
        raise AssertionError("QUESTION cannot dispatch an action")


async def quiet(session, world):
    before = session.perception.sequence
    for _ in range(20):
        await session.perception.wait_through(world.publish())
    assert session.perception.sequence >= before + 20
    await asyncio.sleep(.02)


@pytest.mark.parametrize("skill", PROFILE)
def test_optional_l2_token_overflow_recompiles_same_selected_subject(tmp_path, skill):
    async def run():
        root = tmp_path / "self"
        if skill == "REPLY":
            world, notes = ChatBody(), [NOTE]
        elif skill == "QUESTION":
            world, notes = QuestionBody(), []
        elif skill == "IMAGINE":
            world, notes = scene(skill)[0], [NOTE]
        else:
            world, notes = scene(skill)
            notes = notes[:2]
        create(root, SOUL, notes)
        backend = Capacity(skill)
        stop, worker, session = await opened(root, backend, world, 4096)
        initial_revision = session.individual.understanding.revision
        try:
            if skill == "REPLY":
                await seen(session, world, Speech(4, "この辺は落ち着いている？", "synthetic", "route"))
            await until(lambda: any(row["skill_id"] == skill for row in events(session, "RUN_ENDED")))
            ended = [row for row in events(session, "RUN_ENDED") if row["skill_id"] == skill]
            assert len(ended) == 1 and ended[0]["reason"] == REASON[skill]
            assert ended[0]["outcome"] == "SUCCESS"
            assert len(backend.think_prefixes) == 2 and len(backend.think_posts) == 1
            first, minimum = backend.think_prefixes
            actual, wire = backend.think_posts[0]
            assert actual == minimum and first != minimum
            assert first["profile"] == minimum["profile"] == PROFILE[skill]
            assert first["soul"] == minimum["soul"] == SOUL
            assert first["current"] == minimum["current"]
            assert wire["response_format"]["type"] == "json_object"
            if skill == "REPLY":
                assert first["speech"] == minimum["speech"] == "この辺は落ち着いている？"
                assert first["understanding"] and not minimum.get("understanding")
                assert len(world.sent) == 1
                assert world.sent[0][0].speech.route == "route" and world.sent[0][0].speech.sequence == 4
            elif skill == "QUESTION":
                assert first["goal"] == minimum["goal"] and first["missing_target"] == minimum["missing_target"]
                assert first["observed_objects"] == [{"observed_block": "chest"}]
                assert not minimum.get("observed_objects") and not world.calls
                record = session.memory.inspect(ended[0]["question_id"])
                assert record["kind"] == "QUESTION"
                assert record["payload"]["source"]["experience_refs"] == []
            elif skill == "IMAGINE":
                assert first["goal"] == minimum["goal"] and first["idle_landmark"] == minimum["idle_landmark"]
                assert first["understanding"] and not minimum.get("understanding") and not world.operations_called
            else:
                assert first["goal"] == minimum["goal"]
                assert len(first["subjects"]) == 2 and len(minimum["subjects"]) == 1
                ids = {row["id"] for row in minimum["subjects"]}
                assert ids <= {row["id"] for row in first["subjects"]}
                assert set(ended[0]["dream_evaluated_ids"]) == ids
                assert not world.body_calls
                understood = session.individual.understanding
                assert understood.revision == initial_revision + 1
                assert {row["id"] for row in understood.entries if row["reviewed_at"] is not None} == ids
                assert {row["text"] for row in understood.entries} == set(notes)
            if skill != "DREAM":
                assert session.individual.understanding.revision == initial_revision
            await until(lambda: not session.execution.recognition.locked() and not session.execution.pending.is_set())
            count = len(backend.selects)
            await quiet(session, world)
            assert len(backend.selects) == count
            assert len(backend.think_posts) == 1 and backend.calls.count("/props") == 1
            assert session.execution.cognition._reusable and not session.execution.cognition.slot.locked()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_minimal_reply_overflow_leaves_meal_available_without_chat_dispatch(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, SOUL, [NOTE])
        world = ChatBody()
        backend = Capacity("REPLY", always=True, fallback="EAT")
        stop, worker, session = await opened(root, backend, world, 4096)
        try:
            world.hunger = 12
            await seen(session, world, Speech(4, "この辺は落ち着いている？", "synthetic", "route"))
            await until(lambda: world.hunger == 20 and not session.execution.runs)
            rows = events(session, "RUN_ENDED")
            assert rows[0]["skill_id"] == "REPLY" and rows[0]["reason"] == "CHAT_INPUT_BUDGET"
            assert rows[1]["skill_id"] == "EAT" and rows[1]["outcome"] == "SUCCESS"
            assert not world.sent and world.bread == 0 and backend.think_posts == []
            assert len(backend.think_prefixes) == 2
            first, minimum = backend.think_prefixes
            assert first["understanding"] and not minimum.get("understanding")
            assert first["speech"] == minimum["speech"] and first["current"] == minimum["current"]
            await until(lambda: not session.execution.recognition.locked() and not session.execution.pending.is_set())
            count = len(backend.selects)
            await quiet(session, world)
            assert len(backend.selects) == count and not backend.think_posts
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


class GateCapacity(Capacity):
    def __init__(self):
        super().__init__("QUESTION", fallback="EAT")
        self.waiting, self.release = Event(), Event()

    def _http(self, path, payload=None):
        if (path == "/tokenize" and payload["content"] == self.prefix
                and self.prepared[-1]["profile"] == "THINK_QUESTION"
                and not self.think_prefixes):
            self.waiting.set()
            assert self.release.wait(3)
        return super()._http(path, payload)


class FoodArrives(QuestionBody):
    async def operate(self, operation, target, ref):
        self.calls.append((operation, target))
        return await SurvivalWorld.operate(self, operation, target, ref)


def test_question_loses_required_food_scope_during_preparation_no_stale_post(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, SOUL, [])
        world, backend = FoodArrives(), GateCapacity()
        stop, worker, session = await opened(root, backend, world, 4096)
        try:
            await until(backend.waiting.is_set)
            assert session.execution.cognition.slot.locked()
            world.bread = 1
            await session.perception.wait_through(world.publish())
            backend.release.set()
            await until(lambda: world.hunger == 20 and not session.execution.runs)
            rows = events(session, "RUN_ENDED")
            assert rows[0]["skill_id"] == "QUESTION" and rows[0]["reason"] == "STALE_QUESTION"
            assert rows[1]["skill_id"] == "EAT" and rows[1]["outcome"] == "SUCCESS"
            assert "question_id" not in rows[0] and not backend.think_posts
            assert len(backend.think_prefixes) == 1
            assert world.calls == [("EAT", "bread")] and world.bread == 0
            await until(lambda: not session.execution.recognition.locked() and not session.execution.pending.is_set())
            count = len(backend.selects)
            await quiet(session, world)
            assert len(backend.selects) == count
        finally:
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())


def test_already_minimal_reply_overflow_does_not_repeat_same_prompt(tmp_path):
    async def run():
        root = tmp_path / "self"
        create(root, SOUL, [])
        world, backend = ChatBody(), Capacity("REPLY", always=True)
        stop, worker, session = await opened(root, backend, world, 4096)
        try:
            await seen(session, world, Speech(4, "この辺は落ち着いている？", "synthetic", "route"))
            await until(lambda: bool(events(session, "RUN_ENDED")))
            row, = events(session, "RUN_ENDED")
            assert row["reason"] == "CHAT_INPUT_BUDGET" and not world.sent
            assert len(backend.think_prefixes) == 1 and not backend.think_posts
            await until(lambda: not session.execution.recognition.locked() and not session.execution.pending.is_set())
            count = len(backend.selects)
            await quiet(session, world)
            assert len(backend.selects) == count and len(backend.think_prefixes) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(run())
