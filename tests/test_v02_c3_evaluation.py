"""C3 checks on temporary, stopped copies only; no server, model or real waiting."""

import asyncio
import json
import shutil
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import uuid4

import pytest

import relay_v02.state as events
from relay_v02.backup import publish, restore_bundle
from relay_v02.memory import memory
from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.runtime import start
from relay_v02.storage import create, exclusive, restore
from test_v02_a2 import until
from test_v02_b3_runtime_respawn import transition


@pytest.fixture
def census():
    from tools import v02_stage_c

    return v02_stage_c


def fingerprints(path):
    return {
        p.relative_to(path): sha256(p.read_bytes()).digest() for p in path.rglob("*") if p.is_file()
    }


def test_cpu_first_window_reads_checkpoints_and_backs_up_on_the_existing_path(tmp_path, census):
    async def exercise():
        root, backups = tmp_path / "self", tmp_path / "backups"
        identity = create(root, "never report this private Soul", ["private note"])
        stop, ready = asyncio.Event(), asyncio.Future()
        body, backend = SurvivalWorld(threat=0), MockBackend()
        worker = asyncio.create_task(
            start(
                root, backend, body, stop, ready.set_result, backup_options={"directory": backups}
            )
        )
        try:
            session = await asyncio.wait_for(ready, 2)
            await until(lambda: len(session.individual.continuity.recent()) == 2)
            await until(
                lambda: all(
                    session.memory.inspect(f"{session.session_id}:{e['event_id']}")
                    for e in session.individual.continuity.recent()
                )
            )
            # Accelerate only the fixture clock; use the actual saver and Runtime.
            for virtual_s in range(5, 301, 5):
                if virtual_s == 180:
                    for change in ("DIED", "RESTORED"):
                        await session.perception.wait_through(transition(body, change))
                await session.perception.wait_through(body.publish())
                if virtual_s in (60, 120, 180, 240):
                    await session.persistence._cycle(None, periodic=True)
            assert session.individual.generation == 5
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)
        return root, backups, identity

    root, backups, identity = asyncio.run(exercise())
    copy = shutil.copytree(root, tmp_path / "snapshot")
    before = fingerprints(copy), fingerprints(backups)
    row = census.report(copy, backups=backups)
    assert (fingerprints(copy), fingerprints(backups)) == before
    assert row["kind"] == "OFFLINE_RETAINED_WINDOW" and row["mvp"] == "NOT_EVALUATED"
    assert row["generation"] == 6
    assert (
        row["backup_inventory"],
        row["daily_bundles_present"],
        row["manual_bundles_present"],
    ) == (
        "COUNTED",
        1,
        0,
    )
    (window,) = row["windows"]
    assert window["deaths"] == window["body_restores"] == 1
    assert window["selected_count"] == window["physical_completed"] == 2
    assert window["terminals_by_skill"] == {"EAT": {"SUCCESS": 1}, "REST": {"SUCCESS": 1}}
    assert row["retained_experiences"] == row["records"]["EXPERIENCE"] == 4
    assert row["missing_retained"] == row["mismatched_retained"] == 0
    assert row["latest_retained_lookup"]["status"] == "MATCHED"
    assert row["one_offline_latest_skill_lookup"] is None  # This is not L2 retrieval evidence.
    assert "private" not in json.dumps(row)
    (bundle,) = (backups / identity).iterdir()
    separate = shutil.copytree(copy, tmp_path / "restore-only")
    assert restore_bundle(separate, bundle) == 2
    after = census.report(separate)
    assert after["retained_experiences"] == 2 and after["missing_retained"] == 0
    assert after["windows"][0]["deaths"] == 0
    assert (fingerprints(copy), fingerprints(backups)) == before


