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
from relay_v02.route_construction import RouteObstruction, TerrainChoice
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
        self.route = RouteObstruction(self.scope, (0, 64, 0), 1)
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
            State("BodyHealth", 20),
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
                route_obstruction=self.route,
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
                if isinstance(item, dict) and item["goal_id"] == CONSTRUCTION_GOAL:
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
            self.waiting.set()
            if self.mode == "changed":
                await self.release.wait()
            external = os.getenv("ROUTE_ANSWER")
            if external and self.mode == "normal":
                return Path(external).read_text()
            result = {
                "question": "壁を一箇所変えれば新しい通路が見つかるだろうか？",
                "hypotheses": [],
            }
            if refs and self.mode != "decline":
                result["next_goal_ref"] = next(iter(refs))
            return json.dumps({"result": result}, ensure_ascii=False)

        return MockInference(asyncio.create_task(run()))


@pytest.mark.parametrize("mode", ["normal", "defer", "decline", "changed", "danger", "no-target"])
def test_route_question_and_construction(tmp_path, mode):
    async def case():
        root = tmp_path / "self"
        create(root, "慎重に探索する。", [], world="minecraft")
        body, backend = Body(mode), Backend(mode)
        stop, worker, s = await started(root, backend, body)
        try:
            if mode == "danger":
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


def test_linked_native_route_observation_to_real_effect_wal(tmp_path, monkeypatch):
    """Actual LiveBody projection and existing EffectJournal; only child transport is scripted."""
    from dataclasses import replace
    from itertools import count

    from adapters.mineflayer import v02_live, v02_move
    from adapters.mineflayer.process_session import MineflayerProcessSession
    from adapters.mineflayer.python_protocol import MineflayerObservation
    from adapters.mineflayer.v02_effects import EffectJournal
    from adapters.mineflayer.v02_gather import GatherObservation
    from adapters.mineflayer.v02_live import LiveBody
    from relay_v02.decision import Skill
    from test_v02_b2_live_effects import records
    from test_v02_c_move_destination_runtime import CONFIG_WITH_LOOK
    from test_v02_frontier_move_wire import TARGET, RoutedFrontierChild

    cell = (1, 65, 2)
    scope = ("minecraft:overworld", 1)

    class Child(RoutedFrontierChild):
        removed = False
        before = None

        async def receive(self):
            row = await super().receive()
            if not isinstance(row, MineflayerObservation):
                return row
            proof = (
                GatherObservation(self.before, *scope, cell, ())
                if self.removed and ":after:" in (row.request_id or "")
                else None
            )
            block = (
                ObservedBlock(*cell, "dirt")
                if not self.removed
                else ObservedBlock(0, 63, 2, "grass_block")
            )
            return replace(
                row,
                snapshot=replace(
                    row.snapshot,
                    hand_ready=True,
                    observed_objects=ObservedObjects(*scope, (block,), ()),
                    gather=proof,
                ),
            )

        async def send_dig_block(self, key, *, witness, cell: tuple):
            assert witness == self.before and cell == (1, 65, 2)
            assert any(row[2] == "PREPARED_UNRESOLVED" for row in records(self.journal))
            self.sent.append("dig_block")
            self.removed = True
            self.ack(key, "dig_block")

        async def send_observe(self, key, *, settled_step=None, destination=None):
            if "dig_block" in self.sent or self.drive_end is not None and key.endswith(":before"):
                if key.endswith(":before"):
                    self.before = key
                self.emit("probe", key)
                return
            await super().send_observe(key, settled_step=settled_step, destination=destination)

    async def scenario():
        root = tmp_path / "self"
        journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に探索する。", []))
        child = Child(journal, 2.0, 0.0, 0, terminal="BLOCKED", next_walk="NO_LANE")
        child.started.config = replace(CONFIG_WITH_LOOK, gather="dig")

        async def launch(*a, **kw):
            return child

        monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
        monkeypatch.setattr(v02_move, "monotonic_ns", count(1_000_000_000, 220_000_000).__next__)
        monkeypatch.setattr(v02_move, "_RPC_S", 0.15)
        monkeypatch.setattr(v02_live, "_NEXT_PROBE_SECONDS", 0.15)
        body = LiveBody(
            child.started.config, journal=journal, operations=frozenset({"MOVE", "LOOK", "DIG"})
        )
        backend = Backend("native")
        stop, worker, s = await started(root, backend, body)
        try:
            action, ref = s.execution.action, s.execution._ref()
            result = await action.run(Skill("MOVE", "MOVE", "StepOpen", TARGET), ref)
            assert result.reason == "DESTINATION_BLOCKED" and journal.ready()
            frame = s.perception.body_frame
            assert frame.route_obstruction is not None and frame.route_obstruction.cell == (
                0,
                64,
                2,
            )
            assert len(frame.terrain_choices) == 1 and frame.terrain_choices[0].cell == cell
            await until(lambda: "dig_block" in child.sent)
            await until(lambda: any(e["skill_id"] == "DIG" for e in events(s, "RUN_ENDED")))
            ended = next(e for e in events(s, "RUN_ENDED") if e["skill_id"] == "DIG")
            assert ended["reason"] == "OBSERVED_BLOCK_REMOVAL" and journal.ready()
            assert child.sent == ["start", "stop", "dig_block"]
            assert any(
                row[2] == "OBSERVED" and '"block": [1, 65, 2]' in row[-1]
                for row in records(journal)
            )
            assert len(child.readers) == 1
            child.lateral += 1
            child.emit("move")
            await s.perception.wait_through(child.seq)
            assert s.perception.body_frame.route_obstruction is None
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    asyncio.run(scenario())
