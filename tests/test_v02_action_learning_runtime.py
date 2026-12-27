"""Independent ordinary Runtime + LiveBody wire test of action experiments.

All game-side changes are synthetic and explicitly published independent facts.
The actual codec, gather result corroboration, Perception, SELECT, QUESTION,
Execution, and SQLite Memory are unchanged product paths.
"""
import asyncio
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.llama_think import question_payload
from relay_v02.memory import attributed_scope
from relay_v02.plugins import MockBackend, MockInference
from relay_v02.storage import create, restore
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import CONFIG, ScriptedChild

LEVEL = "minecraft:overworld"
ITEM = "wheat"


class ActionChild(ScriptedChild):
    def __init__(self, journal, *, mode="normal"):
        self.variant = mode
        self.quantity = 0
        self.active_drop = None
        self.seen_birth = None
        self.collect_request = None
        self.collection = None
        self.feature = None
        self.hand = True
        self.actual_collections = []
        super().__init__(journal)
        self.started.config = replace(CONFIG, gather="acquire")

    def emit(self, kind, request_id=None):
        self.seq += 1
        row = json.loads(observation_line())
        row.update(session_id="native", seq=self.seq, kind=kind)
        if kind == "spawn":
            self.spawn_seq = self.seq
        snapshot = row["snapshot"]
        snapshot.update(
            health=20, food=20, position=dict(x=.5, y=64, z=.5),
            readiness=dict(hand=self.hand, nearby=True),
            actor=dict(entity_id=10, spawn_seq=self.spawn_seq),
            inventory=[dict(name=ITEM, slot=10, count=self.quantity)] if self.quantity else [],
            nearby_entities=[],
        )
        if self.feature:
            snapshot["environment_features"] = [
                dict(kind=self.feature, bearing="front", distance=2)
            ]
        if self.feature or self.active_drop or self.collection:
            # Always-visible independent cell keeps the same World scope
            # even after the collected drop no longer exists.
            snapshot["observed_objects"] = dict(
                level=LEVEL, epoch=1,
                blocks=[dict(x=0, y=64, z=2, block="chest")], drops=[],
            )
        if self.active_drop:
            eid, birth, _ = self.active_drop
            snapshot["nearby_entities"] = [
                dict(id=eid, name="item", type="other", distance=.2,
                     position=dict(x=.7, y=64, z=.5), born_seq=birth)
            ]
            snapshot["observed_objects"]["drops"].append(dict(entity_id=eid, born_seq=birth, item=ITEM))
        snapshot["nearby_entities_coverage"].update(
            candidate_count=len(snapshot["nearby_entities"]), truncated=False)
        if request_id:
            row["request_id"] = request_id
            if (self.collection is not None and self.collect_request
                    and request_id.startswith(self.collect_request[:-7] + ":after:")):
                snapshot["gather"] = dict(witness=self.collect_request, level=LEVEL, epoch=1,
                                          removed=None, collected=[self.collection])
        self.inbox.put_nowait(parse_mineflayer_line(json.dumps(row), gather="acquire"))

    def add_drop(self, eid, count, feature):
        self.active_drop = (eid, self.seq + 1, count)
        self.feature = feature
        self.collect_request = None
        self.collection = None
        self.emit("move")
        return self.seq

    async def send_observe(self, key):
        self.probes.append(key)
        if key.endswith(":before"):
            self.collect_request = key
        elif (self.collect_request and key.startswith(self.collect_request[:-7] + ":after:")
              and self.active_drop is not None):
            eid, birth, count = self.active_drop
            self.active_drop = None
            before = self.quantity
            self.quantity += count
            self.actual_collections.append((eid, birth, before, self.quantity))
            self.collection = dict(entity_id=eid if self.variant != "wrong-proof" else eid + 9,
                                   born_seq=birth, count=count)
            if self.variant == "unknown-after":
                self.hand = False
        self.emit("probe", key)


