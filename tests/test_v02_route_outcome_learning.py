"""Existing QUESTION and independent terminal observation; no product World."""
import asyncio
import json
import os
from itertools import count
from pathlib import Path

import pytest

from adapters.mineflayer import v02_live, v02_move
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.action_learning import (
    ActionExperiment,
    ActionPrediction,
    ActionProbe,
    OutcomeWitness,
)
from relay_v02.decision import EXPERIMENT_GOAL, ROUTE_REVIEW_GOAL, Skill
from relay_v02.llama_think import question_payload
from relay_v02.memory import memory
from relay_v02.plugins import MockInference, Ref
from relay_v02.storage import create
from relay_v02.think import Hypothesis, QuestionInput, QuestionResult, parse_question
from test_v02_a2 import until
from test_v02_action_learning_memory import EXPERIENCE_SCOPE, SCOPE
from test_v02_adjacent_wall_route_plan import PlanBackend, WallChild
from test_v02_b1_stop import events, started
from test_v02_frontier_move_wire import TARGET


def assert_linked_dream(root, skill, knowledge_id):
    """Reopen the real persisted experiment, compile ordinary DREAM, then corrupt the link."""
    from relay_v02.llama_think import dream_payload
    from relay_v02.storage import restore
    from test_v02_dream_experience_context import create_context

    saved = restore(root)
    ctx, cap, candidate, ref = create_context()
    cap.perception.self_id = saved.self_id
    ref = Ref(saved.self_id, ref.session_id, ref.run_id, ref.request_id)
    with memory(root, saved.self_id) as db:
        cap.memory = db
        actual = next(e for e in db.dream_candidates(ref.session_id, saved.generation) if e.skill == skill)
        original = db.inspect(knowledge_id)["payload"]
        evidence = original["evidence"]
        facts = actual.view()["facts"]["local_action_verification"]
        assert tuple(evidence["action_cell"]) == facts["cell"]
        assert facts["expected_outcome"] == evidence["expected_outcome"]
        assert facts["observed_outcome"] == evidence["observed_outcome"]
        assert facts["basis"] == "SINGLE_OBSERVED_ACTION_CURRENT_UNVERIFIED"
        source = ctx.compile_dream(candidate, ref, 4096)
        payload = dream_payload(source, model="fixture", max_tokens=256)
        found = [r["facts"]["local_action_verification"] for r in
                 json.loads(payload["messages"][1]["content"])["experiences"].values()
                 if r["skill"] == skill]
        assert len(found) == 1 and found[0]["observed_outcome"] == evidence["observed_outcome"]
        for key, bad in (("native_epoch", 999), ("run_id", "not-this-run"), ("observed_sequence", 999),
                         ("action_cell", [0, 0, 0]), ("expected_outcome", "UNKNOWN")):
            altered = dict(original, evidence=dict(evidence, **{key: bad}))
            db._db.execute("UPDATE records SET payload=? WHERE id=?", (json.dumps(altered), knowledge_id))
            changed = next(e for e in db.dream_candidates(ref.session_id, saved.generation) if e.skill == skill)
            assert "local_action_verification" not in dict(changed.facts)
        db._db.execute("UPDATE records SET payload=? WHERE id=?", (json.dumps(original), knowledge_id))


