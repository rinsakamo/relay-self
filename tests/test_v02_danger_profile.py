"""The original Native protocol facts are sufficient for the shared risk classifier."""

import pytest

from adapters.mineflayer.danger_profile import mob_danger
from adapters.mineflayer.python_protocol import _decode_entity_fact


@pytest.mark.parametrize(
    ("name", "kind", "expected"),
    [
        ("slime", "mob", True),
        ("phantom", "mob", True),
        ("magma_cube", "mob", True),
        ("ghast", "mob", True),
        ("hoglin", "animal", True),
        ("ender_dragon", "mob", True),
        ("shulker", "mob", True),
        ("zombie", "hostile", True),
        ("zombie", "mob", True),
        ("skeleton", "hostile", True),
        ("end_crystal", "other", False),
        ("strider", "animal", False),
        ("bee", "animal", False),
        ("wolf", "animal", False),
        ("player", "player", False),
        ("otherSelf", "player", False),
        ("pig", "animal", False),
        ("unknown", "other", None),
        (None, "mob", None),
        ("pig", None, None),
        ("pig", "unknown", None),
    ],
)
def test_native_fact_classifies_risk_without_changing_type_or_scope(name, kind, expected):
    fact = _decode_entity_fact(
        {
            "id": 7,
            "name": name,
            "type": kind,
            "distance": 2,
            "position": {"x": 2, "y": 64, "z": 0},
            "born_seq": 5,
            "protected": False,
        }
    )
    assert fact.entity_type == kind and fact.name == name and fact.born_seq == 5
    assert mob_danger(fact.name, fact.entity_type) is expected


@pytest.mark.parametrize(("name", "kind", "distance", "threat", "melee"), [
    ("skeleton", "hostile", 2, 1, 7),
    ("creeper", "hostile", 2, 1, 7),
    ("skeleton", "hostile", 10, 1, None),
    ("skeleton", "hostile", 13, 1, None),
    ("creeper", "hostile", 5, 1, None),
    ("creeper", "hostile", 8, 1, None),
    ("zombie", "hostile", 5, 1, None),
    ("zombie", "hostile", 2, 1, 7),
    ("pig", "animal", 2, 0, None),
    ("unknown", "other", 2, None, None),
    ("arrow", "projectile", 2, 0, None),
])
def test_current_nearby_danger_is_independent_of_melee_target(name, kind, distance, threat, melee):
    from types import SimpleNamespace

    from adapters.mineflayer.v02_effects import visible_mob
    from adapters.mineflayer.v02_live import _nearby_threat

    fact = _decode_entity_fact({
        "id": 7, "name": name, "type": kind, "distance": distance,
        "position": {"x": distance, "y": 64, "z": 0}, "born_seq": 5, "protected": False,
    })
    row = SimpleNamespace(seq=6, snapshot=SimpleNamespace(
        actor=SimpleNamespace(entity_id=1, spawn_seq=1), nearby_ready=True,
        position=SimpleNamespace(x=0, y=64, z=0), nearby_entities=(fact,),
        nearby_entities_coverage=SimpleNamespace(truncated=False, candidate_count=1, max_distance=16),
    ))
    assert _nearby_threat(row) is threat
    assert visible_mob(row) == melee
