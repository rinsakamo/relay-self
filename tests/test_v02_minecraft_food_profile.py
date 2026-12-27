"""No connection/model: configured creation and explicit offline migration only."""

import json
import sqlite3
import sys

import pytest

from relay_v02 import cli
from relay_v02.classification_profiles import minecraft_classifications, minecraft_food_profile
from relay_v02.memory import memory
from relay_v02.storage import create, prepare_world_classification, restore


def rows(root):
    with sqlite3.connect(root / "memory.sqlite3") as db:
        return db.execute("SELECT * FROM records ORDER BY id").fetchall()


def classifications(root):
    return {
        target: (ident, source, json.loads(payload))
        for ident, kind, target, source, payload in rows(root)
        if kind == "CLASSIFICATION"
    }


def test_minecraft_new_self_seed_and_generic_classification_query(tmp_path):
    root = tmp_path / "self"
    identity = create(root, "fixture", ["prior understanding"], world="minecraft")
    profile = minecraft_food_profile()
    assert len(profile["edible"]) == 40
    assert len(profile["food"]) == 34
    assert {"apple", "bread", "porkchop", "beef", "mutton", "carrot", "potato", "beetroot",
            "chicken", "rabbit", "cooked_chicken", "cooked_rabbit"} <= set(profile["food"])
    assert set(profile["edible"]) - set(profile["food"]) == {
        "pufferfish", "poisonous_potato", "rotten_flesh", "spider_eye", "suspicious_stew", "chorus_fruit",
    }
    assert "chicken" in profile["risky_food"]
    assert set(profile["food_source"]) == {
        "pig", "cow", "sheep", "chicken", "rabbit", "mooshroom", "cod", "salmon", "tropical_fish",
    }
    assert ("chicken", "chicken") in profile["food_source_loot"]
    assert ("rabbit", "rabbit") in profile["food_source_loot"]
    assert not {"wheat", "wheat_seeds", "stone", "unknown"} & set(profile["edible"])
    assert not {"hoglin", "zombie", "player", "polar_bear", "dolphin"} & set(profile["food_source"])
    with memory(root, identity) as db:
        assert set(db.classified("Food")) == set(profile["food"])
        assert set(db.classified_entities("FoodSource")) == set(profile["food_source"])
        assert "entity:chicken" in db.classified("FoodSource") and "chicken" not in db.classified("FoodSource")
        assert db.classify("chicken") == db.classify("rabbit") == db.classify("salmon") == "Food"
        assert db.classify_entity("chicken") == db.classify_entity("rabbit") == db.classify_entity("salmon") == "FoodSource"
        assert db.classify("wheat") == db.classify("rotten_flesh") == "Unknown"
        assert db.classify_entity("unknown") == db.classify_entity("hoglin") == "Unknown"
        assert db.classify_entity("player") == "Person"
        assert db.classify("zombie") == "HostileEntity"
        assert db.classify("player") == "Person"
        assert db.classify("pig") != "Food"
        assert db.classify("unobserved mystery") == "Unknown"
        assert not db.classified("Unknown")
    assert all(source == "INNATE" for _, source, _ in classifications(root).values())
    assert prepare_world_classification(root, "minecraft") == 0


def test_old_self_restore_does_not_seed_and_explicit_preparation_preserves_records(tmp_path):
    root = tmp_path / "old"
    identity = create(root, "same soul", ["old knowledge"])
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.execute(
            "INSERT INTO records VALUES (?,?,?,?,?)",
            ("learned-pig", "CLASSIFICATION", "pig", "Learned", '{"category":"Unknown"}'),
        )
        db.execute(
            "INSERT INTO records VALUES (?,?,?,?,?)",
            ("old-note", "QUESTION", "topic", "Execution", '{"prior":true}'),
        )
        db.execute("DELETE FROM records WHERE target_type='bread' AND kind='CLASSIFICATION'")
    original = rows(root)
    state_files = {p.name: p.read_bytes() for p in root.glob("save_*.json")}
    metadata = (root / "self.json").read_bytes()
    first = restore(root)
    assert first.self_id == identity
    with memory(root, identity) as db:
        assert db.classify("porkchop") == "Unknown"
        assert db.classified("FoodSource") == ()
    assert rows(root) == original

    assert prepare_world_classification(root, "minecraft") == len(minecraft_classifications()) - 3
    new = rows(root)
    assert set(original) <= set(new)
    assert classifications(root)["pig"] == ("learned-pig", "Learned", {"category": "Unknown"})
    assert "bread" not in classifications(root)
    assert classifications(root)["porkchop"][1:] == (
        "WorldProfile",
        {"category": "Food", "profile": "minecraft-food-v3"},
    )
    assert (root / "self.json").read_bytes() == metadata
    assert {p.name: p.read_bytes() for p in root.glob("save_*.json")} == state_files
    assert restore(root).self_id == identity
    assert prepare_world_classification(root, "minecraft") == 0
    assert rows(root) == new
    # A later explicit correction or deletion must not be overwritten by repeated preparation.
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.execute("DELETE FROM records WHERE target_type='cow' AND kind='CLASSIFICATION'")
    assert prepare_world_classification(root, "minecraft") == 0
    assert "cow" not in classifications(root)


def test_mock_profile_remains_old_default_and_migration_rejects_mock(tmp_path):
    root = tmp_path / "mock"
    identity = create(root, "fixture", [])
    with memory(root, identity) as db:
        assert db.classified("Food") == ("apple", "bread")
        assert db.classified("FoodSource") == ()
    before = rows(root)
    with pytest.raises(ValueError, match="unsupported classification migration"):
        prepare_world_classification(root, "mock")
    assert rows(root) == before


