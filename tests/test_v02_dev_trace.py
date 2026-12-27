import asyncio
import json
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from relay_v02 import dev_trace as trace
from relay_v02.llama_backend import BUILD, CONTEXT, LlamaBackend
from relay_v02.perception import Frame, State
from relay_v02.plugins import MockWorldBody, Ref
from relay_v02.think import QuestionInput


class LocalReply:
    def __init__(self, data, status=200):
        self.data, self.status = data, status

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, _):
        return json.dumps(self.data, ensure_ascii=False).encode("utf-8")


class LocalHTTP:
    calls = []
    failure = None

    def __init__(self, host, port, timeout):
        if (host, port) != ("127.0.0.1", 18888) or timeout not in (8, 25):
            raise ValueError("unexpected destination")
        self.timeout = timeout

    def request(self, method, path, body=None, headers=None):
        if self.timeout != (25 if path == "/v1/chat/completions" else 8):
            raise ValueError("unexpected request-specific timeout")
        self.path, self.body = path, body
        if self.failure == "write" and path == "/v1/chat/completions":
            raise OSError("test no write: do not emit this string")
        self.calls.append((method, path, body, headers))

    def close(self):
        pass

    def getresponse(self):
        if self.path == "/props":
            return LocalReply(dict(
                build_info=BUILD, model_alias="fixture", total_slots=1,
                default_generation_settings=dict(n_ctx=CONTEXT),
                credential="never-record-this-management-body",
            ))
        if self.path == "/v1/models":
            return LocalReply(dict(data=[dict(id="fixture")]))
        if self.path == "/slots":
            return LocalReply([dict(n_ctx=CONTEXT, is_processing=False)])
        req = json.loads(self.body)
        if self.path == "/apply-template":
            return LocalReply({"prompt": "自前の試験:prompt:"})
        if self.path == "/tokenize":
            content = req["content"]
            prefix = [{"id": 1, "piece": "head"}]
            if not content.endswith(":"):
                prefix.append({"id": 2, "piece": content[-1]})
            return LocalReply({"tokens": prefix})
        if self.path != "/v1/chat/completions":
            raise AssertionError(self.path)
        if self.failure == "status":
            return LocalReply({"secret": "do-not-dump-error-body"}, status=503)
        is_select = req["max_tokens"] == 1
        text = "A" if is_select else "テスト上の打ち切り"
        reason = "stop" if is_select else "length"
        msg = dict(role="assistant", content=text)
        return LocalReply(dict(
            model="fixture", choices=[dict(index=0, message=msg, finish_reason=reason)],
            usage=dict(prompt_tokens=12, completion_tokens=1),
        ))


def read(folder):
    return [json.loads(line) for line in (folder / "api-trace.jsonl").read_text().splitlines()]


def find(rows, event):
    return [r["data"] for r in rows if r["event"] == event]


def new_backend():
    return LlamaBackend("http://127.0.0.1:18888", "fixture")


