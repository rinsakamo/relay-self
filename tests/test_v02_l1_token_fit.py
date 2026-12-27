"""Exact adapter pre-POST token overflow, through ordinary CPU Runtime."""

import asyncio
import json

import pytest

from relay_v02 import dev_trace as trace
from relay_v02.budget import CognitionBudgets, RequestBudget
from relay_v02.decision import BackendStopUnknown
from relay_v02.llama_backend import CONTEXT
from relay_v02.plugins import ContextOverflow, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_runtime_edges import Fixture
from test_v02_b1_stop import ControlledBackend, events, started

SOUL = "身体を大切にして安全に行動したい。"
OPTIONAL = "今まで観測した周囲の事情は覚えておきたい。" * 6


class TokenFixture(Fixture):
    """Token overflow is tied to actual optional content, never call count."""

    def __init__(self, mode):
        super().__init__("none")
        self.mode = mode
        self.prefixes = []
        self.posts = []
        self.prefix = ""

    def _http(self, path, body=None):
        if path == "/apply-template":
            self.calls.append(path)
            self.prefix = body["messages"][-1]["content"]
            self.prompts.append(json.loads(self.prefix))
            return {"prompt": self.prefix}
        if path == "/tokenize":
            self.calls.append(path)
            content = body["content"]
            if content == self.prefix:
                self.prefixes.append(self.prompts[-1])
                if (self.mode == "always-overflow"
                        or self.mode == "optional-overflow" and OPTIONAL in content
                        or self.mode == "pick-overflow" and self.prompts[-1]["profile"] == "PICK"
                        or self.mode == "pick-optional" and self.prompts[-1]["profile"] == "PICK"
                        and OPTIONAL in content):
                    return {"tokens": [{"id": 1}] * CONTEXT}
            return {"tokens": [{"id": ord(c), "piece": c} for c in content]}
        if path == "/v1/chat/completions":
            self.calls.append(path)
            shown = json.loads(body["messages"][-1]["content"])
            self.posts.append(shown)
            assert shown == self.prompts[-1] and body["max_tokens"] == 1
            if self.mode == "lost":
                raise ConnectionError("synthetic transport lost after POST")
            label = next((k for k, row in shown["options"].items()
                          if row != "DEFER" and row["skill"]["skill_id"] in {"EAT", "EAT_FOOD"}),
                         next(k for k, row in shown["options"].items() if row == "DEFER"))
            return {"model": self.model,
                    "usage": {"prompt_tokens": len(self.prefix), "completion_tokens": 1},
                    "choices": [{"finish_reason": "length", "message": {
                        "role": "assistant", "content": label}}]}
        return super()._http(path, body)


class WitnessWorld(SurvivalWorld):
    def __init__(self, **kwargs):
        super().__init__(health=20, threat=0, **kwargs)
        self.applied = []

    async def before_apply(self, operation):
        self.applied.append((operation, frozenset(self.held)))


def mandatory(view, *, profile="DECISION"):
    assert view["profile"] == profile and view["soul"] == SOUL
    assert view["current"]["health"] == 20
    assert view["current"]["hunger"] == 12
    assert view["current"]["threat"] == 0
    assert view["current"]["bread"] == 1
    assert list(view["options"].values()).count("DEFER") == 1


async def quiet(session, world, count=20):
    for _ in range(count):
        await session.perception.wait_through(world.publish())
    await asyncio.sleep(.02)


@pytest.mark.parametrize("tracing", [False, True])
def test_optional_context_overflow_gets_one_fresh_minimal_decision(tmp_path, tracing):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [OPTIONAL])
        world, backend = WitnessWorld(), TokenFixture("optional-overflow")
        folder = tmp_path / "trace"
        folder.mkdir(mode=0o700)
        sink = trace._Trace(folder) if tracing else None
        token = trace._ACTIVE.set(sink)
        try:
            stop, worker, session = await started(root, backend, world)
            try:
                await until(lambda: any(row["skill_id"] == "EAT" for row in events(session, "RUN_ENDED")))
                await quiet(session, world)
                assert len(backend.prefixes) == len(backend.prompts) == 2
                first, minimal = backend.prompts
                assert OPTIONAL in first["understanding"]
                assert OPTIONAL not in json.dumps(minimal, ensure_ascii=False)
                assert len(backend.posts) == 1 and backend.posts[0] == minimal
                mandatory(first)
                mandatory(minimal)
                retained = [row for row in minimal["options"].values() if row != "DEFER"]
                assert len(retained) == 1 and retained[0]["skill"]["skill_id"] == "EAT"
                assert retained[0]["skill"]["target"] == "bread"
                assert [r["skill_id"] for r in events(session, "SELECTED")] == ["EAT"]
                assert world.hunger == 20 and world.bread == 0
                assert world.applied == [("EAT", frozenset({"hands"}))] and not world.held
                assert session.execution.cognition._reusable and not session.execution.cognition.slot.locked()
                assert not session.execution.pending.is_set()
                assert backend.calls.count("/props") == 1
            finally:
                stop.set()
                await asyncio.wait_for(worker, 2)
        finally:
            trace._ACTIVE.reset(token)
            completed = sink.close() if sink else None
        if tracing:
            assert completed
            rows = [json.loads(line) for line in (folder / "api-trace.jsonl").read_text().splitlines()]
            contexts = [row["data"] for row in rows if row["event"] == "context.result"
                        and row["data"].get("profile") == "DECISION"]
            assert contexts and contexts[-1]["presented"] == backend.posts[0]["options"]
            assert contexts[-1]["basis"] == backend.posts[0]["current"]
            applies = [row["data"] for row in rows if row["event"] == "execution.apply"]
            assert len(applies) == 1 and applies[0]["skill"] == "EAT" and applies[0]["target"] == "bread"
    asyncio.run(case())


