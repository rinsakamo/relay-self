import copy
import unittest

from trace_to_evidence import convert


def example():
    w0 = dict(http_id="c", path="/v1/chat/completions", method="POST", phase="calibration",
              profile="DECISION", decision_id=None, run_id=None)
    w1 = dict(w0, http_id="w1", phase="runtime", decision_id="d1")
    ref = dict(run_id="r1", session_id="s", request_id="rq")
    return [
        ("trace.open", {}),
        ("http.written", w0),
        ("http.response", dict(w0, status=200, finish_reason="stop")),
        ("runtime.ready", dict(session_id="s")),
        ("context.result", dict(decision_id="d1", profile="DECISION", compile_seq=42,
                                goals=[dict(goal_id="walk", sequence=40, strength=0.07)],
                                candidates={"A": {"skill": {"skill_id": "MOVE"}}, "B": "DEFER"},
                                look_seq=41)),
        ("http.written", dict(w1, raw_body="SECRET-MUST-NOT-PROPAGATE")),
        ("http.response", dict(w1, status=200, finish_reason="stop")),
        ("cognition.result", dict(decision_id="d1", profile="DECISION", status="SELECTED",
                                 selected="A", selected_skill="MOVE")),
        ("execution.apply", dict(decision_id="d1", ref=ref, skill="MOVE", operation="MOVE",
                                target="place:12:-9:68:-46", target_source="LOOK",
                                target_observation_seq=41)),
        ("world.receipt", dict(ref=ref, operation="MOVE", target="place:12:-9:68:-46",
                              receipt=dict(reason="DESTINATION_ARRIVED", outcome="SUCCESS", sequence=58))),
        ("continuity.event", dict(event_type="RUN_ENDED", source="Execution", event_id="evt",
                                 session_id="s", payload=dict(run_id="r1", request_id="rq",
                                skill_id="MOVE", outcome="SUCCESS", reason="DESTINATION_ARRIVED",
                                native_evidence=dict(segments=8), after_sequence=58))),
        ("runtime.stop_requested", {}),
        ("runtime.final_save", dict(generation=6)),
        ("runtime.finished", dict(status="WINDOW_LIMIT")),
        ("trace.close", dict(complete=True, dropped=0)),
    ]


def envelope(cases):
    return [(i, dict(index=i, t_ns=i*10**9, event=k, data=d))
            for i, (k, d) in enumerate(cases, 1)]


