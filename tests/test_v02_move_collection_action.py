"""A collected object is an observed effect, not a physical arrival."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from relay_v02.execution import Action
from relay_v02.observations import ObservedDrop, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref, TrackedMoveReceipt
from relay_v02.walk import ApproachSubject, ItemCollection, WalkDestination


@pytest.mark.parametrize("case", [
    "confirmed", "lost", "missing_frame_proof", "missing_receipt_proof",
    "wrong_count", "wrong_item", "wrong_subject", "different_probe", "body_retired",
])
def test_move_collection_needs_same_run_frame_and_does_not_override_arrival(case):
    p = Perception("self", "session")
    dest = WalkDestination(2, 0, 64, 4, "nearby", "item", ApproachSubject(7, 1), True)
    observed = ObservedObjects("world", 1, (), (ObservedDrop(7, 1, "oak_log"),))
    assert p.receive(Frame("self", "session", 2, 2, (State("BodyHealth", 20),),
                           observed_objects=observed))
    ref = Ref("self", "session", "run", "request")
    proof = ItemCollection(7, 1, "oak_log", 2)

    class Body:
        native_session = "native"

        async def operate(self, operation, target, actual_ref):
            assert (operation, target, actual_ref) == ("MOVE", dest.target, ref)
            observed_proof = proof
            receipt_proof = proof
            if case in {"lost", "missing_frame_proof", "body_retired"}:
                observed_proof = None
            if case in {"lost", "missing_receipt_proof", "body_retired"}:
                receipt_proof = None
            if case == "wrong_count":
                receipt_proof = replace(proof, count=3)
            if case == "wrong_item":
                receipt_proof = observed_proof = replace(proof, item="dirt")
            if case == "wrong_subject":
                receipt_proof = replace(proof, born_seq=2)
            if case == "body_retired":
                assert p.receive(Frame("self", "session", 3, 3, (State("BodyHealth", 0),),
                                       body_change="DIED"))
                assert p.receive(Frame("self", "session", 4, 4, (State("BodyHealth", 20),),
                                       body_change="RESTORED"))
            seq = 5
            key = "other:part:0:next" if case == "different_probe" else "request:part:0:next"
            assert p.receive(Frame("self", "session", seq, seq, (
                State("BodyHealth", 20), State("PositionX", 0), State("PositionY", 64),
                State("PositionZ", 3),
            ), native_probe=key, tracked_collection=(dest.target, observed_proof)
                if observed_proof is not None else None))
            return TrackedMoveReceipt(ref, seq, "DESTINATION_TARGET_LOST", dest.target,
                                      self.native_session, "UNKNOWN", 1, cause="TARGET_LOST",
                                      collection=receipt_proof)

    result = asyncio.run(Action(Body(), SimpleNamespace(perception=p))._walk_to(dest, ref))
    assert result.outcome == "UNKNOWN"
    if case in {"different_probe", "body_retired"}:
        assert result.reason == "UNMATCHED_DESTINATION" and not result.terminal_observed
    else:
        assert result.reason == "DESTINATION_TARGET_LOST" and result.terminal_observed
        assert "tracked_destination" not in result.evidence
    if case == "confirmed":
        assert result.evidence["collected_item"] == dict(entity_id=7, born_seq=1, item="oak_log", count=2)
    else:
        assert "collected_item" not in (result.evidence or {})
