"""C3 retained-window census of a stopped copy. No Runtime, writes, or trial verdict."""

import argparse
import fcntl
import json
import os
import sqlite3
import stat
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from time import perf_counter_ns

from relay_v02.backup import BACKUP_NAME, BUNDLE, NORMAL, RESTORE_MARKER, SIDECARS
from relay_v02.decision import HOME_GOAL, Schema
from relay_v02.memory import RETRIEVED_LIMIT, ExperienceScope, Memory
from relay_v02.menu import MENU_OPERATIONS
from relay_v02.state import require, valid_time
from relay_v02.storage import read_json, restore, versioned

EXPERIENCE = {"RUN_ENDED", "BODY_DIED", "BODY_RESTORED"}
PHYSICAL = {"EAT", "REST", "ATTACK", "MOVE", "BRACE"}
# A separate current-C census, retaining the original B-only metric above.
# Count concrete Body Run labels only, not parent routines, decisions, or
# THINK results. This is a historical readback, not a new physical proof.
BODY_SKILLS = PHYSICAL | {
    "LOOK", "DIG", "ACQUIRE", "DROP", "SLEEP", "CRAFT", "PLACE",
    "USE", "UNUSE", "SOW", "HARVEST", "PREPARE_HAND", "TILL",
} | MENU_OPERATIONS
HOME_RETURN_REASONS = (
    "DESTINATION_ARRIVED", "DESTINATION_BLOCKED", "DESTINATION_TARGET_LOST",
    "DESTINATION_UNCONFIRMED", "DESTINATION_NO_PROGRESS", "DESTINATION_INTERRUPTED",
    "DESTINATION_LIMIT", "STALE_TARGET", "STALE_BINDING", "HOLD",
)
RETURN_REASONS = (
    "OBSERVED_PROGRESS",
    "OBSERVED_ARRIVAL",
    "NO_OBSERVED_PROGRESS",
    "TARGET_LOST",
    "STALE_TARGET",
)
QUESTION_REASONS = (
    "QUESTION_REGISTERED",
    "NO_QUESTION_RESULT",
    "UNMATCHED_THINK",
    "QUESTION_REGISTRATION_REJECTED",
    "CANCELLED",
)
DREAM_REASONS = (
    "DREAM_REVIEWED",
    "DREAM_UNCHANGED",
    "DREAM_NOT_STARTED",
    "NO_DREAM_RESULT",
    "DREAM_REJECTED",
    "UNMATCHED_THINK",
    "CANCELLED",
)
BUSY_MARKERS = (*SIDECARS, *("world.sqlite3" + s for s in ("-wal", "-shm", "-journal")),
                RESTORE_MARKER, "runtime.sock", "launcher.sock")


def _file(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "not a regular copied file")
    return info


