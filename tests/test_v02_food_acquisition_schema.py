"""Physical offers attach to a desire; a classification is not a drop or hit."""
from dataclasses import replace

import pytest

from relay_v02.classification_profiles import minecraft_classifications, minecraft_food_profile
from relay_v02.decision import FOOD_RESERVE_GOAL, Capability, Schema
from relay_v02.memory import memory
from relay_v02.perception import Frame, Perception, State
from relay_v02.storage import create, prepare_world_classification, restore
from relay_v02.survival import HUNGER_GOAL


def frame(identity, *, stock=0, hunger=10, threat=0, unknown=False):
    return Frame(identity, "session", 2, 0, (
        State("BodyHealth", 20), State("BodyHunger", hunger), State("Threat", threat),
        State("HandReady", 1), State("NearbyReady", 1), State("Stationary", 1),
        *(State("Inventory", stock if item == "porkchop" else
                 None if unknown and item == "mutton" else 0, item)
          for item in minecraft_food_profile()["edible"]),
    ), observed_entity_kinds=("pig",), attack_offers=(("pig", "7:1"),))


def options(identity, db, observation):
    p = Perception(identity, "session")
    cap = Capability(p, db)
    cap.operations = frozenset({"EAT", "ATTACK"})
    cap.exploration = schema = Schema(cap.replace)
    p.subscribe(Schema.rules, schema.observe)
    assert p.receive(observation)
    cap.observe_food_reserve()
    return tuple(cap.candidates(goal_limit=None))


@pytest.mark.parametrize(("stock", "hunger", "threat", "unknown", "expected"),
    [(0, 10, 0, False, ("ATTACK", HUNGER_GOAL)),
     (0, 20, 0, False, ("ATTACK", FOOD_RESERVE_GOAL)),
     (2, 10, 0, False, ("EAT", HUNGER_GOAL)),
     (0, 10, 1, False, None),
     (0, 10, 0, True, None)])
def test_food_motive_uses_only_witnessed_current_sources(tmp_path, stock, hunger, threat, unknown, expected):
    root = tmp_path / "self"
    identity = create(root, "fixture", [], world="minecraft")
    with memory(root, identity) as db:
        candidates = options(identity, db, frame(identity, stock=stock, hunger=hunger,
                                                  threat=threat, unknown=unknown))
        selected = {(c.skill.operation, c.goal_id) for c in candidates}
        assert selected == ({expected} if expected else set())
        if expected and expected[0] == "ATTACK":
            assert candidates[0].skill.target == "7:1"
            assert candidates[0].view()["observed_target_kind"] == "pig"


def test_old_restored_self_migration_enables_existing_same_hunger_goal(tmp_path):
    root = tmp_path / "old"
    identity = create(root, "same soul", ["past knowledge"])
    current = restore(root)
    assert current.self_id == identity
    with memory(root, identity) as db:
        assert not options(identity, db, frame(identity))
    assert prepare_world_classification(root, "minecraft") == len(minecraft_classifications()) - 2
    assert restore(root).self_id == identity
    with memory(root, identity) as db:
        assert [(c.skill.operation, c.goal_id) for c in options(identity, db, frame(identity))] == [
            ("ATTACK", HUNGER_GOAL)]
        # An outdated or non-Mob offer does not become a target.
        p = Perception(identity, "session")
        with pytest.raises(ValueError):
            p.receive(replace(frame(identity), attack_offers=(("player", "7:1"),)))


@pytest.mark.parametrize("kind", ["chicken", "rabbit", "mooshroom", "pig", "cow", "sheep"])
def test_food_item_and_food_source_have_independent_identity(tmp_path, kind):
    root = tmp_path / "self"
    identity = create(root, "fixture", [], world="minecraft")
    with memory(root, identity) as db:
        present = replace(frame(identity), observed_entity_kinds=(kind,),
                          attack_offers=((kind, "7:1"),))
        attacks = [c for c in options(identity, db, present) if c.skill.operation == "ATTACK"]
        assert len(attacks) == 1 and attacks[0].skill.target == "7:1"
        # Same name as the mob is still an item; consuming does not target the entity.
        if kind in ("chicken", "rabbit"):
            ready = replace(present, percepts=tuple(
                replace(state, value=1) if state.type == "Inventory" and state.subject == kind else state
                for state in present.percepts))
            candidates = options(identity, db, ready)
            assert {c.skill.operation for c in candidates} == {"EAT"}
            assert candidates[0].skill.target == kind

@pytest.mark.parametrize("kind", ["horse", "zombie", "unknown"])
def test_nonfood_and_unknown_never_give_hunting_motive(tmp_path, kind):
    root = tmp_path / "self"
    identity = create(root, "fixture", [], world="minecraft")
    with memory(root, identity) as db:
        present = replace(frame(identity), observed_entity_kinds=(kind,),
                          attack_offers=((kind, "7:1"),))
        if kind == "unknown":
            with pytest.raises(ValueError):
                options(identity, db, present)
        else:
            assert not options(identity, db, present)