class OutcomeBackend(PlanBackend):
    async def select(self, prompt, identifiers):
        data = json.loads(prompt)
        self.selects.append(data)
        for key, item in data["options"].items():
            if not isinstance(item, dict):
                continue
            if item["goal_id"] == ROUTE_REVIEW_GOAL and not self.questions:
                return key
            if (self.mode == "recall" and len(self.questions) == 1 and self.recall_ready
                    and item["skill"]["skill_id"] == "QUESTION"):
                # Let the real correlated DIG terminal register its witness.
                # Do not DEFER the only fresh requalified choice because the
                # test task has not yet been scheduled after Perception.
                await until(lambda: any(e["skill_id"] == "DIG" and e.get("hypothesis_verification", {}).get("knowledge_id")
                                        for e in events(self.session, "RUN_ENDED")))
                return key
            if item["goal_id"] == EXPERIMENT_GOAL or "action_test" in item:
                self.capture("outcome-l1.json", dict(prompt=data, identifiers=list(identifiers)))
                external = os.getenv("OUTCOME_L1_ANSWER")
                if external:
                    return Path(external).read_text().strip()
                return key
        return next(key for key, item in data["options"].items() if item == "DEFER")

    def begin_question(self, source, *, max_tokens=None, admit=None):
        async def run():
            if admit and not admit():
                return ""
            payload = question_payload(source, model="fixture", max_tokens=max_tokens)
            data = json.loads(payload["messages"][1]["content"])
            self.questions.append(data)
            self.capture("outcome-l2.json" if len(self.questions) == 1 else "outcome-recall-l2.json", payload)
            self.waiting.set()
            if self.mode == "recall" and len(self.questions) > 1:
                fact = data["retrieved_verification"]
                cell = fact["action_cell"]
                return json.dumps({"result": {"intent": {"kind": "REFLECT"},
                                               "question": "以前の地形編集を再確認", "hypotheses": []},
                    "understanding_delta": {"knowledge_id": fact["record_id"], "changes": [
                        {"op": "ADD", "text": f"以前の観測では{cell}の掘削が成功した。通行可否は未検証。",
                         "epistemic_status": "REMEMBERED", "lenses": ["WORLD"]}]}})

            if self.mode == "stale":
                await self.release.wait()
            alias = next((k for k, v in data.get("action_options", {}).items()
                          if v["operation"] == "DIG"), None)
            if alias is None:
                return json.dumps({"result": {"intent": {"kind": "REFLECT"}, "question": "観測を待つ", "hypotheses": []}})
            external = os.getenv("OUTCOME_L2_ANSWER")
            if external:
                return Path(external).read_text()
            expected = "FAILED" if self.mode == "refute" else "SUCCESS"
            return json.dumps({"result": {"intent": {"kind": "TEST", "hypothesis_index": 0,
                "check": {"kind": "ACT_OBSERVE", "action_ref": alias, "expected_outcome": expected}},
                "question": "このブロックを除去できる？", "hypotheses": [{
                    "claim": "除去を試せる", "prediction": "一つの実行結果で確かめる"}]}})
        return MockInference(asyncio.create_task(run()))


@pytest.mark.parametrize("mode", ["normal", "refute", "stale", "no-walls", "recall", "tight"])
def test_route_question_actual_l1_dig_terminal(tmp_path, monkeypatch, mode):
    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に移動する。", []))
        child = WallChild(journal, mode)
        if mode == "recall":
            from dataclasses import replace

            from adapters.mineflayer.python_protocol import MineflayerObservation
            from relay_v02.observations import EnvironmentCell, EnvironmentFeature
            receive = child.receive
            child.recall_ready = False
            async def observed_air():
                row = await receive()
                if isinstance(row, MineflayerObservation) and child.applied:
                    child.recall_ready = backend.recall_ready = True
                    row = replace(row, snapshot=replace(row.snapshot,
                        environment_cells=(EnvironmentCell("minecraft:overworld", 1, *child.applied[0], "air"),),
                        environment_features=(EnvironmentFeature("height_change", "front", 2),)))
                return row
            child.receive = observed_air
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        monkeypatch.setattr(v02_move, "_RPC_S", .15)
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", .15)
        body = LiveBody(child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK", "DIG"}))
        backend = OutcomeBackend(mode)
        backend.recall_ready = False
        stop, worker, session = await started(root, backend, body)
        backend.session = session
        if mode == "tight":
            session.execution.cognition.max_chars = 2048
        try:
            result = await session.execution.action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET),
                                                        session.execution._ref())
            assert result.reason == "DESTINATION_BLOCKED" and journal.ready()
            await until(lambda: backend.waiting.is_set())
            if mode == "stale":
                child.world_epoch = 2
                child.emit("move")
                await session.perception.wait_through(child.seq)
                backend.release.set()
            await until(lambda: any(e["skill_id"] == "QUESTION" for e in events(session, "RUN_ENDED")))
            question = next(e for e in events(session, "RUN_ENDED") if e["skill_id"] == "QUESTION")
            if mode in {"stale", "no-walls"}:
                assert question.get("experiment_status") != "OFFERED"
                assert not child.applied and journal.ready()
                return
            assert question["experiment_status"] == "OFFERED", question
            if mode == "tight":
                assert backend.questions[0]["action_options"]
                assert len(json.dumps(backend.questions[0], ensure_ascii=False, separators=(",", ":"))) <= 2048
                assert all(v["operation"] == "DIG" for v in backend.questions[0]["action_options"].values())
            await until(lambda: any(e["skill_id"] == "DIG" for e in events(session, "RUN_ENDED")))
            dig = next(e for e in events(session, "RUN_ENDED") if e["skill_id"] == "DIG")
            assert dig["reason"] == "OBSERVED_BLOCK_REMOVAL"
            assert len(child.applied) == 1 and journal.ready()
            fact = dig["hypothesis_verification"]
            assert fact["status"] == ("REFUTED" if mode == "refute" else "SUPPORTED")
            saved = session.execution.capability.memory.inspect(fact["knowledge_id"])["payload"]
            assert saved["evidence"]["operation"] == "DIG"
            assert saved["evidence"]["observed_outcome"] == "SUCCESS"
            assert tuple(saved["evidence"]["action_cell"]) == child.applied[0]
            # Two-high wall still lacks a path. DIG success is not MOVE success.
            assert session.perception.body_frame.walk is None
            assert not any(e["skill_id"] == "MOVE" and e["outcome"] == "SUCCESS"
                           for e in events(session, "RUN_ENDED"))
            backend.capture("outcome-result.json", dict(question=question, dig=dig, knowledge=saved))
            if mode == "recall":
                await until(lambda: len([e for e in events(session, "RUN_ENDED")
                                        if e["skill_id"] == "QUESTION"]) == 2)
                second = [e for e in events(session, "RUN_ENDED") if e["skill_id"] == "QUESTION"][1]
                assert second["understanding_update"] == "APPLIED"
                assert backend.questions[1]["retrieved_verification"]["record_id"] == fact["knowledge_id"]
                assert any("通行可否は未検証" in e["text"] for e in session.individual.understanding.entries)
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert_linked_dream(root, "DIG", fact["knowledge_id"])
    asyncio.run(run())


