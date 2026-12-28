"""Regular L2 -> bound observation -> ordinary L1 -> existing native staged MOVE."""

import asyncio
import json
from threading import Event
from types import SimpleNamespace

import pytest

from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.decision import CURIOSITY_GOAL, VERIFY_GOAL, Capability, Context, Schema
from relay_v02.observations import EnvironmentFeature, ObservedBlock, ObservedObjects
from relay_v02.perception import Frame, Perception, State
from relay_v02.plugins import Ref
from relay_v02.state import Continuity
from relay_v02.storage import create
from relay_v02.think import NeedTargetType, parse_question
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, OPEN, StepChild, incoming, script
from test_v02_b2_move import rows
from test_v02_c2_question import MODEL, QuestionBackend


class ViewChild(StepChild):
    def __init__(self, journal, mode):
        self.objects = True
        self.revoke_probe = mode == "revoke-probe"
        self.epoch = 1
        self.layout = "behind" if mode == "off-route" else "ahead"
        self.water = False
        self.unsampled = False
        super().__init__(journal, "unsupported" if mode == "no-footing" else "ok")

    def emit(self, kind, request_id=None, *, site=None):
        self.seq += 1
        row = incoming(self.seq, site=site, kind=kind, z=self.z)
        snapshot = row["snapshot"]
        snapshot["position"]["x"] = self.lateral
        snapshot["time"]["time_of_day"] = 100 + self.tick
        if kind != "spawn":
            snapshot["environment_features"] = [
                {"kind": "tree_part", "bearing": "left", "distance": 2},
            ]
            if self.unsampled:
                snapshot["environment_features"] = []
            if self.water:
                snapshot["environment_features"].append(
                    {"kind": "water", "bearing": "front", "distance": 1},
                )
            if self.objects:
                snapshot["observed_objects"] = {
                    "level": "minecraft:overworld", "epoch": self.epoch,
                    "blocks": [
                        {"x": 1, "y": 65, "z": 2 if self.layout == "ahead" else -2,
                         "block": "oak_log"},
                    ],
                    "drops": [],
                }
                if site is not None and site["issued"]:
                    snapshot["observed_objects"]["blocks"].append(
                        {"x": 0, "y": 65, "z": 6, "block": "chest"},
                    )
        if request_id:
            row["request_id"] = request_id
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), move="adjacent_once"))
        return self.seq

    async def send_observe(self, key):
        if self.revoke_probe and key.endswith(":before"):
            self.objects = False
        await super().send_observe(key)


class InspectBackend(QuestionBackend):
    def __init__(self, mode):
        proposal = {"claim": "木の先へ景色が続くかもしれない", "prediction": "一歩違う位置から先が見える"}
        if mode != "no-check":
            proposal["check"] = {
                "kind": "INSPECT_NEAR",
                "observation_ref": "obs:3" if mode == "invented" else "obs:1",
            }
        super().__init__(
            result={"result": {"question": "木の先も同じ地形かな？", "hypotheses": [proposal]}},
            mode="hold" if mode in ("stale-world", "fresh-tick", "historical-anchor") else "normal",
        )
        self.scenario = mode
        self.verify_dispatched = Event()
        self.release_verify = Event()

    def _http(self, path, payload=None):
        if path != "/v1/chat/completions" or "grammar" not in payload:
            return super()._http(path, payload)
        self.calls.append(path)
        body = json.loads(payload["messages"][1]["content"])
        self.selects.append(body)
        options = body["options"]
        choice = next(key for key, value in options.items() if value == "DEFER")
        for key, value in options.items():
            if not isinstance(value, dict):
                continue
            if len(self.selects) == 1 and value["goal_id"] == CURIOSITY_GOAL:
                choice = key
            elif value["goal_id"] == VERIFY_GOAL and self.scenario != "defer":
                if self.scenario in ("revoke-anchor", "revoke-parent"):
                    self.verify_dispatched.set()
                    assert self.release_verify.wait(4)
                choice = key
        return {
            "model": MODEL,
            "choices": [{"finish_reason": "length", "message": {
                "role": "assistant", "content": choice,
            }}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 1},
        }


