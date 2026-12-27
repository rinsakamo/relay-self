import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

from relay_v02.control import runtime_window
from relay_v02.decision import Capability
from relay_v02.perception import Frame, Perception, State


def test_home_readback_only_from_current_self_body_observation(tmp_path):
    p = Perception("self", "session")
    capability = Capability(p, None)
    session = SimpleNamespace(
        individual=SimpleNamespace(
            root=tmp_path, self_id="self", continuity=SimpleNamespace(history=[]),
        ),
        session_id="session",
        perception=p,
        execution=SimpleNamespace(capability=capability, cognition=None),
        persistence=SimpleNamespace(status=lambda: {}),
    )
    request = None

    @asynccontextmanager
    async def transport(path, handler):
        nonlocal request
        assert path == tmp_path / "runtime.sock"
        request = handler
        yield

    def frame(sequence, *states, change=None, identity="self", run="session"):
        return Frame(identity, run, sequence, 0, states, body_change=change)

    async def read(sequence, value):
        reply = await request({"op": "inspect", "target": "perception"})
        assert (reply["self_id"], reply["session_id"], reply["status"]) == (
            "self", "session", "OK",
        )
        data = reply["data"]
        assert data["sequence"] == sequence
        body = dict(data["current"])
        assert body.pop("at_shelter") == value
        assert body == capability.current()

    async def scenario():
        with patch("relay_v02.control.endpoint", transport):
            async with runtime_window(session, asyncio.Event()):
                await read(-1, None)
                assert not p.receive(frame(1, State("AtShelter", 1), identity="other"))
                assert not p.receive(frame(1, State("AtShelter", 1), run="old"))
                await read(-1, None)
                assert p.receive(frame(1, State("AtShelter", 1)))
                await read(1, 1)
                assert p.receive(frame(2))  # Event only, not a newer body sample.
                await read(2, 1)
                assert p.receive(frame(3, State("BodyHealth", 20)))
                assert p.get("AtShelter").state.value == 1
                await read(3, None)  # A cached value isn't current-body evidence.
                assert p.receive(frame(4, State("AtShelter", 0)))
                await read(4, 0)
                assert p.receive(frame(5, State("AtShelter", 1)))
                await read(5, 1)
                assert p.receive(frame(6, State("BodyHealth", 0), change="DIED"))
                await read(6, None)
                assert p.receive(frame(7, State("BodyHealth", 20), change="RESTORED"))
                await read(7, None)

    asyncio.run(scenario())