def test_retained_death_intervals_do_not_span_sessions_or_invent_missing_history(
    tmp_path, monkeypatch, census
):
    root = tmp_path / "sample"
    create(root, "Soul", [])
    state = restore(root)
    stamp = [datetime(2026, 12, 19, tzinfo=UTC)]
    monkeypatch.setattr(events, "now", lambda: stamp[0].isoformat())
    monkeypatch.setattr(events.Continuity, "max_events", 6)
    a, b = str(uuid4()), str(uuid4())
    c = state.continuity
    c.session_started(a)

    def body(session, kind, epoch, sec):
        stamp[0] += timedelta(seconds=sec)
        c.record(
            session, kind, "Perception", dict(target="self", body_epoch=epoch, frame_sequence=epoch)
        )

    body(a, "BODY_DIED", 1, 2)
    body(a, "BODY_RESTORED", 2, 1)
    body(a, "BODY_DIED", 3, 6)
    c.session_started(b)
    body(b, "BODY_RESTORED", 2, 1)
    body(b, "BODY_DIED", 3, 5)
    with exclusive(root), memory(root, state.self_id) as db:
        state.save(db, state.snapshot())
    row = census.report(root)
    assert row["discarded_events"] == 1
    left, right = row["windows"]
    assert not left["session_start_retained"] and left["first_death_s"] is None
    assert left["death_to_death_s"] == [7] and left["restored_to_death_s"] == [6]
    assert right["session_start_retained"] and right["first_death_s"] == 6
    assert right["death_to_death_s"] == [] and right["restored_to_death_s"] == [5]
    assert row["missing_retained"] == 5  # retained records were not materialized as Memory


def test_backwards_wall_time_is_not_an_elapsed_measurement(census):
    now = datetime(2026, 12, 19, tzinfo=UTC)
    rows = [
        dict(
            session_id="session",
            event_type="SESSION_STARTED",
            sequence=1,
            accepted_at=now.isoformat(),
            payload={},
        ),
        dict(
            session_id="session",
            event_type="BODY_DIED",
            sequence=2,
            accepted_at=(now - timedelta(seconds=2)).isoformat(),
            payload={},
        ),
    ]
    result = census._window(rows)
    assert result["deaths"] == 1 and result["recorded_span_s"] is None
    assert result["first_death_s"] is result["death_to_death_s"] is None


def test_outcomes_are_recorded_and_not_inferred_from_snapshots(census):
    def item(skill, operation, outcome, sequence):
        return dict(
            session_id="session",
            event_type="RUN_ENDED",
            sequence=sequence,
            accepted_at="2026-12-19T00:00:00+00:00",
            payload=dict(
                skill_id=skill,
                operation=operation,
                outcome=outcome,
                reason="NO_OBSERVATION",
                after={"hunger": 20, "at_step": 1},
            ),
        )

    result = census._window(
        [
            item("MOVE", "MOVE", "UNKNOWN", 1),
            item("REST", "REST", None, 2),
            item("ATTACK", "ATTACK", "FAILED", 3),
            item("COMMUNICATE", "CHAT", "SUCCESS", 4),
            item("PICK", "EAT", "SUCCESS", 5),
            item("EAT_FOOD", "EAT", "SUCCESS", 6),
            item("EAT", {"invalid": "operation"}, "SUCCESS", 7),
        ]
    )
    assert result["physical_completed"] == 1
    assert result["physical_outcomes"] == {
        "UNKNOWN": 1,
        "UNEXECUTED_OR_CANCELLED": 1,
        "FAILED": 1,
    }
    assert result["terminals_by_skill"]["COMMUNICATE"] == {"SUCCESS": 1}


def test_readback_separates_missing_mismatched_and_intact_memory(tmp_path, census):
    root = tmp_path / "sample"
    self_id = create(root, "Soul", [])
    state = restore(root)
    session = str(uuid4())
    c = state.continuity
    c.session_started(session)
    with exclusive(root), memory(root, self_id) as db:
        for epoch, kind in enumerate(("BODY_DIED", "BODY_RESTORED", "BODY_DIED"), 1):
            c.record(
                session,
                kind,
                "Perception",
                dict(target="self", body_epoch=epoch, frame_sequence=epoch),
            )
        db._store(c.history[-3])
        wrong = dict(c.history[-2], accepted_at="2026-12-17T02:00:00+00:00")
        db._store(wrong)
        state.save(db, state.snapshot())
    before = fingerprints(root)
    row = census.report(root)
    assert row["retained_experiences"] == 3 and row["records"]["EXPERIENCE"] == 2
    assert row["missing_retained"] == row["mismatched_retained"] == 1
    assert row["latest_retained_lookup"]["status"] == "MISSING"
    assert fingerprints(root) == before


