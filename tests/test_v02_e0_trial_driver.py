import asyncio
import json
from pathlib import Path

from e0_trial_driver import Audit
from relay_v02.broadcast import MockBroadcastWorld
from relay_v02.disclosure import SharedContext
from relay_v02.plugins import ChatReceipt
from relay_v02.storage import create, restore
from test_v02_e0_broadcast import SOUL, Proxy, close, first_world, running


class Cases(Proxy):
    def __init__(self):
        super().__init__()
        self.gate = None
        self.entered = asyncio.Event()

    async def reply(self, request):
        text = request.binding.speech.text
        if text in ("TIMEOUT", "CANCEL"):
            self.entered.set()
            await asyncio.Event().wait()
        if self.gate is not None:
            self.entered.set()
            await self.gate.wait()
            self.gate = None
        return await super().reply(request)


class Body(MockBroadcastWorld):
    async def send_chat(self, binding, text, ref):
        if binding.speech.text == "FAIL":
            return ChatReceipt(ref, binding, "REJECTED")
        return await super().send_chat(binding, text, ref)


async def scenario(root):
    sid = create(root, SOUL, [])
    origin = await first_world(root)
    grant = SharedContext(sid, restore(root).soul.version, (origin,))
    audit = Audit()
    mock = Body("same-room", grant)
    proxy = Cases()
    stop, task, s = await running(root, mock, proxy)
    audit.attach(s)
    try:
        # Ensure historical RUN_ENDED is in the ledger before first comment.
        assert any(e["session_id"] == origin[0] and e["event_type"] == "RUN_ENDED"
                   for e in s.individual.continuity.history)
        a = audit.submit(s, mock, "viewer-a", "repeat text", "first")
        assert await audit.wait(a) == "SENT"
        b = audit.submit(s, mock, "viewer-a", "repeat text", "same text/new sequence")
        assert await audit.wait(b) == "SENT"
        # Multiple comments while L2 is awaiting completion. The intermediate
        # can be superseded; this is not a DEFER or a failed reply.
        proxy.gate = asyncio.Event()
        proxy.entered.clear()
        c = audit.submit(s, mock, "viewer-a", "delayed", "delayed")
        await asyncio.wait_for(proxy.entered.wait(), 1)
        d = audit.submit(s, mock, "viewer-b", "overwritten", "no l1")
        await s.perception.wait_through(d.sequence)
        e = audit.submit(s, mock, "viewer-b", "latest", "newest")
        await s.perception.wait_through(e.sequence)
        proxy.gate.set()
        assert await audit.wait(c) == "SENT"
        assert await audit.wait(e) == "SENT"
        assert await audit.wait(d, seconds=.1) == "NO_L1"
        proxy.defer = True
        f = audit.submit(s, mock, "viewer-b", "defer", "defer")
        assert await audit.wait(f) == "DEFER"
        proxy.defer = False
        g = audit.submit(s, mock, "viewer-b", "FAIL", "failure")
        assert await audit.wait(g) == "FAILED"
        s.execution.cognition.inference_timeout = .05
        h = audit.submit(s, mock, "viewer-b", "TIMEOUT", "timeout")
        assert await audit.wait(h) == "TIMEOUT", h.row()
        s.execution.cognition.inference_timeout = 5
        proxy.entered.clear()
        i = audit.submit(s, mock, "viewer-b", "CANCEL", "cancel on shutdown")
        await asyncio.wait_for(proxy.entered.wait(), 2)
    finally:
        await close(stop, task)
    assert i.status() == "CANCELLED", i.row()
    # Same Self and room, new session. Sequence restarts; old rows cannot
    # match its new result even if identical text/target sequence.
    mock, proxy = Body("same-room", grant), Cases()
    stop, task, s2 = await running(root, mock, proxy)
    audit.attach(s2)
    try:
        j = audit.submit(s2, mock, "viewer-a", "repeat text", "restart")
        assert j.sequence == a.sequence and j.session_id != a.session_id
        assert await audit.wait(j) == "SENT"
    finally:
        await close(stop, task)
        audit.detach()
    report = audit.report()
    assert report["submitted"] == 10
    assert not report["issues"], report["issues"]
    assert report["counts"] == {"CANCELLED":1,"DEFER":1,"FAILED":1,"NO_L1":1,"SENT":5,"TIMEOUT":1}, report
    assert sum(x["count"] for x in report["fractions"].values()) == report["submitted"]
    return report


