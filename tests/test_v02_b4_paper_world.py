"""RC14 with synthetic process receipts only. No sockets or process launches."""

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from relay_v02.minecraft_dev import ObservationStartup
from relay_v02.paper_world import OwnedPaper, PaperDeadline, PaperSample, PaperWorld

TARGET = ObservationStartup(30001, "Relay")
RELAY, A, B = uuid4(), uuid4(), uuid4()


class Fixture:
    def __init__(self):
        self.current = PaperSample(TARGET, uuid4(), "STOPPED")
        self.starts = []
        self.stops = []
        self.world = PaperWorld(
            TARGET, read=self.read, launch_if_stopped=self.launch, allow_management=True,
        )

    async def read(self):
        return self.current

    async def launch(self, expected, deadline):
        if expected != self.current:
            return None
        deadline.check()
        self.starts.append(expected)
        self.current = PaperSample(TARGET, uuid4(), "STARTING")
        return OwnedPaper(TARGET, self.current.instance, self.stop)

    async def stop(self, expected, deadline):
        if expected != self.current:
            return False
        deadline.check()
        self.stops.append(expected)
        self.current = replace(expected, status="STOPPING", players=None, relay=None)
        return True

    async def running(self, players=frozenset()):
        assert await self.world.start() == {"status": "ACCEPTED"}
        assert (await self.world.snapshot())["status"] == "STARTING"
        self.current = replace(
            self.current, status="RUNNING", players=players,
            relay=RELAY if players and RELAY in players else None,
        )
        return await self.world.snapshot()


def test_no_ambient_permission_or_remote_target():
    async def case():
        world = PaperWorld()
        assert (await world.snapshot())["status"] == "UNKNOWN"
        assert (await world.start())["status"] == "UNAVAILABLE"
        assert (await world.shutdown("x", confirmed=True))["status"] == "UNAVAILABLE"
        f = Fixture()
        view_only = PaperWorld(TARGET, read=f.read)
        assert not (await view_only.snapshot())["can_start"]
        assert (await view_only.start())["status"] == "UNAVAILABLE"
        for bad in (
            dict(target="remote", read=f.read),
            dict(target=TARGET, launch_if_stopped=f.launch, allow_management=True),
            dict(target=TARGET, read=f.read, launch_if_stopped=f.launch),
            dict(target=TARGET, read=f.read, allow_management=True),
            dict(target=TARGET, read=f.read, launch_if_stopped=f.launch, allow_management=1),
        ):
            with pytest.raises(ValueError):
                PaperWorld(**bad)
        assert not f.starts and not f.stops

    asyncio.run(case())


@pytest.mark.parametrize("status", ["STARTING", "RUNNING", "STOPPING", "UNKNOWN"])
def test_no_duplicate_start_or_adoption_of_an_existing_process(status):
    f = Fixture()
    f.current = replace(f.current, status=status)
    view = asyncio.run(f.world.snapshot())
    assert view["status"] == status and not view["can_start"] and not view["can_shutdown"]
    assert "confirmation" not in view
    assert asyncio.run(f.world.start())["status"] == "REJECTED"
    assert asyncio.run(f.world.shutdown("x", confirmed=True, players_confirmed=True))[
        "status"
    ] == "REJECTED"
    assert not f.starts and not f.stops


@pytest.mark.parametrize(
    "players,extra",
    [
        (frozenset(), False), (frozenset({RELAY}), False),
        (frozenset({A}), True), (frozenset({A, RELAY}), True), (None, True),
    ],
)
def test_fresh_confirmation_and_extra_for_non_relay_or_unknown(players, extra):
    async def case():
        f = Fixture()
        view = await f.running(players)
        assert view["players"] == (None if players is None else len(players))
        assert view["extra_confirmation"] is extra
        assert all(str(value) not in str(view) for value in (RELAY, A, f.current.instance))
        token = view["confirmation"]
        assert (await f.world.snapshot())["confirmation"] == token
        assert (await f.world.shutdown(token))["status"] == "REJECTED"
        assert (await f.world.shutdown(token, confirmed=1))["status"] == "REJECTED"
        if extra:
            for wrong in (False, 1, "true"):
                denied = await f.world.shutdown(token, confirmed=True, players_confirmed=wrong)
                assert denied["status"] == "REJECTED"
        assert not f.stops
        expected = f.current
        flags = dict(confirmed=True, players_confirmed=extra)
        assert await f.world.shutdown(token, **flags) == {"status": "ACCEPTED"}
        assert (await f.world.snapshot())["status"] == "STOPPING"
        assert (await f.world.shutdown(token, **flags))["status"] == "REJECTED"
        assert f.stops == [expected] and len(f.starts) == 1

    asyncio.run(case())


