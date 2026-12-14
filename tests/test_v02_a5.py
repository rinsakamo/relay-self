"""A5 contract checks with synthetic inputs and local protocol fixtures."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError

import pytest

from relay_v02 import gemma_dev as dev


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.test:80",
        "http://localhost:8080",
        "https://127.0.0.1:8080",
        "http://us:pw@127.0.0.1:8080",
        "http://127.0.0.1:8080/else",
        "http://127.0.0.1",
        "http://127.0.0.1:8080/?secret=x",
    ],
)
def test_only_pinned_loopback_target(endpoint):
    with pytest.raises(ValueError):
        dev.Backend(endpoint, "generated")


@pytest.fixture
def service():
    seen = []
    canned = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(
                (self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            )
            code, row = canned.pop(0)
            data = json.dumps(row).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", seen, canned
        finally:
            server.shutdown()
            worker.join(1)


def generated(answer="A", tokens=1, reasoning=None):
    return dict(
        choices=[
            dict(message=dict(content=answer, reasoning_content=reasoning), finish_reason="length")
        ],
        usage=dict(prompt_tokens=420, completion_tokens=tokens),
    )


def systemone(answer="A", tokens=0):
    return dict(
        answers={"decision": dict(type="choice", choice=answer)},
        usage=dict(input_tokens=421, output_tokens=tokens),
    )


def test_matching_inputs_and_different_wire_formats(service):
    endpoint, seen, canned = service
    canned += [(200, systemone()), (200, generated())]
    trial = dev.trial("pressure", 4, order=True, permute=True)
    entries = [dev.assess(dev.Backend(endpoint, mode), trial) for mode in dev.MODES]
    jev, gen = seen
    assert jev[0] == "/v1/systemone" and gen[0] == "/v1/chat/completions"
    state = jev[1]["state"]
    prompt = json.loads(gen[1]["messages"][-1]["content"])
    assert state == prompt["state"]
    assert list(jev[1]["questions"]["decision"]["criteria"].items()) == [
        tuple(item) for item in prompt["options"]
    ]
    assert "expected" not in state and gen[1]["reasoning_effort"] == "none"
    assert gen[1]["max_tokens"] == 1 and gen[1]["grammar"].startswith("root ::=")
    assert [row["reply"]["output_tokens"] for row in entries] == [0, 1]
    assert [row["chosen"] for row in entries] == [trial["options"]["A"]] * 2


@pytest.mark.parametrize(
    "mode,row,status",
    [
        ("systemone", systemone("Z"), "INVALID_IDENTIFIER"),
        ("systemone", systemone(tokens=1), "INVALID_RESPONSE"),
        ("generated", generated(" A"), "INVALID_IDENTIFIER"),
        ("generated", generated(tokens=2), "INVALID_RESPONSE"),
        ("generated", generated(reasoning="hidden"), "INVALID_RESPONSE"),
        ("generated", {"choices": []}, "INVALID_RESPONSE"),
    ],
)
def test_invalid_responses_are_not_defer(service, mode, row, status):
    endpoint, seen, canned = service
    canned.append((200, row))
    backend = dev.Backend(endpoint, mode)
    result = backend.select({}, {"A": "action", "B": "defer"}, "ja")
    assert result.status == status and result.identifier is None
    assert len(seen) == 1


def test_unsupported_is_not_fallback_and_empty_is_not_request(service):
    endpoint, seen, canned = service
    canned.append((501, {"error": "Native decision head unavailable"}))
    backend = dev.Backend(endpoint, "systemone")
    assert backend.select({}, {}, "ja").status == "NO_OPTIONS"
    assert backend.select({}, {"A": "action"}, "ja").status == "UNAVAILABLE"
    assert backend.select({}, {"A": "action"}, "ja").status == "UNAVAILABLE"
    assert len(seen) == 1 and seen[0][0] == "/v1/systemone"


def test_oversize_character_budget_skips_wire(service):
    endpoint, seen, _ = service
    result = dev.Backend(endpoint, "generated").select({"text": "あ" * 4096}, {"A": "one"}, "ja")
    assert result.status == "INPUT_OVER_BUDGET" and seen == []


def test_server_loss_is_unknown_and_not_automatically_retried(service):
    endpoint, seen, canned = service
    canned.append((503, {"error": "disconnected"}))
    result = dev.Backend(endpoint, "generated").select({}, {"A": "action"}, "ja")
    assert result.status == "TRANSPORT_UNKNOWN"
    assert len(seen) == 1


def test_candidate_count_labels_and_order_are_independently_counterbalanced():
    for size in dev.COUNTS:
        base = dev.trial("pressure", size)
        reverse = dev.trial("pressure", size, order=True)
        labels = dev.trial("pressure", size, permute=True)
        assert len(base["options"]) == size
        assert list(reverse["options"]) == list(base["options"])[::-1]
        assert list(labels["options"].values()) == list(base["options"].values())
        assert list(labels["options"]) != list(base["options"])
    assert dev.trial("conditional", 4, understood=True, condition=True)["expected"] == "SHELTER"
    assert dev.trial("conditional", 4, understood=True, condition=False)["expected"] == "FIELD"
    assert dev.trial("pick", 2, condition=False)["expected"] == "DEFER"


def test_representatives_and_question_paths_keep_finite_budget():
    plain = dev.trial("representative", 4, policy="score")
    supported = dev.trial("representative", 4, policy="representative")
    assert len(plain["options"]) == len(supported["options"]) == 4
    assert "EAT" not in plain["options"].values() and "EAT" in supported["options"].values()
    fetched = dev.trial("question", 4, policy="question_fetch")
    admitted = dev.trial("question", 4, policy="question_add_one")
    assert fetched["extra_discovered"] == ["EAT"] == admitted["extra_discovered"]
    assert set(fetched["options"].values()) == {"DEFER", "QUESTION"}
    assert set(admitted["options"].values()) == {"DEFER", "QUESTION", "EAT"}


def test_actual_latency_and_matched_clock_change_target_validity():
    class Chooser:
        mode = "generated"

        def select(self, state, candidates, lang):
            return dev.Reply("OK", next(iter(candidates)), 100, 1, 300)

    stimuli = (
        (0, {"danger": True, "shelter": True, "hunger": 20, "bread": 0}),
        (200, {"shelter": False}),
    )
    fast = dev.activity(Chooser(), 100, events=stimuli)
    actual = dev.activity(Chooser(), events=stimuli)
    assert fast["actions"] == 1 and fast["danger_delays_ms"] == [100]
    assert actual["stale_targets"] == 1 and actual["survived_ms"] == 1400
    assert actual["actions"] == 0


def test_preflight_checks_artifact_build_context_and_slots(tmp_path, monkeypatch):
    gguf = tmp_path / "fixture.gguf"
    gguf.write_bytes(b"GGUF-test-header-not-a-real-model")
    digest = dev.hashlib.sha256(gguf.read_bytes()).hexdigest()
    props = dict(
        model_path=str(gguf),
        build_info="b10874-fixture",
        total_slots=1,
        default_generation_settings={"n_ctx": 8192},
    )
    monkeypatch.setattr(
        dev, "wire", lambda base, path: props if path == "/props" else {"data": [{"id": "fixture"}]}
    )
    result = dev.preflight("http://127.0.0.1:8080", gguf, digest, "10874", 8192)
    assert result["gguf_sha256"] == digest
    with pytest.raises(ValueError, match="hash"):
        dev.preflight("http://127.0.0.1:8080", gguf, "0" * 64, "10874", 8192)
    with pytest.raises(ValueError, match="capacity"):
        dev.preflight("http://127.0.0.1:8080", gguf, digest, "10874", 4096)
    props["total_slots"] = 2
    with pytest.raises(ValueError, match="one serving slot"):
        dev.preflight("http://127.0.0.1:8080", gguf, digest, "10874", 8192)


def test_cli_fixture_export_never_calls_http_or_overwrites(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("fixture export touched network")

    monkeypatch.setattr(dev, "wire", forbidden)
    out = tmp_path / "fixtures"
    args = ["--fixtures", "--quick", "--out", str(out)]
    assert dev.main(args) == 0
    assert dev.main(args) == 2
    assert json.loads((out / "summary.json").read_text()) == {"status": "PLAN_ONLY", "requests": 0}


def test_batch_stops_after_unknown_transport_without_second_mode(tmp_path, monkeypatch):
    touched = []
    monkeypatch.setattr(dev, "preflight", lambda *args: {"mock": True})

    def lost(base, path, request):
        touched.append(path)
        raise TimeoutError

    monkeypatch.setattr(dev, "wire", lost)
    out = tmp_path / "hold"
    assert dev.main(["--gguf", "fixture.gguf", "--out", str(out), "--quick"]) == 2
    assert touched == ["/v1/systemone"]
    data = json.loads((out / "summary.json").read_text())
    assert data["status"] == "HOLD" and data["stopped_for_unknown_transport"]
    assert json.loads((out / "activities.json").read_text()) == []


def test_goal_representatives_reduce_virtual_delay_without_changing_stimuli():
    class Chooser:
        mode = "generated"

        def select(self, state, criteria, lang):
            chosen = next((key for key, desc in criteria.items() if "パン" in desc), None)
            return dev.Reply("OK", chosen or next(iter(criteria)), 100, 1, 100)

    same_stimulus = ((0, {"hunger": 4, "bread": 1, "danger": False, "shelter": True}),)
    score = dev.activity(Chooser(), 100, events=same_stimulus, policy="score")
    representative = dev.activity(Chooser(), 100, events=same_stimulus, policy="representative")
    assert score["hunger_delays_ms"][0] > representative["hunger_delays_ms"][0] == 100
    assert score["actions"] == representative["actions"] == 1


def _reply_for_request(path, request, *, valid=True):
    if path == "/v1/systemone":
        options = request["questions"]["decision"]["criteria"]
        return systemone(next(iter(options)) if valid else "?")
    options = json.loads(request["messages"][-1]["content"])["options"]
    return generated(options[0][0] if valid else "?")


@pytest.mark.parametrize("after_single_shot", [False, True])
def test_run_holds_if_one_mode_becomes_unavailable_after_first_success(
    tmp_path, monkeypatch, after_single_shot
):
    cases = list(dev.matrix(True))
    fail_at = len(cases) + 1 if after_single_shot else 2
    calls = {"/v1/systemone": 0, "/v1/chat/completions": 0}
    monkeypatch.setattr(dev, "preflight", lambda *args: {"mock": True})

    def changing_server(base, path, request):
        calls[path] += 1
        if path == "/v1/systemone" and calls[path] == fail_at:
            raise HTTPError(base + path, 501, "unavailable", None, None)
        return _reply_for_request(path, request)

    monkeypatch.setattr(dev, "wire", changing_server)
    out = tmp_path / "hold"
    assert dev.main(["--gguf", "fixture.gguf", "--out", str(out), "--quick"]) == 2
    data = json.loads((out / "summary.json").read_text())
    assert data["status"] == "HOLD"
    assert data["single_shot"]["systemone"]["all"]["valid"] > 0
    assert data["unavailable"]["systemone"].startswith("HTTP 501")
    assert calls["/v1/systemone"] == fail_at
    assert data["paired_coverage"]["activity_recorded"] == 0


def test_separate_valid_responses_do_not_count_as_a_valid_comparison_pair(tmp_path, monkeypatch):
    calls = {"/v1/systemone": 0, "/v1/chat/completions": 0}
    monkeypatch.setattr(dev, "preflight", lambda *args: {"mock": True})

    def disjoint(base, path, request):
        calls[path] += 1
        valid = calls[path] == (1 if path == "/v1/systemone" else 2)
        return _reply_for_request(path, request, valid=valid)

    monkeypatch.setattr(dev, "wire", disjoint)
    out = tmp_path / "unpaired"
    assert dev.main(["--gguf", "fixture.gguf", "--out", str(out), "--quick"]) == 2
    data = json.loads((out / "summary.json").read_text())
    assert data["status"] == "HOLD" and not data["unavailable"]
    assert all(data["single_shot"][mode]["all"]["valid"] == 1 for mode in dev.MODES)
    paired = data["paired_coverage"]
    assert paired["single_shot_recorded"] == paired["single_shot_expected"]
    assert paired["single_shot_both_valid"] == paired["activity_recorded"] == 0


def test_all_paired_evidence_keeps_smoke_valid(tmp_path, monkeypatch):
    monkeypatch.setattr(dev, "preflight", lambda *args: {"mock": True})
    monkeypatch.setattr(dev, "wire", lambda base, path, request: _reply_for_request(path, request))
    out = tmp_path / "paired"
    assert dev.main(["--gguf", "fixture.gguf", "--out", str(out), "--quick"]) == 0
    data = json.loads((out / "summary.json").read_text())
    assert data["status"] == "SMOKE_ONLY"
    paired = data["paired_coverage"]
    assert paired["single_shot_both_valid"] == paired["single_shot_expected"] > 0
    assert paired["activity_recorded"] == paired["activity_expected"] == 2


@pytest.mark.parametrize("policy", ["question_fetch", "question_add_one"])
def test_question_is_offered_while_shelter_blocked_and_no_direct_action(policy):
    class Chooser:
        mode = "generated"

        def select(self, state, criteria, lang):
            return dev.Reply("OK", next(iter(criteria)), 100, 1, 1)

    events = (
        (0, {"hunger": 14, "bread": 0, "danger": True, "shelter": False}),
        (500, {"shelter": True}),
    )
    run = dev.activity(Chooser(), 100, events=events, policy=policy, horizon_ms=1000)
    first = run["trace"][0]
    assert first["start_ms"] == 0
    assert list(first["options"].values()) == ["QUESTION", "DEFER"]
    assert not first["applied"]
    assert [row["chosen"] for row in run["trace"]].count("QUESTION") == 1
    assert run["actions"] == 1


def test_summary_character_count_matches_budgeted_generated_input(monkeypatch):
    sample = dev.trial("pick", 2, lang="ja", condition=True)
    actual = []

    def server(base, path, request):
        actual.append(request["messages"][-1]["content"])
        return _reply_for_request(path, request)

    monkeypatch.setattr(dev, "wire", server)
    backend = dev.Backend("http://127.0.0.1:8080", "generated")
    reported = dev.assess(backend, sample)
    assert reported["input_characters"] == len(actual[0]) < len(actual[0].encode())
    monkeypatch.setattr(dev, "INPUT_CHARS", reported["input_characters"])
    assert dev.assess(backend, sample)["reply"]["status"] == "OK"
    monkeypatch.setattr(dev, "INPUT_CHARS", reported["input_characters"] - 1)
    blocked = dev.assess(backend, sample)
    assert blocked["input_characters"] == reported["input_characters"]
    assert blocked["reply"]["status"] == "INPUT_OVER_BUDGET"
    assert len(actual) == 2


def test_full_run_omits_duplicate_fetch_only_activity_but_keeps_its_fixture(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(dev, "preflight", lambda *args: {"mock": True})
    monkeypatch.setattr(dev, "wire", lambda base, path, request: _reply_for_request(path, request))
    out = tmp_path / "paired-full"
    assert dev.main(["--gguf", "fixture.gguf", "--out", str(out)]) == 0
    summary = json.loads((out / "summary.json").read_text())
    assert summary["status"] == "RUN_RECORDED"
    assert summary["paired_coverage"]["activity_recorded"] == 10
    assert summary["paired_coverage"]["activity_expected"] == 10
    assert {
        (row["mode"], row["clock"], row["policy"]) for row in summary["activities"]
    } == {
        (mode, clock, policy)
        for mode in dev.MODES
        for clock in ("measured", "matched")
        for policy in ("unpressured", "score", "representative", "half", "question_add_one")
    }
    rows = [json.loads(line) for line in (out / "trials.jsonl").read_text().splitlines()]
    assert {row["mode"] for row in rows if row["policy"] == "question_fetch"} == set(dev.MODES)
