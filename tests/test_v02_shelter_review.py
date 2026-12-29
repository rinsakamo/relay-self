"""Ordinary Runtime: observed route failure, QUESTION alias, L1 selection, linked DIG/PLACE result."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from relay_v02.decision import CONSTRUCTION_GOAL, ROUTE_REVIEW_GOAL
from relay_v02.llama_think import question_payload
from relay_v02.observations import ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockBackend, MockInference, MockWorldBody, ObservedReceipt, Receipt
from relay_v02.route_construction import ShelterGeometry, ShelterReview, TerrainChoice
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started


class Body(MockWorldBody):
    native_session = "fixture-native"
    scope = ("minecraft:overworld", 1)
    target = "dig:" + "1" * 32

    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.handlers = {"MOVE": None, "DIG": None}
        self.geometry = ShelterGeometry.decode({
            "level": self.scope[0], "epoch": self.scope[1], "anchor": [0,64,0],
            "floor": True, "headroom": True, "cover": False,
            "connected": [[0,64,0]],
            "boundary":[{"cell":[0,64,0],"direction":"east","state":"OPEN"}],
            "fixtures":[],
        })
        self.route = ShelterReview(self.scope, self.geometry.anchor, 0, self.geometry)
        self.wall = True
        self.calls = []
        self.threat = int(mode == "danger")
        self.hand_ready = True

    def publish(self, *, native_probe=None, proof=()):
        self.sequence += 1
        block = ObservedBlock(1, 65, 0, "dirt")
        offers = (("DIG", self.target),) if self.wall and self.mode != "no-target" else ()
        choices = (
            (TerrainChoice("DIG", self.target, (1, 65, 0), "dirt", self.route),)
            if offers and self.route
            else ()
        )
        states = (
            State("BodyHealth", 20 if self.mode == "no-need" else 12),
            State("BodyHunger", 20),
            State("Threat", self.threat),
            State("HandReady", int(self.hand_ready)),
            State("NearbyReady", 1),
            State("PositionX", 0),
            State("PositionY", 64),
            State("PositionZ", 0),
            State("Inventory", 0, "dirt"),
            State("Stationary", 1),
        )
        self.frames.put_nowait(
            Frame(
                *self.identity,
                self.sequence,
                0,
                states,
                native_probe=native_probe,
                observed_objects=ObservedObjects(
                    *self.scope,
                    (block,) if self.wall else (ObservedBlock(0, 63, 0, "grass_block"),),
                    (),
                ),
                gather_offers=offers,
                gather_kinds=((self.target, "dirt"),) if offers else (),
                gather_proofs=proof,
                terrain_choices=choices,
                shelter_geometry=self.geometry if self.route is not None else None,
                shelter_review=self.route,
                terrain_dig_refs=(self.target,) if offers else (),
            )
        )
        return self.sequence

    async def operate(self, operation, target, ref):
        self.calls.append((operation, target))
        if operation != "DIG" or target != self.target or not self.wall:
            return Receipt(ref, None, "REJECTED")
        before = self.publish(native_probe=ref.request_id + ":before")
        self.sequence += 1
        ack = self.sequence
        self.wall = False
        self.route = None
        after = self.publish(native_probe=ref.request_id + ":after:0", proof=(target,))
        return ObservedReceipt(
            ref,
            after,
            "OBSERVED_BLOCK_REMOVAL",
            "DIG",
            target,
            self.native_session,
            before,
            ack,
            None,
            "SUCCESS",
        )


class Backend(MockBackend):
    def __init__(self, mode):
        self.mode = mode
        self.selects = []
        self.questions = []
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        for k, item in data["options"].items():
            if (
                isinstance(item, dict)
                and item["goal_id"] == ROUTE_REVIEW_GOAL
                and item["skill"]["skill_id"] == "QUESTION"
            ):
                return k
        if self.mode not in ("defer", "danger"):
            for k, item in data["options"].items():
                if isinstance(item, dict) and CONSTRUCTION_GOAL in (item["goal_id"], *item.get("motive_refs", ())):
                    capture = os.getenv("ROUTE_L1_CAPTURE")
                    external = os.getenv("ROUTE_L1_ANSWER")
                    if capture and self.mode == "normal":
                        Path(capture).write_text(
                            json.dumps(
                                {"prompt": prompt, "identifiers": list(identifiers)},
                                ensure_ascii=False,
                                indent=2,
                            )
                            + "\n"
                        )
                    if external and self.mode == "normal":
                        chosen = json.loads(Path(external).read_text())
                        return chosen if isinstance(chosen, str) else chosen["choice"]
                    return k
        return next(k for k in identifiers if data["options"][k] == "DEFER")

    def begin_question(self, source, *, max_tokens=None, admit=None):
        async def run():
            if admit and not admit():
                return ""
            payload = question_payload(source, model="fixture", max_tokens=max_tokens)
            data = json.loads(payload["messages"][1]["content"])
            self.questions.append(payload)
            capture = os.getenv("ROUTE_CAPTURE")
            if capture and self.mode == "normal":
                Path(capture).write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
            refs = data.get("next_goal_options", {})
            assert data["goal"]["review_evidence"]["reason"] == "LIVING_SPACE_REVIEW"
            self.waiting.set()
            if self.mode == "changed":
                await self.release.wait()
            external = os.getenv("ROUTE_ANSWER")
            if external and self.mode == "normal":
                return Path(external).read_text()
            result = {
                "question": "生活空間の安全性を改善できるだろうか？",
                "hypotheses": [],
            }
            if refs and self.mode != "decline":
                result["next_goal_ref"] = next(iter(refs))
            return json.dumps({"result": result}, ensure_ascii=False)

        return MockInference(asyncio.create_task(run()))


@pytest.mark.parametrize("mode", ["normal", "defer", "decline", "changed", "danger", "no-need"])
def test_shelter_question_and_construction(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, "慎重に探索する。", [], world="minecraft")
        body, backend = Body(mode), Backend(mode)
        stop, worker, s = await started(root, backend, body)
        try:
            if mode in {"danger", "no-need"}:
                await asyncio.sleep(0.15)
                assert not backend.questions and not body.calls
                return
            await until(lambda: bool(backend.questions))
            if mode == "changed":
                body.route = None
                body.publish()
                await asyncio.sleep(0.05)
                backend.release.set()
            await until(lambda: any(e["skill_id"] == "QUESTION" for e in events(s, "RUN_ENDED")))
            if mode == "changed":
                row = next(e for e in events(s, "RUN_ENDED") if e["skill_id"] == "QUESTION")
                assert row["reason"] == "QUESTION_HISTORICAL"
                stored = s.memory.inspect(row["question_id"])["payload"]
                assert stored["observation"]["historical_context"] == "ROUTE_CHANGED"
                assert stored["epistemic_status"] == "HYPOTHETICAL"
                assert "proposed_next_goal" not in stored["observation"]
                assert CONSTRUCTION_GOAL not in s.execution.capability.goals
            if mode == "normal":
                await until(lambda: bool(body.calls))
                await until(lambda: any(e["skill_id"] == "DIG" for e in events(s, "RUN_ENDED")))
                assert body.calls == [("DIG", body.target)]
                assert CONSTRUCTION_GOAL not in s.execution.capability.goals
                assert (
                    next(e for e in events(s, "RUN_ENDED") if e["skill_id"] == "DIG")["reason"]
                    == "OBSERVED_BLOCK_REMOVAL"
                )
            else:
                for i in range(6):
                    if mode == "defer":
                        body.hand_ready = bool(i % 2)
                    body.publish()
                    await asyncio.sleep(0.02)
                    if mode == "defer":
                        assert CONSTRUCTION_GOAL in s.execution.capability.goals
                        assert bool(s.execution.capability.construction_candidate()) == body.hand_ready
                assert not body.calls
            assert len(backend.questions) == 1
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(case())


def test_unknown_geometry_not_completion_or_action_grant():
    row = {"level":"minecraft:overworld", "epoch":1,"anchor":[0,64,0],
           "floor":True,"headroom":True,"cover":None,"connected":[[0,64,0]],
           "boundary":[{"cell":[0,64,0],"direction":"east","state":"UNKNOWN"}],"fixtures":[]}
    geometry = ShelterGeometry.decode(row)
    assert not geometry.incomplete
    assert geometry.view()["completion"] == "UNVERIFIED"
    with pytest.raises(ValueError):
        ShelterGeometry.decode(dict(row, anchor=[0,64,0], connected=[[70,64,0]]))
    with pytest.raises(ValueError):
        ShelterGeometry.decode(dict(row, floor=None))