@pytest.mark.parametrize("change", ["same-count", "relay", "unknown", "process", "source", "outage"])
def test_refresh_before_shutdown_and_never_reuse_a_stale_confirmation(change):
    async def case():
        f = Fixture()
        token = (await f.running(frozenset({A})))["confirmation"]
        original = f.current
        f.current = {
            "same-count": replace(original, players=frozenset({B})),
            "relay": replace(original, relay=A),
            "unknown": replace(original, players=None),
            "process": replace(original, instance=uuid4()),
            "source": replace(original, target=ObservationStartup(TARGET.port, TARGET.username)),
            "outage": None,
        }[change]
        flags = dict(confirmed=True, players_confirmed=True)
        assert (await f.world.shutdown(token, **flags))["status"] == "REJECTED"
        f.current = original
        view = await f.world.snapshot()
        assert view.get("confirmation") != token
        if change == "process":
            assert not view["can_shutdown"]
        assert (await f.world.shutdown(token, **flags))["status"] == "REJECTED"
        assert not f.stops

    asyncio.run(case())


def test_owner_compares_the_exact_roster_again_at_the_graceful_stop_boundary():
    async def case():
        f = Fixture()
        stop = f.stop

        async def race(expected, deadline):
            f.current = replace(f.current, players=frozenset({B}))
            return await stop(expected, deadline)

        f.stop = race
        token = (await f.running())["confirmation"]
        assert (await f.world.shutdown(token, confirmed=True))["status"] == "REJECTED"
        view = await f.world.snapshot()
        assert view["confirmation"] != token and view["extra_confirmation"]
        assert not f.stops

    asyncio.run(case())


def test_failed_inspection_is_not_a_stopped_world_or_an_error_disclosure(caplog):
    async def case():
        async def read():
            raise ConnectionError("private diagnostic")

        f = Fixture()
        f.world = PaperWorld(TARGET, read=read, launch_if_stopped=f.launch, allow_management=True)
        view = await f.world.snapshot()
        assert view["status"] == "UNKNOWN" and not view["can_start"]
        assert (await f.world.start())["status"] == "REJECTED"
        assert not f.starts and "private diagnostic" not in str(view) + caplog.text

    asyncio.run(case())


def test_missing_or_foreign_start_receipt_cannot_confer_stop_or_replay_start():
    async def case():
        for bad in ("loss", "foreign", "stale", "untyped"):
            f = Fixture()
            original = f.current

            async def launch(expected, deadline):
                deadline.check()
                f.starts.append(expected)
                if bad == "loss":
                    raise TimeoutError
                if bad == "foreign":
                    return OwnedPaper(ObservationStartup(30002, "Other"), uuid4(), f.stop)
                if bad == "stale":
                    return OwnedPaper(TARGET, original.instance, f.stop)
                return True

            world = PaperWorld(TARGET, read=f.read, launch_if_stopped=launch, allow_management=True)
            assert (await world.start())["status"] == "UNKNOWN"
            assert not (await world.snapshot())["can_start"]
            assert (await world.start())["status"] == "REJECTED"
            f.current = replace(original, instance=uuid4(), status="RUNNING")
            assert not (await world.snapshot())["can_shutdown"]
            assert f.starts == [original] and not f.stops

    asyncio.run(case())


def test_concurrent_commands_do_not_queue_and_unknown_stop_is_never_reissued():
    async def case():
        f = Fixture()
        entered, release = asyncio.Event(), asyncio.Event()

        async def uncertain_stop(expected, deadline):
            deadline.check()
            f.stops.append(expected)
            entered.set()
            await release.wait()
            raise ConnectionError

        f.stop = uncertain_stop
        token = (await f.running())["confirmation"]
        pending = asyncio.create_task(f.world.shutdown(token, confirmed=True))
        await asyncio.wait_for(entered.wait(), 1)
        assert (await f.world.start())["status"] == "BUSY"
        assert (await f.world.shutdown(token, confirmed=True))["status"] == "BUSY"
        release.set()
        assert (await pending)["status"] == "UNKNOWN"
        assert not (await f.world.snapshot())["can_shutdown"]
        assert (await f.world.shutdown(token, confirmed=True))["status"] == "REJECTED"
        assert f.stops == [f.current]

    asyncio.run(case())


def test_do_not_treat_malformed_or_unverified_participation_as_empty():
    f = Fixture()
    for bad in (
        dict(players=[]),
        dict(players=frozenset({"Relay"})),
        dict(players=frozenset({A}), relay=RELAY),
        dict(players=frozenset(uuid4() for _ in range(257))),
        dict(players=None, relay=RELAY),
    ):
        with pytest.raises(ValueError):
            replace(f.current, status="RUNNING", **bad)