@pytest.mark.parametrize("mode", [
    "move", "fresh-tick", "invented", "no-check", "defer", "no-footing", "off-route",
    "stale-world", "historical-anchor", "revoke-anchor", "revoke-parent", "revoke-probe", "revoke-reserved",
])
def test_observed_question_can_offer_only_the_existing_verified_step(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に見る。", []))
    body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    child = ViewChild(journal, mode)
    script(monkeypatch, child)
    backend = InspectBackend(mode)
    offered = mode in {
        "move", "fresh-tick", "defer", "revoke-anchor", "revoke-parent", "revoke-probe",
        "revoke-reserved",
    }
    goes = mode in {"move", "fresh-tick"}
    reserved, release_reserve = Event(), Event()
    if mode == "revoke-reserved":
        reserve = journal.reserve

        def hold_after_reserve(*args, **kwargs):
            reserve(*args, **kwargs)
            reserved.set()
            assert release_reserve.wait(4)

        monkeypatch.setattr(journal, "reserve", hold_after_reserve)

    async def scenario():
        stop, worker, session = await started(root, backend, body)
        try:
            if mode in ("stale-world", "fresh-tick", "historical-anchor"):
                await until(backend.dispatched.is_set)
                if mode == "stale-world":
                    child.epoch += 1
                elif mode == "historical-anchor":
                    child.objects = False
                    child.unsampled = True
                await session.perception.wait_through(child.emit("move", site=OPEN))
                backend.release.set()
            if mode in ("revoke-anchor", "revoke-parent"):
                await until(backend.verify_dispatched.is_set)
                if mode == "revoke-anchor":
                    child.objects = False
                else:
                    child.water = True  # A newly observed kind replaces the original curiosity.
                await session.perception.wait_through(child.emit("move", site=OPEN))
                backend.release_verify.set()
            if mode == "revoke-reserved":
                await until(reserved.is_set)
                ((_, state, _),) = rows(journal.path)
                assert state == "PREPARED_UNRESOLVED" and not child.sent
                child.objects = False
                await session.perception.wait_through(child.emit("move", site=OPEN))
                release_reserve.set()
            await until(lambda: any(r["skill_id"] == "QUESTION" for r in events(session, "RUN_ENDED")))
            if goes or mode in ("revoke-probe", "revoke-reserved"):
                await until(lambda: any(r["skill_id"] == "MOVE" for r in events(session, "RUN_ENDED")))
            elif mode == "defer":
                # pending is cleared before the HTTP SELECT has returned.
                await until(lambda: session.execution.defers == 1)
            else:
                await until(lambda: not session.execution.pending.is_set()
                            and session.execution.cognition.phase == "IDLE"
                            and not session.execution.runs)
            (question,) = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "QUESTION"]
            if mode == "stale-world":
                assert question["reason"] == "STALE_QUESTION"
                assert "question_id" not in question and session.memory.inspect(question["request_id"]) is None
            elif mode == "historical-anchor":
                assert question["reason"] == "QUESTION_HISTORICAL"
                historical = session.memory.inspect(question["question_id"])["payload"]
                assert historical["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
                assert "block_prediction" not in historical["observation"]
                assert "body_prediction" not in historical["observation"]
                assert not any(g.goal_id == VERIFY_GOAL for g in session.execution.capability.goals.values())
            else:
                assert question["reason"] == "QUESTION_REGISTERED"
            assert question.get("inspection_offered", False) is offered
            (post,) = backend.requests
            context = json.loads(post["messages"][1]["content"])
            observation = context["observed_objects"][0]
            assert observation["observed_block"] == "oak_log"
            props = post["response_format"]["schema"]["properties"]["result"]["properties"]
            test = next((row for row in props["intent"]["anyOf"]
                         if row["properties"]["kind"]["const"] == "TEST"), None)
            inspection_refs = [row for row in test["properties"]["check"]["anyOf"]
                               if row["properties"]["kind"]["const"] == "INSPECT_NEAR"] if test else []
            if mode in ("no-footing", "off-route"):
                assert "ref" not in observation and not inspection_refs
            else:
                assert observation == {"observed_block": "oak_log", "ref": "obs:1"}
                assert inspection_refs[0]["properties"]["observation_ref"]["enum"] == ["obs:1"]
            if mode != "stale-world":
                memory = session.memory.inspect(question["question_id"])
                assert memory["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
                assert memory["payload"]["epistemic_status"] == "HYPOTHETICAL"
            actual_offers = [
                choice for select in backend.selects
                for choice in select["options"].values()
                if isinstance(choice, dict) and choice["goal_id"] == VERIFY_GOAL
            ]
            assert bool(actual_offers) is offered
            assert all(choice["skill"]["target"] == "step:2" for choice in actual_offers)
            for view in backend.selects:
                ids = [choice["goal_id"] for choice in view["options"].values()
                       if isinstance(choice, dict)]
                if VERIFY_GOAL in ids:
                    assert "exploration:INSPECT:self" not in ids
                    assert "DEFER" in view["options"].values()
            if goes:
                assert child.sent == ["start", "stop"]
                ((_, status, _),) = rows(journal.path)
                assert status == "NATIVE_MOVE_SETTLED" and journal.ready()
                (move,) = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "MOVE"]
                assert move["goal_id"] == VERIFY_GOAL
                assert move["inspection_question_id"] == question["question_id"]
                assert (move["outcome"], move["reason"]) == ("SUCCESS", "OBSERVED_ARRIVAL")
                assert any(
                    b.block == "chest" for b in session.perception.body_frame.observed_objects.blocks
                )
            elif mode == "revoke-reserved":
                assert not child.sent and len(child.probes) == 1  # No START or STOP.
                assert not rows(journal.path) and journal.ready()
                (move,) = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "MOVE"]
                assert (move["reason"], move["outcome"]) == ("STALE_TARGET", None)
                assert not body._hold
            else:
                assert not child.sent and not rows(journal.path)
                if mode == "revoke-probe":
                    (move,) = [r for r in events(session, "RUN_ENDED") if r["skill_id"] == "MOVE"]
                    assert move["reason"] == "STALE_TARGET" and move["outcome"] is None
                    assert journal.ready() and len(child.probes) == 1
            if mode == "defer":
                count = len(backend.selects)
                for _ in range(8):
                    await session.perception.wait_through(child.emit("move", site=OPEN))
                await asyncio.sleep(0)
                assert len(backend.selects) == count and len(backend.requests) == 1
                assert not child.sent
        finally:
            backend.release.set()
            backend.release_verify.set()
            release_reserve.set()
            stop.set()
            await asyncio.wait_for(worker, 4)

    asyncio.run(scenario())