@pytest.mark.parametrize("actual, status", [(0, "REFUTED"), (1, "SUPPORTED"), (None, "UNDETERMINED")])
def test_terminal_knowledge_exact_scope_cell_and_freshness(tmp_path, actual, status):
    probe = ActionProbe("MOVE", "frontier:2:16", "route", 0, SCOPE, "ACTION_OBSERVED_OUTCOME",
                        (1, 64, 2), "basis", (1, 0))
    source = QuestionInput(Ref(*SCOPE[:2], "question-run", "question-ref"), "goal", 1, 4,
                           "{}", action_refs=(("act:1", probe),))
    raw = json.dumps({"result": {"question": "進める？", "hypotheses": [{"claim": "進む", "prediction": "到着",
        "check": {"kind": "ACT_OBSERVE", "action_ref": "act:1", "expected_outcome": "SUCCESS"}}]}})
    reply = parse_question(source, raw)
    assert reply.action_prediction == ActionPrediction(0, probe, 1)
    assert parse_question(source, raw.replace('"expected_outcome": "SUCCESS"', '"expected_delta": 1')) is None
    with memory(tmp_path, "self", seed={}) as db:
        record = db.register_question(reply)
        plan = ActionExperiment(record, 4, reply.action_prediction)
        ref = Ref(*SCOPE[:2], "action-run", "action-ref")
        reason = "DESTINATION_ARRIVED" if actual == 1 else "DESTINATION_BLOCKED"
        witness = None if actual is None else OutcomeWitness(SCOPE, 5, 7, actual)
        verified = db.verify_action_experiment(plan, ref, witness, reason=reason)
        assert verified["status"] == status
        assert db.action_verification_candidates(EXPERIENCE_SCOPE, (("MOVE", "route"),)) == ()
        found = db.action_verification_candidates(EXPERIENCE_SCOPE, (), cells=(probe.cell,))
        assert bool(found) == (actual is not None)
        assert not db.action_verification_candidates(EXPERIENCE_SCOPE, (), cells=((2, 64, 2),))
        if found:
            assert found[0]["operation"] == "MOVE" and found[0]["observed_outcome"] == (
                "SUCCESS" if actual else "FAILED")
            assert db.action_verification_knowledge(verified["knowledge_id"], EXPERIENCE_SCOPE, (),
                                                    cells=(probe.cell,)) is not None
        else:
            assert verified["knowledge_id"] is None
        assert db.verify_action_experiment(plan, ref, witness, reason=reason) is None


