"""Deterministic A3 checks against the installed CPU runtime boundary."""

import asyncio

import pytest

from relay_v02.plugins import Receipt, SurvivalWorld
from relay_v02.storage import create, restore
from test_v02_a2 import Trace, exercise, until


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "individual"
    create(path, "私は慎重だ。", [])
    return path


class Barriers(SurvivalWorld):
    def __init__(self, pauses=(), **kwargs):
        super().__init__(**kwargs)
        self.started = {op: asyncio.Event() for op in self.handlers}
        self.release = {op: asyncio.Event() for op in pauses}
        self.calls = []

    async def before_apply(self, operation):
        self.calls.append(operation)
        self.started[operation].set()
        if operation in self.release:
            await self.release[operation].wait()


def test_redecide_while_action_is_open_and_deduplicate(root):
    body = Barriers(("EAT",), health=20)
    backend = Trace()

    async def inspect(session):
        await body.started["EAT"].wait()
        body.health = 16
        body.publish()
        await body.started["REST"].wait()
        assert len(session.execution.runs) == 2
        assert backend.prompts[1]["active"][0]["skill_id"] == "EAT"
        assert all(
            v == "DEFER" or v["skill"]["operation"] != "EAT"
            for v in backend.prompts[1]["options"].values()
        )
        await until(lambda: len(session.execution.runs) == 1)
        body.release["EAT"].set()

    _, runs = exercise(root, body, ["REST", "EAT"], backend, inspect)
    assert all(r["outcome"] == "SUCCESS" for r in runs)


@pytest.mark.parametrize("abstain", [False, True])
def test_routine_pick_uses_fixed_target_scope_and_can_abstain(root, abstain):
    body = Barriers(health=20, apple=1)
    trace = Trace("A", "C" if abstain else "B")
    expected = ["PICK", "EAT_FOOD"] if abstain else ["PICK", "EAT", "EAT_FOOD"]
    session, ended = exercise(root, body, expected, trace)
    assert [p["profile"] for p in trace.prompts] == ["DECISION", "PICK"]
    assert [v["skill"]["target"] for v in trace.prompts[1]["options"].values() if v != "DEFER"] == [
        "bread",
        "apple",
    ]
    assert body.calls == ([] if abstain else ["EAT"])
    assert ended[0]["parent_run_id"] == ended[-1]["run_id"]
    assert len({r["run_id"] for r in ended}) == len(ended)
    assert restore(root).continuity.history == session.individual.continuity.history
    if not abstain:
        assert body.apple == 0 and body.bread == 1


def test_reflex_does_not_wait_for_slot_and_pending_coalesces(root):
    body = Barriers(health=20, threat=0)
    gate = asyncio.Event()

    class Held(Trace):
        async def select(self, *args):
            result = await super().select(*args)
            if len(self.prompts) == 1:
                await gate.wait()
            return result

    trace = Held("B", "B")

    async def inspect(session):
        await until(lambda: len(trace.prompts) == 1)
        body.threat = 1
        body.publish()
        await body.started["BRACE"].wait()
        assert session.execution.cognition.slot.locked()
        assert not session.execution.runs
        for hunger in (11, 10, 9):
            body.hunger = hunger
            final = body.publish()
        await session.perception.wait_through(final)
        gate.set()
        await until(lambda: session.execution.defers == 2)

    _, runs = exercise(root, body, ["BRACE"], trace, inspect)
    assert len(trace.prompts) == 2
    assert trace.prompts[-1]["current"]["hunger"] == 9
    assert runs[0]["outcome"] == "SUCCESS"


def test_cancelled_action_does_not_replay(root):
    body = Barriers(("EAT",), health=20)

    async def inspect(session):
        await body.started["EAT"].wait()
        (run_id,) = session.execution.runs
        assert session.execution.cancel(run_id)
        assert not session.execution.cancel(run_id)

    _, rows = exercise(root, body, ["EAT"], inspect=inspect)
    assert rows[0]["outcome"] == "UNKNOWN"
    assert rows[0]["reason"] == "CANCELLED_AFTER_DISPATCH"
    assert body.hunger == 12 and body.calls == ["EAT"] and not body.held


@pytest.mark.parametrize("with_evidence", [True, False])
def test_late_receipt_cannot_substitute_latest_frame(root, with_evidence):
    received = asyncio.Event()
    released = asyncio.Event()

    class Late(Barriers):
        async def operate(self, operation, target, ref):
            if with_evidence:
                reply = await super().operate(operation, target, ref)
            else:
                # Claim a frame that did not contain the relevant state.
                self.sequence += 1
                reply = Receipt(ref, self.sequence, "APPLIED")
                self.eat(target)
            self.publish()  # identical refresh, or the first actual evidence
            received.set()
            await released.wait()
            return reply

    world = Late(health=20)

    async def inspect(session):
        await received.wait()
        await session.perception.wait_through(3)
        released.set()

    _, rows = exercise(root, world, ["EAT"], inspect=inspect)
    assert rows[0]["outcome"] == ("SUCCESS" if with_evidence else "UNKNOWN")