@contextmanager
def _offline(root):
    require(root.is_dir() and root.resolve(strict=True) == root, "not an offline directory copy")
    lock = root / "self.lock"
    locked = os.path.lexists(lock)
    with ExitStack() as scope:
        if locked:
            pin = _file(lock)
            fd = os.open(lock, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            scope.callback(os.close, fd)
            require(os.path.samestat(pin, os.fstat(fd)), "offline copy lock changed")
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ValueError("active Self is not an offline copy") from exc
        _check_stopped(root)
        for name in NORMAL:
            path = root / name
            if not name.startswith("save_") or os.path.lexists(path):
                _file(path)
        yield
        _check_stopped(root)
        require(
            os.path.samestat(pin, lock.lstat()) if locked else not os.path.lexists(lock),
            "offline copy lock changed",
        )


def _check_stopped(root):
    require(
        not any(os.path.lexists(root / name) for name in BUSY_MARKERS),
        "use a stopped, consolidated offline copy",
    )


def _checkpoint(state):
    """Bind the retained document, not authorization or World provenance."""
    value = (
        state.self_id,
        state.soul.version,
        state.generation,
        state.continuity.export(),
        state.understanding.export(),
    )
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _window(rows):
    times = [datetime.fromisoformat(row["accepted_at"]) for row in rows]
    monotone = all(a <= b for a, b in zip(times, times[1:]))
    anchored = rows[0]["event_type"] == "SESSION_STARTED"
    deaths, repeat_deaths = [], []
    resumed = None
    restores, selected = 0, 0
    physical = Counter()
    terminals, body_terminals = defaultdict(Counter), defaultdict(Counter)
    selected_times = []
    home_reasons = Counter()
    return_reasons, question_reasons, dream_reasons = Counter(), Counter(), Counter()
    for row, stamp in zip(rows, times):
        kind = row["event_type"]
        if kind == "BODY_DIED":
            if resumed is not None and monotone:
                repeat_deaths.append((stamp - resumed).total_seconds())
            deaths.append(stamp)
            resumed = None
        elif kind == "BODY_RESTORED":
            resumed = stamp
            restores += 1
        elif kind == "SELECTED":
            selected += 1
            selected_times.append(stamp)
        elif kind == "RUN_ENDED":
            event = row["payload"]
            outcome = event["outcome"] or "UNEXECUTED_OR_CANCELLED"
            terminals[event["skill_id"]][outcome] += 1
            # The ordinary PICK and its parent EAT_FOOD can carry operation
            # EAT as well. Count only the concrete Run, never all three.
            skill = event["skill_id"]
            operation = event.get("operation")
            concrete = (
                operation == skill
                or operation is None
                and skill == "BRACE"
                and row.get("source") == "Reflex"
            )
            if concrete and skill in PHYSICAL:
                physical[outcome] += 1
            if concrete and skill in BODY_SKILLS:
                body_terminals[skill][outcome] += 1
            # Display the saved labels, not a new witness of the action, World, or model.
            reason = event.get("reason")
            if (
                skill == operation == "MOVE" and event.get("goal_id") == HOME_GOAL
                and isinstance(event.get("target"), str) and event["target"].startswith("place:")
            ):
                home_reasons[reason if reason in HOME_RETURN_REASONS else "OTHER"] += 1
            if (
                skill == operation == "MOVE"
                and event.get("target") == "shelter"
                and event.get("goal_id") == Schema.rules["ReturnMargin"][0]
            ):
                return_reasons[reason if reason in RETURN_REASONS else "OTHER"] += 1
            elif skill == "QUESTION" and operation == "THINK":
                question_reasons[reason if reason in QUESTION_REASONS else "OTHER"] += 1
            elif skill == "DREAM" and operation == "THINK":
                dream_reasons[reason if reason in DREAM_REASONS else "OTHER"] += 1
    return dict(
        session=rows[0]["session_id"],
        session_start_retained=anchored,
        first_sequence=rows[0]["sequence"],
        last_sequence=rows[-1]["sequence"],
        recorded_span_s=(times[-1] - times[0]).total_seconds() if monotone else None,
        first_death_s=(deaths[0] - times[0]).total_seconds()
        if deaths and anchored and monotone
        else None,
        deaths=len(deaths),
        body_restores=restores,
        death_to_death_s=[(b - a).total_seconds() for a, b in zip(deaths, deaths[1:])]
        if monotone
        else None,
        restored_to_death_s=repeat_deaths if monotone else None,
        selected_count=selected,
        max_retained_selected_interval_s=max(
            ((b-a).total_seconds() for a,b in zip(selected_times, selected_times[1:])), default=None,
        ) if monotone else None,
        body_terminals_by_skill={skill: dict(outcomes) for skill,outcomes in body_terminals.items()},
        home_return_terminal_reasons=dict(home_reasons),
        physical_outcomes=dict(physical),
        physical_completed=physical["SUCCESS"] + physical["FAILED"],
        terminals_by_skill={skill: dict(outcomes) for skill, outcomes in terminals.items()},
        return_terminal_reasons=dict(return_reasons),
        question_terminal_reasons=dict(question_reasons),
        dream_terminal_reasons=dict(dream_reasons),
    )


def _bundle_counts(backups, self_id):
    # Retention skips incomplete paths; an inventory cannot silently hide a damaged publish.
    if backups is None:
        return "NOT_REQUESTED", None, None
    root = backups.absolute()
    directory = root / self_id
    try:
        require(root.is_dir() and root.resolve(strict=True) == root)
        require(not directory.is_symlink() and directory.is_dir())
        counts = Counter()
        for bundle in directory.iterdir():
            if not BACKUP_NAME.fullmatch(bundle.name):
                continue
            require(not bundle.is_symlink() and bundle.is_dir())
            for name in BUNDLE:
                _file(bundle / name)
            _check_stopped(bundle)
            meta = read_json(bundle / "self.json")
            require(versioned(meta) and meta.get("self_id") == self_id)
            require(valid_time(meta.get("created_at")))
            counts[bundle.name.split("-")[1]] += 1
    except (OSError, ValueError, RecursionError):
        return "UNAVAILABLE", None, None
    return "COUNTED", counts["daily"], counts["manual"]


def _indexed_lookup(db, owner):
    names = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='index'"
    )}
    expected = {"experience_scope_topic_recent", "experience_owner_level_topic_recent"}
    missing = sorted(expected - names)
    if missing:
        return missing, None
    # One existing attributed row supplies a representative index key, not
    # a claim that this historical session is the current world.
    sample = db.execute("SELECT scope,topic FROM experience_index LIMIT 1").fetchone()
    if sample is None:
        return missing, None
    try:
        scope = ExperienceScope(*json.loads(sample[0]))
    except (ValueError, TypeError):
        return missing, {"status": "UNAVAILABLE_SCOPE"}
    if scope.self_id != owner:
        return missing, {"status": "UNAVAILABLE_SCOPE"}
    topic = sample[1]
    memory = Memory(db, owner)
    queries = {
        "exact": (memory._query(()), (scope.key, topic, RETRIEVED_LIMIT),
                  memory.retrieve, "experience_scope_topic_recent"),
        "historical": (memory._historical_query(()),
                       (scope.self_id, scope.level, topic, scope.session_id, RETRIEVED_LIMIT),
                       memory.retrieve_historical, "experience_owner_level_topic_recent"),
    }
    result = {"status": "MEASURED_OFFLINE_QUERY"}
    for name, (sql, params, retrieve, expected_index) in queries.items():
        plan = [row[-1] for row in db.execute("EXPLAIN QUERY PLAN " + sql, params)]
        indexed = any("SEARCH" in entry and expected_index in entry for entry in plan)
        bounded_plan = indexed and not any("SCAN" in entry or "TEMP B-TREE" in entry for entry in plan)
        if not bounded_plan:
            result[name] = {"indexed": False, "status": "UNQUALIFIED_PLAN"}
            continue
        started = perf_counter_ns()
        rows = retrieve(scope, topic)
        result[name] = {"indexed": True, "elapsed_ns": perf_counter_ns()-started, "returned": len(rows)}
    return missing, result


