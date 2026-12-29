"""Ordinary Runtime combat reassessment never supersedes physical settlement."""

import asyncio
import sqlite3
from dataclasses import replace
from time import time_ns

import pytest

from relay_v02.equipment import EquipmentView
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import DamageEvent, Frame, NearbySubject, State
from relay_v02.plugins import ObservedReceipt, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_hunt_automatic import HuntWorld, OneSelection


class CombatBody(HuntWorld):
    """Fresh scoped frames, independently controlled receipt and HP change."""
    def __init__(self, mode):
        super().__init__("same")
        self.case = mode
        self.session = None
        self.enter = asyncio.Event()
        self.release = asyncio.Event()
        self.health = 20
        self.physical_authority_held = False
        self.kind = "pig"
        self.scope = ("minecraft:overworld", 1)
        self.ambient_scope = True
        self.correlate_hit = True

    def publish(self, **kwargs):
        seq = super().publish(**kwargs)
        queued = []
        while not self.frames.empty():
            queued.append(self.frames.get_nowait())
        frame = queued.pop()
        assert frame.sequence == seq
        for prior in queued:
            self.frames.put_nowait(prior)
        rows = () if self.target_ref is None else (NearbySubject(
            7, int(self.target_ref.split(":")[1]), self.kind,
            (0., 0., 2.), self.kind != "pig"),)
        states = tuple(State("BodyHealth", self.health) if row.type == "BodyHealth" else row
                       for row in frame.percepts)
        self.frames.put_nowait(replace(
            frame, percepts=(*states, State("BodyInWater", 0), State("BodySubmerged", 0)),
            nearby_subjects=rows, nearby_subjects_complete=True, nearby_subjects_range=16.,
            subject_origin=(0., 64., float(self.cell)), subject_scope=self.scope,
            equipment=EquipmentView((0,) * 40),
            observed_objects=(ObservedObjects(*self.scope, (ObservedBlock(0, 63, 0, "stone"),), ())
                              if self.ambient_scope else None),
            attack_offers=tuple((self.kind, target) for _, target in frame.attack_offers),
        ))
        return seq

    async def operate(self, operation, target, ref):
        assert operation == "ATTACK" and target == "7:1"
        self.operations.append((operation, target))
        before = self.publish(probe=f"{ref.request_id}:before")
        self.sequence += 1
        ack = self.sequence
        self.hits += 1
        if self.hits == 1:
            self.enter.set()
            await self.release.wait()
        if self.case == "hold":
            self.physical_authority_held = True
            return Receipt(ref, None, "HOLD")
        if self.case == "unissued":
            return Receipt(ref, None, "STALE_TARGET")
        if self.case == "unconfirmed":
            return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")
        if self.hits == 2:
            self.target_ref = None
        after = self.publish(probe=f"{ref.request_id}:after:0" if self.correlate_hit else "other-probe")
        return ObservedReceipt(ref, after, "OBSERVED_HIT", operation, target,
                               self.native_session, before, ack, None, "SUCCESS")

    def damage(self):
        self.sequence += 1
        self.frames.put_nowait(Frame(*self.identity, self.sequence, time_ns() // 1_000_000, (),
                                     damage=DamageEvent(7, 1)))
        return self.sequence


