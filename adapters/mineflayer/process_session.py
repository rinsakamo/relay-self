from __future__ import annotations

import asyncio
import json
import os
import sys
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from adapters.mineflayer.python_protocol import (
    MineflayerActor,
    MineflayerAdapterErrorMessage,
    MineflayerAdapterStarted,
    MineflayerCommandError,
    MineflayerConnectionEnd,
    MineflayerDecodedMessage,
    MineflayerLaunchConfig,
    MineflayerShutdownAck,
    MineflayerStreamDecoder,
    bind_witness,
    encode_agro,
    encode_attack_entity,
    encode_brace_effect,
    encode_cancel_dig,
    encode_cancel_equipment,
    encode_chat_reply,
    encode_clear_controls,
    encode_consume_held,
    encode_creation,
    encode_dig_block,
    encode_drop,
    encode_equip_item,
    encode_equipment,
    encode_look,
    encode_menu,
    encode_observe,
    encode_observed_look,
    encode_set_control,
    encode_shutdown,
    encode_sleep_effect,
    encode_swim_effect,
)
from relay_v02 import dev_trace as trace


class MineflayerProcessError(RuntimeError):
    """Base error for the target-local Mineflayer child process."""


class MineflayerProcessStartError(MineflayerProcessError):
    """Raised when the Mineflayer bridge cannot establish a valid session."""


class MineflayerProcessEnded(MineflayerProcessError):
    """Raised when the child process stream ends before a requested message."""


class MineflayerProcessIOError(MineflayerProcessError):
    """Raised when JSONL input cannot be delivered to the child process."""


@dataclass(frozen=True, slots=True)
class NativeShutdownReceipt:
    """Exact joined owner terminal, independent of any individual effect.

    This is produced by the in-process shutdown exchange, not parsed from a
    log, guessed from a process exit, or a claim that a block changed.
    """
    session_id: str
    ack_seq: int
    connection_end_seq: int
    stdin_close_requested: bool
    stdout_eof: bool
    exit_code: int
    fallback_attempted: bool

    def __post_init__(self):
        if (type(self.session_id) is not str or not self.session_id
                or type(self.ack_seq) is not int or type(self.connection_end_seq) is not int
                or not 0 < self.ack_seq < self.connection_end_seq < 2**53
                or self.stdin_close_requested is not True or self.stdout_eof is not True
                or type(self.exit_code) is not int or self.exit_code != 0
                or self.fallback_attempted is not False):
            raise ValueError("unconfirmed native shutdown owner")


@dataclass(frozen=True, slots=True)
class NativeDisconnectReceipt:
    """An abnormal but joined terminal owner; no claim of clean shutdown.

    The accepted stream's connection_end is distinct from a dead actor or
    a nonzero process status alone. No later row, input, or old process may
    remain active when this receipt is produced.
    """
    session_id: str
    connection_end_seq: int
    stdin_closed: bool
    stdout_eof: bool
    exit_code: int

    def __post_init__(self):
        if (type(self.session_id) is not str or not self.session_id
                or type(self.connection_end_seq) is not int
                or not 0 < self.connection_end_seq < 2**53
                or self.stdin_closed is not True or self.stdout_eof is not True
                or type(self.exit_code) is not int):
            raise ValueError("unconfirmed disconnected native owner")


