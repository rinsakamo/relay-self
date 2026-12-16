"""Staged RC18 serializer/receipt contract. No connection, credentials or CLI grant.

An adapter must already own the authenticated local Paper generation. Neither a
constructed handle nor a matching raw RCON response can establish that fact.
No such production adapter is installed; do not infer live delivery from tests.
"""

import asyncio
import json
from collections.abc import Callable
from dataclasses import InitVar, dataclass, field
from inspect import iscoroutine
from uuid import UUID

from . import console_chat
from .console_chat import OracleLine
from .paper_world import PaperDeadline, PaperSample
from .state import require


@dataclass(frozen=True, slots=True, eq=False)
class LoopbackOracle:
    """A trusted adapter's current local attachment; not ownership proof."""

    peer: tuple[str, int]
    instance: UUID

    def __post_init__(self):
        require(type(self.peer) is tuple and len(self.peer) == 2)
        host, port = self.peer
        require(type(host) is str and host == "127.0.0.1")
        require(
            type(port) is int
            and 1 <= port <= 65535
            and type(self.instance) is UUID
            and self.instance.int != 0
        )

    def publisher(
        self,
        *,
        current: Callable[[], "LoopbackOracle | None"],
        issue: Callable[["Tellraw"], "asyncio.Future[AcceptedTellraw]"],
    ):
        """For PaperChat's explicit send grant. Both hooks must be synchronous.

        current attests this exact still-authorized connection. issue must
        compare again and issue once immediately, returning only a receipt
        future. No deferred writes; missing receipts never prove refusal.
        """
        require(type(self) is LoopbackOracle and callable(current) and callable(issue))

        def bound():
            active = current()
            if iscoroutine(active):
                active.close()
            return active is self

        async def publish(line, *, deadline=None):
            loop = asyncio.get_running_loop()
            end = loop.time() + console_chat.PAPER_TIMEOUT
            request = Tellraw(self, line)
            task = asyncio.current_task()
            refused = object()

            def issue_if_current():
                if (not bound() or task.cancelling() or loop.time() >= end
                        or (deadline is not None and deadline.expired())):
                    return refused
                try:
                    return issue(request)
                except Exception:
                    # Once entered, even a transport's refusal-shaped exception
                    # is not reliable evidence that no bytes were issued.
                    return None

            reply = (
                issue_if_current() if deadline is None
                else deadline.issue_authorized(issue_if_current)
            )
            if reply is refused:
                return "REJECTED"
            if iscoroutine(reply):
                reply.close()
            if type(reply) is not asyncio.Future or reply.get_loop() is not loop:
                return "UNKNOWN"
            try:
                proof = await reply
                if (
                    type(proof) is AcceptedTellraw
                    and proof.request is request
                    and proof.source is self
                    and type(proof.executed) is bytes
                    and proof.executed == request.wire
                    and bound()
                ):
                    return "ACCEPTED"
            except asyncio.CancelledError:
                if task.cancelling():
                    raise
            except Exception:
                pass  # A late receipt/binding failure cannot prove no dispatch.
            return "UNKNOWN"

        return publish

    def owned_publisher(self, *, current, issue):
        publish = self.publisher(current=current, issue=issue)

        async def publish_if_current(sample: PaperSample, line: OracleLine, deadline: PaperDeadline):
            require(type(sample) is PaperSample and type(deadline) is PaperDeadline)
            if sample.instance != self.instance or sample.status != "RUNNING":
                return "REJECTED"
            # Check Console auth and the owned connection around the same
            # synchronous issue; there is no await until the receipt.
            return await publish(line, deadline=deadline)

        return publish_if_current


@dataclass(frozen=True, slots=True, eq=False)
class Tellraw:
    source: LoopbackOracle
    line: InitVar[OracleLine]
    wire: bytes = field(init=False, repr=False)

    def __post_init__(self, line):
        require(type(self.source) is LoopbackOracle and type(line) is OracleLine)
        # Only double-quoted strings in compounds/list: no interpolated SNBT.
        body = json.dumps(line.component(), ensure_ascii=False, separators=(",", ":"))
        object.__setattr__(self, "wire", b"minecraft:tellraw @a " + body.encode("utf-8"))


@dataclass(frozen=True, slots=True)
class AcceptedTellraw:
    """Independent positive execution evidence, never an RCON echo, ACK or empty reply."""

    request: Tellraw
    source: LoopbackOracle
    executed: bytes = field(repr=False)
