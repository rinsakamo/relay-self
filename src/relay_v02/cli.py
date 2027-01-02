import argparse
import asyncio
import json
import logging
import signal
import sqlite3
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from .aituber import AituberStartup
from .area_exploration import validate_idle_seconds
from .backup import restore_bundle
from .budget import BudgetTargets
from .console_settings import console_endpoint, session_store
from .control import endpoint, runtime_window, summary_event
from .llama_backend import BUILD, SWA_FIXED_BUILD, LlamaBackend
from .llama_profile import llama_profile_preparation
from .minecraft_dev import DevStartup, ObservationStartup, configured_world
from .plugins import (
    BodyTransportLost,
    MockBackend,
    MockWorldBody,
    PaperUnavailable,
    PreparationOutage,
    SurvivalWorld,
)
from .runtime import start
from .state import nonempty, require
from .storage import create, exclusive, import_external_knowledge, prepare_world_classification
from .studio_runner import StudioStartup, studio_session, validate_studio_lan


@dataclass(frozen=True)
class RestartPolicy:
    delay_seconds: int = 10
    max_restarts: int = 3
    reset_seconds: int = 600
    paper_seconds: int = 60

    def __post_init__(self):
        require(
            all(
                type(n) is int and 1 <= n <= 86400
                for n in (self.delay_seconds, self.reset_seconds, self.paper_seconds)
            )
            and type(self.max_restarts) is int
            and 0 <= self.max_restarts <= 100,
            "invalid restart limits",
        )


def restart_delay(exc, policy, failures, *, body, backend):
    """Only explicit transient errors and confirmed old-session release permit a fresh start."""
    if not all(getattr(plugin, "restart_safe", False) is True for plugin in (body, backend)):
        return None
    errors = exc if isinstance(exc, ExceptionGroup) else ExceptionGroup("start", [exc])
    transient, other = errors.split((PreparationOutage, BodyTransportLost, PaperUnavailable))
    if other is not None:
        return None
    if transient.split(PaperUnavailable)[1] is None:
        return policy.paper_seconds, failures
    if failures < policy.max_restarts:
        return policy.delay_seconds, failures + 1
    logging.error("Automatic restart limit reached (%s)", failures)
    return None


def _new_world(world):
    if isinstance(world, DevStartup):
        raise ValueError("Minecraft DEV requires the locked individual directory")
    if isinstance(world, ObservationStartup):
        from adapters.mineflayer.v02_observe import MineflayerObservationBody

        return MineflayerObservationBody(world.native(), allow_respawn=True)
    if world == "mock_survival":
        return SurvivalWorld()
    if world == "mock":
        return MockWorldBody()
    raise ValueError("unsupported WorldBody")


