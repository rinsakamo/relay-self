"""A generic observed object follows the actual bound Runtime QUESTION/VERIFY chain."""
import asyncio
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerObservation
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.observations import ObservedBlock, ObservedObjects, valid_observed_objects
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_adjacent import CONFIGURED, script
from test_v02_b4_chat import running
from test_v02_c2_question import QuestionBackend
from test_v02_c_imagine import ANSWER, Scene
from test_v02_question_inspection import InspectBackend
from test_v02_typed_block_verification import VerificationBody


class GenericView(VerificationBody):
    def __init__(self, journal, block, mode):
        self.block = block
        self.change_mode = mode
        self.post = False
        super().__init__(journal, missing=mode == "missing")

    async def send_clear_controls(self, key, *, witness):
        await super().send_clear_controls(key, witness=witness)
        self.post = True

    async def receive(self):
        row = await super().receive()
        if not isinstance(row, MineflayerObservation) or row.snapshot.observed_objects is None:
            return row
        objects = row.snapshot.observed_objects
        actual = "cobblestone" if self.change_mode == "changed" and ":after:" in (row.request_id or "") else self.block
        blocks = tuple(replace(b, block=actual) if b.block == "oak_log" else b for b in objects.blocks)
        return replace(row, snapshot=replace(row.snapshot, environment_features=(),
                       observed_objects=replace(objects, blocks=blocks)))


@pytest.mark.parametrize("block,mode,status", [
    ("stone", "same", "SUPPORTED"), ("oak_leaves", "changed", "REFUTED"),
    ("water", "missing", "UNDETERMINED"), ("furnace", "same", "SUPPORTED"),
])
def test_actual_runtime_generic_question_inspection(tmp_path, monkeypatch, block, mode, status):
    root = tmp_path / "self"
    journal = EffectJournal.create(root / "world.sqlite3", create(root, "慎重に見る。", []))
    child = GenericView(journal, block, mode)
    body = LiveBody(CONFIGURED, journal=journal, operations=frozenset({"MOVE"}))
    script(monkeypatch, child)
    backend = InspectBackend("move")
    backend.result["result"]["hypotheses"][0]["check"]["expected_block"] = block

    async def case():
        stop, worker, s = await started(root, backend, body)
        try:
            await until(lambda: any(r["skill_id"] == "MOVE" for r in events(s, "RUN_ENDED")))
            result = next(r for r in events(s, "RUN_ENDED") if r["skill_id"] == "MOVE")
            evidence = result["hypothesis_verification"]
            assert evidence["status"] == status
            record = s.memory.inspect(evidence["question_id"])["payload"]
            assert record["observation"]["observed_block"]["block"]["block"] == block
            assert record["result"]["hypotheses"][0]["status"] == status
            assert child.sent == ["start", "stop"] and journal.ready()
        finally:
            stop.set()
            await asyncio.wait_for(worker, 4)
    asyncio.run(case())


@pytest.mark.parametrize("name", ["furnace", "oak_leaves", "water"])
def test_generic_idle_imagination_only_retains_hypothesis(tmp_path, name):
    root = tmp_path / "self"
    create(root, "想像する。", [])
    async def case():
        world, backend = Scene(), QuestionBackend(result=ANSWER)
        stop, worker, s = await running(root, backend, world)
        try:
            # QUESTION disabled on this specific fixture keeps IMAGINE independent.
            s.execution.capability.question_enabled = False
            world.landmarks = (ObservedBlock(0, 64, -3, name),)
            await s.perception.wait_through(world.publish())
            await until(lambda: any(r["skill_id"] == "IMAGINE" for r in events(s, "RUN_ENDED")))
            result = next(r for r in events(s, "RUN_ENDED") if r["skill_id"] == "IMAGINE")
            record = s.memory.inspect(result["question_id"])["payload"]
            assert record["observation"]["idle_landmark"]["block"]["block"] == name
            assert record["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())


def test_general_observation_has_no_air_or_unknown_placeholder():
    def objects(*blocks):
        return ObservedObjects("world", 1, tuple(ObservedBlock(i, 64, 1, b) for i, b in enumerate(blocks)), ())
    assert valid_observed_objects(objects("stone", "water", "furnace"))
    for block in ("air", "unknown", "cave_air", "entity"):
        assert not valid_observed_objects(objects(block))
    assert not valid_observed_objects(objects("stone", "stone"))


@pytest.mark.parametrize("subject", ["entity", "drop", "unbound"])
def test_idle_subject_is_current_and_identity_bound(tmp_path, subject):
    from relay_v02.observations import ObservedDrop
    from relay_v02.perception import NearbySubject

    class SubjectScene(Scene):
        visible = False

        def publish(self):
            sequence = super().publish()
            if not self.visible:
                return sequence
            frame = self.frames.get_nowait()
            if subject == "drop":
                frame = replace(frame, observed_objects=ObservedObjects(
                    "world", 1, (), (ObservedDrop(6, sequence, "wheat"),)
                ))
            else:
                frame = replace(frame, nearby_subjects=(
                    NearbySubject(8, sequence if subject == "entity" else None,
                                  "pig", (2., 0., 0.), False),
                ), nearby_subjects_complete=True, nearby_subjects_range=16.)
            self.frames.put_nowait(frame)
            return sequence

    root = tmp_path / "self"
    create(root, "観測した対象を想像する。", [])
    async def case():
        world, backend = SubjectScene(), QuestionBackend(result=ANSWER)
        stop, worker, s = await running(root, backend, world)
        try:
            s.execution.capability.question_enabled = False
            # This is explicit accepted neutral classification for the fixture,
            # independent of mere registry presence.
            s.execution.capability.exploration._danger_known = lambda *_: False
            world.visible = True
            await s.perception.wait_through(world.publish())
            if subject == "unbound":
                await asyncio.sleep(0.05)
                assert not backend.requests
                return
            await until(lambda: any(r["skill_id"] == "IMAGINE" for r in events(s, "RUN_ENDED")))
            result = next(r for r in events(s, "RUN_ENDED") if r["skill_id"] == "IMAGINE")
            record = s.memory.inspect(result["question_id"])["payload"]
            observed = record["observation"]["idle_landmark"]
            assert "block" not in observed
            assert observed[subject]["entity_id"] == (8 if subject == "entity" else 6)
            assert record["result"]["hypotheses"][0]["status"] == "UNTESTED"
            assert not world.operations_called
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
    asyncio.run(case())
