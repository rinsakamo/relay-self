"""C1 return uses current registered-shelter evidence on the normal MOVE path."""

import asyncio
import json
from dataclasses import replace

import pytest

from adapters.mineflayer.python_protocol import MineflayerActor
from relay_v02.control import inspect
from relay_v02.plugins import MockBackend
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import make_body, shelter_sample


def values(frame):
    return {state.type: state.value for state in frame.percepts}


@pytest.mark.parametrize("change", [
    None,
    {"world": "separate-world"},
    {"level": "separate-level"},
    {"native_session": "old"},
    {"actor": MineflayerActor(10, 99)},
    {"sequence": 400},
    {"request_id": "other-probe"},
    {"usable": None},
    {"usable": False},
    {"present": None},
])
def test_route_without_current_shelter_readback_is_unknown(tmp_path, monkeypatch, change):
    def uncorroborated(row):
        witness, estimate = shelter_sample(row, remaining=0.1, present=True)
        return None if change is None else (replace(witness, **change), estimate)

    child, body = make_body(tmp_path / "self", monkeypatch, route=uncorroborated)

    async def case():
        await body.connect(body.journal.self_id, "runtime")
        try:
            await body.observe()
            states = values(await body.observe())
            assert states["AtShelter"] is None
            assert states["ReturnMargin"] is None
            assert not child.probes and not child.sent
        finally:
            await body.close()

    asyncio.run(case())


def test_current_clock_is_required_after_each_spawn(tmp_path, monkeypatch):
    child, body = make_body(tmp_path / "self", monkeypatch, route=shelter_sample)

    async def case():
        await body.connect(body.journal.self_id, "runtime")
        try:
            spawn = values(await body.observe())
            assert spawn["AtShelter"] is None and spawn["ReturnMargin"] is None
            first_clock = values(await body.observe())
            assert first_clock["AtShelter"] == 0 and first_clock["ReturnMargin"] == 1

            child.health = 0
            child.emit("death")
            assert (await body.observe()).body_change == "DIED"
            child.emit("respawn")
            child.health = 20
            child.emit("spawn")
            restored = await body.observe()
            assert restored.body_change == "RESTORED"
            assert values(restored)["ReturnMargin"] is None
            child.emit("health")
            assert values(await body.observe())["ReturnMargin"] is None
            child.emit("time")
            assert values(await body.observe())["ReturnMargin"] == 1
        finally:
            await body.close()

    asyncio.run(case())


def test_progress_is_not_arrival_even_if_estimate_is_close(tmp_path, monkeypatch):
    def outside(row):
        return shelter_sample(row, remaining=1.05 - row.snapshot.position.x)

    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch, route=outside)

    async def case():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            event = events(session, "RUN_ENDED")[0]
            assert event["reason"] == "OBSERVED_PROGRESS"
            assert session.perception.get("AtShelter").state.value == 0
            assert [s[0] for s in child.sent] == ["start", "stop"]
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


def test_defer_waits_for_meaningful_return_change(tmp_path, monkeypatch):
    """SIM58: the normal context may reconsider, but no hand-picked action is forced."""
    ticks = 900

    def observed(row):
        return shelter_sample(row, ticks=ticks)

    class Defers(MockBackend):
        def __init__(self):
            self.requests = []

        async def select(self, prompt, identifiers):
            current = json.loads(prompt)
            self.requests.append(current["current"]["return_margin"])
            return next(i for i in identifiers if current["options"][i] == "DEFER")

    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch, route=observed)
    backend = Defers()

    async def case():
        nonlocal ticks
        stop, worker, session = await started(root, backend, body)
        try:
            cognition = session.execution.cognition
            await until(lambda: (cognition.latest or {}).get("status") == "DEFER")
            assert backend.requests == [1]

            child.tick = 40
            child.emit("time")
            await asyncio.wait_for(session.perception.wait_through(child.seq), 2)
            assert session.perception.get("ReturnMargin").state.value == 0
            # Divergent evidence that changes the risk band, unlike a small
            # clock step: shorter observed route, then a longer detour.
            ticks = 300
            child.emit("move")
            await asyncio.wait_for(session.perception.wait_through(child.seq), 2)
            assert session.perception.get("ReturnMargin").state.value >= 5
            ticks = 850
            child.emit("move")
            await until(lambda: len(backend.requests) == 2)
            assert backend.requests == [1, 0]
            assert not child.sent and not child.probes
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(case())


@pytest.mark.parametrize(("owner_after", "reason", "present"), [
    ("arrived", "OBSERVED_ARRIVAL", 1),
    ("outside", "OBSERVED_PROGRESS", 0),
    ("unavailable", "TARGET_LOST", None),
])
def test_one_cell_return_uses_the_return_goal_and_reports_only_witnessed_arrival(
    tmp_path, monkeypatch, owner_after, reason, present,
):
    """Same native motion; only independent current site evidence changes the verdict."""

    def read_site(row):
        after = row.kind == "probe" and ":after:" in row.request_id
        if after and owner_after == "unavailable":
            return None
        return shelter_sample(
            row, remaining=2.0 - row.snapshot.position.x,
            present=after and owner_after == "arrived",
            # The fixture's independently observed remaining travel is shorter.
            # Otherwise this low-margin progress can correctly open another MOVE.
            ticks=300 if after else 900,
        )

    root = tmp_path / "self"
    child, body = make_body(root, monkeypatch, route=read_site)

    async def scenario():
        stop, worker, session = await started(root, MockBackend(), body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (step,) = events(session, "RUN_ENDED")
            assert (step["goal_id"], step["skill_id"], step["target"]) == (
                "route:RETURN:self", "MOVE", "shelter",
            )
            assert step["before"]["return_margin"] == 1
            assert [entry[0] for entry in child.sent] == ["start", "stop"]
            assert child.x > 0 and len(child.readers) == 1
            assert step["reason"] == reason
            assert step["outcome"] == ("UNKNOWN" if present is None else "SUCCESS")
            projected = inspect(session, "perception", {})
            assert projected["sequence"] == step["native_evidence"]["after"]
            assert projected["current"]["at_shelter"] == present
        finally:
            stop.set()
            await asyncio.wait_for(worker, 2)

    asyncio.run(scenario())
