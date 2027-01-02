"""Explicit local DEV target. Configuration alone never authorizes a connection."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .agro import AGRO_OPERATIONS, LEGACY_AGRO_OPERATIONS
from .creation import CREATE_OPERATIONS
from .equipment import EQUIPMENT_OPERATIONS
from .menu import MENU_OPERATIONS
from .state import require, valid_id
from .storage import exclusive, read_json

if TYPE_CHECKING:
    from adapters.mineflayer.v02_home_corridor import NativeCorridorBinding
    from adapters.mineflayer.v02_return_evidence import NativeReturnBinding

# The installed core must import without the repository-local adapter.
_LOCAL_MOVE_MODES = ("adjacent_once", "observed_steps")


@dataclass(frozen=True)
class ObservationStartup:
    port: int
    username: str
    life_view: str = field(default="off", kw_only=True)
    auth: str = field(default="offline", kw_only=True)

    def __post_init__(self):
        require(
            type(self.port) is int and 1 <= self.port <= 65535 and self.port != 25565,
            "Minecraft DEV requires a dedicated non-default port",
        )
        require(
            isinstance(self.username, str) and re.fullmatch(r"[A-Za-z0-9_]{3,16}", self.username),
            "Minecraft DEV requires a valid dedicated bot username",
        )

        require(self.life_view in ("off", "v1", "paper_home_v1", "paper_home_return_v1"), "invalid Minecraft life view")
        require(
            self.auth in ("offline", "microsoft") and (self.auth == "offline" or
                (self.port >= 1024 and self.life_view != "paper_home_return_v1")),
            "Microsoft requires isolated local Java profile and no legacy return binding",
        )

    def native(
        self, chat="off", move="off", *, creation="off", gather="off",
        sleep=False, release=False, equipment=False, look=False, agro=False, menu=False, menu_extended=False,
    ):
        from adapters.mineflayer.python_protocol import MineflayerLaunchConfig

        return MineflayerLaunchConfig(
            host="127.0.0.1", port=self.port, username=self.username, version="1.21.8",
            auth=self.auth, chat=chat, move=move, life_view=self.life_view, creation=creation, gather=gather,
            sleep=sleep, release=release, equipment=equipment, look=look, agro=agro,
            **({"menu": True, "menu_extended": menu_extended} if menu else {}),
        )


@dataclass(frozen=True)
class DevStartup(ObservationStartup):
    operations: frozenset[str]
    chat: str
    move: str = "off"
    menu_view: str = field(default="off", kw_only=True)
    return_binding: NativeReturnBinding | NativeCorridorBinding | None = field(
        default=None, kw_only=True
    )

    def __post_init__(self):
        super().__post_init__()
        returning = self.life_view == "paper_home_return_v1"
        if returning:
            from adapters.mineflayer.v02_home_corridor import NativeCorridorBinding
            from adapters.mineflayer.v02_return_evidence import NativeReturnBinding

            binding = {"off": NativeReturnBinding, "home_corridor": NativeCorridorBinding}
            require(
                type(self.return_binding) is binding.get(self.move)
                and self.operations == frozenset({"MOVE"}) and self.chat == "off",
                "return view is read-only without an explicit isolated return binding",
            )
        else:
            require(self.return_binding is None, "return binding requires the isolated return view")
        require(self.chat in ("off", "receive", "reply_public"), "invalid Minecraft chat mode")
        require(
            self.menu_view in ("off", "paper_container_v1", "paper_container_v2")
            and (self.operations & MENU_OPERATIONS) == (
                MENU_OPERATIONS if self.menu_view != "off" else frozenset()
            ) and not (returning and self.menu_view != "off"),
            "menu operations require explicit full family and pinned paper_container companion",
        )
        require(
            isinstance(self.operations, frozenset)
            and self.operations <= {
                "EAT", "REST", "ATTACK", "MOVE", "DIG", "ACQUIRE", "SLEEP", "DROP", "LOOK",
                *CREATE_OPERATIONS, *EQUIPMENT_OPERATIONS, *AGRO_OPERATIONS, *MENU_OPERATIONS,
            }
            and (self.operations & EQUIPMENT_OPERATIONS) in (frozenset(), EQUIPMENT_OPERATIONS)
            and (self.operations & AGRO_OPERATIONS) in (frozenset(), LEGACY_AGRO_OPERATIONS, AGRO_OPERATIONS)
            and ("SLEEP" not in self.operations or self.life_view in ("v1", "paper_home_v1"))
            and (self.move in ("off", *_LOCAL_MOVE_MODES) or (
                self.move == "home_corridor" and returning
            ))
            and ("MOVE" in self.operations) == (self.move in _LOCAL_MOVE_MODES or returning)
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
        route = self.return_binding.for_self(journal.self_id) if self.return_binding else None
        creation = self.operations & CREATE_OPERATIONS
        mode = "both" if len(creation) == 2 else next(iter(creation), "off").lower()
        dig, acquire = "DIG" in self.operations, "ACQUIRE" in self.operations
        gather = "both" if dig and acquire else "dig" if dig else "acquire" if acquire else "off"
        return LiveBody(
            self.native(
                self.chat, self.move, creation=mode, gather=gather,
                sleep="SLEEP" in self.operations, release="DROP" in self.operations,
                equipment=EQUIPMENT_OPERATIONS <= self.operations, look="LOOK" in self.operations,
                agro=LEGACY_AGRO_OPERATIONS <= self.operations,
                menu=self.menu_view != "off", menu_extended=self.menu_view == "paper_container_v2",
            ),
            journal=journal, operations=self.operations, route=route,
        )


def configured_world(data, backend_type, *, return_binding=None):
    kind = data.get("world", "mock")
    require(return_binding is None or kind == "minecraft_dev", "return binding requires DEV")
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
    if isinstance(settings, dict) and "auth" in settings:
        require(settings["auth"] in ("offline", "microsoft"), "invalid Minecraft authentication mode")
        fields.add("auth")
    if isinstance(settings, dict) and "life_view" in settings:
        require(settings["life_view"] in ("v1", "paper_home_v1", "paper_home_return_v1"), "invalid Minecraft life view")
        fields.add("life_view")
    if kind == "minecraft_dev":
        if isinstance(settings, dict) and settings.get("life_view") == "paper_home_return_v1":
            require(return_binding is not None, "return view is read-only without an explicit binding")
        fields |= {"operations", "chat"}
        if isinstance(settings, dict) and "menu_view" in settings:
            require(settings["menu_view"] in ("paper_container_v1", "paper_container_v2"), "invalid menu view")
            fields.add("menu_view")
        if isinstance(settings, dict) and "move" in settings:
            require(settings["move"] in (*_LOCAL_MOVE_MODES, "home_corridor"), "invalid MOVE mode")
            fields.add("move")
    require(
        isinstance(settings, dict)
        and settings.keys() == fields
        and settings["isolated_dev"] is True,
        "exact, isolated Minecraft DEV settings required",
    )
    if kind == "minecraft_observe":
        require(backend_type == "mock", "observation DEV requires the mock Backend")
        return ObservationStartup(
            settings["port"], settings["username"], life_view=settings.get("life_view", "off"),
            auth=settings.get("auth", "offline"),
        )
    ops = settings["operations"]
    require(
        isinstance(ops, list)
        and all(isinstance(v, str) for v in ops)
        and len(set(ops)) == len(ops),
        "operations must be explicit and unique",
    )
    world = DevStartup(
        settings["port"], settings["username"], frozenset(ops), settings["chat"],
        settings.get("move", "off"), life_view=settings.get("life_view", "off"),
        return_binding=return_binding, menu_view=settings.get("menu_view", "off"),
        auth=settings.get("auth", "offline"),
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
