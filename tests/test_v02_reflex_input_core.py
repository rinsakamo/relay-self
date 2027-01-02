"""Direct input release proves only the input terminal, never route arrival."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace

import pytest

from relay_v02.decision import Skill
from relay_v02.execution import Action
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref, ReflexMoveReceipt
from relay_v02.walk import ReflexInput


@pytest.mark.parametrize("case", ["normal", "tangent", "no_pose", "wrong_ref", "wrong_native",
                                 "wrong_order", "wrong_after", "inward", "different_epoch"])
def test_direct_input_without_walk_readiness(case):
    p = Perception("self", "session")
    scope = ("minecraft:overworld", 1)
    states = (State("BodyHealth", 20), State("HandReady", 0), State("NearbyReady", 0),
              State("Stationary", 0))
    baseline = Frame("self", "session", 1, 1000, states,
                     nearby_subjects=(), nearby_subjects_complete=False, nearby_subjects_range=16,
                     subject_origin=(0.1, 64.6, 0.2), subject_scope=scope)
    assert p.receive(baseline)
    ref = Ref("self", "session", "run", "request")

    class Body:
        native_session = "native"

        async def operate_reflex_retreat(self, direction, request, guard):
            assert request == ref and direction == (0., -1.) and guard()
            selected = (1., 0.) if case == "tangent" else (0., 1.) if case == "inward" else direction
            inp = ReflexInput(2, "forward", *selected)
            assert p.receive(replace(baseline, sequence=2, native_probe="request:before", reflex_input=inp))
            after = replace(baseline, sequence=5, observed_at=1100,
                            native_probe="request:after:1" if case == "wrong_after" else "request:after:0")
            # Zero displacement is still a released input; no arrival proof.
            if case == "no_pose":
                after = replace(after, nearby_subjects=None, nearby_subjects_complete=None,
                                nearby_subjects_range=None, subject_origin=None, subject_scope=None)
            if case == "different_epoch":
                after = replace(after, subject_scope=("minecraft:overworld", 2))
            assert p.receive(after)
            return ReflexMoveReceipt(
                replace(ref, request_id="other") if case == "wrong_ref" else ref,
                5, "REFLEX_INPUT_RELEASED", "other" if case == "wrong_native" else "native",
                2, 3, 3 if case == "wrong_order" else 4, inp)

    action = Action(Body(), SimpleNamespace(perception=p))
    result = asyncio.run(action.run(Skill("MOVE", "MOVE", "StepOpen", "step:intent"), ref,
                                    retreat=True, retreat_direction=(0., -1.),
                                    inspection_current=lambda: True))
    if case in ("normal", "tangent", "no_pose"):
        assert result.outcome == "SUCCESS" and result.reason == "REFLEX_INPUT_RELEASED"
        assert result.move_frames and result.terminal_observed
        assert result.evidence["directional_progress"] == (None if case == "no_pose" else 0.)
    else:
        assert result.outcome == "UNKNOWN"


@pytest.mark.parametrize("inp", [ReflexInput(2, "left", 2, 0), ReflexInput(2, "bogus", 1, 0),
                                 ReflexInput(1, "left", 1, 0), ReflexInput(2, "left", True, 0)])
def test_direct_input_qualification(inp):
    assert not inp.valid(2)
