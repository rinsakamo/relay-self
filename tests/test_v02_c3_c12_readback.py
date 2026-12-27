"""Current C1/C2 CPU evidence read through the normal stopped-copy C3 entry."""

import asyncio
import json
import sys

import pytest

from relay_v02.plugins import MockBackend, SurvivalWorld
from relay_v02.storage import create
from test_v02_a2 import until
from test_v02_b1_stop import events, started
from test_v02_b2_live_move import make_body, shelter_sample
from test_v02_c2_dream import BEFORE, DreamBackend, RestBody
from test_v02_c2_question import ANSWER, QuestionBackend
from tools.v02_stage_c import main, report


def stopped_sample(root, backend, body):
    async def exercise():
        stop, worker, session = await started(root, backend, body)
        try:
            await until(lambda: events(session, "RUN_ENDED"))
            (run,) = events(session, "RUN_ENDED")
            return run, session.session_id
        finally:
            stop.set()
            await asyncio.wait_for(worker, 3)

    run, session_id = asyncio.run(exercise())
    sample = report(root)
    assert sample["mvp"] == "NOT_EVALUATED"
    assert sample["generation"] == 2 and sample["missing_retained"] == 0
    assert sample["windows"][-1]["session"] == session_id
    return run, sample, sample["windows"][-1]


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("progress", "OBSERVED_PROGRESS"),
        ("arrival", "OBSERVED_ARRIVAL"),
        ("blocked", "NO_OBSERVED_PROGRESS"),
    ],
)
def test_c3_retains_distinct_c1_return_reasons(tmp_path, monkeypatch, mode, reason):
    root = tmp_path / "self"

    def readback(row):
        x = row.snapshot.position.x
        # The shorter remaining route removes urgency without claiming arrival.
        return shelter_sample(
            row,
            remaining=1.05 - x,
            present=mode == "arrival" and x > 0.8,
            ticks=100 if x > 0.8 else 900,
        )

    child, body = make_body(root, monkeypatch, route=readback)
    child.mode = mode
    run, sample, window = stopped_sample(root, MockBackend(), body)
    assert run["reason"] == reason and body.journal.ready() and child.process_returncode == 0
    assert window["return_terminal_reasons"] == {reason: 1}
    assert window["question_terminal_reasons"] == {}
    assert window["physical_completed"] == 1
    assert "grounded_return" in sample["unmeasured"]


@pytest.mark.parametrize("valid", [False, True])
def test_c3_counts_c2_recorded_registration_without_implying_learning(tmp_path, valid):
    root = tmp_path / "self"
    create(root, "fixture", [])
    backend = QuestionBackend(finish="stop" if valid else "length")
    run, sample, window = stopped_sample(root, backend, SurvivalWorld(health=20, bread=0, apple=0))
    reason = "QUESTION_REGISTERED" if valid else "NO_QUESTION_RESULT"
    assert run["reason"] == reason and len(backend.requests) == 1
    assert window["question_terminal_reasons"] == {reason: 1}
    assert window["return_terminal_reasons"] == {} and window["physical_completed"] == 0
    assert sample["records"].get("QUESTION", 0) == int(valid)
    assert sample["missing_retrieval_indexes"] == []
    assert sample["one_offline_latest_skill_lookup"] is None  # No attributed skill experience to probe.
    assert ANSWER["result"]["question"] not in json.dumps(sample, ensure_ascii=False)