class LearningBackend(MockBackend):
    def __init__(self, *, mode="normal", capture_dir=None):
        self.mode = mode
        self.capture_dir = capture_dir
        self.prompts = []
        self.selects = []
        self.armed = False
        self.predict = True
        self.add_understanding = False
        self.dispatched = asyncio.Event()
        self.release_l2 = asyncio.Event()
        self.action_select = asyncio.Event()
        self.release_l1 = asyncio.Event()
        self.deferred = False

    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        options = data["options"]
        defer = next(key for key in identifiers if options[key] == "DEFER")
        experiments = [(k, options[k]) for k in identifiers if isinstance(options[k], dict)
                       and options[k].get("action_test") is not None]
        if experiments:
            self.action_select.set()
            if self.mode == "defer":
                self.deferred = True
                return defer
            if self.mode == "gate":
                await self.release_l1.wait()
            return experiments[0][0]
        if self.armed:
            choice = next((key for key in identifiers if isinstance(options[key], dict)
                           and options[key]["skill"]["skill_id"] == "QUESTION"), None)
            if choice:
                self.armed = False
                return choice
        return defer

    def begin_question(self, source, *, max_tokens=None, admit=None):
        async def run():
            if admit and not admit():
                return ""
            payload = question_payload(source, model="fixture", max_tokens=max_tokens or 128)
            data = json.loads(payload["messages"][1]["content"])
            self.prompts.append((source, data, payload))
            self.dispatched.set()
            if self.mode == "stale":
                await self.release_l2.wait()
            alias = next((k for k, v in data.get("action_options", {}).items()
                          if v["operation"] == "ACQUIRE" and v["subject"] == ITEM), None)
            result = {"question": "実際の所持数がどう変わるだろうか？", "hypotheses": []}
            if self.predict and alias is not None:
                result["hypotheses"] = [
                    dict(claim="拾うと小麦が一つ増えるかもしれない。", prediction="取得後の所持数との差を調べる。",
                         check=dict(kind="ACT_OBSERVE", action_ref=alias, expected_delta=1))
                ]
            doc = {"result": result}
            if self.add_understanding:
                fact = data["retrieved_verification"]
                doc["understanding_delta"] = dict(
                    knowledge_id=fact["record_id"],
                    changes=[dict(op="ADD", text="以前の一回の小麦取得は所持数が1から4に増え、差+3だった。",
                                  epistemic_status="REMEMBERED", lenses=["WORLD"])]
                )
            # Optional independent responses to the *captured actual* prompts.
            # Stable action aliases survive a fresh Self; do not invent or
            # silently rewrite old knowledge IDs from a different session.
            replay = os.getenv("ACTION_LEARNING_REPLAY")
            if replay:
                path = Path(replay) / f"act-observe-{len(self.prompts)}.json"
                if path.is_file():
                    external = json.loads(path.read_text())
                    doc = external.get("response", external)
            if self.capture_dir:
                path = self.capture_dir / f"act-observe-{len(self.prompts)}.json"
                path.write_text(json.dumps(dict(payload=payload, response=doc), ensure_ascii=False, indent=2) + "\n")
            return json.dumps(doc, ensure_ascii=False)
        return MockInference(asyncio.create_task(run()))


def experiment_goals(session):
    return [g for g in session.execution.capability.goals.values() if g.experiment is not None]


def open_questions(session):
    return [e for e in events(session, "RUN_ENDED") if e["skill_id"] == "QUESTION"]


def pickups(session):
    return [e for e in events(session, "RUN_ENDED") if e["skill_id"] == "PICKUP"]


def setup(root, monkeypatch, *, body_mode="normal", model_mode="normal", capture_dir=None):
    identity = create(root, "観察から学ぶ。", [], world="minecraft")
    journal = EffectJournal.create(root / "world.sqlite3", identity)
    child = ActionChild(journal, mode=body_mode)
    body = LiveBody(child.started.config, journal=journal, operations=frozenset({"ACQUIRE"}))
    backend = LearningBackend(mode=model_mode, capture_dir=capture_dir)

    async def launch(config, **kwargs):
        assert config == child.started.config
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    return child, body, backend, journal