def test_cases(tmp_path):
    report=asyncio.run(scenario(tmp_path / "self"))
    (tmp_path / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    import argparse
    import tempfile
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        report=asyncio.run(scenario(Path(work) / "self"))
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(report["counts"])


def test_wrong_delivery_and_instrumentation_restoration(tmp_path):
    from dataclasses import replace
    from uuid import uuid4

    class WrongBody(Body):
        async def send_chat(self, binding, text, ref):
            return ChatReceipt(replace(ref, run_id=str(uuid4())), binding, "SENT")

    async def run():
        root = tmp_path / "self"
        sid = create(root, SOUL, [])
        grant = SharedContext(sid, restore(root).soul.version)
        body, proxy = WrongBody("studio", grant), Cases()
        stop, task, s = await running(root, body, proxy)
        audit = Audit()
        c = s.execution.cognition
        original = (c.decide, c.reply, body.send_chat)
        try:
            audit.attach(s)
            row = audit.submit(s, body, "viewer", "bad receipt", "wrong run")
            assert await audit.wait(row) == "TERMINAL_OTHER", row.row()
            assert not row.delivery
            assert audit.issues == [("delivery binding mismatch", s.session_id, row.sequence)]
            audit.detach(s.session_id)
            assert (c.decide, c.reply, body.send_chat) == original
            audit.attach(s)
            assert c.decide != original[0]
            audit.detach()
            assert (c.decide, c.reply, body.send_chat) == original
        finally:
            await close(stop, task)
            audit.detach()
    asyncio.run(run())


def test_duplicate_and_unmatched_defer_are_not_silently_counted():
    from types import SimpleNamespace

    from relay_v02.state import Continuity

    async def run():
        class ScriptCognition:
            latest = {}
            good = True
            async def decide(self):
                self.latest = dict(decision_id="same-id", status="DEFER", selected="B",
                                   presented={"A":{"skill":{"operation":"CHAT","target":"1"}},
                                              "B":"DEFER" if self.good else {}})
                return "B", None

            async def reply(self, *args, **kwargs):
                return None

        class Fake:
            async def send_chat(self, *args):
                raise AssertionError("unneeded")

            def comment(self, *args, **kwargs):
                return 1
        c, world = ScriptCognition(), Fake()
        session = SimpleNamespace(session_id="fixture", individual=SimpleNamespace(continuity=Continuity()),
                                  execution=SimpleNamespace(cognition=c, action=SimpleNamespace(world=world)))
        audit = Audit()
        audit.attach(session)
        row = audit.submit(session, world, "viewer", "hello", "duplicate offer")
        await c.decide()
        assert row.status() == "DEFER"
        await c.decide()
        assert len(row.offered) == 1
        assert audit.issues == [("duplicate offer", "fixture", 1, "same-id")]
        c.good = False
        await c.decide()
        assert audit.issues[-1] == ("unmatched DEFER", "fixture", "B")
        assert len(row.decisions) == 1  # duplicate and bad DEFER are not accepted
        audit.detach()
    asyncio.run(run())


def test_l1_timeout_cancel_and_pre_dispatch_proof():
    from types import SimpleNamespace

    from relay_v02.state import Continuity

    async def run():
        class ScriptCognition:
            latest = {}
            seq = 0
            status = "TIMEOUT"
            pred = False
            async def decide(self):
                if self.status != "STALE":
                    self.latest = dict(decision_id=str(self.seq), status=self.status,
                                       presented={"A":{"skill":{"operation":"CHAT","target":str(self.seq)}},
                                                  "B":"DEFER"})
                if self.pred:
                    self.latest["confirmed_pre_dispatch_timeout"] = True
                if self.status in ("CANCELLED", "STALE", "INFERENCE"):
                    raise asyncio.CancelledError
                return None

            async def reply(self, *args, **kwargs):
                return None

        class Fake:
            seq=0
            async def send_chat(self, *args):
                raise AssertionError("unneeded")

            def comment(self, *args, **kwargs):
                self.seq += 1
                return self.seq

        c, world = ScriptCognition(), Fake()
        session = SimpleNamespace(session_id="fixture", individual=SimpleNamespace(continuity=Continuity()),
                                  execution=SimpleNamespace(cognition=c, action=SimpleNamespace(world=world)))
        audit = Audit()
        audit.attach(session)
        for status, pred, expected, dispatch in (
            ("TIMEOUT", False, "L1_TIMEOUT", "UNCONFIRMED"),
            ("TIMEOUT", True, "L1_PRE_DISPATCH_TIMEOUT", "NOT_DISPATCHED"),
            ("CANCELLED", False, "L1_CANCELLED", "UNCONFIRMED"),
            ("INFERENCE", False, "L1_CANCELLED", "UNCONFIRMED"),
            ("STALE", False, "NO_L1", None),
        ):
            row = audit.submit(session, world, "viewer", "hello", expected)
            c.seq, c.status, c.pred = row.sequence, status, pred
            try:
                await c.decide()
            except asyncio.CancelledError:
                assert status in ("CANCELLED", "STALE", "INFERENCE")
            assert row.status() == expected
            if dispatch is not None:
                assert len(row.offered) == 1 and row.offered[0]["dispatch"] == dispatch
            else:
                assert not row.offered
        assert not audit.issues
        audit.detach()
    asyncio.run(run())
