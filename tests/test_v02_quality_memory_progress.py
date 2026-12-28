"""Historical objective progress stays separate from physical outcome and authority."""
import json
from dataclasses import replace

from relay_v02.llama_think import dream_payload
from relay_v02.memory import memory
from relay_v02.survival import FOOD_RESERVE_GOAL
from relay_v02.think import parse_dream
from test_v02_dream_experience_context import create_context
from test_v02_dream_experience_memory import SCOPE, event


def sample(*, outcome="UNKNOWN", reason="DESTINATION_LIMIT", stage="APPROACH_UNFINISHED", after=0):
    evidence = dict(native_session="native-fixture", segments=1, after=12,
                    stopped_route={"observed_sequence": 12, "cell": [4, 64, 5]},
                    move_stop_reason="TIME_LIMIT")
    row = event(target="subject:12345:56789", outcome=outcome, reason=reason, evidence=evidence)
    row["payload"].update(goal_id="exploration:OPEN_VIEW:self", motive_refs=[FOOD_RESERVE_GOAL],
                          before_sequence=4, after_sequence=12,
                          purpose_progress=[dict(goal_id=FOOD_RESERVE_GOAL, stage=stage,
                                                before_count=0, after_count=after, outcome=outcome,
                                                reason=reason, subject_kind="rabbit")])
    return row


def test_purpose_progress_retrieved_and_reviewed_by_normal_dream(tmp_path):
    limited = sample()
    success = sample(outcome="SUCCESS", reason="DESTINATION_ARRIVED", stage="APPROACH_REACHED")
    with memory(tmp_path, "self", seed={}) as db:
        for row in (limited, success):
            db._store(row, SCOPE)
        db.commit()
    with memory(tmp_path, "self") as db:
        past = db.retrieve_historical(replace(SCOPE, session_id="now"), "view")
        assert len(past) == 2
        facts = {x.outcome: x.view()["purpose_progress"][0] for x in past}
        assert facts["UNKNOWN"]["stage"] == "APPROACH_UNFINISHED"
        assert facts["SUCCESS"]["stage"] == "APPROACH_REACHED"
        assert all(x["before_count"] == x["after_count"] == 0 for x in facts.values())
        assert all(x["basis"] == "PAST_MATCHED_OBSERVATION_CURRENT_UNVERIFIED" for x in facts.values())
        assert all(x["subject_kind"] == "rabbit" for x in facts.values())
        assert all(x["goal_id"] == FOOD_RESERVE_GOAL for x in facts.values())
        context, cap, candidate, ref = create_context()
        cap.memory = db
        bound = context.compile_dream(candidate, ref, 4096)
        prompt = dream_payload(bound, model="fixture", max_tokens=256)
        data = json.loads(prompt["messages"][1]["content"])
        assert len(data["experiences"]) == 2
        for value in data["experiences"].values():
            assert value["facts"]["purpose_progress"] == [facts[value["outcome"]]]
            assert value["epistemic_status"] == "REMEMBERED"
            assert value["scope_relationship"] == "PAST_SESSION_CURRENT_WORLD_BODY_UNKNOWN"
        assert "12345:56789" not in json.dumps(data) and "native-fixture" not in json.dumps(data)
        answer = json.dumps({"result": {"evaluated_ids": [], "evaluated_experience_refs": list(data["experiences"]),
                                         "changes": [{"op": "ADD", "lenses": ["WORLD"],
                                                      "epistemic_status": "REMEMBERED", "text": "Earlier rabbit approach reached one target; another ended at its time limit. No food quantity increased; current access is unknown."}]}})
        parsed = parse_dream(bound, answer)
        assert parsed is not None
        assert db.review_dream_experiences(tuple(row for _, row in bound.experience_refs), ref.session_id, 2)
        assert db.dream_candidates(ref.session_id, 2) == ()