def test_actual_runtime_action_learning_supported_then_refuted_and_recalled(tmp_path, monkeypatch):
    async def case():
        capture_path = os.getenv("ACTION_LEARNING_CAPTURE")
        child, body, backend, journal = setup(
            tmp_path / "self", monkeypatch, model_mode="gate",
            capture_dir=Path(capture_path) if capture_path else None,
        )
        stop, worker, session = await started(tmp_path / "self", backend, body)
        learned_id = None
        try:
            backend.armed = True
            await session.perception.wait_through(child.add_drop(40, 1, "water"))
            await asyncio.wait_for(backend.action_select.wait(), 2)
            assert not child.probes and not child.actual_collections
            assert len(open_questions(session)) == 1
            first = open_questions(session)[0]
            assert first["experiment_status"] == "OFFERED"
            first_question = first["question_id"]
            assert session.memory.inspect(first_question)["payload"]["result"]["hypotheses"][0]["status"] == "UNTESTED"
            source, prompt, _ = backend.prompts[0]
            alias, option = next(iter(prompt["action_options"].items()))
            assert option["subject"] == ITEM and option["observed_count"] == 0
            assert source.action_refs[0][0] == alias
            assert "retrieved_verification" not in prompt
            backend.release_l1.set()
            await until(lambda: len(pickups(session)) == 1)
            supported = pickups(session)[0]["hypothesis_verification"]
            assert supported["status"] == "SUPPORTED"
            assert supported["question_id"] == first_question
            first_fact = session.memory.inspect(supported["knowledge_id"])
            evidence = first_fact["payload"]["evidence"]
            assert (evidence["before_count"], evidence["after_count"], evidence["observed_delta"]) == (0, 1, 1)
            assert child.actual_collections[-1][2:] == (0, 1)
            cap = session.execution.capability
            scope = attributed_scope(session.perception, cap.motive_scope())
            # The collected drop is gone. Its historical fact remains at the
            # same scope, but cannot by itself bind a new action.
            assert not cap.action_probes()
            assert ("ACQUIRE", ITEM) in cap.action_recall_subjects()
            assert session.memory.action_verification_candidates(scope, (("ACQUIRE", ITEM),))[0]["record_id"] == supported["knowledge_id"]

            backend.armed = True
            await session.perception.wait_through(child.add_drop(41, 3, "height_change"))
            await until(lambda: len(pickups(session)) == 2)
            second = pickups(session)[1]["hypothesis_verification"]
            assert second["status"] == "REFUTED" and second["question_id"] != first_question
            second_fact = session.memory.inspect(second["knowledge_id"])
            assert second_fact["payload"]["evidence"]["expected_delta"] == 1
            assert second_fact["payload"]["evidence"]["observed_delta"] == 3
            assert child.actual_collections[-1][2:] == (1, 4)
            assert session.memory.inspect(supported["knowledge_id"]) == first_fact
            assert child.active_drop is None and not cap.action_probes()
            assert ("ACQUIRE", ITEM) in cap.action_recall_subjects()
            same_scope = attributed_scope(session.perception, cap.motive_scope())
            assert session.memory.action_verification_candidates(
                same_scope, (("ACQUIRE", ITEM),))[0]["record_id"] == second["knowledge_id"]
            assert len(backend.prompts) == 2
            assert backend.prompts[1][1]["retrieved_verification"]["record_id"] == supported["knowledge_id"]

            backend.predict = False
            backend.add_understanding = True
            backend.armed = True
            await session.perception.wait_through(child.add_drop(42, 2, "flower"))
            await until(lambda: len(open_questions(session)) == 3)
            assert len(backend.prompts) == 3
            last = backend.prompts[-1][1]["retrieved_verification"]
            assert (last["record_id"], last["verification_status"], last["observed_delta"]) == (
                second["knowledge_id"], "REFUTED", 3)
            assert last["before_count"] == 1 and last["after_count"] == 4
            assert last["epistemic_status"] == "REMEMBERED"
            assert last["evidence_scope"] == "SINGLE_OBSERVED_ACTION"
            assert open_questions(session)[-1]["understanding_update"] == "APPLIED"
            context = session.execution.cognition.context
            learned = next(entry for entry in context.state.understanding.entries
                           if any(ref.get("knowledge_id") == second["knowledge_id"] for ref in entry["refs"]))
            learned_id = learned["id"]
            assert learned["epistemic_status"] == "REMEMBERED" and learned["lenses"] == ["WORLD"]
            assert learned_id in {entry["id"] for entry in context._dream_subjects(sleeping=True)}
            assert learned_id not in {entry["id"] for entry in context._dream_subjects(sleeping=False)}
            assert not experiment_goals(session)
            assert child.quantity == 4 and len(child.actual_collections) == 2 and not child.sent
            assert journal.ready()
        finally:
            backend.release_l1.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert learned_id is not None
        stored = next(entry for entry in restore(tmp_path / "self").understanding.entries if entry["id"] == learned_id)
        assert stored == learned
    asyncio.run(case())


