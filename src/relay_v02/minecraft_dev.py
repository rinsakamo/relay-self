"""Explicit local DEV target. Configuration alone never authorizes a connection."""

import re
from dataclasses import dataclass

from .state import require, valid_id
from .storage import exclusive, read_json


@dataclass(frozen=True)
class ObservationStartup:
    port: int
    username: str

    def __post_init__(self):
        require(
            type(self.port) is int and 1 <= self.port <= 65535 and self.port != 25565,
            "Minecraft DEV requires a dedicated non-default port",
        )
        require(
            isinstance(self.username, str) and re.fullmatch(r"[A-Za-z0-9_]{3,16}", self.username),
            "Minecraft DEV requires a valid dedicated bot username",
        )

    def native(self, chat="off", move="off"):
        from adapters.mineflayer.python_protocol import MineflayerLaunchConfig

        return MineflayerLaunchConfig(
            host="127.0.0.1", port=self.port, username=self.username, version="1.21.8",
            chat=chat, move=move,
        )


@dataclass(frozen=True)
class DevStartup(ObservationStartup):
    operations: frozenset[str]
    chat: str
    move: str = "off"

    def __post_init__(self):
        super().__post_init__()
        require(self.chat in ("off", "receive", "reply_public"), "invalid Minecraft chat mode")
        require(
            isinstance(self.operations, frozenset)
            and self.operations <= {"EAT", "REST", "ATTACK", "MOVE"}
            and self.move in ("off", "adjacent_once")
            and ("MOVE" in self.operations) == (self.move == "adjacent_once")
            and (self.operations or self.chat != "off"),
            "unsupported or empty Minecraft DEV capabilities; MOVE needs a current route source",
        )

    @property
    def sends(self):
        return bool(self.operations) or self.chat == "reply_public"

    @staticmethod
    def _identity(root):
        ident = read_json(root / "self.json").get("self_id")
        require(valid_id(ident), "invalid WorldBody individual")
        return ident

    def provision(self, root, created_id):
        """Only called as part of explicit Self creation; never from start or restore."""
        if self.operations:
            from adapters.mineflayer.v02_effects import EffectJournal

            with exclusive(root):
                require(self._identity(root) == created_id, "individual changed during create")
                EffectJournal.create(root / "world.sqlite3", created_id)

    def body(self, root):
        from adapters.mineflayer.v02_effects import EffectJournal
        from adapters.mineflayer.v02_live import LiveBody
        from adapters.mineflayer.v02_move import MoveHold

        journal = None
        if self.operations:
            journal = EffectJournal(root / "world.sqlite3", self._identity(root))
            try:
                require(journal.ready(), "unresolved native operation; no new connection")
            except MoveHold as exc:
                raise ValueError("unverified physical journal") from exc
        return LiveBody(
            self.native(self.chat, self.move), journal=journal, operations=self.operations
        )


def configured_world(data, backend_type):
    kind = data.get("world", "mock")
    sections = data.keys() & {"minecraft_observe", "minecraft_dev"}
    if kind in ("mock", "mock_survival"):
        require(not sections, "Minecraft settings require the matching world")
        return kind
    require(
        kind in ("minecraft_observe", "minecraft_dev") and sections == {kind},
        "unsupported WorldBody",
    )
    settings = data[kind]
    fields = {"isolated_dev", "port", "username"}
    if kind == "minecraft_dev":
        fields |= {"operations", "chat"}
        if isinstance(settings, dict) and "move" in settings:
            require(settings["move"] == "adjacent_once", "expected adjacent_once")
            fields.add("move")
    require(
        isinstance(settings, dict)
        and settings.keys() == fields
        and settings["isolated_dev"] is True,
        "exact, isolated Minecraft DEV settings required",
    )
    if kind == "minecraft_observe":
        require(backend_type == "mock", "observation DEV requires the mock Backend")
        return ObservationStartup(settings["port"], settings["username"])
    ops = settings["operations"]
    require(
        isinstance(ops, list)
        and all(isinstance(v, str) for v in ops)
        and len(set(ops)) == len(ops),
        "operations must be explicit and unique",
    )
    world = DevStartup(
        settings["port"], settings["username"], frozenset(ops), settings["chat"],
        settings.get("move", "off"),
    )
    if world.sends:
        backend = data.get("llama_cpp")
        require(
            backend_type == "llama_cpp"
            and isinstance(backend, dict)
            and {"profile", "budget"} <= backend.keys(),
            "outbound Minecraft operations require an explicitly budgeted llama_cpp Backend",
        )
    return world