def test_only_a_fresh_empty_generation_allows_a_new_launch():
    async def case():
        f = Fixture()
        first = f.current
        view = await f.running()
        assert (await f.world.shutdown(view["confirmation"], confirmed=True))["status"] == "ACCEPTED"
        f.current = first
        assert (await f.world.start())["status"] == "REJECTED"
        f.current = replace(first, instance=uuid4())
        assert (await f.world.snapshot())["can_start"]
        second = await f.running()
        assert second["confirmation"] != view["confirmation"]
        assert (await f.world.shutdown(view["confirmation"], confirmed=True))["status"] == "REJECTED"
        assert len(f.starts) == 2 and len(f.stops) == 1

    asyncio.run(case())


def test_late_read_cannot_dispatch_and_late_ack_cannot_claim_acceptance(monkeypatch):
    async def case():
        f = Fixture()
        loop = asyncio.get_running_loop()
        now = loop.time()

        async def late_read():
            nonlocal now
            now += 3
            return f.current

        async def late_stop(expected, deadline):
            nonlocal now
            deadline.check()
            f.stops.append(expected)
            now += 3
            return True

        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            world = PaperWorld(
                TARGET, read=late_read, launch_if_stopped=f.launch, allow_management=True,
            )
            assert (await world.start())["status"] == "REJECTED"
            assert not f.starts
            f.stop = late_stop
            token = (await f.running())["confirmation"]
            assert (await f.world.shutdown(token, confirmed=True))["status"] == "UNKNOWN"
        assert f.stops == [f.current]
        assert not (await f.world.snapshot())["can_shutdown"]

    asyncio.run(case())


def test_source_suppressing_cancellation_stays_busy_and_cannot_authorize_late(monkeypatch):
    async def case():
        f = Fixture()
        release, cancelled, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def stalled():
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            finished.set()
            return f.current

        world = PaperWorld(TARGET, read=stalled, launch_if_stopped=f.launch, allow_management=True)
        monkeypatch.setattr("relay_v02.paper_world.PAPER_TIMEOUT", 0.02)
        try:
            assert (await asyncio.wait_for(world.start(), 1))["status"] == "REJECTED"
            await asyncio.wait_for(cancelled.wait(), 1)
            assert (await world.start())["status"] == "BUSY"
            assert (await world.snapshot())["status"] == "UNKNOWN"
        finally:
            release.set()
        await asyncio.wait_for(finished.wait(), 1)
        assert f.current.status == "STOPPED" and not f.starts

    asyncio.run(case())


@pytest.mark.parametrize("stop", [False, True])
def test_budget_expires_after_the_probe_before_queued_dispatch(monkeypatch, stop):
    async def case():
        f = Fixture()
        if stop:
            token = (await f.running())["confirmation"]
        loop = asyncio.get_running_loop()
        now, queued = loop.time(), 0

        def stall():
            nonlocal now
            now += 3

        def schedule(loop, coro, **kwargs):
            nonlocal queued
            queued += 1
            if queued == 2:  # Stall the event loop ahead of the actual mutation, not its reply.
                loop.call_soon(stall)
            return asyncio.Task(coro, loop=loop, **kwargs)

        original = loop.get_task_factory()
        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            loop.set_task_factory(schedule)
            try:
                result = await (f.world.shutdown(token, confirmed=True) if stop else f.world.start())
            finally:
                loop.set_task_factory(original)
        assert result["status"] == "UNKNOWN"
        assert not f.stops and len(f.starts) == int(stop)

    asyncio.run(case())