@pytest.mark.parametrize("mode", ["wrong-proof", "unknown-after", "unknown-before", "stale", "defer"])
def test_no_unwitnessed_effect_is_promoted_to_action_knowledge(tmp_path, monkeypatch, mode):
    async def case():
        child, body, backend, journal = setup(
            tmp_path / "self", monkeypatch,
            body_mode=mode,
            model_mode=mode if mode in {"stale", "defer"} else "normal",
        )
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            if mode == "unknown-before":
                child.hand = False
            backend.armed = True
            await session.perception.wait_through(child.add_drop(50, 3, "" if mode == "defer" else "water"))
            await asyncio.wait_for(backend.dispatched.wait(), 2)
            if mode == "stale":
                child.quantity += 1
                child.emit("inventory")
                await session.perception.wait_through(child.seq)
                backend.release_l2.set()
            await until(lambda: bool(open_questions(session)))
            first = open_questions(session)[0]
            if mode == "unknown-before":
                assert "action_options" not in backend.prompts[0][1]
            elif mode == "stale":
                assert "action_options" in backend.prompts[0][1]
                assert first.get("experiment_status") != "OFFERED" and not child.probes
            elif mode == "defer":
                await until(lambda: backend.deferred and session.execution.defers >= 1)
                await until(lambda: not session.execution.pending.is_set()
                            and not session.execution.recognition.locked() and not session.execution.runs)
                assert experiment_goals(session) and not child.probes
                before = len(backend.selects)
                for _ in range(5):
                    child.emit("move")
                    await session.perception.wait_through(child.seq)
                await asyncio.sleep(.04)
                assert len(backend.selects) == before and experiment_goals(session), [
                    [(row.get("goal_id"), row.get("skill"), row.get("action_test"))
                     for row in selection["options"].values() if isinstance(row,dict)]
                    for selection in backend.selects
                ]
            else:
                await until(lambda: bool(pickups(session)))
                end = pickups(session)[0]
                assert end["reason"] != "OBSERVED_PICKUP"
            record = session.memory.inspect(first["question_id"])["payload"]
            if record["result"]["hypotheses"]:
                hypothesis = record["result"]["hypotheses"][0]
                if mode in {"wrong-proof", "unknown-after"}:
                    assert hypothesis["status"] == "UNDETERMINED"
                else:
                    assert hypothesis["status"] == "UNTESTED"
                assert "observed_delta" not in hypothesis.get("evidence", {})
            assert session.memory.inspect(first["question_id"] + ":action-prediction:0") is None
            assert journal.ready() and not child.sent
        finally:
            backend.release_l2.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_historical_question_cannot_propose_live_action_experiment(tmp_path, monkeypatch):
    async def case():
        child, body, backend, journal = setup(
            tmp_path / "self", monkeypatch, model_mode="stale",
        )
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            backend.armed = True
            await session.perception.wait_through(child.add_drop(50, 3, "water"))
            await asyncio.wait_for(backend.dispatched.wait(), 2)
            assert backend.prompts[0][1].get("action_options")
            # The sampled item leaves the bounded observation. The unrelated
            # feature keeps the same independently observed world scope.
            child.active_drop = None
            child.emit("move")
            await session.perception.wait_through(child.seq)
            assert not session.execution.capability.action_probes()
            backend.release_l2.set()
            await until(lambda: bool(open_questions(session)))
            first = open_questions(session)[0]
            assert first["reason"] == "QUESTION_HISTORICAL"
            assert first.get("experiment_status") != "OFFERED"
            note = session.memory.inspect(first["question_id"])["payload"]
            assert note["observation"]["historical_context"] == "OBSERVATION_UNSAMPLED"
            assert "action_prediction" not in note["observation"]
            assert note["epistemic_status"] == "HYPOTHETICAL"
            assert note["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert not experiment_goals(session) and not child.probes
            assert journal.ready() and not child.sent
        finally:
            backend.release_l2.set()
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())