@pytest.mark.parametrize(
    ("model_result", "reason"),
    [
        ("change", "DREAM_REVIEWED"),
        ("unchanged", "DREAM_UNCHANGED"),
        ("partial", "NO_DREAM_RESULT"),
        ("unpresented", "DREAM_REJECTED"),
    ],
)
def test_c3_reads_short_dream_terminal_without_model_text(
    tmp_path, monkeypatch, capsys, model_result, reason,
):
    root = tmp_path / "self"
    create(root, "fixture", ["私が見た足場を頼りに戻る。", "暗い森では余裕を持つ。"])
    backend = DreamBackend(result=model_result)
    run, _, _ = stopped_sample(root, backend, RestBody(resting=1))
    assert run["reason"] == reason and len(backend.requests) == 1

    monkeypatch.setattr(sys, "argv", ["v02_stage_c.py", str(root)])
    assert main() == 0
    output = capsys.readouterr().out
    sample = json.loads(output)
    window = sample["windows"][-1]
    assert window["dream_terminal_reasons"] == {reason: 1}
    assert window["question_terminal_reasons"] == {} and window["physical_completed"] == 0
    assert BEFORE not in output
    assert "understanding_changes" not in output and "dream_evaluated_ids" not in output
    assert "understanding_used" in sample["unmeasured"] and sample["mvp"] == "NOT_EVALUATED"


def test_adjacent_move_and_unrecognized_reason_cannot_alias_known_labels():
    from tools.v02_stage_c import _window

    def row(seq, skill, goal, target, reason, operation=None):
        return {
            "sequence": seq,
            "event_type": "RUN_ENDED",
            "session_id": "option-fixture",
            "accepted_at": "2026-12-19T00:00:00+00:00",
            "payload": {
                "operation": operation or ("THINK" if skill in ("QUESTION", "DREAM") else skill),
                "skill_id": skill,
                "goal_id": goal,
                "target": target,
                "outcome": "SUCCESS",
                "reason": reason,
            },
        }

    payload = _window(
        [
            row(2, "MOVE", "exploration:INSPECT:self", "step:9", "OBSERVED_ARRIVAL"),
            row(3, "QUESTION", "hunger:SATISFY_HUNGER:self", "self", "private evidence text"),
            row(4, "DREAM", "rest:RECOVER:self", "rest:3", "private evidence text"),
            row(5, "DREAM", "rest:RECOVER:self", "rest:3", "DREAM_REVIEWED", "REST"),
        ]
    )
    assert payload["return_terminal_reasons"] == {}
    assert payload["question_terminal_reasons"] == {"OTHER": 1}
    assert payload["dream_terminal_reasons"] == {"OTHER": 1}
    assert "private evidence text" not in str(payload)


def test_c3_reports_current_body_skills_and_home_without_inventing_action():
    from datetime import UTC, datetime, timedelta

    from tools.v02_stage_c import _window

    start = datetime(2026, 12, 19, tzinfo=UTC)
    def row(seq, kind, payload):
        return dict(sequence=seq, event_type=kind, session_id="fixture",
                    accepted_at=(start+timedelta(seconds=seq)).isoformat(), payload=payload)
    def end(seq, skill, operation, reason, outcome, *, goal="other", target="private"):
        return row(seq, "RUN_ENDED", dict(skill_id=skill, operation=operation,
                    reason=reason, outcome=outcome, goal_id=goal, target=target))

    sample = _window([
        row(1, "SESSION_STARTED", {}), row(2, "SELECTED", {}),
        end(3,"DIG","DIG","OBSERVED_DIG","SUCCESS"),
        end(4,"TABLE_CRAFT","TABLE_CRAFT","OBSERVED_TABLE_CRAFT","UNKNOWN"),
        end(5,"MOVE","MOVE","DESTINATION_BLOCKED","FAILED",
            goal="route:RETURN_HOME:self",target="place:4:10:64:20"),
        # Composite and L2 never inflate concrete Body activity.
        end(6,"EAT_FOOD","EAT","OBSERVED_CONSUMPTION","SUCCESS"),
        end(7,"QUESTION","THINK","QUESTION_REGISTERED","SUCCESS"),
        row(10,"SELECTED", {}),
    ])
    assert sample["physical_outcomes"] == {"FAILED": 1}
    assert sample["body_terminals_by_skill"] == {
        "DIG":{"SUCCESS":1},"TABLE_CRAFT":{"UNKNOWN":1},"MOVE":{"FAILED":1},
    }
    assert sample["home_return_terminal_reasons"] == {"DESTINATION_BLOCKED":1}
    assert sample["max_retained_selected_interval_s"] == 8
    assert "private" not in str(sample) and "place:4" not in str(sample)