def test_optional_verification_preserves_shared_step_rank_against_other_goals():
    p = Perception("self", "session")
    # This unit isolates ranking and verification; the ordinary Runtime's
    # SQLite retrieval and its no-results path have their own integration test.
    memory = SimpleNamespace(classify=lambda _: NeedTargetType.FOOD,
                             classified=lambda category: ("bread", "apple") if category == "Food" else (),
                             recent_experience=lambda *args: (), retrieve=lambda *args, **kwargs: (),
                             retrieve_historical=lambda *args, **kwargs: (),
                             retrieve_questions=lambda *args, **kwargs: (), verification_candidates=lambda *args: (),
                             action_verification_candidates=lambda *args, **kwargs: ())
    cap = Capability(p, memory)
    schema = Schema(cap.replace)
    cap.exploration = schema
    cap.question_enabled = True
    cap.operations = frozenset({"EAT", "REST", "MOVE"})
    meters = {
        "BodyHealth": 17, "BodyHunger": 17, "Stationary": 1, "Threat": 0,
        "HandReady": 1, "NearbyReady": 1, "StepTarget": 2, "StepOpen": 1, "AtStep": 0,
        "PositionX": 0, "PositionY": 64, "PositionZ": 0,
    }
    frame = Frame(
        p.self_id, p.session_id, 2, 0,
        (*(State(kind, value) for kind, value in meters.items()),
         State("Inventory", 1, "bread"), State("Inventory", 0, "apple")),
        environment_features=(EnvironmentFeature("tree_part", "left", 2),),
        observed_objects=ObservedObjects(
            "minecraft:overworld", 1, (ObservedBlock(1, 65, 2, "oak_log"),), (),
        ),
        adjacent_direction=(0, 1),
    )
    assert p.receive(frame)
    for kind in meters.keys() & schema.rules.keys():
        schema.observe(p.get(kind))
    schema.observe_surroundings(frame)
    before = list(cap.candidates())
    assert {c.skill.operation for c in before} == {"MOVE", "EAT"}
    assert len(before) == 2
    state = SimpleNamespace(soul=SimpleNamespace(text="よく見る。"), continuity=Continuity())
    request = Context(state, cap).compile_question(
        cap.curiosity_question(), Ref(p.self_id, p.session_id, "run", "request"), 1024,
    )
    raw = json.dumps({"result": {"question": "木の近くを見る？", "hypotheses": [
        {"claim": "木の奥に何かあるかも", "prediction": "一歩進むと足元の先が見える",
         "check": {"kind": "INSPECT_NEAR", "observation_ref": "obs:1"}},
    ]}})
    assert cap.offer_inspection(parse_question(request, raw))
    after = list(cap.candidates())
    assert {(c.skill, c.score) for c in before} == {(c.skill, c.score) for c in after}
    assert len(after) == 2
    (verification,) = [c for c in after if c.skill.operation == "MOVE"]
    assert verification.goal_id == VERIFY_GOAL and verification.score == 0.2
    assert verification.inspection is not None
    assert [g.strength for g in cap.selection_goals() if g.goal_id == VERIFY_GOAL] == [0.1]
