"""Actual Runtime raw experience -> ordinary sleeping DREAM -> restored SELECT.

Game physics in the route fixture are synthetic. SLEEP uses the existing
Native-wire / LiveBody scripted server, not an injected rest or dream state.
"""
import asyncio
import json
import os
import shutil
from pathlib import Path

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.memory import memory
from relay_v02.plugins import FrontierMoveReceipt, MockBackend
from relay_v02.storage import create, restore
from relay_v02.walk import frontier_target
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_c2_question import MODEL
from test_v02_c_sleep import SETTINGS
from test_v02_frontier_direction_runtime import DIRECTIONS, IndependentDirections
from test_v02_historical_home import ScopedSleep
from test_v02_sleep_dream import SleepBackend, ended, finish, wake


def dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


class Route(IndependentDirections):
    def __init__(self, controls, blocked):
        super().__init__()
        self.controls = controls
        self.blocked = blocked
        self.walk = self._walk()
        self.moves = []

    async def operate(self, operation, target, ref):
        offered = {frontier_target(self.source, c): c for c in self.controls}
        assert operation == "MOVE" and target in offered
        control = offered[target]
        fail = control == self.blocked
        distance = 3.5 if fail else 16.
        dx, dz = DIRECTIONS[control]
        self.x += dx * distance
        self.z += dz * distance
        self.moves.append(dict(direction=control, distance=distance, outcome="FAILED" if fail else "SUCCESS"))
        self.source = self.walk = None
        after = self.publish(probe=f"{ref.request_id}:part:0:next",
                             arrival=None if fail else (target, (self.x, 64., self.z)))
        return FrontierMoveReceipt(
            ref, after, "DESTINATION_BLOCKED" if fail else "DESTINATION_ARRIVED",
            target, self.native_session, outcome="FAILED" if fail else "SUCCESS",
            segments=1, forward=distance, horizontal_distance=distance,
        )


class DirectionBackend(MockBackend):
    def __init__(self, first):
        self.first = first
        self.prompts = []
        self.selected = []

    async def select(self, prompt, identifiers):
        d = json.loads(prompt)
        self.prompts.append(d)
        defer = next(k for k in identifiers if d["options"][k] == "DEFER")
        if len(self.prompts) == 1:
            if self.first == "forward":
                choice = next(k for k in identifiers if d["options"][k] != "DEFER" and
                              d["options"][k].get("exploration_move", {}).get("direction") == "forward")
            else:
                choice = self.first if self.first in identifiers else defer
        else:
            choice = defer
        self.selected.append(choice)
        return choice


class RawDream(SleepBackend):
    def __init__(self, path, mode, answer=None):
        super().__init__(choose_dream=mode != "defer", result="unchanged")
        self.path, self.mode, self.answer = path, mode, answer

    def _http(self, path, payload=None):
        if path == "/v1/chat/completions" and "grammar" not in payload:
            source = json.loads(payload["messages"][1]["content"])
            if source["profile"] == "DREAM":
                self.requests.append(payload)
                dump(self.path, payload)
                refs = list(source["experiences"])
                ids = [e["id"] for e in source["subjects"]]
                if self.mode == "invalid":
                    answer = {"result": {"evaluated_ids": ids, "evaluated_experience_refs": ["exp:99"], "changes": []}}
                elif self.answer:
                    answer = self.answer
                elif self.mode == "noop":
                    answer = {"result": {"evaluated_ids": ids, "evaluated_experience_refs": refs, "changes": []}}
                else:
                    answer = {"result": {"evaluated_ids": ids, "evaluated_experience_refs": refs, "changes": [
                        {"op": "ADD", "text": "以前の前進探索は途中で止まった。別の経路の成否や現在の地形は未確認。",
                         "epistemic_status": "REMEMBERED", "lenses": ["WORLD"]},
                    ], "recall_cues": [{"ref": refs[0], "cues": ["前進探索が途中で止まった"]}]}}
                return {"model": MODEL, "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 70}}
        return super()._http(path, payload)


async def run_route(root, first, *, controls=("forward", "left"), blocked="forward"):
    body, backend = Route(controls, blocked), DirectionBackend(first)
    stop, worker, session = await started(root, backend, body, explore_regions=True)
    try:
        await until(lambda: bool(events(session, "RUN_ENDED")) or session.execution.defers > 0)
        return dict(prompts=backend.prompts, selected=backend.selected, moves=body.moves,
                    ends=events(session, "RUN_ENDED"))
    finally:
        stop.set()
        await asyncio.wait_for(worker, 3)


async def run_sleep(root, monkeypatch, path, mode, answer=None):
    state = restore(root)
    journal_path = root / "world.sqlite3"
    journal = EffectJournal(journal_path, state.self_id) if journal_path.exists() else EffectJournal.create(journal_path, state.self_id)
    holder = {}

    async def launch(*args, **kwargs):
        child = holder["child"] = ScopedSleep(journal, "limit")
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_sleep, "_ENTER_TIMEOUT", .18)
    monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", .022)
    body = LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"}))
    backend = RawDream(path, mode, answer)
    stop, worker, session = await started(root, backend, body)
    try:
        if mode == "defer":
            await until(lambda: session.execution.defers > 0)
        else:
            await until(lambda: bool(ended(session, "DREAM")))
        backend.choose_sleep = False
        await wake(holder["child"], session)
        dream = ended(session, "DREAM")
        assert len(ended(session, "SLEEP")) == 1
        assert journal.ready()
    finally:
        await finish(stop, worker, backend)
    return dict(ends=dream, requests=backend.requests, entries=restore(root).understanding.entries)


