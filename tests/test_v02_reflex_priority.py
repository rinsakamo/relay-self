"""All direct responses use the same real Runtime cooperative handoff."""
import asyncio
from dataclasses import replace
from time import time_ns

import pytest

from relay_v02.perception import AttackCue, Frame, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_hunt_automatic import OneSelection
from test_v02_reflex_escape_handoff import CooperativePursuit


class OtherResponseBody(CooperativePursuit):
    def __init__(self, pattern, release):
        super().__init__(1, release)
        self.pattern = pattern
        self.wet = False
        self.submerged = False
        self.handlers.update({"BRACE": None, "SWIM": None})
        self.skeleton = replace(self.skeleton, relative_position=(2., 0., 0.))

    def publish(self, **kwargs):
        sequence = super().publish(**kwargs)
        row = self.frames.get_nowait()
        self.frames.put_nowait(replace(row, percepts=tuple(
            state for state in row.percepts if state.type not in
            ("BodyInWater", "BodySubmerged", "BodyOxygen", "WaterEscape", "WaterEscapeStatus")) + (
                State("BodyInWater", int(self.wet)), State("BodySubmerged", int(self.submerged)),
                State("BodyOxygen", 4 if self.submerged else 20),
                State("WaterEscape", None), State("WaterEscapeStatus", 2),
            ), defense_available=self.pattern == "BRACE",
            attack_offers=((self.skeleton.kind, f"{self.skeleton.entity_id}:{self.skeleton.born_seq}"),)
            if self.pattern == "COUNTER" and not self.clear else ()))
        return sequence

    async def response(self, operation, target, ref, still_current):
        # Old physical writer and true HOLD are actual gates, not a route
        # oracle or a reason to suppress the original priority intention.
        assert self.current is None and not self.physical_authority_held
        assert still_current()
        self.order.append("REFLEX")
        self.reflexes.append((operation, target, ref))
        if operation == "SWIM":
            # Physical input can be released without claiming air was reached.
            self.wet = self.submerged = False
        await self.session.perception.wait_through(self.publish())
        return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")

    async def operate_reflex_swim(self, target, ref, still_current):
        return await self.response("SWIM", target, ref, still_current)

    async def operate_counterattack(self, target, ref, still_current):
        return await self.response("ATTACK", target, ref, still_current)

    async def operate_brace(self, target, ref, still_current):
        return await self.response("BRACE", target, ref, still_current)


@pytest.mark.parametrize("pattern,operation", [
    ("WATER_ESCAPE", "SWIM"), ("COUNTER", "ATTACK"), ("BRACE", "BRACE"),
])
@pytest.mark.parametrize("release", ["settled", "unknown", "hold"])
def test_other_direct_priority_joins_same_old_writer(tmp_path, monkeypatch, pattern, operation, release):
    async def scenario():
        body = OtherResponseBody(pattern, release)
        root = tmp_path / "self"
        create(root, "危険から離れたい。", [])
        stop, worker, session = await started(root, OneSelection(choose="MOVE"), body, explore_regions=False)
        body.session = session
        try:
            await asyncio.wait_for(body.started.wait(), 2)
            # The exchange policy is verified in the independent observed
            # two-hit counter tests. Here isolate the already qualified
            # response's competition with a still-owned ordinary MOVE.
            if pattern == "COUNTER":
                appraisal = session.execution.capability.exploration.appraisal
                monkeypatch.setattr(appraisal, "reflex_counter_ready", lambda target: target == "17:1")
                await session.perception.wait_through(body.hit())
            elif pattern == "BRACE":
                body.sequence += 1
                frame = Frame(*body.identity, body.sequence, time_ns() // 1_000_000, (),
                              attack_cue=AttackCue(body.skeleton.entity_id, body.skeleton.born_seq, toward_self=True))
                body.frames.put_nowait(frame)
                await session.perception.wait_through(frame.sequence)
            else:
                body.wet = body.submerged = True
                await session.perception.wait_through(body.publish())
            await until(lambda: body.interrupt.is_set())
            await until(lambda: session.reflex.running is None)
            assert len(body.interrupts) == 1
            assert body.cancelled == 0
            if release == "hold":
                assert body.order == ["OLD_STARTED", "HOLD"]
                assert not body.reflexes
            else:
                assert body.order[:3] == ["OLD_STARTED", "OLD_RELEASED", "REFLEX"]
                assert len(body.reflexes) == 1 and body.reflexes[0][0] == operation
                assert body.reflexes[0][2] != body.interrupts[0]
                row, = [r for r in events(session, "RUN_ENDED") if r.get("identifier") == "REFLEX"]
                assert (row["operation"], row["outcome"], row["reason"]) == (
                    operation, "UNKNOWN", "EFFECT_AUTHORITY_RELEASED")
        finally:
            body.interrupt.set()
            body.finish.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())


def test_breathing_priority_preserves_observed_world_scope_and_body():
    from types import SimpleNamespace

    from relay_v02.reflex import Reflex

    p = SimpleNamespace(body_available=True, body_epoch=1, self_id="self", session_id="s")
    world = SimpleNamespace(operate_reflex_swim=lambda *_: None, physical_authority_held=False)
    action = SimpleNamespace(capability=SimpleNamespace(operations={"SWIM"}, perception=p), world=world)
    reflex = Reflex(action, None, asyncio.Event())
    calls = []
    reflex._offer = lambda pattern, skill, **kw: calls.append((pattern, skill, kw))
    fields = (State("BodyInWater", 1), State("BodySubmerged", 1), State("BodyOxygen", 3))

    p.body_frame = Frame("self", "s", 1, 10, fields, subject_scope=("world", 1))
    reflex.observe_water(p.body_frame)
    guard = calls[-1][2]["guard"]
    assert guard()
    p.body_frame = Frame("self", "s", 2, 11, fields, subject_scope=None)
    assert guard()  # Missing nearby pose alone is not a different Body.
    reflex.observe_water(p.body_frame)
    assert len(calls) == 1  # Unknown scope alone is not a new physical opportunity.
    p.body_frame = Frame("self", "s", 3, 12, fields, subject_scope=("nether", 2))
    assert not guard()  # A positive different World invalidates old intent.
    reflex.observe_water(p.body_frame)
    assert len(calls) == 2 and calls[-1][2]["guard"]()
    p.body_epoch += 1
    assert not calls[-1][2]["guard"]()


def test_breathing_repeat_is_bounded_by_fresh_observed_time():
    from types import SimpleNamespace

    from relay_v02.reflex import Reflex

    p = SimpleNamespace(body_available=True, body_epoch=1, self_id="self", session_id="s")
    world = SimpleNamespace(operate_reflex_swim=lambda *_: None, physical_authority_held=False)
    reflex = Reflex(SimpleNamespace(capability=SimpleNamespace(operations={"SWIM"}, perception=p),
                                    world=world), None, asyncio.Event())
    calls = []
    reflex._offer = lambda pattern, skill, **kw: calls.append((pattern, skill, kw))
    for seq, observed_at, scope in [(1, 10, None), (2, 100, ("world", 1)),
                                    (3, 200, None), (4, 1009, ("world", 1)),
                                    (5, 1010, ("world", 1))]:
        p.body_frame = Frame("self", "s", seq, observed_at,
                             (State("BodyInWater", 1), State("BodySubmerged", 1),
                              State("BodyOxygen", 3)), subject_scope=scope)
        reflex.observe_water(p.body_frame)
        assert len(calls) == (2 if seq == 5 else 1)
    assert calls[-1][2]["stimulus_sequence"] == 5