def config(path, creating, *, launch_options=None, return_binding=None):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    require(
        data.keys()
        <= {
            "directory",
            "world",
            "backend",
            "llama_cpp",
            "minecraft_observe",
            "minecraft_dev",
            "aituber_private",
            "studio_private",
            "activity_world",
            "soul",
            "initial_self",
            "save_seconds",
            "backup_directory",
            "backup_retention",
            "backup_daily",
            "backup_time",
            "restart",
            "console",
            "idle_explore_seconds",
            "explore_regions",
        },
        "unknown config key",
    )
    if "explore_regions" in data:
        require(type(data["explore_regions"]) is bool, "explore_regions must be boolean")
        if launch_options is not None:
            launch_options["explore_regions"] = data["explore_regions"]
    if "idle_explore_seconds" in data:
        value = data["idle_explore_seconds"]
        validate_idle_seconds(value)
        if launch_options is not None:
            launch_options["idle_explore_seconds"] = value
    lan = None
    if "console" in data:
        lan = console_endpoint(data["console"], path.resolve().parent)
        if launch_options is not None:
            launch_options["lan"] = lan
    if "restart" in data:
        settings = data["restart"]
        require(
            isinstance(settings, dict)
            and settings.keys()
            <= {"delay_seconds", "max_restarts", "reset_seconds", "paper_seconds"},
            "invalid restart configuration",
        )
        policy = RestartPolicy(**settings)
        if launch_options is not None:
            launch_options["restart_policy"] = policy
    require(nonempty(data.get("directory")), "directory required")
    backend_type = data.get("backend", "mock")
    require(backend_type in ("mock", "llama_cpp"), "unsupported Backend")
    if data.get("world") == "studio_private":
        require(return_binding is None and "studio_private" in data
                and ("console" not in data or lan is not None)
                and not (data.keys() & {"aituber_private", "restart"}),
                "closed Studio requires its own loopback configuration")
        activity = None
        if "activity_world" in data:
            require(data["activity_world"] in {"mock_survival", "minecraft_dev", "minecraft_observe"},
                    "unsupported Studio activity World")
            activity = configured_world(
                {"world": data["activity_world"], **{k:v for k,v in data.items()
                  if k in {"minecraft_dev", "minecraft_observe", "llama_cpp"}}}, backend_type)
        else:
            require(not data.keys() & {"minecraft_dev", "minecraft_observe", "idle_explore_seconds", "explore_regions"},
                    "Studio physical operation requires explicit activity_world")
        world = StudioStartup.from_config(data["studio_private"], activity=activity)
    elif data.get("world") == "aituber_private":
        require("activity_world" not in data, "activity_world requires Studio")
        require(return_binding is None and "aituber_private" in data
                and not (data.keys() & {"minecraft_dev", "minecraft_observe", "console", "studio_private"}),
                "private presentation requires its own local configuration")
        world = AituberStartup.from_config(data["aituber_private"])
    else:
        require(not (data.keys() & {"aituber_private", "studio_private", "activity_world"}),
                "private presentation settings require matching world")
        world = configured_world(data, backend_type, return_binding=return_binding)
    profile_preparation = budget_targets = None
    if backend_type == "llama_cpp":
        settings = data.get("llama_cpp")
        require(
            isinstance(settings, dict)
            and {"endpoint", "model"}
            <= settings.keys()
            <= {"endpoint", "model", "profile", "budget", "engine_build", "expected_build", "cache_prompt"},
            "llama_cpp requires endpoint and model settings",
        )
        require(not {"engine_build", "expected_build"} <= settings.keys(),
                "set only llama_cpp.engine_build (expected_build is a legacy alias)")
        engine_build = settings.get("engine_build", settings.get("expected_build", BUILD))
        cache_prompt = settings.get("cache_prompt", False)
        # Keep the legacy adapter call contract exactly; only the explicit
        # new profile supplies additional engine settings.
        engine = ({} if engine_build == BUILD and cache_prompt is False else
                  dict(engine_build=engine_build, cache_prompt=cache_prompt))
        backend = LlamaBackend(settings["endpoint"], settings["model"], **engine)
        if engine_build == SWA_FIXED_BUILD:
            require("profile" in settings, "fixed SWA engine requires its measured profile")
        if "budget" in settings:
            targets = settings["budget"]
            require("profile" in settings, "llama_cpp.budget requires llama_cpp.profile")
            require(
                isinstance(targets, dict)
                and targets.keys() == {"select_seconds", "think_seconds", "think_output_tokens"},
                "invalid llama_cpp.budget settings",
            )
            budget_targets = BudgetTargets(**targets)
        if "profile" in settings:
            profile = settings["profile"]
            require(
                isinstance(profile, dict)
                and {"directory", "rig"} <= profile.keys() <= {"directory", "rig", "force"}
                and nonempty(profile["directory"])
                and type(profile.get("force", False)) is bool,
                "invalid llama_cpp.profile settings",
            )
            profile_preparation = llama_profile_preparation(
                (path.parent / profile["directory"]).resolve(),
                profile["rig"],
                force=profile.get("force", False),
                **engine,
            )
    else:
        require("llama_cpp" not in data, "llama_cpp settings require the llama_cpp Backend")
        backend = MockBackend()
    if isinstance(world, (AituberStartup, StudioStartup)) and backend_type == "llama_cpp":
        require(profile_preparation is not None and budget_targets is not None,
                "private presentation requires explicitly budgeted llama_cpp")
    if creating or "soul" in data:
        require(nonempty(data.get("soul")), "soul text required")
    texts = data.get("initial_self", [])
    require(isinstance(texts, list) and all(nonempty(t) for t in texts), "invalid initial_self")
    interval = data.get("save_seconds", 60)
    require(type(interval) is int and 0 < interval <= 86400, "invalid save_seconds")
    directory = data.get("backup_directory")
    keep = data.get("backup_retention", 7)
    daily = data.get("backup_daily", True)
    time = data.get("backup_time", "00:00")
    require(directory is None or nonempty(directory), "invalid backup directory")
    require(type(keep) is int and 1 <= keep <= 365, "invalid backup retention")
    require(type(daily) is bool, "invalid backup_daily")
    require(
        isinstance(time, str)
        and len(time) == 5
        and time[2] == ":"
        and time[:2].isascii()
        and time[:2].isdigit()
        and time[3:].isascii()
        and time[3:].isdigit(),
        "backup_time must be HH:MM",
    )
    hour, minute = int(time[:2]), int(time[3:])
    require(hour < 24 and minute < 60, "invalid backup time")
    options = dict(
        directory=path.parent / directory if directory is not None else None,
        retention=keep,
        daily=daily,
        daily_minute=hour * 60 + minute,
    )
    return (
        (path.parent / data["directory"]).resolve(),
        data.get("soul"),
        texts,
        interval,
        world,
        options,
        backend,
        budget_targets,
        profile_preparation,
    )