def test_cli_configured_minecraft_create_and_explicit_migration(tmp_path, monkeypatch, capsys):
    config = tmp_path / "relay.toml"
    config.write_text(
        'directory="self"\nsoul="fixture"\nworld="minecraft_dev"\nbackend="mock"\n'
        '[minecraft_dev]\nisolated_dev=true\nport=25579\nusername="RelayDev"\n'
        'chat="receive"\noperations=[]\n'
    )

    def run(command):
        monkeypatch.setattr(sys, "argv", ["relay", command, "--config", str(config)])
        assert cli.main() == 0
        return json.loads(capsys.readouterr().out)

    assert run("create")["status"] == "CREATED"
    assert classifications(tmp_path / "self")["pig"][1:] == ("INNATE", {"category": "FoodSource"})
    assert run("prepare-world-classification") == {
        "status": "CLASSIFICATION_PREPARED",
        "inserted": 0,
    }

    config.write_text(config.read_text().replace('directory="self"', 'directory="old"'))
    identity = create(tmp_path / "old", "fixture", [])
    assert run("prepare-world-classification") == {
        "status": "CLASSIFICATION_PREPARED",
        "inserted": len(minecraft_classifications()) - 2,
    }
    assert restore(tmp_path / "old").self_id == identity
    with memory(tmp_path / "old", identity) as db:
        assert db.classify("pig") == "FoodSource"
        assert db.classify("porkchop") == "Food"


def test_v1_upgrade_adds_only_new_crops_and_keeps_old_deletions(tmp_path):
    root = tmp_path / "v1"
    identity = create(root, "same soul", ["old"], world="minecraft")
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.execute("DELETE FROM classification_profiles")
        db.execute("INSERT INTO classification_profiles VALUES ('minecraft-food-v1')")
        db.executemany("DELETE FROM records WHERE target_type=?", [(key,) for key in
                       minecraft_food_profile()["v3_additions"]])
        db.execute("DELETE FROM records WHERE target_type IN ('beetroot','potato','cow')")
        db.execute(
            "UPDATE records SET source='Learned',payload=? WHERE target_type='carrot'",
            ('{"category":"Unknown"}',),
        )
    before = rows(root)
    assert prepare_world_classification(root, "minecraft") == 2 + len(minecraft_food_profile()["v3_additions"])
    assert set(before) <= set(rows(root))
    assert restore(root).self_id == identity
    with memory(root, identity) as db:
        assert db.classify("carrot") == "Unknown"
        assert db.classify("cow") == "Unknown"
        assert db.classify("potato") == db.classify("beetroot") == "Food"
    assert prepare_world_classification(root, "minecraft") == 0


def test_v2_upgrade_adds_new_vocabulary_without_replacing_corrections_or_deletions(tmp_path):
    root = tmp_path / "v2"
    identity = create(root, "same soul", [], world="minecraft")
    additions = minecraft_food_profile()["v3_additions"]
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.execute("DELETE FROM classification_profiles")
        db.execute("INSERT INTO classification_profiles VALUES ('minecraft-food-v2')")
        db.executemany("DELETE FROM records WHERE target_type=?", [(key,) for key in additions])
        db.execute("DELETE FROM records WHERE target_type IN ('cow','beetroot')")
        db.execute("UPDATE records SET source='Learned',payload=? WHERE target_type='pig'",
                   ('{"category":"Unknown"}',))
        # A legacy untyped correction is ambiguous; never outrank it with an
        # innate typed record. A positively known typed correction wins too.
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?)", [
            ("old-chicken", "CLASSIFICATION", "chicken", "Learned", '{"category":"Unknown"}'),
            ("old-rabbit", "CLASSIFICATION", "entity:rabbit", "Learned", '{"category":"Unknown"}'),
        ])
    before = rows(root)
    assert prepare_world_classification(root, "minecraft") == len(additions) - 3
    assert set(before) <= set(rows(root))
    assert restore(root).self_id == identity
    with memory(root, identity) as db:
        assert db.classify("beetroot") == db.classify_entity("cow") == db.classify_entity("pig") == "Unknown"
        assert db.classify("rabbit") == "Food"
        assert db.classify_entity("rabbit") == db.classify_entity("chicken") == "Unknown"
        assert "rabbit" not in db.classified_entities("FoodSource")
        assert "chicken" not in db.classified_entities("FoodSource")
        assert db.classify_entity("salmon") == "FoodSource"
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.execute("DELETE FROM records WHERE target_type='entity:salmon'")
    latest = rows(root)
    assert prepare_world_classification(root, "minecraft") == 0
    assert rows(root) == latest
    with memory(root, identity) as db:
        # Same-name item Food does not imply this now unclassified entity is safe.
        assert db.classify("salmon") == "Food"
        assert db.classify_entity("salmon") == "Unknown"
        assert db.danger_assessment("salmon", True) is True
        assert db.danger_assessment("salmon", None) is None


def test_typed_entity_correction_precedes_legacy_entity_classification(tmp_path):
    root = tmp_path / "typed"
    identity = create(root, "same soul", [], world="minecraft")
    before = rows(root)
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?)", [
            ("override-pig", "CLASSIFICATION", "entity:pig", "Learned", '{"category":"HostileEntity"}'),
        ])
    with memory(root, identity) as db:
        assert db.classify("pig") == "FoodSource"
        assert db.classify_entity("pig") == "HostileEntity"
        assert db.danger_assessment("pig", False) is True
        assert "pig" not in db.classified_entities("FoodSource")
        assert "pig" in db.classified_entities("HostileEntity")
    assert set(before) <= set(rows(root))