@pytest.mark.parametrize(
    "fault",
    [
        "active_lock",
        "runtime.sock",
        "launcher.sock",
        "restore.incomplete",
        "memory.sqlite3-wal",
        "memory.sqlite3-shm",
        "memory.sqlite3-journal",
        "linked_soul",
        "linked_save",
        "foreign_db",
    ],
)
def test_census_rejects_ambiguity_instead_of_reporting_empty(tmp_path, fault, census):
    root = tmp_path / "sample"
    create(root, "Soul", [])
    if fault == "active_lock":
        with exclusive(root), pytest.raises(ValueError, match="offline"):
            census.report(root)
        return
    if fault in ("linked_soul", "linked_save"):
        path = root / ("soul.txt" if fault == "linked_soul" else "save_a.json")
        path.symlink_to(path.rename(tmp_path / "elsewhere"))
    elif fault == "foreign_db":
        (root / "memory.sqlite3").unlink()
        foreign = tmp_path / "foreign"
        create(foreign, "Another Soul", [])
        shutil.copyfile(foreign / "memory.sqlite3", root / "memory.sqlite3")
    else:
        (root / fault).symlink_to(tmp_path / "not-present")
    with pytest.raises(ValueError):
        census.report(root)


def test_inventory_counts_daily_and_manual_in_shared_limit(tmp_path, census):
    root, backups = tmp_path / "self", tmp_path / "backups"
    identity = create(root, "Soul", [])
    state = restore(root)

    def inventory(path):
        r = census.report(root, backups=path)
        return r["backup_inventory"], r["daily_bundles_present"], r["manual_bundles_present"]

    assert inventory(None) == ("NOT_REQUESTED", None, None)
    assert inventory(backups) == ("UNAVAILABLE", None, None)
    base = backups / identity
    (base / ".writing-fixture").mkdir(parents=True)
    assert inventory(backups) == ("COUNTED", 0, 0)
    for day in range(1, 8):
        publish(state, backups, day=f"202612{day:02d}")
    for manual in (1, 2):
        publish(state, backups, day="20261207", kind="manual")
        assert inventory(backups) == ("COUNTED", 7 - manual, manual)


@pytest.mark.parametrize("fault", ["foreign", "linked", "missing", "sidecar", "marker"])
def test_bad_published_bundle_reports_unknown_not_smaller_healthy_count(tmp_path, fault, census):
    root, backups = tmp_path / "self", tmp_path / "backups"
    identity = create(root, "Soul", [])
    state = restore(root)
    publish(state, backups, day="20261219")
    bad = backups / identity / publish(state, backups, kind="manual", day="20261219")
    if fault == "foreign":
        doc = json.loads((bad / "self.json").read_text())
        (bad / "self.json").write_text(json.dumps(doc | {"self_id": str(uuid4())}))
    elif fault == "linked":
        (bad / "self.json").unlink()
        (bad / "self.json").symlink_to(root / "self.json")
    elif fault == "missing":
        (bad / "save.json").unlink()
    else:
        name = "memory.sqlite3-wal" if fault == "sidecar" else "restore.incomplete"
        (bad / name).symlink_to(tmp_path / "not-present")
    before = fingerprints(backups)
    row = census.report(root, backups=backups)
    assert row["backup_inventory"] == "UNAVAILABLE"
    assert row["daily_bundles_present"] is row["manual_bundles_present"] is None
    assert fingerprints(backups) == before


def test_cyclic_optional_backup_path_does_not_abort_the_census(tmp_path, census):
    root, loop = tmp_path / "self", tmp_path / "loop"
    create(root, "Soul", [])
    loop.symlink_to(loop.name)
    report = census.report(root, backups=loop)
    assert report["generation"] == 1 and report["backup_inventory"] == "UNAVAILABLE"
    assert report["daily_bundles_present"] is report["manual_bundles_present"] is None


def test_operator_entry_point_reads_copy_and_fails_closed(tmp_path, monkeypatch, capsys, census):
    root = tmp_path / "sample"
    create(root, "Soul", [])
    monkeypatch.setattr(sys, "argv", ["v02_stage_c.py", str(root)])
    assert census.main() == 0
    assert json.loads(capsys.readouterr().out)["generation"] == 1
    with exclusive(root):
        assert census.main() == 2
    out, err = capsys.readouterr()
    assert not out and "offline" in err
