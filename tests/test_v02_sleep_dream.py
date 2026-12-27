"""Runtime SLEEP→DREAM through one scripted native reader and mocked llama HTTP."""

import asyncio
import json
from uuid import uuid4

import pytest

from adapters.mineflayer import v02_sleep
from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.python_protocol import parse_mineflayer_line
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.llama_backend import THINK_DEV_TOKENS
from relay_v02.memory import memory
from relay_v02.state import UnderstandingDelta
from relay_v02.storage import create, restore
from test_mineflayer_process_session import observation_line
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import records
from test_v02_c2_dream import NOTES, DreamBackend
from test_v02_c2_question import MODEL
from test_v02_c_sleep import SETTINGS, SleepChild


class SleepBackend(DreamBackend):
    def __init__(self, *, choose_sleep=True, choose_dream=True, **kwargs):
        super().__init__(**kwargs)
        self.choose_sleep, self.choose_dream = choose_sleep, choose_dream

    def _http(self, path, payload=None):
        if path == "/v1/chat/completions" and "grammar" in payload:
            data = json.loads(payload["messages"][1]["content"])
            options = data["options"]
            ids = {value["skill"]["skill_id"]: key for key, value in options.items() if value != "DEFER"}
            self.offered.append(ids)
            self.calls.append(path)
            chosen = (
                (ids.get("DREAM") if self.choose_dream else None)
                or (ids.get("SLEEP") if self.choose_sleep else None)
                or next(key for key, value in options.items() if value == "DEFER")
            )
            return {
                "model": MODEL,
                "choices": [{"finish_reason": "length",
                             "message": {"role": "assistant", "content": chosen}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
            }
        return super()._http(path, payload)


def setup(root, monkeypatch, *, mode="limit", tags=False):
    identity = create(root, "眠っている間は、経験の条件を振り返る。", [] if tags else NOTES)
    if tags:
        state = restore(root)
        state.understanding.apply_think(
            0, frozenset(),
            tuple(UnderstandingDelta("ADD", note, "INFERRED", ("WORLD",)) for note in NOTES),
            dict(**{k: str(uuid4()) for k in ("session_id", "run_id", "request_id")}, speech_event=0),
        )
        with memory(root, identity) as db:
            state.save(db, state.snapshot())
    journal = EffectJournal.create(root / "world.sqlite3", identity)
    holder = {}

    async def launch(*args, **kwargs):
        child = holder["child"] = SleepChild(journal, mode)
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    monkeypatch.setattr(v02_sleep, "_ENTER_TIMEOUT", 0.18)
    monkeypatch.setattr(v02_sleep, "_SAMPLE_DELAY", 0.022)
    return LiveBody(SETTINGS, journal=journal, operations=frozenset({"SLEEP"})), holder, journal


def ended(session, skill):
    return [row for row in events(session, "RUN_ENDED") if row["skill_id"] == skill]


async def wake(child, session):
    child.phase = False
    child.emit("health")
    await session.perception.wait_through(child.seq)
    await until(lambda: bool(ended(session, "SLEEP")))


def dead(child):
    child.health, child.phase = 0, None
    child.seq += 1
    data = json.loads(observation_line())
    data.update(session_id="native", seq=child.seq, kind="death",
                life_view={"bed_reachable": None}, sleep=None)
    data["snapshot"].update(health=0, actor=dict(entity_id=10, spawn_seq=child.spawn_seq))
    child.inbox.put_nowait(parse_mineflayer_line(json.dumps(data), life_view="v1", sleep=True))


async def finish(stop, worker, backend):
    backend.could_prepare.set()
    backend.release.set()
    stop.set()
    await asyncio.wait_for(worker, 3)


def test_sleep_uses_same_confirmed_interval_in_normal_bounded_dream_and_save(tmp_path, monkeypatch):
    root = tmp_path / "self"
    body, holder, journal = setup(root, monkeypatch, tags=True)
    backend = SleepBackend(result="change")

    async def case():
        stop, worker, session = await started(root, backend, body)
        try:
            child = holder["child"]
            await until(lambda: bool(ended(session, "DREAM")))
            (dream,) = ended(session, "DREAM")
            # Independent cognitive Root; no synthetic REST and no physical DREAM action.
            assert dream["reason"] == "DREAM_REVIEWED" and "parent_run_id" not in dream
            assert session.perception.get("Sleeping").state.value == 1
            assert "SLEEP" in backend.offered[0] and "DREAM" not in backend.offered[0]
            assert backend.offered[1].keys() == {"DREAM"}
            active = next(row for row in session.execution.active() if row["skill_id"] == "SLEEP")
            assert active["short_dream_target"] == dream["target"]
            (request,) = backend.requests
            data = json.loads(request["messages"][1]["content"])
            assert data["current"]["sleeping"] == 1 and "resting" not in data["current"]
            assert "SleepSafe" not in data["current"] and "understanding" not in data
            assert len(data["subjects"]) == 2 and all(not e["goal_tags"] for e in data["subjects"])
            assert request["max_tokens"] == THINK_DEV_TOKENS
            assert request["chat_template_kwargs"] == {"enable_thinking": False}
            assert set(dream["dream_evaluated_ids"]) == {e["id"] for e in data["subjects"]}

            # More correct samples still do not create another admission in this interval.
            watch = len(child.probes)
            await until(lambda: len(child.probes) >= watch + 3)
            assert len(backend.requests) == 1
            backend.choose_sleep = False
            await wake(child, session)
            (sleep,) = ended(session, "SLEEP")
            assert sleep["reason"] == "OBSERVED_SLEEP"
            assert dream["target"] == f"sleep:{sleep['native_evidence']['sleeping']}"
            assert child.sent == ["sleep"] and len(child.readers) == 1
            assert records(journal)[0][2] == "OBSERVED"
            return dream
        finally:
            await finish(stop, worker, backend)

    completed = asyncio.run(case())
    saved = restore(root)
    assert saved.understanding.revision == 2
    assert any(e["source"] == "DREAM" and e["refs"][0]["request_id"] == completed["request_id"]
               for e in saved.understanding.entries)


@pytest.mark.parametrize("mode", ["natural", "split-wake", "ack-only", "other-bed", "unsolicited", "defer"])
def test_brief_or_unowned_pose_and_defer_never_submit_dream(tmp_path, monkeypatch, mode):
    root = tmp_path / "self"
    body, holder, _ = setup(root, monkeypatch, mode=mode)
    backend = SleepBackend(choose_sleep=mode != "unsolicited", choose_dream=mode != "defer")

    async def case():
        stop, worker, session = await started(root, backend, body)
        try:
            child = holder["child"]
            if mode == "unsolicited":
                child.phase = True
                child.emit("health")
                await session.perception.wait_through(child.seq)
                assert session.perception.get("Sleeping").state.value == 1
                assert not child.sent
                return
            if mode == "defer":
                await until(lambda: any("DREAM" in opts for opts in backend.offered))
                await until(lambda: session.execution.defers >= 1)
                await wake(child, session)
            else:
                await until(lambda: bool(ended(session, "SLEEP")))
                assert not any("DREAM" in opts for opts in backend.offered)
            assert not ended(session, "DREAM")
        finally:
            await finish(stop, worker, backend)

    asyncio.run(case())
    assert not backend.requests and restore(root).understanding.revision == 1


@pytest.mark.parametrize("mode", ["prepare", "hold"])
def test_ordinary_wake_prevents_new_generation_but_does_not_wait_for_admitted_dream(
    tmp_path, monkeypatch, mode,
):
    root = tmp_path / "self"
    body, holder, _ = setup(root, monkeypatch)
    backend = SleepBackend(mode=mode, result="unchanged")

    async def case():
        stop, worker, session = await started(root, backend, body)
        try:
            boundary = backend.preparing if mode == "prepare" else backend.dispatched
            await until(boundary.is_set)
            backend.choose_sleep = False
            await wake(holder["child"], session)
            assert session.perception.get("Sleeping").state.value == 0
            assert session.execution.cognition.slot.locked() and not ended(session, "DREAM")
            backend.could_prepare.set()
            backend.release.set()
            await until(lambda: bool(ended(session, "DREAM")))
            (done,) = ended(session, "DREAM")
            assert done["reason"] == ("DREAM_NOT_STARTED" if mode == "prepare" else "DREAM_UNCHANGED")
            assert len(backend.requests) == (mode == "hold")
        finally:
            await finish(stop, worker, backend)

    asyncio.run(case())
    assert restore(root).understanding.revision == (1 if mode == "prepare" else 2)


@pytest.mark.parametrize("loss", ["danger", "unknown", "changed-bed", "after-wake", "existing-stop", "death"])
def test_unsafe_episode_cancels_and_never_publishes_late_changes(tmp_path, monkeypatch, loss):
    root = tmp_path / "self"
    body, holder, _ = setup(root, monkeypatch)
    backend = SleepBackend(mode="hold", result="change")

    async def case():
        stop, worker, session = await started(
            root, backend, body, inference=0.16 if loss == "existing-stop" else 5,
        )
        cognition = session.execution.cognition
        try:
            await until(backend.dispatched.is_set)
            child = holder["child"]
            if loss == "existing-stop":
                await until(lambda: cognition.latest_think["status"] == "STOPPING")
            elif loss == "after-wake":
                backend.choose_sleep = False
                await wake(child, session)
            if loss == "unknown":
                child.phase = None
            elif loss == "changed-bed":
                child.sleep_case = "other-bed"
            elif loss == "after-wake":
                child.health -= 0.3
            elif loss != "death":
                child.sleep_case = "danger"
            if loss == "death":
                dead(child)
            else:
                child.emit("health")
            await session.perception.wait_through(child.seq)
            await until(lambda: cognition.latest_think["status"] == "STOPPING")
            assert cognition.slot.locked() and not ended(session, "DREAM")
            assert session.individual.understanding.revision == 1
            if loss == "unknown":
                await wake(child, session)
            elif loss in ("danger", "existing-stop"):
                # The body owner must finish its own RELEASE while the
                # cognitive Slot still awaits the mocked terminal response.
                await until(lambda: bool(ended(session, "SLEEP")))
                assert child.sent == ["sleep", "wake"]
            backend.release.set()
            await until(lambda: bool(ended(session, "DREAM")))
            (done,) = ended(session, "DREAM")
            assert done["reason"] == "CANCELLED" and "understanding_changes" not in done
            assert not cognition.slot.locked() and len(backend.requests) == 1
        finally:
            await finish(stop, worker, backend)

    asyncio.run(case())
    saved = restore(root)
    assert saved.understanding.revision == 1
    assert all(e["reviewed_at"] is None for e in saved.understanding.entries)