@pytest.mark.parametrize("case", ["deteriorated", "harm", "same", "hold", "unissued", "unconfirmed", "replace", "world"])
def test_automatic_reappraisal_requires_settled_or_unissued_boundary(tmp_path, case):
    async def scenario():
        root = tmp_path / "self"
        create(root, "食料を集める。", [], world="minecraft")
        body, model = CombatBody(case), OneSelection(choose="ATTACK")
        stop, worker, session = await started(root, model, body)
        body.session = session
        try:
            await asyncio.wait_for(body.enter.wait(), 2)
            initial = len(model.prompts)
            assert initial == 1 and body.operations == [("ATTACK", "7:1")]
            if case in {"harm", "unissued", "hold", "unconfirmed", "replace"}:
                await session.perception.wait_through(body.damage())
            if case != "same":
                body.health = 3
            if case == "replace":
                body.target_ref = f"7:{body.sequence+1}"
            if case == "world":
                body.scope = ("minecraft:nether", 2)
            await session.perception.wait_through(body.publish())
            # Perception sees deterioration while a native write is in
            # progress. It cannot retire/cancel the pending writer or start
            # another physical action before that child's own terminal.
            assert len(body.operations) == 1 and not events(session, "RUN_ENDED")
            body.release.set()
            await until(lambda: not session.execution.runs and bool(events(session, "RUN_ENDED")))
            ended = events(session, "RUN_ENDED")
            parent = next(row for row in ended if "parent_run_id" not in row)
            children = [row for row in ended if "parent_run_id" in row]
            if case in {"harm", "unissued"}:
                assert parent["outcome"] is None and parent["reason"] == "AUTOMATIC_REAPPRAISAL"
                assert "combat_reappraisal" in parent
                assert len(body.operations) == len(children) == 1
                assert children[0]["reason"] == ("STALE_TARGET" if case == "unissued" else "OBSERVED_HIT")
                # Ordinary reconsideration occurs; the proxy defers instead
                # of being forced to run the old attack or the new retreat.
                await until(lambda: len(model.prompts) > initial)
                await until(lambda: session.execution.defers >= 1)
                before = len(model.prompts)
                assert any(row != "DEFER" and row["skill"]["operation"] == "ATTACK"
                           for row in model.prompts[-1].values())
                for _ in range(16):
                    await session.perception.wait_through(body.publish())
                await asyncio.sleep(.02)
                assert len(model.prompts) == before and len(body.operations) == 1
            elif case in {"same", "deteriorated"}:
                assert len(children) == len(body.operations) == 2
                assert parent["reason"] == "AUTOMATIC_SUBJECT_OR_MOTIVE_UNAVAILABLE"
                assert all(row["reason"] == "OBSERVED_HIT" for row in children)
            elif case == "hold":
                assert len(children) == len(body.operations) == 1
                assert (parent["outcome"], parent["reason"]) == ("UNKNOWN", "HOLD")
                assert not session.execution.cognition.context.presentable()
            elif case == "unconfirmed":
                assert (parent["outcome"], parent["reason"]) == ("UNKNOWN", "AUTOMATIC_CHILD_ENDED")
                assert children[0]["reason"] == "EFFECT_AUTHORITY_RELEASED"
            else:
                assert parent["reason"] == "AUTOMATIC_SUBJECT_OR_MOTIVE_UNAVAILABLE"
                assert "combat_reappraisal" not in parent
                assert len(body.operations) == 1
            assert parent["outcome"] != "SUCCESS"  # The parent never proves a kill.
        finally:
            body.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(("proof", "ambient", "kind", "expected"), [
    (True, True, "zombie", True),
    (True, False, "zombie", True),  # Nearby subject scope is independently validated.
    (False, True, "zombie", False),  # Uncorrelated after snapshot cannot supply a learning result.
    (True, True, "pig", False),  # Passive food-target hits are not combat superiority.
])
def test_runtime_scoped_hit_experience_only_when_independently_supported(tmp_path, proof, ambient, kind, expected):
    async def scenario():
        root = tmp_path / "self"
        create(root, "自分を守りたい。", [], world="minecraft")
        body, model = CombatBody("same"), OneSelection(choose="ATTACK")
        body.kind, body.ambient_scope, body.correlate_hit = kind, ambient, proof
        stop, worker, session = await started(root, model, body)
        try:
            await asyncio.wait_for(body.enter.wait(), 2)
            assert not events(session, "RUN_ENDED")
            body.release.set()
            await until(lambda: not session.execution.runs and bool(events(session, "RUN_ENDED")))
            ended = events(session, "RUN_ENDED")
            hit = next(r for r in ended if r["reason"] == "OBSERVED_HIT")
            assert ("combat_judgement" in hit) is expected
            if expected:
                row = hit["combat_judgement"]
                assert row["basis"] == "OBSERVED_HIT_NO_NET_LOSS" and row["before_hp"] == row["after_hp"]
                assert row["observed_sequence"] == hit["native_evidence"]["after"]
                assert "parent_run_id" not in hit  # DIRECT defense remains one hit and ordinary re-selection.
                assert len(body.operations) == 1
        finally:
            body.release.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        with sqlite3.connect(root / "memory.sqlite3") as db:
            count, = db.execute("SELECT count(*) FROM subject_judgement_index WHERE operation='COMBAT'").fetchone()
            assert count == int(expected)

    asyncio.run(scenario())