def test_raw_experience_dream_to_restored_normal_select(tmp_path, monkeypatch):
    async def case():
        external = os.getenv("DREAM_EXPERIENCE_CAPTURE")
        out = Path(external) if external else tmp_path
        base = out / "trained"
        if not base.exists():
            create(base, "まだ確かめていない場所を慎重に探索し、安全な経路から進みたい。", [])
            trained = await run_route(base, "forward", controls=("forward",))
            assert trained["ends"][0]["reason"] == "DESTINATION_BLOCKED"
            dump(out / "training.json", trained)
        state = restore(base)
        assert not state.understanding.entries
        with memory(base, state.self_id) as db:
            candidates = db.dream_candidates("test-inspection", state.generation)
            candidate = next(e for e in candidates if e.reason == "DESTINATION_BLOCKED")
            old_record = db.inspect(candidate.record_id)
        answer_path = out / "response.json"
        answer = json.loads(answer_path.read_text()) if answer_path.exists() else None
        mode = "replay" if answer else "capture"
        choice_path = out / "l1-choices.json"
        choices = json.loads(choice_path.read_text()) if choice_path.exists() else {}
        result_mode = "post-choice" if choices else mode
        data = {}
        for label, behavior in (("dream", "normal"), ("control", "defer"), ("noop", "noop"), ("invalid", "invalid")):
            root = tmp_path / label
            shutil.copytree(base, root)
            result = await run_sleep(root, monkeypatch, out / f"{result_mode}-{label}-issued.json",
                                     behavior, answer if label == "dream" else None)
            saved = restore(root)
            with memory(root, saved.self_id) as db:
                assert db.inspect(candidate.record_id) == old_record
                remaining = db.dream_candidates("post-restore-" + label, saved.generation)
                cues = db._db.execute("SELECT evidence,cue FROM memory_recall_cues").fetchall()
                if label == "dream" and answer is None:
                    assert cues == [(candidate.record_id, "前進探索が途中で止まった")]
                elif label != "dream":
                    assert cues == []
            result["remaining"] = [e.view() for e in remaining]
            record_ids = {e.record_id for e in remaining}
            if label in ("dream", "noop"):
                assert candidate.record_id not in record_ids
                assert len(result["requests"]) == 1
                payload = json.loads(result["requests"][0]["messages"][1]["content"])
                assert payload["subjects"] == []
                assert list(payload["experiences"]) == ["exp:1"]
                assert payload["experiences"]["exp:1"]["record_id"] == candidate.record_id
                assert payload["experiences"]["exp:1"]["target"] == {"kind":"frontier","direction":"forward"}
                assert result["ends"][0]["dream_reviewed_experience_ids"] == [candidate.record_id]
                if label == "dream":
                    assert saved.understanding.entries
                    assert saved.understanding.entries[0]["refs"][0]["experience_ids"] == [candidate.record_id]
                else:
                    assert not saved.understanding.entries and result["ends"][0]["reason"] == "DREAM_UNCHANGED"
            else:
                assert candidate.record_id in record_ids and not saved.understanding.entries
                if label == "control":
                    assert not result["requests"]
                else:
                    assert result["ends"][0]["reason"] in {"NO_DREAM_RESULT", "DREAM_REJECTED"}
            if label == "dream":
                # New ordinary sleep session after save/restart; use a new
                # fixture journal because scripted Native expects one sleep row.
                again = tmp_path / "second-sleep"
                shutil.copytree(root, again, ignore=shutil.ignore_patterns("world.sqlite3*"))
                next_sleep = await run_sleep(again, monkeypatch, out / f"{result_mode}-second-sleep-issued.json","noop")
                next_payload = json.loads(next_sleep["requests"][0]["messages"][1]["content"])
                assert candidate.record_id not in {item["record_id"] for item in next_payload["experiences"].values()}
                assert any(item["skill"]=="SLEEP" for item in next_payload["experiences"].values())
                result["next_sleep"]=next_sleep
            if label in ("dream", "control"):
                for condition, blocked in (("same", "forward"), ("changed", "left")):
                    reroot = tmp_path / (label + "-" + condition)
                    shutil.copytree(root, reroot)
                    result[condition] = await run_route(reroot, choices.get(label, "defer"), blocked=blocked)
                    actual = result[condition]["prompts"][0]
                    if label in choices:
                        prior = json.loads((out / f"{mode}-{label}-{condition}-l1.json").read_text())
                        for key in ("current","options","understanding","soul","goals"):
                            assert actual.get(key) == prior.get(key)
                        assert result[condition]["selected"][0] == choices[label]
                    dump(out / f"{result_mode}-{label}-{condition}-l1.json", actual)
            data[label] = result
        dump(out / f"{result_mode}-result.json", data)
    asyncio.run(case())


def test_linked_passive_pickup_has_actual_item_delta_in_dream_review(tmp_path, monkeypatch):
    from test_v02_action_learning_runtime import pickups, setup

    async def case():
        root = tmp_path / "pickup"
        child, body, backend, journal = setup(root, monkeypatch)
        stop, worker, session = await started(root, backend, body)
        try:
            backend.armed = True
            await session.perception.wait_through(child.add_drop(40, 3, "water"))
            await until(lambda: len(pickups(session)) == 1)
            row = pickups(session)[0]
            assert row["reason"] == "OBSERVED_PICKUP"
            assert row["native_evidence"]["ack"] is None
            assert child.actual_collections[-1][2:] == (0, 3)
            assert row["hypothesis_verification"]["status"] == "REFUTED"
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        assert journal.ready()
        saved = restore(root)
        with memory(root, saved.self_id) as db:
            actual = next(e for e in db.dream_candidates("after-pickup-restore", saved.generation)
                          if e.skill == "PICKUP")
        assert dict(actual.target) == {"item": "wheat"}
        assert dict(actual.facts) == {"inventory_before":0,"inventory_after":3,"observed_delta":3}
    asyncio.run(case())