@pytest.mark.parametrize("stop", [False, True])
def test_late_synchronous_factory_does_not_enter_the_returned_coroutine(monkeypatch, stop):
    async def case():
        f = Fixture()
        loop = asyncio.get_running_loop()
        now = loop.time()
        operation = f.stop if stop else f.launch
        deferred = []

        def factory(expected, deadline):
            nonlocal now
            now += 3
            deferred.append(operation(expected, deadline))
            return deferred[-1]

        if stop:
            f.stop = factory
            token = (await f.running())["confirmation"]
        else:
            f.world = PaperWorld(
                TARGET, read=f.read, launch_if_stopped=factory, allow_management=True,
            )
        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            result = await (f.world.shutdown(token, confirmed=True) if stop else f.world.start())
        assert result["status"] == "UNKNOWN"
        assert not f.stops and len(f.starts) == int(stop)
        assert len(deferred) == 1 and deferred[0].cr_frame is None

    asyncio.run(case())


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("delay", ["scheduled_task", "after_await", "after_issue"])
def test_adapter_checks_original_deadline_at_issue_not_just_at_handoff(monkeypatch, stop, delay):
    async def case():
        f = Fixture()
        loop = asyncio.get_running_loop()
        now = start = loop.time()
        operation = f.stop if stop else f.launch
        deadlines = []

        def expire():
            nonlocal now
            now = start + 2

        async def deferred(expected, deadline):
            if delay == "after_await":
                await asyncio.sleep(0)
                expire()
            receipt = await operation(expected, deadline)
            if delay == "after_issue":
                expire()
            return receipt

        def factory(expected, deadline):
            deadlines.append(deadline)
            if delay == "scheduled_task":
                loop.call_soon(expire)
                return loop.create_task(deferred(expected, deadline))
            return deferred(expected, deadline)

        if stop:
            f.stop = factory
            token = (await f.running())["confirmation"]
        else:
            f.world = PaperWorld(
                TARGET, read=f.read, launch_if_stopped=factory, allow_management=True,
            )

        async def request():
            return await (f.world.shutdown(token, confirmed=True) if stop else f.world.start())

        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            assert (await request())["status"] == "UNKNOWN"
            assert (await request())["status"] == "REJECTED"
        assert deadlines == [PaperDeadline(loop, start + 2)]
        issued = f.stops if stop else f.starts
        assert len(issued) == int(delay == "after_issue")

    asyncio.run(case())


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("verdict", ["allow", "revoked", "invalid", "error", "late", "deferred"])
def test_request_auth_after_probe_and_again_at_deferred_issue(monkeypatch, stop, verdict):
    async def case():
        f = Fixture()
        loop = asyncio.get_running_loop()
        now = loop.time()
        events = []
        operation = f.stop if stop else f.launch

        async def read():
            events.append("probe")
            return await f.read()

        async def guard():
            nonlocal now
            events.append("auth")
            if verdict == "error":
                raise OSError("private login detail")
            if verdict == "late":
                now += 2
            if verdict == "invalid":
                return 1
            return verdict != "revoked" and events.count("auth") == 1

        async def adapter(expected, deadline):
            events.append("handoff")
            if verdict == "deferred":
                await asyncio.sleep(0)
                await deadline.authorize_issue()  # Operator revoked while the adapter waited.
            return await operation(expected, deadline)

        if stop:
            f.stop = adapter
        f.world = PaperWorld(
            TARGET, read=read, launch_if_stopped=f.launch if stop else adapter, allow_management=True,
        )
        if stop:
            token = (await f.running())["confirmation"]
            events.clear()
        with monkeypatch.context() as patch:
            patch.setattr(loop, "time", lambda: now)
            result = await (
                f.world.shutdown(token, confirmed=True, authorize=guard) if stop
                else f.world.start(authorize=guard)
            )
        issued = f.stops if stop else f.starts
        if verdict == "allow":
            assert result == {"status": "ACCEPTED"}
            assert events == ["probe", "auth", "handoff"] and len(issued) == 1
        else:
            assert result == dict(status="REJECTED", reason="AUTHORIZATION_REQUIRED")
            assert events == ["probe", "auth"] + (["handoff", "auth"] if verdict == "deferred" else [])
            assert not issued
            view = await f.world.snapshot()
            assert view["can_shutdown" if stop else "can_start"]
            if stop:
                assert view["confirmation"] != token

    asyncio.run(case())


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("defer", [False, True])
@pytest.mark.parametrize("replace_target", [False, True])
def test_final_cas_binds_the_configured_object_across_authorization(stop, defer, replace_target):
    async def case():
        f = Fixture()
        operation = f.stop if stop else f.launch
        checks = 0

        async def guard():
            nonlocal checks
            await asyncio.sleep(0)
            checks += 1
            if checks == 1 + int(defer):
                target = replace(TARGET) if replace_target else TARGET
                assert target == TARGET and (target is TARGET) is not replace_target
                f.current = replace(f.current, target=target)
            return True

        async def adapter(expected, deadline):
            if defer:
                await asyncio.sleep(0)
                await deadline.authorize_issue()
            return await operation(expected, deadline)

        if stop:
            f.stop = adapter
            token = (await f.running())["confirmation"]
            result = await f.world.shutdown(token, confirmed=True, authorize=guard)
        else:
            world = PaperWorld(
                TARGET, read=f.read, launch_if_stopped=adapter, allow_management=True,
            )
            result = await world.start(authorize=guard)
        assert checks == 1 + int(defer)
        assert result["status"] == ("REJECTED" if replace_target else "ACCEPTED")
        assert len(f.stops if stop else f.starts) == int(not replace_target)

    asyncio.run(case())
