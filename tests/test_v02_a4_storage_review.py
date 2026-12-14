"""Regression witnesses for the A4 unreadable-save-slot fix."""

import errno
import json
from uuid import uuid4

import pytest

from relay_v02 import storage
from relay_v02.memory import memory


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "self"
    storage.create(path, "模擬", [])
    return path


def test_unreadable_directory_in_either_slot_cannot_block_other_generation(root):
    state = storage.restore(root)
    with memory(root, state.self_id) as db:
        state.save(db, state.snapshot())
    # Exercise the unreadable first slot as well as the initially missing case.
    (root / "save_a.json").unlink()
    (root / "save_a.json").mkdir()
    fallback = storage.restore(root)
    assert fallback.current == "save_b.json" and fallback.generation == 2
    assert fallback.unreadable_slots == {"save_a.json"}
    with memory(root, fallback.self_id) as db, pytest.raises(IsADirectoryError):
        fallback.save(db, fallback.snapshot())
    assert (root / "save_a.json").is_dir()
    assert storage.restore(root).generation == 2


@pytest.mark.parametrize("error", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("later", ["own-newer", "foreign", "gone"])
def test_unreadable_alternate_never_overwritten_without_identity_and_age_check(
    root, monkeypatch, error, later
):
    initial = storage.restore(root)
    old = (root / "save_a.json").read_bytes()
    alternate = root / "save_b.json"
    data = initial.snapshot()  # a newer generation than the readable A
    if later == "foreign":
        data["self_id"] = str(uuid4())
    alternate.write_text(json.dumps(data))
    original = alternate.read_bytes()
    read = storage.read_json

    def deny(path):
        if path == alternate:
            raise OSError(error, "injected local disk error")
        return read(path)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "read_json", deny)
        restored = storage.restore(root)
        assert restored.generation == 1 and restored.unreadable_slots == {"save_b.json"}

        class NoCommit:
            def commit(self):
                pytest.fail("uncertain target was not checked before committing Memory")

        with pytest.raises(OSError):
            restored.save(NoCommit(), restored.snapshot())
    assert alternate.read_bytes() == original and (root / "save_a.json").read_bytes() == old

    if later == "gone":
        alternate.unlink()
        with memory(root, restored.self_id) as db:
            restored.save(db, restored.snapshot())
        assert restored.unreadable_slots == set() and storage.restore(root).generation == 2
    else:
        message = "foreign Save Point" if later == "foreign" else "newer Save Point"
        with pytest.raises(ValueError, match=message):
            restored.save(NoCommit(), restored.snapshot())
        assert alternate.read_bytes() == original and (root / "save_a.json").read_bytes() == old
        if later == "foreign":
            with pytest.raises(ValueError, match="foreign Save Point"):
                storage.restore(root)
        else:
            assert storage.restore(root).generation == 2


def test_no_save_point_stops_and_metadata_io_is_not_treated_as_an_old_slot(root, monkeypatch):
    real = storage.read_json

    def only_metadata(path):
        if path.name in ("save_a.json", "save_b.json"):
            raise OSError(errno.EIO, "both slots unreadable")
        return real(path)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "read_json", only_metadata)
        with pytest.raises(ValueError, match="no valid Save Point"):
            storage.restore(root)

    def only_slots(path):
        if path.name == "self.json":
            raise PermissionError("identity unavailable")
        return real(path)

    monkeypatch.setattr(storage, "read_json", only_slots)
    with pytest.raises(PermissionError, match="identity unavailable"):
        storage.restore(root)