@pytest.mark.parametrize("race", [False, True])
def test_busy_release_after_or_before_subscription(root, race):
    class Busy(Barriers):
        async def operate(self, operation, target, ref):
            receipt = await super().operate(operation, target, ref)
            if race and receipt.reason == "BUSY":
                self.release["BRACE"].set()
                await cleared.wait()
            return receipt

    cleared = asyncio.Event()
    body = Busy(("BRACE",), hunger=20, health=20, threat=1)

    async def inspect(session):
        await body.started["BRACE"].wait()
        body.hunger = 12
        body.publish()
        if race:
            await until(lambda: body.threat == 0)
            await session.perception.wait_through(body.sequence)
            cleared.set()
        else:
            await until(lambda: "EAT" in session.execution.busy)
            body.release["BRACE"].set()

    _, rows = exercise(
        root, body, ["BRACE", "EAT", "EAT"] if race else ["EAT", "BRACE", "EAT"], inspect=inspect
    )
    assert sorted(r["reason"] for r in rows) == ["BUSY", "OBSERVED", "OBSERVED"]
    assert body.calls == ["BRACE", "EAT"]


def test_route_margin_only_reacts_to_threshold_crossing(root):
    body = Barriers(health=20, hunger=20, return_margin=10)
    trace = Trace("B")  # decline the first return opportunity

    async def inspect(session):
        for margin in (9, 7, 4):
            body.return_margin = margin
            seq = body.publish()
            await session.perception.wait_through(seq)
        await until(lambda: session.execution.defers == 1)
        for margin in (3, 2, 5, 4):
            body.return_margin = margin
            seq = body.publish()
            await session.perception.wait_through(seq)

    _, rows = exercise(root, body, ["MOVE"], trace, inspect)
    assert len(trace.prompts) == 2
    assert rows[0]["outcome"] == "SUCCESS"


def test_additional_candidate_fetch_is_once_per_compile(root):
    # Highest two Goals have no eligible operations; the third is REST.
    body = Barriers(hunger=0, bread=0, health=16, return_margin=2)
    body.handlers.pop("MOVE")
    trace = Trace()

    _, runs = exercise(root, body, ["REST"], trace)
    assert len(trace.prompts) == 1
    assert trace.prompts[0]["options"]["A"]["skill"]["operation"] == "REST"
    assert runs[0]["outcome"] == "SUCCESS"


def test_pick_revalidates_target_before_dispatch(root):
    body = Barriers(health=20, apple=1)
    entered, gate = asyncio.Event(), asyncio.Event()

    class DelayedPick(Trace):
        async def select(self, *args):
            choice = await super().select(*args)
            if self.prompts[-1]["profile"] == "PICK":
                entered.set()
                await gate.wait()
            return choice

    trace = DelayedPick("A", "B", "B")

    async def inspect(session):
        await entered.wait()
        body.apple = 0
        await session.perception.wait_through(body.publish())
        gate.set()

    _, rows = exercise(root, body, ["PICK", "EAT_FOOD"], trace, inspect)
    assert rows[-1]["reason"] == "TARGET_INVALID_OR_DUPLICATE"
    assert body.calls == [] and body.bread == 1


def test_latest_perception_is_compiled_only_after_slot_grant(root):
    body = Barriers(health=20, threat=0)
    trace = Trace()
    acquired = asyncio.Event()
    release = asyncio.Event()

    async def inspect(session):
        # Start with no candidates. Occupy the mock backend slot, then publish
        # a candidate and an independent reflex while DECISION waits.
        async def hold():
            async with session.execution.cognition.slot:
                acquired.set()
                await release.wait()

        owner = asyncio.create_task(hold())
        try:
            await acquired.wait()
            body.hunger = 12
            body.threat = 1
            await session.perception.wait_through(body.publish())
            await body.started["BRACE"].wait()
            body.hunger = 8
            await session.perception.wait_through(body.publish())
            assert not trace.prompts and session.execution.pending.is_set()
        finally:
            release.set()
            await owner

    body.hunger = 20
    _, rows = exercise(root, body, ["BRACE", "EAT"], trace, inspect)
    assert trace.prompts[0]["current"]["hunger"] == 8
    assert [r["outcome"] for r in rows] == ["SUCCESS", "SUCCESS"]