def active(session):
    def report(event):
        if event["event_type"] == "RUN_ENDED":
            print(json.dumps(summary_event(event), ensure_ascii=False), flush=True)

    session.individual.continuity.subscribe(report)
    p = session.perception
    budget = {"cognition_budgets": {key: value for key, value in asdict(session.budgets).items()
                                      if value is not None}} if session.budgets else {}
    print(
        json.dumps(
            dict(
                status="ACTIVE",
                self_id=session.individual.self_id,
                session_id=session.session_id,
                supported_operations=sorted(session.supported_operations),
                sequence=p.sequence,
                BodyHealth=p.get("BodyHealth").state.value,
                BodyHunger=p.get("BodyHunger").state.value,
                **budget,
            )
        ),
        flush=True,
    )


async def launch(
    root,
    interval,
    world,
    backup_options=None,
    *,
    backend=None,
    profile_preparation=None,
    budget_targets=None,
    restart_policy=RestartPolicy(),
    arm_isolated_dev=False,
    arm_private_aituber=False,
    dev_prompts=False,
    mock_fixture=False,
    idle_explore_seconds=None,
    explore_regions=None,
):
    require(
        type(dev_prompts) is bool and (not dev_prompts or type(backend) is LlamaBackend),
        "DEV prompt inspection requires llama_cpp",
    )
    if isinstance(world, DevStartup):
        require(arm_isolated_dev is True, "isolated DEV session is not armed")
        if world.sends:
            require(
                isinstance(backend, LlamaBackend)
                and profile_preparation is not None and budget_targets is not None,
                "outbound Minecraft requires the budgeted Backend",
            )
    private_presentation = isinstance(world, AituberStartup)
    authenticated_minecraft = isinstance(world, ObservationStartup) and world.auth == "microsoft"
    require(arm_private_aituber == private_presentation,
            "private presentation requires explicit local start")
    if private_presentation and isinstance(backend, LlamaBackend):
        require(profile_preparation is not None and budget_targets is not None,
                "private presentation requires explicitly budgeted llama_cpp")
    backend = MockBackend() if backend is None else backend
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    operation = None
    session_id = None
    requested_from = None
    closing = False
    active_since = None
    failures = 0

    def shutdown():
        nonlocal closing
        closing = True
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown)

    def on_active(session):
        nonlocal session_id, active_since, dev_prompts
        if dev_prompts:
            session.execution.cognition.dev_prompts = True
            dev_prompts = False  # Only this Session, not a subsequent Launcher restart.
        elif (
            mock_fixture is True and world == "mock_survival"
            and type(backend) is MockBackend and type(body) is SurvivalWorld
        ):
            session.execution.cognition.mock_fixture = True
        session_id = session.session_id
        active_since = loop.time()
        active(session)

    async def manage(request):
        nonlocal operation, requested_from
        if request.keys() != {"op"}:
            return dict(status="REJECTED")
        op = request["op"]
        if op == "status":
            status = "STOPPING" if stop.is_set() else ("RUNNING" if session_id else "STARTING")
            return dict(
                status=status,
                session_id=session_id,
                last_operation=operation,
                previous_session=requested_from,
            )
        if op not in ("restart", "shutdown"):
            return dict(status="REJECTED")
        if stop.is_set():
            return dict(status="BUSY")
        if op == "restart" and (authenticated_minecraft or isinstance(world, (DevStartup, AituberStartup))):
            return dict(status="REJECTED", reason="LOCAL_DEV_START_REQUIRED")
        if op == "restart" and session_id is None:
            return dict(status="REJECTED", reason="NOT_RUNNING")
        operation = op
        requested_from = session_id
        stop.set()
        return dict(status="ACCEPTED", session_id=session_id)

    with exclusive(root):
        async with endpoint(root / "launcher.sock", manage):
            while True:
                body = (world.body(root) if isinstance(world, DevStartup) else
                        world.body() if private_presentation else _new_world(world))
                try:
                    await start(
                        root,
                        backend,
                        body,
                        stop,
                        on_active,
                        interval=interval,
                        timeout=120 if private_presentation else (60 if profile_preparation else (30 if authenticated_minecraft else 10)),
                        profile_preparation=profile_preparation,
                        budget_targets=budget_targets,
                        backup_options=backup_options,
                        locked=True,
                        control=runtime_window,
                        idle_explore_seconds=idle_explore_seconds, explore_regions=explore_regions,
                    )
                except (ConnectionError, ExceptionGroup) as exc:
                    if stop.is_set() or authenticated_minecraft or isinstance(world, (DevStartup, AituberStartup)):
                        raise  # One explicitly armed DEV launch never reconnects or retries.
                    if (
                        active_since is not None
                        and loop.time() - active_since >= restart_policy.reset_seconds
                    ):
                        failures = 0
                    retry = restart_delay(exc, restart_policy, failures, body=body, backend=backend)
                    if retry is None:
                        raise
                    delay, failures = retry
                    requested_from, session_id = session_id, None
                    operation = "restarting"
                    logging.warning("Session ended: %s; fresh start in %ds", exc, delay)
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=delay)
                    except TimeoutError:
                        pass
                    if stop.is_set():
                        break
                else:
                    if operation != "restart" or closing:
                        break
                    failures = 0
                stop = asyncio.Event()
                active_since = session_id = None
                operation = "restarting"