def _memory_census(state, retained):
    path = state.root / "memory.sqlite3"
    uri = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        require(
            db.execute("SELECT self_id,format_version FROM identity").fetchall()
            == [(state.self_id, 1)],
            "foreign Memory",
        )
        memory = Memory(db)
        counts = dict(db.execute("SELECT kind,count(*) FROM records GROUP BY kind"))
        missing = mismatched = 0
        lookup = None
        for event in retained:
            # This is the existing by-ID inspection path, not indexed L2 skill retrieval.
            started = perf_counter_ns()
            try:
                found = memory.inspect(f"{event['session_id']}:{event['event_id']}")
            except ValueError:
                status = "MISMATCHED"
            else:
                status = (
                    "MISSING"
                    if found is None
                    else "MATCHED"
                    if found == {"kind": "EXPERIENCE", "payload": event}
                    else "MISMATCHED"
                )
            lookup = {"status": status, "elapsed_ns": perf_counter_ns() - started}
            missing += status == "MISSING"
            mismatched += status == "MISMATCHED"
        missing_indexes, indexed_lookup = _indexed_lookup(db, state.self_id)
        return dict(
            sqlite_bytes=path.stat().st_size,
            records=counts,
            retained_experiences=len(retained),
            missing_retained=missing,
            mismatched_retained=mismatched,
            latest_retained_lookup=lookup,
            missing_retrieval_indexes=missing_indexes,
            one_offline_latest_skill_lookup=indexed_lookup,
        )


