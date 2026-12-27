"""Danger knowledge is a read-only projection, not learned species aggression."""

import sqlite3

from relay_v02.memory import memory
from relay_v02.storage import create


def records(root):
    with sqlite3.connect(root / "memory.sqlite3") as db:
        return db.execute("SELECT * FROM records ORDER BY id").fetchall()


def test_known_danger_and_registry_hint_preserve_corrections(tmp_path):
    root = tmp_path / "self"
    identity = create(root, "fixture", [], world="minecraft")
    with sqlite3.connect(root / "memory.sqlite3") as db:
        db.executemany("INSERT INTO records VALUES (?,?,?,?,?)", [
            ("learned-a", "CLASSIFICATION", "strange_alpha", "Learned", '{"category":"HostileEntity"}'),
            ("learned-b", "CLASSIFICATION", "strange_beta", "Learned", '{"category":"Unknown"}'),
            ("learned-c", "CLASSIFICATION", "strange_gamma", "Learned", '{"category":"FoodSource"}'),
        ])
    before = records(root)
    with memory(root, identity) as db:
        assert db.danger_known("zombie")
        assert db.danger_known("zombie", False)
        assert db.danger_known("strange_alpha", None)
        assert not db.danger_known("strange_beta", True)
        assert not db.danger_known("strange_gamma", True)
        assert db.danger_known("strange_delta", True)
        assert not db.danger_known("strange_delta", False)
        assert not db.danger_known("strange_delta", None)
        assert not db.danger_known("strange_delta", 1)
        for unknown in (None, "unknown", "entity", "player", "display Name"):
            assert not db.danger_known(unknown, True)
        assert db.classify("strange_delta") == "Unknown"
    assert records(root) == before
