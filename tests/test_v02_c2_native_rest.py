"""Ordinary Minecraft adapter and Runtime; the native child and llama HTTP are scripted."""

import asyncio
import json
from threading import Event

from adapters.mineflayer.process_session import MineflayerProcessSession
from adapters.mineflayer.v02_effects import EffectJournal
from adapters.mineflayer.v02_live import LiveBody
from relay_v02.storage import create, restore
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_effects import GameChild
from test_v02_b2_live_move import CONFIG
from test_v02_c2_dream import DreamBackend


def prepared_body(root, monkeypatch):
    self_id = create(root, "休息時は観測の条件を振り返る。", ["森の向こうに道があった。"])
    journal = EffectJournal.create(root / "world.sqlite3", self_id)
    child = GameChild(journal, "rest-idle")

    async def launch(*args, **kwargs):
        return child

    monkeypatch.setattr(MineflayerProcessSession, "launch", launch)
    return LiveBody(CONFIG, journal=journal, operations=frozenset({"REST"})), child


def ended(session, skill):
    return [e for e in events(session, "RUN_ENDED") if e["skill_id"] == skill]


class PausedSelection(DreamBackend):
    def __init__(self):
        super().__init__(choose_rest=True, mode="hold", result="unchanged")
        self.select_started = Event()
        self.release_select = Event()

    def _http(self, path, payload=None):
        if path == "/v1/chat/completions" and "grammar" in payload:
            view = json.loads(payload["messages"][1]["content"])
            if any(v != "DEFER" and v["skill"]["skill_id"] == "DREAM"
                   for v in view["options"].values()):
                self.select_started.set()
                assert self.release_select.wait(2), "test failed to release SELECT"
        return super()._http(path, payload)


def test_native_rest_allows_bounded_start_but_does_not_wait_for_dream(tmp_path, monkeypatch):
    body, child = prepared_body(tmp_path / "self", monkeypatch)
    backend = PausedSelection()

    async def exercise():
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            p = session.perception
            await until(backend.select_started.is_set)
            opened = p.get("Resting")
            assert opened.state.value == 1
            # A controlled slower SELECT, comparable to the initial one-slot hardware profile.
            await asyncio.sleep(0.78)
            assert p.get("Resting").state.value == 1, "native REST closed before DREAM SELECT"
            assert not ended(session, "REST") and not backend.requests
            backend.release_select.set()
            await until(backend.dispatched.is_set)
            assert p.get("Resting").state.value == 1
            await until(lambda: ended(session, "REST"))
            (rest,) = ended(session, "REST")
            assert rest["reason"] == "RESTED_NO_RECOVERY"
            assert p.get("Resting").state.value == 0 and not ended(session, "DREAM")
            # Ordinary REST is already over, but an admitted DREAM may return within its own limit.
            backend.release.set()
            await until(lambda: ended(session, "DREAM"))
            (dream,) = ended(session, "DREAM")
            assert dream["reason"] == "DREAM_UNCHANGED" and dream["dream_started"]
            assert dream["target"] == f"rest:{opened.frame.sequence}"
            assert len(backend.requests) == 1 and not child.sent and len(child.readers) == 1
        finally:
            backend.release_select.set()
            backend.release.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())
    saved = restore(tmp_path / "self")
    assert saved.understanding.revision == 2
    assert saved.understanding.entries[0]["reviewed_at"] is not None


def test_native_rest_interrupt_preparation_never_starts_dream(tmp_path, monkeypatch):
    body, child = prepared_body(tmp_path / "self", monkeypatch)
    backend = DreamBackend(choose_rest=True, mode="prepare", result="unchanged")

    async def exercise():
        stop, worker, session = await started(tmp_path / "self", backend, body)
        try:
            await until(backend.preparing.is_set)
            assert session.perception.get("Resting").state.value == 1
            child.npc = 7
            child.emit("entities")
            async with asyncio.timeout(0.6):
                await until(lambda: ended(session, "REST"))
            (rest,) = ended(session, "REST")
            assert rest["reason"] == "REST_INTERRUPTED"
            assert session.perception.get("Resting").state.value == 0
            assert session.perception.get("Threat").state.value == 1
            backend.could_prepare.set()
            await until(lambda: ended(session, "DREAM"))
            (dream,) = ended(session, "DREAM")
            assert dream["reason"] == "DREAM_NOT_STARTED"
            assert not backend.requests and not child.sent and len(child.readers) == 1
        finally:
            backend.could_prepare.set()
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(exercise())
    assert restore(tmp_path / "self").understanding.revision == 1