class ConverterTests(unittest.TestCase):
    def test_known_move_without_claiming_wal_parts(self):
        out = convert(envelope(example()))
        self.assertEqual(out["warnings"], [])
        self.assertEqual(out["ordinary_l1_coverage"], "complete")
        self.assertEqual(out["completion_writes_observed"], dict(calibration=1, runtime=1))
        self.assertEqual(out["duration_s"], 8.0)
        self.assertEqual(out["cleanup_duration_s"], 2.0)
        self.assertEqual(out["windows"], [])
        self.assertEqual(out["decisions"][0]["selected"], "MOVE")
        self.assertEqual(out["decisions"][0]["candidates"], ["MOVE","DEFER"])
        self.assertEqual(out["decisions"][0]["look_seq_in_prompt"], 41)
        self.assertIsNone(out["runs"][0]["parts"])
        self.assertEqual(out["runs"][0]["native_segment_count"], 8)
        self.assertEqual(out["runs"][0]["world_receipts"][0]["observation_sequence"], 58)
        self.assertTrue(out["shutdown"]["self_final_save"])
        self.assertNotIn("SECRET-MUST-NOT-PROPAGATE", str(out))

    def test_missing_write_never_implies_no_send(self):
        rows = envelope(example())
        del rows[5]  # Deliberately keep the original gap in the index.
        out = convert(rows)
        self.assertEqual(out["ordinary_l1_coverage"], "partial")
        self.assertEqual(out["decisions"], [])
        self.assertTrue(any("missing index" in x for x in out["warnings"]))
        self.assertTrue(any("response without recorded write" in x for x in out["warnings"]))

    def test_missing_terminal_marker_keeps_partial(self):
        out = convert(envelope(example()[:-1]))
        self.assertEqual(out["ordinary_l1_coverage"], "partial")
        self.assertIn("trace incomplete, missing close, or dropped rows", out["warnings"])

    def test_mismatched_response_cannot_claim_finish(self):
        events = copy.deepcopy(example())
        events[6][1]["decision_id"] = "another"
        out = convert(envelope(events))
        self.assertTrue(any("response identity/time mismatch" in x for x in out["warnings"]))

    def test_mismatched_receipt_request_id_cannot_attach(self):
        events = copy.deepcopy(example())
        events[9][1]["ref"] = dict(events[9][1]["ref"], request_id="another")
        out = convert(envelope(events))
        self.assertIsNone(out["runs"][0]["world_receipts"])
        self.assertTrue(any("receipt request ID" in x for x in out["warnings"]))

    def test_stops_timing_before_final_save(self):
        without_stop = [x for x in example() if x[0] != "runtime.stop_requested"]
        out = convert(envelope(without_stop))
        self.assertEqual(out["duration_basis"], "runtime_finished_includes_cleanup")
        self.assertEqual(out["ordinary_l1_coverage"], "partial")

    def test_wal_segments_join_only_exact_part_of_same_move(self):
        rows = example()
        rows[10:10] = [
            ("world.move_settled", dict(ref=dict(run_id="r1", session_id="s", request_id="rq:part:0"),
                 index=0, obs_seq=54, outcome="SUCCESS", reason="OBSERVED_PROGRESS", target="place:12:-9:68:-46")),
            ("world.move_settled", dict(ref=dict(run_id="r1", session_id="s", request_id="other:part:1"),
                 index=1, obs_seq=56, outcome="SUCCESS", reason="OBSERVED_PROGRESS", target="place:12:-9:68:-46")),
        ]
        out = convert(envelope(rows))
        self.assertEqual([(p["index"], p["obs_seq"]) for p in out["runs"][0]["parts"]], [(0,54)])
        self.assertTrue(any("settlement not joined" in x for x in out["warnings"]))

    def test_control_released_pose_unknown_is_not_settled_progress(self):
        rows = example()
        rows[10:10] = [("world.move_pose_unknown", dict(
            ref=dict(run_id="r1", session_id="s", request_id="rq:part:0"),
            index=0, obs_seq=54, outcome="UNKNOWN", reason="DESTINATION_UNCONFIRMED",
            target="place:12:-9:68:-46"))]
        out = convert(envelope(rows))
        self.assertEqual(out["runs"][0]["parts"][0]["status"], "RETIRED_UNKNOWN")
        self.assertEqual(out["runs"][0]["parts"][0]["outcome"], "UNKNOWN")

    def test_no_ready_no_runtime(self):
        events = [x for x in example() if x[0] != "runtime.ready"]
        with self.assertRaisesRegex(ValueError, "runtime.ready"):
            convert(envelope(events))

    def test_l2_finish_and_registration_are_distinct(self):
        events = example()
        rq = dict(http_id="q1", path="/v1/chat/completions", method="POST", phase="runtime",
                  profile="THINK_QUESTION", decision_id="d2", run_id="r1")
        events[10:10] = [
            ("context.result", dict(decision_id="d2", profile="THINK_QUESTION")),
            ("http.written", rq),
            ("http.response", dict(rq, status=200, finish_reason="length")),
            ("cognition.result", dict(decision_id="d2", profile="THINK_QUESTION", status="INVALID")),
        ]
        out = convert(envelope(events))
        q = out["l2"][0]
        self.assertEqual((q["http_status"], q["finish_reason"], q["outcome"]), (200,"length","INVALID"))
        self.assertEqual(q["runtime_outcome"], "SUCCESS")


if __name__ == "__main__":
    unittest.main()