def _world_ledger_census(state):
    """Observe the consolidated physical ledger, not a new action verdict."""
    path = state.root / "world.sqlite3"
    if not os.path.lexists(path):
        return {"status": "NOT_PRESENT"}
    _file(path)
    uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        require(db.execute("SELECT self_id FROM identity").fetchall() == [(state.self_id,)],
                "foreign WorldBody ledger")
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require("moves" in names, "missing MOVE ledger")
        active = {table: dict(db.execute(f"SELECT state,count(*) FROM {table} GROUP BY state"))
                  for table in ("moves", "effects") if table in names}
        retired = []
        if "retired_operations" in names:
            retired = [dict(table=table, outcome=outcome, reason=reason, count=count)
                       for table, outcome, reason, count in db.execute(
                           "SELECT table_name,outcome,reason,count(*) FROM retired_operations "
                           "GROUP BY table_name,outcome,reason ORDER BY table_name,outcome,reason")]
        return dict(status="MEASURED_OFFLINE_LEDGER", active=active,
                    unresolved=sum(counts.get("PREPARED_UNRESOLVED", 0) for counts in active.values()),
                    retired_unknown=retired)


def report(root, *, backups=None):
    root = root.absolute()
    with _offline(root):
        restore_started = perf_counter_ns()
        state = restore(root)
        stopped_restore_read_ns = perf_counter_ns() - restore_started
        saved = read_json(root / state.current)
        prefix = saved.get("memory_checkpoint")
        # Older saves and malformed metadata do not attest a fenced checkpoint.
        if not (
            isinstance(prefix, dict)
            and prefix.get("status") in {"COMPLETE", "INCOMPLETE"}
            and all(
                type(prefix.get(k)) is int and prefix[k] >= 0
                for k in ("accepted", "written", "dropped")
            )
            and prefix["accepted"] == prefix["written"]
            and (prefix["dropped"] == 0) == (prefix["status"] == "COMPLETE")
        ):
            prefix = None
        else:
            prefix = {k: prefix[k] for k in ("status", "accepted", "written", "dropped")}
        history = state.continuity.history
        memory = _memory_census(state, [row for row in history if row["event_type"] in EXPERIENCE])
        inventory, daily, manual = _bundle_counts(backups, state.self_id)
        return dict(
            kind="OFFLINE_RETAINED_WINDOW",
            generation=state.generation,
            save_slot=state.current,
            unreadable_save_slots=sorted(state.unreadable_slots),
            checkpoint_digest=_checkpoint(state),
            discarded_events=state.continuity.sequence - len(history),
            windows=[
                _window(list(rows))
                for _, rows in groupby(history, key=lambda row: row["session_id"])
            ],
            **memory,
            world_ledger=_world_ledger_census(state),
            memory_checkpoint_session_prefix=prefix,
            stopped_restore_read_ns=stopped_restore_read_ns,
            backup_inventory=inventory,
            daily_bundles_present=daily,
            manual_bundles_present=manual,
            unmeasured=[
                "unretained_events",
                "actual_uptime",
                "decision_opportunities",
                "defer_under_threat",
                "grounded_return",
                "base_and_reserves",
                "l2_calls",
                "understanding_used",
                "l2_skill_retrieval",
                "save_cadence_and_latency",
                "restore_test",
                "resource_cleanup",
                "pc_console_overlap",
            ],
            mvp="NOT_EVALUATED",
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("copy", type=Path)
    parser.add_argument("--backups", type=Path)
    args = parser.parse_args()
    try:
        row = report(args.copy, backups=args.backups)
    except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
        print(f"C3 census unavailable: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(row, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