class Diagnostic(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        LocalHTTP.calls = []
        LocalHTTP.failure = None
        self.enterContext(patch("relay_v02.llama_backend.HTTPConnection", LocalHTTP))

    async def test_runtime_end_to_end(self):
        await self._runtime_end_to_end()

    async def test_explicit_long_trace_budget_end_to_end(self):
        await self._runtime_end_to_end(trace_max_bytes=512 * 1024 * 1024)

    async def test_explicit_extended_30min_trace_budget_end_to_end(self):
        await self._runtime_end_to_end(trace_max_bytes=768 * 1024 * 1024)

    async def _runtime_end_to_end(self, **trace_options):
        stop = asyncio.Event()
        world = MockWorldBody()
        hunger, bread = 3, 1

        def states():
            return (
                State("BodyHealth", 20), State("BodyHunger", hunger),
                State("Inventory", bread, "bread"), State("Inventory", 0, "apple"),
            )

        def eat(target):
            nonlocal hunger, bread
            if target != "bread":
                return False
            hunger, bread = 20, 0
            return True

        world.states = states
        world.handlers["EAT"] = eat

        def ready(session):
            def ended(event):
                payload = event["payload"]
                if event["event_type"] == "RUN_ENDED" and payload["skill_id"] == "EAT":
                    stop.set()
            session.individual.continuity.subscribe(ended)

        folder = self.dir / "fresh"
        async with asyncio.timeout(3):
            outcome = await trace.start_traced_trial(
                folder, lambda *_: (new_backend(), world), stop, ready,
                isolated_local_fixture=True, **trace_options,
            )
        self.assertTrue(outcome)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "api-trace.jsonl").stat().st_mode), 0o600)
        rows = read(folder)
        self.assertEqual(find(rows, "trace.open")[0]["max_bytes"],
                         trace_options.get("trace_max_bytes", 64 * 1024 * 1024))
        self.assertEqual([r["index"] for r in rows], list(range(1, len(rows) + 1)))
        original = [(method, path, data) for method, path, data, _ in LocalHTTP.calls]
        archived = [(a["method"], a["path"], a["body_utf8"].encode()
                     if a["body_utf8"] is not None else None) for a in find(rows, "http.attempt")]
        self.assertEqual(archived, original)
        sent = next(e for e in find(rows, "http.written") if e["path"] == "/v1/chat/completions")
        self.assertEqual(sent["phase"], "runtime")
        compiled = next(e for e in find(rows, "context.result") if e["decision_id"] == sent["decision_id"])
        self.assertIn("EAT", compiled["candidates"])
        chosen = next(e for e in find(rows, "cognition.result") if e["decision_id"] == sent["decision_id"])
        self.assertEqual(chosen["selected_skill"], "EAT")
        linked = next(e for e in find(rows, "execution.apply") if e["decision_id"] == sent["decision_id"])
        self.assertEqual(linked["skill"], "EAT")
        executed = next(e for e in find(rows, "continuity.event") if e["event_type"] == "RUN_ENDED")
        self.assertEqual(executed["payload"]["run_id"], linked["ref"]["run_id"])
        self.assertEqual(find(rows, "world.receipt")[0]["ref"], linked["ref"])
        self.assertTrue(find(rows, "perception.input"))
        self.assertTrue(find(rows, "schema.goal"))
        self.assertTrue(find(rows, "capability.options"))
        self.assertGreater(find(rows, "runtime.final_save")[0]["generation"], 1)
        self.assertTrue(find(rows, "trace.close")[0]["complete"])
        self.assertNotIn("never-record-this-management-body", (folder / "api-trace.jsonl").read_text())
        self.assertTrue(all("headers" not in a for a in find(rows, "http.attempt")))
        self.assertFalse(world.connected)
        tool = Path(__file__).resolve().parents[1] / "tools/trace_to_evidence.py"
        joined = subprocess.run(
            [sys.executable, "-B", str(tool), str(folder / "api-trace.jsonl")],
            check=True, capture_output=True, text=True,
        )
        report = json.loads(joined.stdout)
        self.assertEqual(report["ordinary_l1_coverage"], "complete", joined.stderr)
        self.assertEqual(report["decisions"][0]["selected"], "EAT")
        self.assertEqual(report["runs"][0]["decision_id"], sent["decision_id"])
        self.assertEqual(report["windows"], [])
        print(f"trace event census: {len(rows)}; HTTP writes: {len(original)}")

    async def test_once_gate_and_scope(self):
        folder = self.dir / "blocked"
        with self.assertRaises(ValueError):
            await trace.start_traced_trial(folder, lambda *_: None, asyncio.Event(), lambda _: None)
        self.assertFalse(folder.exists())
        existing = self.dir / "exists"
        existing.mkdir(mode=0o700)
        with self.assertRaises(FileExistsError):
            await trace.start_traced_trial(existing, lambda *_: None, asyncio.Event(), lambda _: None,
                                           isolated_local_fixture=True)
        self.assertFalse(LocalHTTP.calls)

    async def test_invalid_trace_budget_has_no_trial_or_writes(self):
        for i, amount in enumerate((False, True, 0, 64.0*1024*1024,
                                    64*1024*1024-1, 768*1024*1024+1, None)):
            folder = self.dir / f"invalid-{i}"
            with self.assertRaisesRegex(ValueError, "trace budget"):
                await trace.start_traced_trial(
                    folder, lambda *_: None, asyncio.Event(), lambda _: None,
                    isolated_local_fixture=True, trace_max_bytes=amount,
                )
            self.assertFalse(folder.exists())
        self.assertFalse(LocalHTTP.calls)

    def test_no_write_of_private_input_or_overrun(self):
        folder = self.dir / "test"
        folder.mkdir(mode=0o700)
        sink = trace._Trace(folder, max_bytes=2048)
        token = trace._ACTIVE.set(sink)
        try:
            trace.emit("example.too_large", body_utf8="a" * 4096)
            frame = Frame("self", "session", 4, 0, (), speech=("third-party-secret-example",))
            trace.frame_in(frame)
            trace.emit("http.attempt", body_utf8="should-never-capture-after-privacy", sensitive=True)
        finally:
            trace._ACTIVE.reset(token)
            self.assertFalse(sink.close())
        rows = read(folder)
        end = find(rows, "trace.close")[0]
        self.assertFalse(end["complete"])
        self.assertTrue(end["privacy_blocked"])
        self.assertEqual(end["drop_reasons"], {"file_or_row_limit": 1, "unexpected_player_or_speech": 2})
        raw = (folder / "api-trace.jsonl").read_text()
        self.assertNotIn("third-party-secret-example", raw)
        self.assertNotIn("should-never-capture-after-privacy", raw)
        self.assertLessEqual(len(raw.encode()), 2048)

    def test_production_catalog_recorded_once_without_internal_index_or_frame_loss(self):
        from relay_v02.prerequisites import ProductionCatalog, ProductionRule

        folder = self.dir / "catalog"
        folder.mkdir(mode=0o700)
        sink = trace._Trace(folder)
        token = trace._ACTIVE.set(sink)
        try:
            first = ProductionCatalog((ProductionRule("r:1", "TABLE_CRAFT", "cookie", (("wheat", 2),)),))
            second = ProductionCatalog((ProductionRule("r:2", "TABLE_CRAFT", "torch", (("stick", 1),)),))
            for seq, catalog in enumerate((first, first, None, second, second), 1):
                frame = Frame("self", "session", seq, 0, (), production_catalog=catalog)
                trace.frame_in(frame)
        finally:
            trace._ACTIVE.reset(token)
            self.assertTrue(sink.close())
        rows = read(folder)
        catalogs = find(rows, "perception.production_catalog")
        self.assertEqual([row["revision"] for row in catalogs], [1, 2])
        self.assertEqual([row["rules"][0]["product"] for row in catalogs], ["cookie", "torch"])
        frames = find(rows, "perception.input")
        self.assertEqual([row["frame"]["production_catalog"] for row in frames],
                         [{"revision": 1}, {"revision": 1}, None, {"revision": 2}, {"revision": 2}])
        self.assertTrue(find(rows, "trace.close")[0]["complete"])
        self.assertNotIn('"by_product"', (folder / "api-trace.jsonl").read_text())

    async def test_http_failed_and_no_send_are_distinct_from_truncated_think(self):
        folder = self.dir / "direct"
        folder.mkdir(mode=0o700)
        sink = trace._Trace(folder)
        token = trace._ACTIVE.set(sink)
        try:
            b = new_backend()
            with trace.scope(phase="backend_check"):
                await b.connect()
            p = json.dumps({"profile": "THINK_QUESTION", "test": "問題"})
            q = QuestionInput(Ref("self", "session", "run", "req"), "g", 1, 2, p)
            with trace.scope(phase="runtime", decision_id="not-sent", profile="THINK_QUESTION"):
                handle = b.begin_question(q, admit=lambda: False)
            self.assertEqual(await handle.reply, "")
            with trace.scope(phase="runtime", decision_id="truncated", profile="THINK_QUESTION"):
                handle = b.begin_question(q)
            self.assertEqual(await handle.reply, "")
            self.assertTrue(handle.confirmed)
            LocalHTTP.failure = "write"
            with trace.scope(phase="calibration", decision_id="failed", profile="THINK_QUESTION"):
                handle = b.begin_question(q)
            with self.assertRaises(OSError):
                await handle.reply
        finally:
            trace._ACTIVE.reset(token)
            self.assertTrue(sink.close())
        rows = read(folder)
        posts = [a for a in find(rows, "http.attempt") if a["path"] == "/v1/chat/completions"]
        self.assertEqual([a["decision_id"] for a in posts], ["truncated", "failed"])
        self.assertEqual([a["phase"] for a in posts], ["runtime", "calibration"])
        emitted = [e for e in find(rows, "http.written") if e["path"] == "/v1/chat/completions"]
        self.assertEqual([e["decision_id"] for e in emitted], ["truncated"])
        self.assertEqual(find(rows, "generation.blocked")[0]["decision_id"], "not-sent")
        self.assertEqual(next(r for r in find(rows, "http.response")
                              if r["path"] == "/v1/chat/completions")["finish_reason"], "length")
        self.assertEqual(find(rows, "http.error")[0]["decision_id"], "failed")
        self.assertNotIn("do not emit this string", (folder / "api-trace.jsonl").read_text())


if __name__ == "__main__":
    # Does not need pytest, network, Java, Node, or Gemma.
    unittest.main()