class MineflayerProcessSession:
    """Own one Node/Mineflayer bridge process without adding Self semantics."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        if process.stdin is None or process.stdout is None:
            raise MineflayerProcessStartError(
                "Mineflayer child process requires stdin and stdout pipes"
            )
        self._process = process
        self._decoder = MineflayerStreamDecoder()
        self._started: MineflayerAdapterStarted | None = None
        self._receiving = self._closing = self._closed_cleanly = False
        self._shutdown_receipt: NativeShutdownReceipt | None = None
        self._connection_end: MineflayerConnectionEnd | None = None
        self._disconnect_receipt: NativeDisconnectReceipt | None = None
        self._trailing_terminal_output = False
        self._body_command = ContextVar("mineflayer_body_command", default=None)

    @classmethod
    async def launch(
        cls,
        config: MineflayerLaunchConfig,
        *,
        bridge_path: str | Path | None = None,
        node_executable: str = "node",
        startup_timeout_s: float = 10.0,
    ) -> "MineflayerProcessSession":
        """Launch exactly one bridge process and consume its startup attestation."""

        _require_positive_timeout("startup_timeout_s", startup_timeout_s)
        bridge = (
            Path(__file__).with_name("bridge.mjs")
            if bridge_path is None
            else Path(bridge_path)
        )
        if not bridge.is_file():
            raise MineflayerProcessStartError(
                f"Mineflayer bridge does not exist: {bridge}"
            )

        try:
            # Do not allow inherited Node debug/preload options to print
            # Microsoft account responses or tokens before native redaction.
            env_options = {}
            if config.auth == "microsoft":
                blocked = {"DEBUG", "DEBUG_COLORS", "NODE_DEBUG", "NODE_OPTIONS"}
                env_options["env"] = {key: value for key, value in os.environ.items() if key not in blocked}
            process = await asyncio.create_subprocess_exec(
                *config.argv(bridge, node_executable=node_executable),
                **env_options,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=None,
            )
        except OSError as exc:
            raise MineflayerProcessStartError(
                f"could not launch Mineflayer bridge: {exc}"
            ) from exc

        try:
            session = cls(process)
        except Exception:
            await _terminate_child(process)
            raise

        try:
            started = await asyncio.wait_for(
                session.receive(),
                timeout=startup_timeout_s,
            )
        except (Exception, asyncio.CancelledError):
            await session.terminate()
            raise

        if not isinstance(started, MineflayerAdapterStarted):
            await session.terminate()
            raise MineflayerProcessStartError(
                "Mineflayer bridge did not produce adapter_started"
            )

        if config.auth == "microsoft" and started.config != config:
            await session.terminate()
            raise MineflayerProcessStartError("authenticated Mineflayer launch mismatch")
        session._started = started
        return session

    @property
    def started(self) -> MineflayerAdapterStarted:
        if self._started is None:
            raise MineflayerProcessStartError(
                "Mineflayer session startup has not completed"
            )
        return self._started

    @property
    def process_returncode(self) -> int | None:
        return self._process.returncode

    async def receive(self) -> MineflayerDecodedMessage:
        """Read and validate exactly one target-local JSONL message."""

        if self._closing or self._receiving:
            raise MineflayerProcessIOError("native stdout already owned or closed")
        self._receiving = True
        try:
            message = await self._read_message()
            if message is None:
                raise MineflayerProcessEnded(
                    "Mineflayer bridge stdout ended; "
                    f"returncode={self._process.returncode}"
                )
            if isinstance(message, MineflayerShutdownAck):
                raise MineflayerProcessIOError("unsolicited Mineflayer shutdown ACK")
            return message
        finally:
            self._receiving = False

    async def _read_message(self) -> MineflayerDecodedMessage | None:
        assert self._process.stdout is not None
        line = await self._process.stdout.readline()
        if not line:
            return None
        if not line.endswith(b"\n"):
            raise MineflayerProcessIOError("incomplete Mineflayer bridge JSONL")
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MineflayerProcessIOError(
                "Mineflayer bridge emitted non-UTF-8 stdout"
            ) from exc
        if self._connection_end is not None:
            self._trailing_terminal_output = True
            raise MineflayerProcessIOError("Mineflayer output after connection end")
        row = self._decoder.decode(text)
        if isinstance(row, MineflayerConnectionEnd):
            self._connection_end = row
        return row

    async def send_set_control(
        self,
        action_id: str,
        *,
        control: str,
        state: bool,
        pulse_ms: int | None = None,
        witness: str | None = None,
        remaining: float | None = None,
        step_seq: int | None = None,
        destination: str | None = None,
    ) -> None:
        line = encode_set_control(action_id, control=control, state=state, pulse_ms=pulse_ms)
        mode = self._started.config.move if self._started is not None else "off"
        await self._send(bind_witness(
            line, witness, remaining=remaining, step_seq=step_seq, move=mode, destination=destination,
        ))

    async def send_clear_controls(self, action_id: str, *, witness: str | None = None) -> None:
        await self._send(bind_witness(encode_clear_controls(action_id), witness))

    async def send_equip_item(
        self,
        action_id: str,
        *,
        item_name: str,
        witness: str | None = None,
    ) -> None:
        await self._send(bind_witness(encode_equip_item(action_id, item_name=item_name), witness))

    async def send_consume_held(self, action_id: str, *, witness: str | None = None) -> None:
        await self._send(bind_witness(encode_consume_held(action_id), witness))

    async def send_look(
        self,
        action_id: str,
        *,
        yaw: float,
        pitch: float,
    ) -> None:
        await self._send(
            encode_look(
                action_id,
                yaw=yaw,
                pitch=pitch,
            )
        )

    async def send_attack_entity(
        self,
        action_id: str,
        *,
        entity_id: int,
        witness: str | None = None,
        seen_since: int | None = None,
    ) -> None:
        line = encode_attack_entity(action_id, entity_id=entity_id)
        await self._send(bind_witness(line, witness, seen_since=seen_since))

    async def send_agro(self, action_id: str, *, witness: str, cancel: bool = False, target: str | None = None) -> None:
        if not self.started.config.agro:
            raise MineflayerProcessIOError("agriculture operation not enabled")
        await self._send(encode_agro(action_id, witness=witness, cancel=cancel, target=target))

    async def send_equipment(self, action_id: str, *, effect_name: str, witness: str, target=None) -> None:
        if not self.started.config.equipment:
            raise MineflayerProcessIOError("equipment operation not enabled")
        await self._send(encode_equipment(action_id, effect_name, witness, target=target))


    async def cancel_equipment(self, action_id: str, *, witness: str) -> None:
        if not self.started.config.equipment:
            raise MineflayerProcessIOError("equipment operation not enabled")
        await self._send(encode_cancel_equipment(action_id, witness=witness))

    async def send_brace(self, action_id, *, witness):
        await self._send(encode_brace_effect(action_id, witness))

    async def send_swim(self, action_id, *, witness, target, emergency=False):
        if self.started.config.move != "observed_steps":
            raise MineflayerProcessIOError("aquatic MOVE not enabled")
        await self._send(encode_swim_effect(action_id,witness,target,emergency=emergency))

    async def send_observed_look(self, action_id: str, *, witness: str, direction: str = "forward") -> None:
        if not self.started.config.look:
            raise MineflayerProcessIOError("observed LOOK not enabled")
        await self._send(encode_observed_look(action_id, witness, direction))

    async def send_menu(self, action_id, *, effect_name, witness, target):
        if not self.started.config.menu:
            raise MineflayerProcessIOError("menu is disabled")
        await self._send(encode_menu(action_id,effect_name,witness,target))

    async def send_creation(self, action_id: str, *, effect_name: str, witness: str, target: str | None = None) -> None:
        from .v02_creation import CREATION_EFFECT, CREATION_MODES

        if effect_name not in {
            CREATION_EFFECT[operation] for operation in CREATION_MODES[self.started.config.creation]
        }:
            raise MineflayerProcessIOError("creation effect not enabled")
        await self._send(encode_creation(action_id, effect_name, witness, target))

    async def send_dig_block(
        self, action_id: str, *, cell: tuple[int, int, int], witness: str,
    ) -> None:
        if self.started.config.gather not in ("dig", "both"):
            raise MineflayerProcessIOError("dig operation not enabled")
        await self._send(encode_dig_block(action_id, cell=cell, witness=witness))

    async def send_drop(self, action_id: str, *, witness: str, cancel: bool = False, target=None) -> None:
        if not self.started.config.release:
            raise MineflayerProcessIOError("DROP operation not enabled")
        await self._send(encode_drop(action_id, witness=witness, cancel=cancel, target=target))

    async def cancel_dig(self, action_id: str, *, witness: str) -> None:
        if self.started.config.gather not in ("dig", "both"):
            raise MineflayerProcessIOError("dig operation not enabled")
        await self._send(encode_cancel_dig(action_id, witness=witness))

    async def send_sleep_at_bed(self, action_id: str, *, witness: str, bed):
        if not self.started.config.sleep:
            raise MineflayerProcessIOError("sleep not enabled")
        await self._send(encode_sleep_effect(action_id, "sleep_at_bed", witness=witness, bed=bed))

    async def send_wake_self(self, action_id: str, *, witness: str):
        if not self.started.config.sleep:
            raise MineflayerProcessIOError("sleep not enabled")
        await self._send(encode_sleep_effect(action_id, "wake_self", witness=witness))

    async def send_chat_reply(self, request_id: str, input_seq: int, text: str, expires_at: int):
        if self.started.config.chat != "reply_public":
            raise MineflayerProcessIOError("public chat send not enabled")
        await self._send(encode_chat_reply(request_id, input_seq, text, expires_at))

    async def send_observe(
        self, request_id: str | None = None, *, settled_step: int | None = None,
        destination: str | None = None, retreat_direction: tuple[float, float] | None = None,
    ) -> None:
        mode = self.started.config.move if settled_step is not None or retreat_direction is not None else "off"
        await self._send(encode_observe(
            request_id, settled_step=settled_step, move=mode, destination=destination,
            retreat_direction=retreat_direction,
        ))

    @property
    def shutdown_receipt(self) -> NativeShutdownReceipt | None:
        return self._shutdown_receipt

    async def shutdown(self, *, timeout_s: float = 5.0) -> int:
        """Use the sole reader for a terminal request after normal reads have joined."""

        _require_positive_timeout("timeout_s", timeout_s)
        if self._closing:
            if self._closed_cleanly:
                return 0
            raise MineflayerProcessIOError("Mineflayer shutdown already attempted")
        self._closing = True
        evidence = dict(
            event="native_stop", session_id=self._decoder.session_id, status="HOLD",
            stage="before_request", ack_seq=None, stdin_close_requested=False,
            connection_end_seq=None, stdout_eof=False, exit_code=None, fallback_attempted=False,
        )
        try:
            if self._receiving:
                raise MineflayerProcessIOError("normal Mineflayer reader has not joined")
            if self._decoder.session_id is None or self._process.returncode is not None:
                raise MineflayerProcessEnded("Mineflayer cannot acknowledge a new shutdown")
            async with asyncio.timeout(timeout_s):
                evidence["stage"] = "write"
                await self._send(encode_shutdown(), terminal=True)
                evidence["stage"] = "ack"
                while (row := await self._read_message()) is not None:
                    # Decode queued rows, but never publish observations or settle effects here.
                    if isinstance(row, MineflayerShutdownAck):
                        if evidence["ack_seq"] is not None:
                            raise MineflayerProcessIOError("duplicate Mineflayer shutdown ACK")
                        evidence["ack_seq"] = row.seq
                        assert self._process.stdin is not None
                        # readline.close() does not retire the Node stdin pipe. Only the
                        # matching ACK proves it is safe not to send any more input.
                        self._process.stdin.close()
                        evidence["stdin_close_requested"] = True
                        evidence["stage"] = "stdout"
                    elif isinstance(row, MineflayerConnectionEnd):
                        if evidence["connection_end_seq"] is not None:
                            raise MineflayerProcessIOError("duplicate Mineflayer connection end")
                        evidence["connection_end_seq"] = row.seq
                        if evidence["ack_seq"] is None:
                            raise MineflayerProcessEnded("Mineflayer disconnected before shutdown ACK")
                    elif isinstance(row, (MineflayerAdapterErrorMessage, MineflayerCommandError)):
                        raise MineflayerProcessIOError("Mineflayer reported a shutdown error")
                evidence["stdout_eof"] = True
                evidence["stage"] = "exit"
                code = await self._process.wait()
                if evidence["ack_seq"] is None:
                    raise MineflayerProcessEnded("Mineflayer stdout ended without shutdown ACK")
                if code != 0:
                    raise MineflayerProcessEnded("Mineflayer did not exit cleanly after shutdown")
                if evidence["connection_end_seq"] is None:
                    raise MineflayerProcessEnded("Mineflayer connection end unconfirmed")
                self._shutdown_receipt = NativeShutdownReceipt(
                    evidence["session_id"], evidence["ack_seq"], evidence["connection_end_seq"],
                    evidence["stdin_close_requested"], evidence["stdout_eof"], code, evidence["fallback_attempted"],
                )
                self._closed_cleanly = True
                evidence.update(status="CLEAN", stage="complete")
                return code
        except (Exception, asyncio.CancelledError) as exc:
            if self._process.returncode is None:
                evidence["fallback_attempted"] = True
                await self.terminate()
            elif self._connection_end is not None:
                await self.terminate()
            if isinstance(exc, TimeoutError):
                raise MineflayerProcessEnded(
                    f"Mineflayer shutdown timed out at {evidence['stage']}"
                ) from exc
            raise
        finally:
            evidence["exit_code"] = self._process.returncode
            trace.emit("native.stop", evidence=evidence)
            # One stderr row even in the standard CLI with default log levels.
            # Keep evidence separate from the stdout protocol and save-point claims.
            try:
                print(json.dumps(evidence, separators=(",", ":")), file=sys.stderr, flush=True)
            except (OSError, ValueError):
                pass

    @property
    def disconnect_receipt(self) -> NativeDisconnectReceipt | None:
        return self._disconnect_receipt

    async def terminate(self) -> int:
        """Terminate the owned child without retrying or launching a replacement."""

        self._closing = True
        end = self._connection_end
        # Receipt creation here is restricted to the actual, already accepted
        # terminal row and the same process instance. Do not infer a terminal
        # from a signal, socket error, or returncode alone.
        eligible = (not self._receiving and self._started is not None
                    and self._shutdown_receipt is None and end is not None
                    and self._started.session_id == end.session_id == self._decoder.session_id
                    and self._decoder.next_seq == end.seq + 1
                    and not self._trailing_terminal_output)
        stdin_closed = False
        if eligible:
            try:
                self._process.stdin.close()
                stdin_closed = True
            except (OSError, RuntimeError):
                pass
        code = await _terminate_child(self._process)
        if eligible and stdin_closed and not self._receiving and self._process.returncode == code:
            try:
                # Connection-end is the last permitted typed row. An
                # unexpected tail is not a new source of physical proof.
                eof = await asyncio.wait_for(self._process.stdout.readline(), timeout=2.0) == b""
            except (OSError, RuntimeError, TimeoutError, ValueError):
                eof = False
            if eof:
                self._disconnect_receipt = NativeDisconnectReceipt(end.session_id, end.seq, True, True, code)
            else:
                self._trailing_terminal_output = True
        return code

    async def send_bound(self, actor: MineflayerActor, send, key, **fields):
        """Bind only the one correlated pipe command in this task."""
        token = self._body_command.set(actor)
        try:
            await send(key, **fields)
        finally:
            self._body_command.reset(token)

    async def _send(self, line: str, *, terminal: bool = False) -> None:
        if self._closing and not terminal:
            raise MineflayerProcessIOError("Mineflayer shutdown has started")
        if self._process.returncode is not None:
            raise MineflayerProcessEnded(
                "cannot send to ended Mineflayer bridge; "
                f"returncode={self._process.returncode}"
            )

        assert self._process.stdin is not None
        actor = self._body_command.get()
        if actor is not None:
            command = json.loads(line)
            if terminal or command.get("type") not in ("observe", "effect"):
                raise MineflayerProcessIOError("invalid body-bound command")
            command["body_actor"] = {"entity_id": actor.entity_id, "spawn_seq": actor.spawn_seq}
            line = json.dumps(command, separators=(",", ":")) + "\n"
        try:
            self._process.stdin.write(line.encode("utf-8"))
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise MineflayerProcessIOError(
                "could not write to Mineflayer bridge stdin"
            ) from exc


async def _terminate_child(process: asyncio.subprocess.Process) -> int:
    # Both signals apply only to the concrete, owned child process.
    if process.returncode is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
    try:
        return await asyncio.wait_for(process.wait(), timeout=2.0)
    except TimeoutError:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
    try:
        return await asyncio.wait_for(process.wait(), timeout=2.0)
    except TimeoutError as exc:
        raise MineflayerProcessEnded("owned Mineflayer child exit unconfirmed") from exc


def _require_positive_timeout(name: str, value: object) -> None:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or value <= 0
    ):
        raise MineflayerProcessStartError(
            f"{name} must be a positive number"
        )