def test_minimum_still_exceeds_context_never_posts_or_polls(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [OPTIONAL])
        world, backend = WitnessWorld(), TokenFixture("always-overflow")
        stop, worker, session = await started(root, backend, world)
        cog = session.execution.cognition
        try:
            await until(lambda: len(backend.prefixes) == 2 and cog.phase == "IDLE")
            for shown in backend.prompts:
                mandatory(shown)
            assert OPTIONAL in backend.prompts[0]["understanding"]
            assert OPTIONAL not in json.dumps(backend.prompts[1], ensure_ascii=False)
            await quiet(session, world)
            assert len(backend.prefixes) == len(backend.prompts) == 2 and not backend.posts
            assert not world.applied and world.bread == 1 and not events(session, "SELECTED")
            assert cog.latest["status"] == "CONTEXT_OVERFLOW"
            assert cog.latest["confirmed_pre_post"] is True
            assert cog._reusable and not cog.slot.locked() and not session.execution.pending.is_set()
            assert not worker.done() and backend.calls.count("/props") == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


@pytest.mark.parametrize("mode", ["pick-overflow", "pick-optional"])
def test_pick_preserves_all_food_choices_and_only_posts_after_fit(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [OPTIONAL])
        world, backend = WitnessWorld(apple=1), TokenFixture(mode)
        stop, worker, session = await started(root, backend, world)
        try:
            await until(lambda: any(row["skill_id"] == "EAT_FOOD" for row in events(session, "RUN_ENDED")))
            await quiet(session, world)
            picks = [shown for shown in backend.prompts if shown["profile"] == "PICK"]
            assert len(picks) == 2 and OPTIONAL in picks[0]["understanding"]
            assert OPTIONAL not in json.dumps(picks[1], ensure_ascii=False)
            for shown in picks:
                mandatory(shown, profile="PICK")
                targets = {row["skill"]["target"] for row in shown["options"].values() if row != "DEFER"}
                assert targets == {"bread", "apple"}
            posts = [row for row in backend.posts if row["profile"] == "PICK"]
            if mode == "pick-overflow":
                assert posts == [] and not world.applied and world.bread == world.apple == 1
            else:
                assert posts == [picks[1]] and world.hunger == 20
                assert world.bread + world.apple == 1
                assert world.applied == [("EAT", frozenset({"hands"}))]
            assert session.execution.cognition._reusable
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


def test_unconfirmed_stop_does_not_retry_minimal(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [OPTIONAL])
        world, backend = WitnessWorld(), TokenFixture("lost")
        _, worker, session = await started(root, backend, world)
        with pytest.RaisesGroup(BackendStopUnknown, flatten_subgroups=True):
            await asyncio.wait_for(worker, 2)
        assert len(backend.prompts) == len(backend.posts) == 1
        assert OPTIONAL in backend.prompts[0]["understanding"]
        cog = session.execution.cognition
        assert cog.latest["status"] == "STOP_UNKNOWN" and not cog._reusable
        assert not world.applied and world.bread == 1
    asyncio.run(case())


@pytest.mark.parametrize("mode", ["generic-overflow", "defer"])
def test_only_proven_pre_post_not_generic_overflow_or_defer(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [OPTIONAL])
        world, backend = WitnessWorld(), ControlledBackend()
        stop, worker, session = await started(root, backend, world)
        try:
            cog = session.execution.cognition
            await until(lambda: len(backend.requests) == 1)
            first = backend.requests[0]
            if mode == "generic-overflow":
                first.reply.set_exception(ContextOverflow("no pre-POST proof"))
                await asyncio.wait_for(first.stop_requested.wait(), 2)
                first.proof.set_result(True)
                await until(lambda: cog.latest["status"] == "CONTEXT_OVERFLOW")
                assert not cog.latest.get("confirmed_pre_post")
            else:
                label = next(k for k, row in backend.prompts[0]["options"].items() if row == "DEFER")
                first.reply.set_result(label)
                await until(lambda: session.execution.defers == 1)
            await quiet(session, world)
            assert len(backend.requests) == 1
            assert not world.applied and not events(session, "SELECTED")
            assert cog._reusable and not cog.slot.locked()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())


def test_already_minimal_identical_input_is_not_retokenized(tmp_path):
    async def case():
        root = tmp_path / "self"
        create(root, SOUL, [])
        world, backend = WitnessWorld(), TokenFixture("always-overflow")
        stop, ready = asyncio.Event(), asyncio.get_running_loop().create_future()

        def active(session):
            session.execution.cognition.configure_budgets(CognitionBudgets(
                RequestBudget(380, 1, 2), RequestBudget(4096, 128, 2),
            ))
            ready.set_result(session)

        worker = asyncio.create_task(start(root, backend, world, stop, active))
        session = await asyncio.wait_for(ready, 2)
        try:
            cog = session.execution.cognition
            await until(lambda: (cog.latest or {}).get("status") == "CONTEXT_OVERFLOW"
                        and cog.phase == "IDLE")
            await quiet(session, world)
            assert len(backend.prefixes) == len(backend.prompts) == 1
            mandatory(backend.prompts[0])
            assert "goals" not in backend.prompts[0] and not backend.posts and not world.applied
            assert not session.execution.pending.is_set()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)
    asyncio.run(case())
