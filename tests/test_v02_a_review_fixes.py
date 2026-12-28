"""Regression cases for the A1–A4 simplification review."""

import asyncio

import pytest

from relay_v02 import console
from relay_v02.control import decode_request, inspection_options
from relay_v02.decision import EAT, active_target
from relay_v02.perception import State
from relay_v02.plugins import MockBackend, MockWorldBody
from relay_v02.runtime import start
from relay_v02.state import valid_observation
from relay_v02.storage import create


def test_startup_waits_for_own_body_meter_and_accepts_partial_unknown(tmp_path):
    class Body(MockWorldBody):
        def __init__(self):
            super().__init__()
            self.own = False
            self.calls = 0
            self.waiting_again = asyncio.Event()

        def states(self):
            return (State("BodyHunger", None),) if self.own else (State("BodyHealth", 20, "other"),)

        async def observe(self):
            self.calls += 1
            if self.calls == 2:
                self.waiting_again.set()
            return await super().observe()

    async def case():
        root = tmp_path / "self"
        create(root, "fixture", [])
        body, stop, ready = Body(), asyncio.Event(), asyncio.Event()
        sessions = []

        def active(session):
            sessions.append(session)
            ready.set()

        child = asyncio.create_task(start(root, MockBackend(), body, stop, active))
        try:
            await asyncio.wait_for(body.waiting_again.wait(), 1)
            assert not ready.is_set()
            body.own = True
            body.publish()
            await asyncio.wait_for(ready.wait(), 1)
            assert sessions[0].perception.sequence == 2
            assert sessions[0].perception.get("BodyHunger").state.status == "UNKNOWN"
        finally:
            stop.set()
            await asyncio.wait_for(child, 3)

    asyncio.run(case())


def test_target_conflicts_include_other_bound_slots_but_not_current_root():
    current = {"run_id": "current", "operation": "EAT", "target": "Food", "bound_target": "bread"}
    other = {"run_id": "other", "operation": "EAT", "target": "Food", "bound_target": "bread"}
    assert active_target([current], EAT)
    assert not active_target([current], EAT, exclude_run_id="current")
    assert active_target([current, other], EAT, exclude_run_id="current")


def test_projected_optional_observations_use_the_same_limits_on_restore():
    complete = dict(hunger=15, health=20, bread=1, stationary=None)
    assert valid_observation(complete)
    assert valid_observation({**complete, "apple": None, "threat": 1, "return_margin": 20})
    assert valid_observation({**complete, "apple": 65})
    for name, value in (("apple", 36 * 64 + 1), ("threat", True), ("return_margin", -1)):
        assert not valid_observation({**complete, name: value})


@pytest.mark.parametrize(
    "query, pairs",
    [
        (True, [("after", "1"), ("after", "2")]),
        (True, [("revision", "1")]),
        (False, [("after", True)]),
    ],
)
def test_inspection_option_rules_match_the_target(query, pairs):
    with pytest.raises(ValueError):
        inspection_options("timeline", pairs, query=query)
    assert inspection_options("timeline", [("after", "1" if query else 1)], query=query) == {
        "after": 1,
    }


def test_http_inspection_rejects_before_ipc_and_does_not_replace_unavailable(monkeypatch, tmp_path):
    async def case():
        calls = []

        async def ask(path, op, **params):
            calls.append((op, params))
            raise ConnectionError("no local Runtime")

        monkeypatch.setattr(console, "ask", ask)
        app = console.app_for(tmp_path, tmp_path / "relay.toml", 8765)

        async def get(query):
            output = []

            async def receive():
                return {"type": "http.request", "body": b""}

            async def send(message):
                output.append(message)

            path = "/api/self/inspect/timeline"
            await app(
                {
                    "type": "http",
                    "asgi": {"version": "3.0", "spec_version": "2.4"},
                    "http_version": "1.1",
                    "method": "GET",
                    "scheme": "http",
                    "path": path,
                    "root_path": "",
                    "headers": [(b"host", b"127.0.0.1:8765")],
                    "query_string": query,
                },
                receive,
                send,
            )
            return next(
                message["status"] for message in output if message["type"] == "http.response.start"
            )

        assert await get(b"prompt=true") == 400
        assert await get(b"after=1&after=2") == 400
        assert calls == []
        assert await get(b"after=4") == 503
        assert calls == [("inspect", {"target": "timeline", "after": 4})]

    asyncio.run(case())


def test_uds_rejects_duplicate_fields_instead_of_last_value_wins():
    assert decode_request(b'{"op":"status"}\n') == {"op": "status"}
    with pytest.raises(ValueError, match="duplicate"):
        decode_request(b'{"op":"status","op":"shutdown"}\n')
    with pytest.raises(ValueError, match="duplicate"):
        decode_request(b'{"op":"inspect","target":"timeline","after":1,"after":2}\n')