def test_unknown_not_promoted_without_exact_progress_evidence(tmp_path):
    missing = sample()
    missing["payload"]["native_evidence"].pop("stopped_route")
    wrong_goal = sample()
    wrong_goal["payload"]["motive_refs"] = []
    invented = sample(stage="ACQUIRED", after=1)
    wrong_count = sample(after=1)
    hold = sample(reason="HOLD")
    offscope = sample()
    accepted = sample(outcome="SUCCESS", reason="DESTINATION_ARRIVED", stage="ACQUIRED", after=1)
    with memory(tmp_path, "self", seed={}) as db:
        for row in (missing, wrong_goal, invented, wrong_count, hold, accepted):
            db._store(row, SCOPE)
        db._store(offscope, replace(SCOPE, self_id="foreign"))
        found = db.retrieve(SCOPE, "view")
        assert len(found) == 1 and found[0].view()["purpose_progress"][0]["after_count"] == 1
        assert found[0].outcome == "SUCCESS"
        assert db.dream_candidates("review", 0)[0].facts


def test_actual_runtime_move_purpose_experience_can_reach_sleep_dream(tmp_path, monkeypatch):
    """CPU Runtime MOVE terminals -> saved Memory -> ordinary simulated SLEEP/DREAM."""
    import asyncio
    import os
    import shutil
    from pathlib import Path

    from relay_v02.storage import create, restore
    from test_v02_a2 import until
    from test_v02_b1_stop import events, started
    from test_v02_dream_experience_runtime import run_sleep
    from test_v02_frontier_revisit_purpose import ReviewTrace
    from test_v02_quality_progress import TravelWorld

    async def case():
        capture = os.getenv("QUALITY_DREAM_CAPTURE")
        archive = Path(capture) if capture else tmp_path
        trained = archive / "trained"
        if not trained.exists():
            create(trained, "食料を確保したい。経験を振り返ってよい方法を考える。", [])
            model, body = ReviewTrace(choose="MOVE"), TravelWorld()
            stop, worker, session = await started(trained, model, body, explore_regions=True)
            try:
                for count in range(1, 4):
                    if count > 1:
                        await session.perception.wait_through(body.update())
                    await until(lambda: len(events(session, "RUN_ENDED")) == count)
                ends = events(session, "RUN_ENDED")
                assert len(ends) == 3 and all(e["outcome"] == "SUCCESS" for e in ends)
                assert all(e.get("purpose_progress") for e in ends)
            finally:
                stop.set()
                await asyncio.wait_for(worker, 3)
        snapshot = restore(trained)
        with memory(trained, snapshot.self_id) as db:
            prior = db.dream_candidates("before-dream-review", snapshot.generation)
            assert len(prior) == 2 and all(dict(row.facts).get("purpose_progress") for row in prior)
        scratch = tmp_path / "sleep-replay"
        shutil.copytree(trained, scratch)
        reply_file = archive / "response.json"
        answer = json.loads(reply_file.read_text()) if reply_file.exists() else None
        result = await run_sleep(scratch, monkeypatch, archive / ("replay-issued.json" if answer else "issued.json"),
                                 "normal" if answer else "noop", answer)
        assert len(result["ends"]) == len(result["requests"]) == 1
        prompt = json.loads(result["requests"][0]["messages"][1]["content"])
        assert len(prompt["experiences"]) == 2
        assert all(row["facts"]["purpose_progress"] for row in prompt["experiences"].values())
        assert all(row["outcome"] == "SUCCESS" for row in prompt["experiences"].values())
        assert all(stage["before_count"] == stage["after_count"] for row in prompt["experiences"].values()
                   for stage in row["facts"]["purpose_progress"])
        assert set(result["ends"][0]["dream_reviewed_experience_ids"]) == {r.record_id for r in prior}
        after = restore(scratch)
        with memory(scratch, after.self_id) as db:
            remaining = db.dream_candidates("after-dream-save", after.generation)
            assert not {r.record_id for r in prior} & {r.record_id for r in remaining}
        if answer:
            (archive / "replay-result.json").write_text(json.dumps({
                "DREAM": result["ends"], "understanding": after.understanding.entries,
                "remaining_dream_experiences": [row.view() for row in remaining],
            }, ensure_ascii=False, indent=2))

    asyncio.run(case())
