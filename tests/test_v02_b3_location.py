"""Current native cell and nearby count stay in Perception, never a route or prompt."""

import asyncio
from dataclasses import replace

from adapters.mineflayer.python_protocol import MineflayerEntityFact
from adapters.mineflayer.v02_live import _location
from relay_v02.decision import Capability, Context
from relay_v02.observations import OPTIONAL, REQUIRED, valid_value
from relay_v02.perception import Perception
from test_v02_b2_live_effects import setup


def test_location_is_current_only_and_does_not_wake_or_enter_prompts(tmp_path, monkeypatch):
    body, child = setup(tmp_path / "self", monkeypatch, "idle", ["EAT"])
    p = Perception(body.journal.self_id, "fixture")
    cap = Capability(p, object())
    wake = []
    unsubscribe = Context(None, cap).subscribe(lambda: wake.append(True))
    assert not {"PositionX", "PositionY", "PositionZ", "NearbyCount"} & {
        kind for kind, _ in (*OPTIONAL.values(), *REQUIRED.values())
    }

    async def case():
        try:
            await body.connect(p.self_id, "fixture")
            for _ in range(3):
                assert p.receive(await body.observe())
            assert p.get("NearbyCount").state.value == 0
            wake.clear()
            child.x = -0.125
            child.emit("move")
            p.receive(await body.observe())
            assert p.get("PositionX").state.value == -1
            assert not wake
            child.health = 0
            child.emit("death")
            p.receive(await body.observe())
            assert p.get("PositionX").frame is None
            assert p.get("NearbyCount").frame is None
            assert not p.operation_ready("EAT")
            child.x, child.health = 100.8, 20
            child.emit("respawn")
            child.emit("spawn")
            p.receive(await body.observe())
            assert p.get("PositionX").state.value == 100 and p.body_epoch == 1
            assert p.get("PositionX").frame.sequence == p.body_since
            assert not child.sent
        finally:
            unsubscribe()
            await body.close()

    asyncio.run(case())


def test_unknown_surroundings_never_mean_empty_and_invalid_cells_do_not_mix(tmp_path, monkeypatch):
    _, child = setup(tmp_path / "self", monkeypatch, "idle", ["EAT"])
    s = child.inbox.get_nowait().snapshot

    def cells(snapshot):
        return tuple(state.value for state in _location(snapshot))

    assert cells(s) == (0, 64, 2, 0)
    assert cells(replace(s, nearby_ready=False)) == (0, 64, 2, None)
    assert cells(replace(s, actor=None)) == (None,) * 4
    assert cells(replace(s, position=replace(s.position, x=-30_000_001))) == (None,) * 4
    assert cells(replace(s, position=replace(s.position, y=-0.1, z=-3.75))) == (0, -1, -4, 0)
    assert not valid_value("Inventory", -1) and not valid_value("PositionX", False)
    mob = MineflayerEntityFact(7, "zombie", "hostile", 1, replace(s.position, x=1))
    pairs = [(mob,), (mob, mob), (replace(mob, entity_id=10),)]
    for i, rows in enumerate(pairs):
        scope = replace(s.nearby_entities_coverage, candidate_count=len(rows))
        row = replace(s, nearby_entities=rows, nearby_entities_coverage=scope)
        assert cells(row)[-1] == (1 if i == 0 else None)
    many = tuple(replace(mob, entity_id=20 + i) for i in range(16))
    truncated = replace(s.nearby_entities_coverage, candidate_count=17, truncated=True)
    assert cells(replace(s, nearby_entities=many, nearby_entities_coverage=truncated))[-1] is None
