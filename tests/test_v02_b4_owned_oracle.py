"""Owned Paper/Console seam, using only in-process ASGI and fake Paper evidence."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.console import app_for
from relay_v02.console_auth import LIFETIME
from relay_v02.console_chat import OracleLine, PaperChat
from relay_v02.console_login import ConsoleLogin
from relay_v02.paper_tellraw import AcceptedTellraw, LoopbackOracle
from relay_v02.paper_world import OwnedPaper, PaperDeadline, _AuthorizationRequired
from test_v02_b4_console_chat import login, read, signed_cookie
from test_v02_b4_paper_tellraw import result
from test_v02_b4_paper_world import TARGET, Fixture

LINE = OracleLine("一緒に遊ぼう")


async def allowed():
    return True


def allow_issue(operation):
    return operation()


class OracleWorld(Fixture):
    async def launch(self, expected, deadline):
        owner = await super().launch(expected, deadline)
        self.oracle = self.connection = LoopbackOracle(("127.0.0.1", 35575), owner.instance)
        self.issue_list = []
        self.receipt = lambda req: result(AcceptedTellraw(req, self.oracle, req.wire))
        return OwnedPaper(
            TARGET, owner.instance, self.stop,
            self.oracle.owned_publisher(
                current=lambda: self.connection if self.current.instance == owner.instance else None,
                issue=self.issue,
            ),
        )

    def issue(self, request):
        self.issue_list.append(request)
        return self.receipt(request)


@pytest.mark.parametrize(
    "change",
    ["none", "revoked", "expired", "malformed", "contended", "replaced_generation", "replaced_connection"],
)
def test_signed_post_rechecks_after_owner_handoff_before_first_byte(tmp_path, monkeypatch, change):
    async def case():
        f = OracleWorld()
        await f.running()
        auth, sessions = login(tmp_path)
        grant = PaperChat(publish_owned=f.world.publish_oracle, allow_public_send=True)
        root = tmp_path / "self"
        app = app_for(root, tmp_path / "relay.toml", 8765, auth=auth, paper_chat=grant)
        assert (await read(app, form={"text": LINE.text}))[0] == 401
        cookie = await signed_cookie(app)
        arrived, release = asyncio.Event(), asyncio.Event()
        verifies = 0
        original_verify = ConsoleLogin.verify
        # Old revision awaits one more worker open immediately before issue.
        final_async_check = 2 if hasattr(PaperDeadline, "issue_authorized") else 3

        async def verify(auth, token):
            nonlocal verifies
            verifies += 1
            verified = await original_verify(auth, token)
            if verifies == final_async_check:  # Let the handoff return a stale True deterministically.
                assert verified is True
                arrived.set()
                await release.wait()
            return verified

        monkeypatch.setattr(ConsoleLogin, "verify", verify)
        post = asyncio.create_task(read(app, cookie=cookie, form={"text": LINE.text}))
        await asyncio.wait_for(arrived.wait(), timeout=1)
        assert f.issue_list == []
        if change == "revoked":
            sessions.revoke_all()
        elif change == "expired":
            before = sessions.clock()
            sessions.clock = lambda: before + LIFETIME
        elif change == "malformed":
            with sessions._locked():
                sessions.path.write_bytes(b"{ broken")
        elif change == "replaced_generation":
            f.current = replace(f.current, instance=uuid4())
        elif change == "replaced_connection":
            f.connection = replace(f.oracle)
        if change == "contended":
            # The same lock serializes both the definitive write and admin
            # revocations. Never block the event loop waiting for it.
            with sessions._locked():
                release.set()
                status, body = await asyncio.wait_for(post, timeout=1)
        else:
            release.set()
            status, body = await asyncio.wait_for(post, timeout=1)
        if change in ("revoked", "expired"):
            assert (status, body) == (401, {"status": "LOGIN_REQUIRED"})
        elif change in ("malformed", "contended"):
            assert (status, body) == (503, {"status": "UNAVAILABLE"})
        else:
            assert (status, body) == (200, {"status": "ACCEPTED" if change == "none" else "REJECTED"})
        assert len(f.issue_list) == (change == "none")
        assert not root.exists()  # Not even a Self directory or Runtime relationship.

    asyncio.run(case())


@pytest.mark.parametrize("proof", ["stale", "ambiguous", "lost", "raised_oserror", "raised_denial", "generation_changed"])
def test_no_retry_or_false_receipt_after_owned_write(proof):
    async def case():
        f = OracleWorld()
        await f.running()
        assert await f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue) == "ACCEPTED"

        def receipt(req):
            if proof == "stale":
                return result(AcceptedTellraw(f.issue_list[0], f.oracle, req.wire))
            if proof == "ambiguous":
                return result("ACCEPTED")
            if proof == "raised_oserror":
                raise OSError("after possible bytes")
            if proof == "raised_denial":
                raise _AuthorizationRequired
            if proof == "lost":
                future = asyncio.get_running_loop().create_future()
                future.set_exception(ConnectionError())
                return future
            f.current = replace(f.current, instance=uuid4())
            return result(AcceptedTellraw(req, f.oracle, req.wire))

        f.receipt = receipt
        assert await f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue) == "UNKNOWN"
        assert len(f.issue_list) == 2

    asyncio.run(case())


@pytest.mark.parametrize("first", ["stop", "send"])
def test_owned_publish_and_shutdown_do_not_overlap(first):
    async def case():
        f = OracleWorld()
        stopped, go = asyncio.Event(), asyncio.Event()

        async def stop(sample, deadline):
            stopped.set()
            await go.wait()
            return await original_stop(sample, deadline)

        original_stop, f.stop = f.stop, stop
        view = await f.running()
        receipt_done = asyncio.get_running_loop().create_future()
        wrote = asyncio.Event()

        def receipt(req):
            wrote.set()
            return receipt_done

        f.receipt = receipt

        async def shutdown():
            return await f.world.shutdown(view["confirmation"], confirmed=True)

        if first == "stop":
            task = asyncio.create_task(shutdown())
            await asyncio.wait_for(stopped.wait(), timeout=1)
            assert await f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue) == "BUSY"
            assert not f.issue_list
            go.set()
            assert await task == {"status": "ACCEPTED"}
            assert await f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue) == "UNAVAILABLE"
        else:
            task = asyncio.create_task(f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue))
            await asyncio.wait_for(wrote.wait(), timeout=1)
            assert await shutdown() == {"status": "BUSY"}
            assert not f.stops
            req, = f.issue_list
            receipt_done.set_result(AcceptedTellraw(req, f.oracle, req.wire))
            assert await task == "ACCEPTED"
            go.set()
            assert await shutdown() == {"status": "ACCEPTED"}

    asyncio.run(case())


def test_live_process_observation_and_console_auth_cannot_grant_a_sender():
    async def case():
        f = OracleWorld()
        f.current = replace(f.current, status="RUNNING")
        p = PaperChat(publish_owned=f.world.publish_oracle, allow_public_send=True)
        assert await p.send(LINE) == {"status": "REJECTED"}
        assert await p.send(LINE, authorize=allowed, issue_authorized=allow_issue) == {"status": "UNAVAILABLE"}

    asyncio.run(case())


def test_reject_mixed_lifecycle_owner_and_unbound_send_at_app_composition(tmp_path):
    auth, _ = login(tmp_path)
    one, other = OracleWorld(), OracleWorld()
    root, config = tmp_path / "self", tmp_path / "relay.toml"
    grant = PaperChat(publish_owned=one.world.publish_oracle, allow_public_send=True)
    app_for(root, config, 8765, auth=auth, paper_chat=grant, paper_world=one.world)
    with pytest.raises(ValueError, match="exact managed owner"):
        app_for(root, config, 8765, auth=auth, paper_chat=grant, paper_world=other.world)
    grant = PaperChat(publish_owned=lambda *_: None, allow_public_send=True)
    with pytest.raises(ValueError, match="exact managed owner"):
        app_for(root, config, 8765, auth=auth, paper_chat=grant)


def test_lock_covers_issue_but_not_receipt_wait_with_distinct_session_store(tmp_path):
    async def case():
        f = OracleWorld()
        await f.running()
        auth, sessions = login(tmp_path)
        other = type(sessions)(sessions.directory)
        app = app_for(
            tmp_path / "self", tmp_path / "relay.toml", 8765, auth=auth,
            paper_chat=PaperChat(publish_owned=f.world.publish_oracle, allow_public_send=True),
        )
        cookie = await signed_cookie(app)
        sent = asyncio.Event()
        receipt = asyncio.get_running_loop().create_future()

        def hold_receipt(req):
            with pytest.raises(BlockingIOError), other._locked(wait=False):
                pytest.fail("a competing store acquired the revocation lock during issue")
            sent.set()
            return receipt

        f.receipt = hold_receipt
        post = asyncio.create_task(read(app, cookie=cookie, form={"text": LINE.text}))
        await asyncio.wait_for(sent.wait(), timeout=1)
        with other._locked(wait=False):
            pass  # The cross-instance lock is not held during receipt wait.
        req, = f.issue_list
        receipt.set_result(AcceptedTellraw(req, f.oracle, req.wire))
        assert await post == (200, {"status": "ACCEPTED"})

    asyncio.run(case())


@pytest.mark.parametrize("late_path", ["failed_receipt", "failed_postproof_bound", "request_cancelled"])
def test_already_issued_never_turns_late_refusal_into_clean_rejection(late_path):
    async def case():
        class LateFailure(OracleWorld):
            def __getattribute__(self, key):
                if key == "connection" and self.issue_list and late_path == "failed_postproof_bound":
                    raise _AuthorizationRequired
                return super().__getattribute__(key)

        f = LateFailure()
        await f.running()
        receipt = asyncio.get_running_loop().create_future()
        sent = asyncio.Event()

        def deferred(_):
            sent.set()
            return receipt

        f.receipt = deferred
        task = asyncio.create_task(
            f.world.publish_oracle(LINE, authorize=allowed, issue_authorized=allow_issue)
        )
        await asyncio.wait_for(sent.wait(), timeout=1)
        req, = f.issue_list
        if late_path == "request_cancelled":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            assert receipt.cancelled()
        else:
            if late_path == "failed_receipt":
                receipt.set_exception(_AuthorizationRequired)
            else:
                receipt.set_result(AcceptedTellraw(req, f.oracle, req.wire))
            assert await task == "UNKNOWN"
        assert f.issue_list == [req]

    asyncio.run(case())
