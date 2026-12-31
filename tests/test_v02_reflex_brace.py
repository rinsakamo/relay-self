"""Actual Runtime, single DIRECT generic defense and independent effect evidence."""
import asyncio
from dataclasses import replace

import pytest

from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import ObservedReceipt, Receipt
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_reflex_cue_runtime import DirectionalCueBody
from test_v02_reflex_evasion import AlwaysDefer


class DefensiveCueBody(DirectionalCueBody):
    def __init__(self, case):
        self.case = case
        super().__init__(moving=case == "moving")
        self.handlers["BRACE"] = None
        self.equipped = False if case == "absent" else None if case == "unknown" else True
        self.hold = case == "held"
        self.native_session = "cpu-defense"
        self.session = None
        self.admitted = 0

    def publish(self, *, restored=False, probe=None, proof=None):
        sequence = super().publish(restored=restored)
        frame = self.frames.get_nowait()
        if self.case == "water":
            frame = replace(frame, percepts=tuple(
                State(row.type, 5 if row.type == "BodyOxygen" else 1, row.subject)
                if row.type in ("BodyOxygen", "BodyInWater", "BodySubmerged") else row
                for row in frame.percepts
            ) + (State("WaterEscape", 1),))
        self.frames.put_nowait(replace(frame, defense_available=self.equipped,
                                        defense_used=proof, native_probe=probe))
        return sequence

    async def operate_brace(self, target, ref, still_current):
        assert target == "self" and still_current()
        self.calls.append(("BRACE_INTENT", target))
        if self.case == "lost_shield":
            self.equipped = False
        before = self.publish(probe=f"{ref.request_id}:before")
        await self.session.perception.wait_through(before)
        if not still_current():
            return Receipt(ref, None, "STALE_DEFENSE_BINDING")
        self.admitted += 1
        if self.case == "released_unknown":
            return Receipt(ref, None, "EFFECT_AUTHORITY_RELEASED")
        if self.case == "unreleased":
            self.hold = True
            return Receipt(ref, None, "HOLD")
        self.sequence += 1
        ack = self.sequence
        if self.case == "wrong_scope":
            self.scope += 1
        receipt_id = "other-request" if self.case == "wrong_ref" else ref.request_id
        after = self.publish(probe=f"{receipt_id}:effect_release:brace_item",
                             proof=None if self.case == "unproven_success" else True)
        await self.session.perception.wait_through(after)
        return ObservedReceipt(ref, after, "OBSERVED_DEFENSE", "BRACE", target,
                              self.native_session, before, ack, None, "SUCCESS")


@pytest.mark.parametrize("case,expected,admitted,outcome,reason", [
    ("equipped", "BRACE_INTENT", 1, "SUCCESS", "OBSERVED_DEFENSE"),
    ("moving", "BRACE_INTENT", 1, "SUCCESS", "OBSERVED_DEFENSE"),
    ("absent", "EVADE_INTENT", 0, None, "STALE_TARGET"),
    ("unknown", "EVADE_INTENT", 0, None, "STALE_TARGET"),
    ("lost_shield", "BRACE_INTENT", 0, None, "STALE_DEFENSE_BINDING"),
    ("released_unknown", "BRACE_INTENT", 1, "UNKNOWN", "EFFECT_AUTHORITY_RELEASED"),
    ("unreleased", "BRACE_INTENT", 1, "UNKNOWN", "HOLD"),
    ("unproven_success", "BRACE_INTENT", 1, "UNKNOWN", "CONTRADICTORY_EVIDENCE"),
    ("wrong_ref", "BRACE_INTENT", 1, "UNKNOWN", "UNMATCHED_EVIDENCE"),
    ("wrong_scope", "BRACE_INTENT", 1, "UNKNOWN", "UNMATCHED_EVIDENCE"),
    ("restored", "BRACE_INTENT", 1, "SUCCESS", "OBSERVED_DEFENSE"),
    ("held", None, 0, None, None),
    ("away", None, 0, None, None),
])
def test_brace_ordinary_runtime_intention_and_evidence(tmp_path, case, expected, admitted, outcome, reason):
    async def scenario():
        world = DefensiveCueBody(case)
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        world.session = session
        try:
            await session.perception.wait_through(world.publish())
            if case == "restored":
                await session.perception.wait_through(world.died())
                world.scope += 1
                world.source = replace(world.source, born_seq=world.sequence+1)
                await session.perception.wait_through(world.publish(restored=True))
            # A threat observation alone does not request BRACE on a Body
            # offering the new actual-defense API.
            assert not world.calls
            cue = world.swing(toward=case != "away")
            await session.perception.wait_through(cue.sequence)
            if expected:
                await until(lambda: bool(world.calls))
                await until(lambda: session.reflex.running is None)
                assert [call[0] for call in world.calls] == [expected]
                ended = [r for r in events(session, "RUN_ENDED") if r.get("pattern_id") in ("EVADE", "BRACE")]
                assert len(ended) == 1 and (ended[0]["outcome"], ended[0]["reason"]) == (outcome, reason)
            else:
                await session.perception.wait_through(world.publish())
                await until(lambda: session.reflex.running is None)
                assert not world.calls
            assert world.admitted == admitted
            assert not session.perception.receive(cue)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())


def test_defense_proof_cannot_replace_current_body_or_infer_from_ordinary_frame():
    p = Perception("self", "session")
    found = Frame("self", "session", 1, 1, (State("BodyHealth", 20),), defense_available=True)
    assert p.receive(found)
    with pytest.raises(ValueError, match="invalid current defense observation"):
        p.receive(replace(found, sequence=2, defense_used=True))
    with pytest.raises(ValueError, match="invalid current defense observation"):
        p.receive(Frame("self", "session", 2, 2, (), defense_available=True))
    with pytest.raises(ValueError, match="invalid current defense observation"):
        p.receive(replace(found, sequence=2, defense_available=1))
    proof = replace(found, sequence=2, defense_used=True, native_probe="request:effect_release:brace_item")
    assert p.receive(proof)
    assert p.receive(replace(found, sequence=3, defense_available=False))
    assert p.body_frame.defense_used is None and p.body_frame.defense_available is False


def test_oxygen_reflex_keeps_priority_over_equipped_shield_and_incoming_cue(tmp_path):
    async def scenario():
        world = DefensiveCueBody("water")
        root = tmp_path / "self"
        create(root, "慎重。", [])
        stop, worker, session = await started(root, AlwaysDefer(), world)
        world.session = session
        try:
            await until(lambda: bool(world.calls))
            cue = world.swing()
            await session.perception.wait_through(cue.sequence)
            await until(lambda: session.reflex.running is None)
            assert world.calls == [("SWIM", "surface")]
            assert world.admitted == 0
            assert not any(r.get("pattern_id") in ("BRACE", "COUNTER", "EVADE")
                           for r in events(session, "RUN_STARTED"))
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(scenario())