@pytest.mark.parametrize("terminal, anticipated, verified", [
    ("ARRIVED", "SUCCESS", "SUPPORTED"), ("BLOCKED", "SUCCESS", "REFUTED"),
])
def test_current_move_prediction_is_separate_selected_run(tmp_path, monkeypatch, terminal, anticipated, verified):
    """Actual Body/WAL and L1; initialize a typed thought from the offered current reference."""
    from relay_v02.decision import AREA_GOAL
    from test_v02_adjacent_wall_route_plan import CONFIG_WITH_LOOK
    from test_v02_frontier_move_wire import RoutedFrontierChild

    async def run():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に移動する。", []))
        from dataclasses import replace

        from adapters.mineflayer.python_protocol import MineflayerObservation
        from relay_v02.observations import ObservedBlock, ObservedObjects
        class ScopedChild(RoutedFrontierChild):
            async def receive(self):
                row = await super().receive()
                if isinstance(row, MineflayerObservation):
                    row = replace(row, snapshot=replace(row.snapshot, hand_ready=True,
                        observed_objects=ObservedObjects("minecraft:overworld", 1,
                            (ObservedBlock(0, 63, 0, "grass_block"),), ())))
                return row

            async def send_observe(self, key, *, settled_step=None, destination=None):
                if ":watch:" in key:
                    self.watch.append(key)
                    self.tick += 20
                    forward, lateral, height = self.displacement
                    self.z += forward
                    self.lateral += lateral
                    self.height += height
                    self.drive_end = self.status
                    self.terminal_status = dict(target=self.target, status=self.status)
                    self.emit("probe", key)
                    return
                return await super().send_observe(key, settled_step=settled_step, destination=destination)
        child = ScopedChild(journal, 15.5 if terminal == "ARRIVED" else 2.0, 0., 0,
                                     terminal=terminal, next_walk="NO_LANE" if terminal == "BLOCKED" else None)
        async def launch(*args, **kwargs):
            return child
        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        monkeypatch.setattr(v02_move, "_RPC_S", .15)
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", .15)
        body = LiveBody(CONFIG_WITH_LOOK, journal=journal, operations=frozenset({"MOVE", "LOOK"}))
        backend = OutcomeBackend("normal")
        stop, worker, session = await started(root, backend, body, explore_regions=True)
        try:
            cap = session.execution.capability
            await until(lambda: any(p.operation == "MOVE" for p in cap.action_probes()))
            probe = next(p for p in cap.action_probes() if p.operation == "MOVE")
            original = cap.current_outcome_probe(probe)
            assert original.skill.target == probe.target
            # A new positive grant of the same observed route rebinds;
            # stale GRANT is not itself an action authority.
            child.site = child.offer(child.seq + 1)
            child.emit("move")
            await session.perception.wait_through(child.seq)
            current = cap.current_outcome_probe(probe)
            assert current is not None and current.skill.target != probe.target
            child.target = current.skill.target
            from dataclasses import replace
            assert cap.current_outcome_probe(replace(probe, cell=(999, 64, 999))) is None
            seq = cap.perception.body_sequence
            source = QuestionInput(session.execution._ref(), AREA_GOAL, seq, seq, "{}",
                                   action_refs=(("act:1", probe),))
            prediction = ActionPrediction(0, probe, 1 if anticipated == "SUCCESS" else 0)
            reply = QuestionResult(source, "この方向を検証する", (Hypothesis("通れる", "到達"),),
                                   action_prediction=prediction)
            cap.memory.register_question(reply)
            assert cap.offer_action_experiment(reply)
            session.execution.pending.set()
            await until(lambda: any(e["skill_id"] == "MOVE" for e in events(session, "RUN_ENDED")))
            result = next(e for e in events(session, "RUN_ENDED") if e["skill_id"] == "MOVE")
            assert result["target"] == current.skill.target
            evidence = result["hypothesis_verification"]
            assert evidence["status"] == verified
            fact = cap.memory.inspect(evidence["knowledge_id"])["payload"]["evidence"]
            assert fact["operation"] == "MOVE" and fact["observed_outcome"] == (
                "SUCCESS" if terminal == "ARRIVED" else "FAILED")
            assert journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert_linked_dream(root, "MOVE", evidence["knowledge_id"])
    asyncio.run(run())
