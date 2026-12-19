"""Opt-in local Paper management boundary. No launcher, RCON or network transport."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from inspect import iscoroutine
from secrets import token_hex
from uuid import UUID

from .console_chat import OracleLine
from .minecraft_dev import DevStartup, ObservationStartup
from .state import require

PAPER_TIMEOUT = 2
_STATES = ("STOPPED", "STARTING", "RUNNING", "STOPPING", "UNKNOWN")
Authorize = Callable[[], Awaitable[bool]]
IssueGuard = Callable[[Callable[[], object]], object]


class _AuthorizationRequired(Exception):
    """A definite pre-issue refusal, never an error after dispatch."""


@dataclass(frozen=True)
class PaperDeadline:
    """One monotonic budget. Adapter must check immediately before issue, after any await."""

    loop: asyncio.AbstractEventLoop
    at: float
    _authorize: Authorize | None = field(default=None, repr=False, compare=False)
    _issue_authorized: IssueGuard | None = field(default=None, repr=False, compare=False)

    def issue_authorized(self, issue):
        self.check()
        if self._issue_authorized is None or asyncio.current_task().cancelling():
            raise _AuthorizationRequired

        def current_issue():
            # The session-store check itself can spend the remaining time.
            # Refuse under the same lock immediately before the first effect.
            if self.expired() or asyncio.current_task().cancelling():
                raise _AuthorizationRequired
            return issue()

        return self._issue_authorized(current_issue)

    async def authorize_issue(self) -> None:
        """Recheck request authority after deferral. Propagate refusal before any effect."""
        self.check()
        if self._authorize is not None:
            try:
                allowed = await self._authorize()
            except Exception:
                raise _AuthorizationRequired from None
            if allowed is not True or asyncio.current_task().cancelling():
                raise _AuthorizationRequired
            self.check()

    def expired(self) -> bool:
        return asyncio.get_running_loop() is not self.loop or self.loop.time() >= self.at

    def check(self) -> None:
        if self.expired():
            raise TimeoutError


def _deadline(authorize=None, issue_authorized=None):
    loop = asyncio.get_running_loop()
    return PaperDeadline(loop, loop.time() + PAPER_TIMEOUT, authorize, issue_authorized)


@dataclass(frozen=True)
class PaperSample:
    """Fresh source witness. STOPPED uses a unique empty-slot generation, never a failed ping."""

    target: ObservationStartup
    instance: UUID
    status: str
    # Complete connection IDs only; a partial list is unknown. Never infer Relay by name.
    players: frozenset[UUID] | None = None
    relay: UUID | None = None

    def __post_init__(self):
        require(type(self.target) in (ObservationStartup, DevStartup))
        require(type(self.instance) is UUID and type(self.status) is str and self.status in _STATES)
        if self.players is not None:
            require(
                self.status == "RUNNING" and type(self.players) is frozenset
                and len(self.players) <= 256 and all(type(p) is UUID for p in self.players)
            )
        if self.relay is not None:
            require(type(self.relay) is UUID and self.players is not None and self.relay in self.players)

    def __eq__(self, other):
        # A final compare-and-issue must not accept a replacement configuration
        # just because its port and username compare equal.
        return (
            type(self) is PaperSample and type(other) is PaperSample
            and self.target is other.target
            and self.instance == other.instance and self.status == other.status
            and self.players == other.players and self.relay == other.relay
        )

    @property
    def extra_confirmation(self):
        return self.players is None or bool(self.players - {self.relay})


@dataclass(frozen=True)
class OwnedPaper:
    """Returned only for a new launch. Compare the exact witness again at graceful dispatch."""

    target: ObservationStartup
    instance: UUID
    stop_if_current: Callable[[PaperSample, PaperDeadline], Awaitable[bool]]
    publish_if_current: Callable[[PaperSample, OracleLine, PaperDeadline], Awaitable[str]] | None = None

    def __post_init__(self):
        require(type(self.target) in (ObservationStartup, DevStartup))
        require(type(self.instance) is UUID and callable(self.stop_if_current))
        require(self.publish_if_current is None or callable(self.publish_if_current))


class PaperWorld:
    """One Console loop and one configured source. No adoption or automatic retries."""

    def __init__(
        self,
        target: ObservationStartup | None = None,
        *,
        read: Callable[[], Awaitable[PaperSample]] | None = None,
        launch_if_stopped: Callable[
            [PaperSample, PaperDeadline], Awaitable[OwnedPaper | None]
        ] | None = None,
        allow_management: bool = False,
        recover_owned: Callable[[PaperSample], OwnedPaper | None] | None = None,
    ):
        require(
            (target is None and read is None)
            or (type(target) in (ObservationStartup, DevStartup) and callable(read)),
            "expected an explicit local target and reader",
        )
        require(type(allow_management) is bool and allow_management == (launch_if_stopped is not None))
        require(not allow_management or (read is not None and callable(launch_if_stopped)))
        require(recover_owned is None or (allow_management and callable(recover_owned)))
        self._recover_owned = recover_owned
        self._target, self._read, self._launch = target, read, launch_if_stopped
        self._pending = None
        self._attempted: UUID | None = None
        self._owned: OwnedPaper | None = None
        self._confirmation: tuple[PaperSample, str] | None = None

    @property
    def management_configured(self):
        return self._launch is not None

    def _release(self, task):
        self._pending = None
        if not task.cancelled():
            task.exception()  # Drain a late error without logging source details.

    async def _call(self, end: PaperDeadline, operation, sample: PaperSample | None = None):
        # No queue. A source suppressing cancellation stays busy until it actually finishes.
        loop = asyncio.get_running_loop()

        handed_off = False

        async def invoke():
            nonlocal handed_off
            if sample is None:
                end.check()
                action = operation()
            else:
                await end.authorize_issue()  # After probing; no await before the adapter.
                handed_off = True
                action = operation(sample, end)
            if end.expired():  # A synchronous factory also spends the same budget.
                if iscoroutine(action):
                    action.close()
                elif asyncio.isfuture(action):
                    action.cancel()
                    await action
                raise TimeoutError
            return await action

        self._pending = task = asyncio.create_task(invoke())
        try:
            await asyncio.wait((task,), timeout=max(0, end.at - loop.time()))
            if not task.done() or task.cancelled() or end.expired():
                if sample is not None and end._authorize is not None and not handed_off:
                    raise _AuthorizationRequired
                raise TimeoutError
            return task.result()
        finally:
            if task.done():
                self._release(task)
            else:
                task.add_done_callback(self._release)
                task.cancel()

    @staticmethod
    def _same_running(expected, current, confirm_players):
        if confirm_players:
            return expected == current
        return (current is not None and expected.target is current.target
                and expected.instance == current.instance and current.status == "RUNNING")

    async def _probe(self, end, *, confirm_players=True):
        try:
            sample = await self._call(end, self._read)
            require(type(sample) is PaperSample and sample.target is self._target)
            require(sample.status != "UNKNOWN")
            # A pre-launch observation cannot authorize a second start after a lost reply.
            require(sample.status != "STOPPED" or sample.instance != self._attempted)
        except Exception:
            sample = None
        if self._confirmation and not self._same_running(
            self._confirmation[0], sample, confirm_players,
        ):
            self._confirmation = None
        if sample and self._owned and (
            sample.instance != self._owned.instance or sample.status == "STOPPED"
        ):
            self._owned = None
        if sample and sample.status == "RUNNING" and self._owned is None and self._recover_owned:
            try:
                owner = self._recover_owned(sample)
                if (type(owner) is OwnedPaper and owner.target is self._target
                        and owner.instance == sample.instance):
                    self._owned = owner
            except (OSError, ValueError):
                pass
        return sample

    async def snapshot(self, *, confirm_players=True):
        view = dict(status="UNKNOWN", players=None, can_start=False, can_shutdown=False)
        if self._read is None or self._pending is not None:
            return view
        sample = await self._probe(_deadline(), confirm_players=confirm_players)
        if sample is not None:
            view.update(
                status=sample.status,
                players=None if sample.players is None else len(sample.players),
                can_start=self._launch is not None and sample.status == "STOPPED",
            )
            if sample.status == "RUNNING" and self._owned is not None:
                if self._confirmation is None:
                    self._confirmation = sample, token_hex(16)
                view.update(
                    can_shutdown=True, confirmation=self._confirmation[1],
                    extra_confirmation=confirm_players and sample.extra_confirmation,
                )
        return view

    async def start(
        self, *, authorize: Authorize | None = None, issue_authorized: IssueGuard | None = None,
    ):
        if self._launch is None:
            return dict(status="UNAVAILABLE")
        if self._pending is not None:
            return dict(status="BUSY")
        end = _deadline(authorize, issue_authorized)
        sample = await self._probe(end)
        if sample is None or sample.status != "STOPPED":
            return dict(status="REJECTED", reason="NOT_CONFIRMED_STOPPED")
        self._attempted = sample.instance
        try:
            receipt = await self._call(end, self._launch, sample)
            if receipt is None:  # Explicitly refused before issue.
                self._attempted = None
                return dict(status="REJECTED", reason="LAUNCH_REFUSED")
            require(type(receipt) is OwnedPaper and receipt.target is self._target)
            require(receipt.instance != sample.instance)
        except _AuthorizationRequired:
            self._attempted = None
            return dict(status="REJECTED", reason="AUTHORIZATION_REQUIRED")
        except Exception:
            return dict(status="UNKNOWN")
        self._owned = receipt
        return dict(status="ACCEPTED")

    async def publish_oracle(
        self, line: OracleLine, *, authorize: Authorize, issue_authorized: IssueGuard,
    ):
        # Same authority and in-flight slot as managed shutdown; never adopt
        # a running server from a status/log observation.
        require(type(line) is OracleLine and callable(authorize) and callable(issue_authorized))
        if self._pending is not None:
            return "BUSY"
        end = _deadline(authorize, issue_authorized)
        sample = await self._probe(end)
        owner = self._owned
        if owner is None or owner.publish_if_current is None:
            return "UNAVAILABLE"
        if sample is None or sample.status != "RUNNING" or sample.instance != owner.instance:
            return "REJECTED"

        def publish(expected, deadline):
            return owner.publish_if_current(expected, line, deadline)

        try:
            status = await self._call(end, publish, sample)
        except _AuthorizationRequired:
            return "REJECTED"
        except Exception:
            return "UNKNOWN"
        return status if type(status) is str and status in ("ACCEPTED", "REJECTED") else "UNKNOWN"

    async def shutdown(
        self, confirmation: str, *, confirmed: bool = False, players_confirmed: bool = False,
        confirm_players: bool = True,
        authorize: Authorize | None = None, issue_authorized: IssueGuard | None = None,
    ):
        if self._launch is None:
            return dict(status="UNAVAILABLE")
        if self._pending is not None:
            return dict(status="BUSY")
        if (
            self._confirmation is None or type(confirmation) is not str
            or confirmation != self._confirmation[1] or confirmed is not True
            or type(players_confirmed) is not bool
            or (confirm_players and self._confirmation[0].extra_confirmation and not players_confirmed)
        ):
            return dict(status="REJECTED", reason="CONFIRM_REQUIRED")
        expected, _ = self._confirmation
        self._confirmation = None
        end = _deadline(authorize, issue_authorized)
        current = await self._probe(end, confirm_players=confirm_players)
        if not self._same_running(expected, current, confirm_players) or self._owned is None:
            return dict(status="REJECTED", reason="RECONFIRM")
        owner, self._owned = self._owned, None  # No replay on cancellation or uncertain delivery.
        try:
            accepted = await self._call(end, owner.stop_if_current, current)
        except _AuthorizationRequired:
            self._owned = owner
            return dict(status="REJECTED", reason="AUTHORIZATION_REQUIRED")
        except Exception:
            return dict(status="UNKNOWN")
        if accepted is False:
            self._owned = owner
            return dict(status="REJECTED", reason="RECONFIRM")
        return dict(status="ACCEPTED" if accepted is True else "UNKNOWN")
