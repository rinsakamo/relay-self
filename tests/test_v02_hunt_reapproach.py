"""A refused second hit does not imply that the animal was killed.
All actions use the regular Runtime, with a deterministic native-body double.
"""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.perception import NearbySubject, State
from relay_v02.plugins import Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_hunt_automatic import HuntWorld, OneSelection


class EscapesAfterHit(HuntWorld):
    def __init__(self, loss):
        super().__init__("same")
        self.loss = loss
        self.rejected = False
        self.route = True
        self.session = None

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        queued = []
        while not self.frames.empty():
            queued.append(self.frames.get_nowait())
        frame = queued.pop()
        assert frame.sequence == seq
        for prior in queued:
            self.frames.put_nowait(prior)
        reference = self.target_ref
        nearby = () if reference is None else (NearbySubject(
            7, int(reference.split(":")[1]), "pig",
            (0., 0., 3.5 if self.far else 2.), False),)
        if self.far and not self.route:
            frame = replace(frame, walk=None, percepts=tuple(
                State(v.type, None, v.subject) if v.type in {"StepTarget", "StepOpen", "AtStep"} else v
                for v in frame.percepts))
        if self.loss == "danger":
            self.frames.put_nowait(frame)  # Legacy danger meter fixture.
        else:
            self.frames.put_nowait(replace(
                frame, nearby_subjects=nearby, nearby_subjects_complete=True,
                nearby_subjects_range=16., attack_offers=() if self.far else frame.attack_offers,
            ))
        return seq

    async def operate(self, operation, target, ref):
        if operation == "ATTACK" and self.hits == 1 and not self.rejected:
            self.rejected = True
            self.operations.append((operation, target))
            if self.loss == "hold":
                return Receipt(ref, None, "HOLD")
            if self.loss != "unchanged":
                self.far = True
                self.subject_z = 8
            if self.loss == "lost":
                self.route = False
                self.target_ref = None
            elif self.loss == "replace":
                self.birth = self.sequence + 1
                self.target_ref = f"7:{self.birth}"
            elif self.loss == "danger":
                self.threat = 1
            elif self.loss == "no_route":
                self.route = False
            seq = self.publish()
            if self.loss == "queued":
                from relay_v02 import plugins
                refusal = getattr(plugins, "AttackPreflightRefusal", None)
                return (refusal(ref, None, "STALE_TARGET", target=target, observed_sequence=seq, native_session=self.native_session)
                        if refusal else Receipt(ref, None, "STALE_TARGET"))
            await self.session.perception.wait_through(seq)
            return Receipt(ref, None, "STALE_TARGET")
        # Ensure the first hit cannot race the startup of this test's owner.
        while self.session is None:
            await asyncio.sleep(0)
        return await super().operate(operation, target, ref)


@pytest.mark.parametrize("loss", ["reapproach", "queued", "unchanged", "lost", "replace", "danger", "no_route", "hold"])
def test_second_hit_preflight_refusal_uses_only_current_same_subject_grant(tmp_path, loss):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = EscapesAfterHit(loss), OneSelection(choose="ATTACK")
        stop, worker, session = await started(root, model, body)
        body.session = session
        try:
            await until(lambda: body.rejected and not session.execution.runs)
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            children = [row for row in ended if row.get("parent_run_id") == parent["run_id"]]
            if loss in {"reapproach", "queued"}:
                assert [row["reason"] for row in children] == [
                    "OBSERVED_HIT", "STALE_TARGET", "DESTINATION_ARRIVED", "OBSERVED_HIT",
                ]
                assert [op for op, _ in body.operations] == ["ATTACK", "ATTACK", "MOVE", "ATTACK"]
                assert body.operations[-1][1] == "7:1"
                assert len(events(session, "SELECTED")) == 1
            else:
                assert len(body.operations) == 2
                assert [row["reason"] for row in children] == [
                    "OBSERVED_HIT", "HOLD" if loss == "hold" else "STALE_TARGET",
                ]
                if loss == "hold":
                    assert parent["reason"] == "HOLD" and parent["outcome"] == "UNKNOWN"
            assert parent["outcome"] != "SUCCESS"  # Never invent a kill.
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_late_same_subject_attack_requalification_reaches_normal_l1(tmp_path):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = EscapesAfterHit("no_route"), OneSelection(choose="ATTACK")
        stop, worker, session = await started(root, model, body)
        body.session = session
        try:
            await until(lambda: body.rejected and not session.execution.runs)
            assert len(body.operations) == 2
            before = len(model.prompts)
            # Same animal is observed but there is neither an attack nor a
            # MOVE grant. More copies of the same evidence cannot run a child.
            for _ in range(5):
                await session.perception.wait_through(body.publish())
            assert len(body.operations) == 2
            assert len(model.prompts) == before
            body.far = False  # The same animal returns to attack range.
            await session.perception.wait_through(body.publish())
            await until(lambda: len(model.prompts) > before)
            assert any(row != "DEFER" and row["skill"]["operation"] == "ATTACK"
                       and row["skill"]["target"] == "7:1"
                       for row in model.prompts[-1].values())
            assert len(body.operations) == 2  # New ordinary L1 was not forced.
            await until(lambda: session.execution.defers > 0)
            reopened = len(model.prompts)
            # Replay the old trial's 31 equivalent qualified observations:
            # a genuine reopened choice is not an automatic retried attack.
            for _ in range(31):
                await session.perception.wait_through(body.publish())
            assert len(model.prompts) == reopened == before + 1
            assert len(body.operations) == 2
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