def main():
    parser = argparse.ArgumentParser(prog="relay", allow_abbrev=False)
    parser.add_argument(
        "command",
        choices=(
            "create", "start", "restore", "console", "console-password", "console-revoke-all",
            "prepare-world-classification", "knowledge-import", "studio",
        ),
        default="start",
        nargs="?",
    )
    parser.add_argument("--config", type=Path, default=Path("relay.toml"))
    restore_modes = parser.add_mutually_exclusive_group()
    restore_modes.add_argument("--backup-from", type=Path)
    restore_modes.add_argument("--resume-restore", action="store_true")
    restore_modes.add_argument("--rollback-restore", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--studio-lan-port", type=int)
    parser.add_argument("--arm-isolated-dev", action="store_true")
    parser.add_argument("--arm-private-aituber", action="store_true")
    parser.add_argument("--local-console-http", action="store_true")
    parser.add_argument("--paper-directory", type=Path)
    parser.add_argument("--dev-prompts", action="store_true")
    parser.add_argument("--knowledge-file", type=Path)
    args = parser.parse_args()
    try:
        require((args.command == "knowledge-import") == (args.knowledge_file is not None),
                "knowledge-import requires --knowledge-file")
        creating = args.command == "create"
        has_restore = bool(args.backup_from or args.resume_restore or args.rollback_restore)
        require(has_restore == (args.command == "restore"), "restore requires an explicit mode")
        require(
            not args.arm_isolated_dev or args.command in ("start", "studio"),
            "only start/studio can arm a Minecraft DEV session",
        )
        require(args.studio_lan_port is None or args.command == "studio",
                "--studio-lan-port is only for studio")
        require(not args.arm_private_aituber or args.command in ("start", "studio"),
                "only start/studio can arm a private presentation session")
        require(not args.dev_prompts or args.command == "start", "only start can enable DEV prompts")
        require(not args.local_console_http or args.command in (
            "console", "console-password", "console-revoke-all", "studio",
        ), "only Console can use authenticated local HTTP")
        require(
            args.paper_directory is None or args.command == "console" and args.local_console_http,
            "a managed Paper directory requires authenticated local Console HTTP",
        )
        if args.command in ("console-password", "console-revoke-all"):
            # Local revocation must not depend on unrelated World, Backend or TLS settings.
            directory = tomllib.loads(args.config.read_text(encoding="utf-8")).get("directory")
            require(nonempty(directory), "directory required")
            root = (args.config.parent / directory).resolve()
            sessions = session_store(root, args.config.resolve(), local_http=args.local_console_http)
            if args.command == "console-password":
                import getpass

                from .console_login import set_password

                require(sys.stdin.isatty(), "set the Console password in a local terminal")
                password = getpass.getpass("Console password: ")
                require(password == getpass.getpass("Confirm: "), "passwords do not match")
                set_password(sessions, password)
            else:
                sessions.revoke_all()
            print(json.dumps(dict(status="REVOKED_ALL")))
            return 0
        if args.command == "knowledge-import":
            directory = tomllib.loads(args.config.read_text(encoding="utf-8")).get("directory")
            require(nonempty(directory), "directory required")
            root = (args.config.parent / directory).resolve()
            with args.knowledge_file.open("rb") as stream:
                raw = stream.read(512 * 1024 + 1)
            require(len(raw) <= 512 * 1024, "knowledge import too large")
            ids = import_external_knowledge(root, json.loads(raw))
            print(json.dumps(dict(status="KNOWLEDGE_IMPORTED", ids=ids)))
            return 0
        launch_options = {}
        root, soul, texts, interval, world, backup_options, backend, targets, profile = config(
            args.config, creating, launch_options=launch_options
        )
        lan = launch_options.pop("lan", None)
        dev = isinstance(world, DevStartup)
        private_presentation = isinstance(world, AituberStartup)
        studio = isinstance(world, StudioStartup)
        require(studio == (args.command == "studio"),
                "studio_private requires the explicit studio command and separate Self creation")
        if studio:
            require(args.arm_isolated_dev == isinstance(world.activity, DevStartup),
                    "Studio minecraft_dev requires --arm-isolated-dev")
            require(args.arm_private_aituber and args.local_console_http,
                    "closed Studio requires --arm-private-aituber and --local-console-http")
            validate_studio_lan(args.port, world, lan, args.studio_lan_port)
        if args.dev_prompts:
            require(lan is None and type(backend) is LlamaBackend, "local llama_cpp DEV only")
            launch_options["dev_prompts"] = True
        elif lan is None and world == "mock_survival" and type(backend) is MockBackend:
            launch_options["mock_fixture"] = True
        if args.command == "start":
            require(args.arm_isolated_dev == dev, "minecraft_dev requires --arm-isolated-dev")
            require(args.arm_private_aituber == private_presentation,
                    "aituber_private requires --arm-private-aituber")
        require(not (private_presentation and creating),
                "create the Self separately, then issue its exact disclosure grant")
        if creating:
            if isinstance(world, ObservationStartup):
                created_id = create(root, soul, texts, world="minecraft")
            else:
                created_id = create(root, soul, texts)
            if dev:
                world.provision(root, created_id)
            print(json.dumps(dict(status="CREATED", self_id=created_id)))
        elif args.command == "prepare-world-classification":
            require(isinstance(world, ObservationStartup), "Minecraft profile required")
            inserted = prepare_world_classification(root, "minecraft")
            print(json.dumps(dict(status="CLASSIFICATION_PREPARED", inserted=inserted)))
        elif args.command == "restore":
            generation = restore_bundle(root, args.backup_from, rollback=args.rollback_restore)
            print(json.dumps(dict(status="RESTORED", generation=generation)))
        elif args.command == "studio":
            asyncio.run(studio_session(
                root, args.config.resolve(), args.port, world, backend, interval=interval,
                backup_options=backup_options, profile_preparation=profile, budget_targets=targets,
                on_active=active, idle_explore_seconds=launch_options.get("idle_explore_seconds"),
                explore_regions=launch_options.get("explore_regions"),
                **({"lan": lan, "lan_port": args.studio_lan_port} if lan is not None else {}),
            ))
        elif args.command == "console":
            from .console import serve_console

            require(1 <= args.port <= 65535, "invalid port")
            console_options = {"local_start_only": True} if dev or private_presentation else {}
            if args.local_console_http:
                console_options["local_http"] = True
            if args.paper_directory is not None:
                from .console_chat import PaperChat
                from .paper_chat_log import PaperChatLog
                from .paper_local import LocalPaper

                require(lan is None and isinstance(world, ObservationStartup),
                        "Paper management needs a local Minecraft target")
                directory = (args.config.parent / args.paper_directory).resolve(strict=True)
                require(world.auth == "offline",
                        "managed Paper does not yet bind authenticated generations; use explicitly owned local Paper")
                require(not (directory.is_relative_to(root) or root.is_relative_to(directory)),
                        "Paper directory must be separate from the Self directory")
                console_options.update(
                    owned_paper=LocalPaper(directory, world).controller(),
                    paper_chat=PaperChat(read=PaperChatLog(directory / "logs" / "latest.log")),
                )
            serve_console(root, args.config.resolve(), args.port, lan=lan, **console_options)
        else:
            asyncio.run(
                launch(
                    root,
                    interval,
                    world,
                    backup_options,
                    backend=backend,
                    profile_preparation=profile,
                    **launch_options,
                    **({"arm_isolated_dev": True} if dev else {}),
                    **({"arm_private_aituber": True} if private_presentation else {}),
                    **({"budget_targets": targets} if targets is not None else {}),
                )
            )
    except (OSError, ValueError, sqlite3.Error, ExceptionGroup, ImportError) as exc:
        print(f"relay: {exc or type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
