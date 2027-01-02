"""Compose the closed owner Studio and one real Self in the same process.

The closed Studio has an optional read-only static presentation view. There
is no acoustic playback, external renderer, platform credential or automatic
restart. An explicitly armed HTTPS LAN view can share this exact Studio
Body and optionally receive correlated local speech PCM. Production
AITuberKit remains a separate Body.
"""
import asyncio
import re
import signal
import socket
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from time import time_ns

from .console_settings import LanEndpoint, require_home_bind, session_store
from .control import endpoint, runtime_window
from .disclosure import SharedContext
from .perception import Frame, State
from .plugins import BodyBindings, communication_owner
from .runtime import start
from .state import require
from .storage import exclusive, restore
from .studio_audio import PhoneAudioConfig
from .studio_presentation import StudioPresentation

_WORLD = re.compile(r"[a-zA-Z0-9_.-]{1,64}")


@dataclass(frozen=True)
class StudioStartup:
    world_id: str
    self_id: str
    soul_version: str
    experience_refs: tuple = ()
    relationships: bool = False
    presentation: StudioPresentation = StudioPresentation()
    phone_audio: PhoneAudioConfig | None = None
    automatic_talk: bool = False
    talk_max_segments: int = 3
    knowledge_refs: tuple = ()
    understanding_refs: tuple = ()
    will_refs: tuple = ()
    experience_context: bool = False
    semantic_recall_model_dir: str | None = None
    activity: object = None  # Explicit validated normal World startup, not another Self.
    live_activity: bool = False
    session_experiences: bool = False

    def __post_init__(self):
        require(type(self.world_id) is str and _WORLD.fullmatch(self.world_id) is not None,
                "invalid Studio world")
        require(type(self.relationships) is bool, "invalid Studio relationship grant")
        require(type(self.presentation) is StudioPresentation, "invalid Studio presentation")
        require(self.phone_audio is None or type(self.phone_audio) is PhoneAudioConfig,
                "invalid Studio phone audio")
        require(type(self.automatic_talk) is bool and type(self.talk_max_segments) is int
                and 1 <= self.talk_max_segments <= 8, "invalid TALK configuration")
        require(self.automatic_talk or not (self.knowledge_refs or self.understanding_refs or self.will_refs or self.experience_context or self.session_experiences),
                "typed recall requires AUTOMATIC TALK")
        model = self.semantic_recall_model_dir
        require(model is None or (
            self.automatic_talk and type(model) is str and model.strip() and model.isprintable()
        ), "semantic recall requires AUTOMATIC TALK and a local model directory")
        require(type(self.live_activity) is bool and type(self.session_experiences) is bool
                and (self.activity is None or self.automatic_talk)
                and (not self.live_activity or self.activity is not None), "invalid Studio activity")
        self.grant()

    def grant(self):
        return SharedContext(
            self.self_id, self.soul_version, self.experience_refs,
            "private-studio:" + self.world_id if self.relationships else None,
            self.knowledge_refs,self.understanding_refs,self.will_refs,self.experience_context,
            self.live_activity, self.session_experiences,
        )

    @classmethod
    def from_config(cls, data, *, activity=None):
        require(type(data) is dict and {"world_id", "self_id", "soul_version"} <= data.keys()
                <= {"world_id", "self_id", "soul_version", "experience_refs", "relationships", "presentation", "phone_audio",
                    "automatic_talk", "talk_max_segments", "knowledge_refs", "understanding_refs", "will_refs",
                    "experience_context", "semantic_recall_model_dir", "live_activity", "session_experiences"},
                "invalid closed Studio configuration")
        refs = data.get("experience_refs", [])
        require(type(refs) is list and all(type(row) is list for row in refs),
                "invalid Studio experience grant")
        knowledge=data.get("knowledge_refs",[])
        understanding=data.get("understanding_refs",[])
        will=data.get("will_refs",[])
        require(type(knowledge) is list and all(type(row) is str for row in knowledge)
                and all(type(rows) is list and all(type(row) is list for row in rows)
                        for rows in (understanding,will)),"invalid Studio recall grants")
        require(data.get("automatic_talk") is True or not (knowledge or understanding or will),
                "typed recall requires AUTOMATIC TALK")
        return cls(**{key: value for key, value in data.items()
                       if key not in {"experience_refs", "presentation", "phone_audio","knowledge_refs","understanding_refs","will_refs"}},
                   experience_refs=tuple(tuple(row) for row in refs),
                   knowledge_refs=tuple(knowledge),
                   understanding_refs=tuple(tuple(row) for row in understanding),
                   will_refs=tuple(tuple(row) for row in will),

                   presentation=StudioPresentation.from_config(data.get("presentation", {})),
                   activity=activity,
                   phone_audio=(PhoneAudioConfig.from_config(data["phone_audio"])
                                if "phone_audio" in data else None))

    def body(self, *, root=None):
        from .studio_body import StudioViewerRegistry, StudioWorld
        from .studio_viewer_store import StudioViewerStore

        registry = (None if root is None else StudioViewerRegistry(
            self.self_id, self.world_id, store=StudioViewerStore(root, self.self_id, self.world_id)))
        if self.automatic_talk:
            from .talk_studio import TalkStudioWorld

            studio = TalkStudioWorld(self.world_id, self.grant(), registry=registry,
                                     max_segments=self.talk_max_segments)
            if self.activity is not None:
                from .cli import _new_world
                from .minecraft_dev import DevStartup
                activity = self.activity.body(root) if isinstance(self.activity, DevStartup) else _new_world(self.activity)
                return OutdoorStudioWorld(activity, studio)
            return studio
        return StudioWorld(self.world_id, self.grant(), registry=registry)


class OutdoorStudioWorld:
    """One ordinary physical World Body with a separate private voice/chat port.

    Both are attached to the same Self/session. Physical requests and Native
    receipts are delegated verbatim, including WAL, sequence and release proof.
    This wrapper never implements another physical policy or cognition loop.
    """
    def __init__(self, physical, studio, *, actor_links=(), world_disclosure=None):
        from .channels import ActorLink
        require(type(actor_links) is tuple and all(type(link) is ActorLink for link in actor_links)
                and len({actor for link in actor_links for actor in link.actors})
                    == sum(len(link.actors) for link in actor_links), "invalid actor link authority")
        require(world_disclosure is None or callable(world_disclosure), "invalid World channel grant")
        self.actor_links = actor_links
        self.world_disclosure = world_disclosure
        if hasattr(studio, "cross_channel"):
            studio.cross_channel = True
        self._body_bindings = BodyBindings(physical, studio)
        self.interface_route = studio.route
        self._readers = {}
        self._next_channel = False
        self._generation = None
        self._interface_sequence = -1
        self._interface_retired = False
        self._interface_identity = None
        self._channel_changed = asyncio.Event()

    @property
    def body_bindings(self):
        return self._body_bindings

    @property
    def physical(self):
        return self.body_bindings.activity

    @property
    def studio(self):
        return self.body_bindings.communication

    @property
    def restart_safe(self):
        return self.physical.restart_safe and self.studio.restart_safe and not self._readers

    # Narrow read/CHAT compatibility surface for existing WorldBody callers.
    # Studio management and optional physical actions bind their actual owner,
    # not a method-name table or an implicit fallback to the other route.
    @property
    def route(self):
        return self.studio.route

    @property
    def disclosure(self):
        return self.studio.disclosure

    @property
    def identity(self):
        return self.studio.identity

    @property
    def connected(self):
        return self.studio.connected

    @property
    def accepting(self):
        return self.studio.accepting

    def speech_events(self):
        return self.studio.speech_events()

    async def send_chat(self, binding, text, ref, *, expression=None):
        return await self.studio.send_chat(binding, text, ref, expression=expression)

    async def connect(self, self_id, session_id):
        if self._readers or self._generation is not None:
            raise ValueError("presentation generation already connected")
        try:
            operations = await self.physical.connect(self_id, session_id)
            scope = await self.studio.connect(self_id, session_id)
            require(scope == frozenset({"CHAT"}), "presentation must own only CHAT")
            self._generation = self.studio.speech_events()["epoch"]
            self._interface_sequence = -1
            self._interface_identity = (self_id, session_id)
            self._interface_retired = False
            require(self._generation is not None, "presentation generation unconfirmed")
            return operations | scope
        except BaseException:
            await self.close()
            raise

    async def operate(self, operation, target, ref):
        if operation == "CHAT":
            return await self.studio.operate(operation, target, ref)
        return await self.physical.operate(operation, target, ref)

    async def observe(self):
        # Two independent readers; at most one outstanding task per lane.
        # Alternating ready sources prevents a rolling game observation stream
        # from starving a confirmed comment, and never renumbers either stream.
        while True:
            for channel, owner in ((False, self.physical), (True, self.studio)):
                if channel and self._interface_retired:
                    continue
                if channel not in self._readers:
                    self._readers[channel] = asyncio.create_task(owner.observe())
            changed = asyncio.create_task(self._channel_changed.wait()) if self._interface_retired else None
            try:
                await asyncio.wait(tuple(self._readers.values()) + ((changed,) if changed else ()),
                                   return_when=asyncio.FIRST_COMPLETED)
                if changed is not None and changed.done():
                    self._channel_changed.clear()
                    continue
                break
            finally:
                if changed is not None:
                    changed.cancel()
                    await asyncio.gather(changed, return_exceptions=True)
        channel = self._next_channel
        if channel not in self._readers or not self._readers[channel].done():
            channel = not channel
        self._next_channel = not channel
        reader = self._readers.pop(channel)
        try:
            frame = reader.result()
        except (ConnectionError, OSError):
            if not channel:
                raise  # Physical owner failures keep their existing HOLD/STOP boundary.
            self._interface_retired = True
            self._interface_sequence += 1
            return Frame(*self._interface_identity, self._interface_sequence, time_ns() // 1_000_000,
                         (State("InterfaceReady", 0),), interface_route=self.interface_route,
                         interface_generation=self._generation)
        if channel:
            self._interface_sequence = frame.sequence
            if frame.percepts == (State("InterfaceReady", 0),):
                self._interface_retired = True
            return replace(frame, interface_route=self.interface_route, interface_generation=self._generation)
        return frame

    async def reconnect_communication(self, studio):
        """Explicit local owner replaces only a retired adapter, on the same route.

        A changed disclosure policy or unknown old writer needs ordinary new
        Session admission. No automatic reconnect or pending utterance replay.
        """
        if (not self._interface_retired or self._interface_identity is None
                or True in self._readers or studio is self.studio
                or studio.route != self.interface_route or studio.disclosure != self.disclosure
                or getattr(studio, "talk_enabled", False) is not True
                or getattr(studio, "chat_expressions", ()) != getattr(self.studio, "chat_expressions", ())
                or getattr(studio, "chat_visibility", "PRIVATE") != getattr(self.studio, "chat_visibility", "PRIVATE")
                or not studio.restart_safe):
            raise ValueError("unavailable communication reattachment")
        await self.studio.close()
        require(self.studio.restart_safe, "old communication authority not retired")
        try:
            if hasattr(studio, "cross_channel"):
                studio.cross_channel = True
            scope = await studio.connect(*self._interface_identity)
            require(scope == frozenset({"CHAT"}), "invalid communication capability")
            generation = studio.speech_events()["epoch"]
            require(generation is not None and generation != self._generation, "stale communication generation")
        except BaseException:
            await studio.close()
            raise
        self._body_bindings = BodyBindings(self.physical, studio)
        self._generation = generation
        self._interface_sequence = -1
        self._interface_retired = False
        self._channel_changed.set()

    async def close(self):
        readers, self._readers = tuple(self._readers.values()), {}
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        self._generation = None
        self._interface_identity = None
        self._channel_changed.set()
        # Closing presentation does not certify any physical release. Join
        # both authorities and propagate a failure of either closer.
        results = await asyncio.gather(self.studio.close(), self.physical.close(), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result


async def _serve_bound(app, port, stop, *, host, tls, label):
    import uvicorn

    class Server(uvicorn.Server):
        def capture_signals(self):
            return nullcontext()

    server = Server(uvicorn.Config(
        app, host=host, port=port, access_log=False, proxy_headers=False,
        limit_concurrency=32, timeout_graceful_shutdown=2, **tls,
    ))

    async def finish():
        await stop.wait()
        server.should_exit = True

    # Own the exact listener; uvicorn does not terminate the event
    # loop with SystemExit on an occupied host/port.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    watcher = None
    try:
        sock.bind((host, port))
        sock.listen()
        sock.setblocking(False)
        watcher = asyncio.create_task(finish())
        await server.serve(sockets=[sock])
        if not server.started and not stop.is_set():
            raise ConnectionError(f"closed Studio could not open its {label} endpoint")
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        sock.close()


async def serve_local(app, port, stop):
    await _serve_bound(app, port, stop, host="127.0.0.1", tls={}, label="loopback")


def validate_studio_lan(port, world, lan, lan_port):
    """LAN config and explicit CLI arm are inseparable; never bind a second port by default."""
    require((lan is None) == (lan_port is None),
            "closed Studio LAN requires [console] access=lan and --studio-lan-port together")
    require(world.phone_audio is None or lan is not None,
            "Studio phone audio requires the explicitly armed LAN listener")
    if lan is not None:
        require(type(lan) is LanEndpoint, "invalid closed Studio LAN interface")
        require_home_bind(lan.address)
        require(type(lan_port) is int and 1024 <= lan_port <= 65535 and lan_port != port,
                "closed Studio LAN requires a distinct high port")
        renderer = world.presentation.renderer_origin
        require(renderer is None or lan_port != int(renderer.rsplit(":", 1)[1]),
                "closed Studio LAN port must differ from the local renderer")
        if world.phone_audio is not None:
            bridge = world.phone_audio.bridge_port
            require(bridge not in (port, lan_port)
                    and (renderer is None or bridge != int(renderer.rsplit(":", 1)[1])),
                    "Studio phone audio bridge must use a distinct local port")


async def serve_lan(app, port, stop, lan, tls):
    """Own only the explicitly configured private HTTPS socket, never a wildcard."""
    require(type(lan) is LanEndpoint, "invalid closed Studio LAN interface")
    require_home_bind(lan.address)
    require(type(port) is int and 1024 <= port <= 65535, "invalid closed Studio LAN port")
    require(tls == dict(ssl_certfile=str(lan.cert), ssl_keyfile=str(lan.key)),
            "invalid closed Studio TLS listener settings")

    await _serve_bound(app, port, stop, host=str(lan.address.ip), tls=tls, label="HTTPS LAN")


async def studio_session(
    root: Path, config: Path, port: int, world: StudioStartup, backend, *,
    interval=60, backup_options=None, profile_preparation=None, budget_targets=None,
    serve=serve_local, on_active=lambda session: None, signals=True,
    lan=None, lan_port=None, serve_lan_listener=serve_lan, idle_explore_seconds=None,
    explore_regions=None,
):
    """Use the exact body object in Runtime and the authenticated private UI.

    The injected serve callable exists for ASGI-only integration tests, not
    for accepting another Studio authority from a network/client.
    """
    from .console import app_for
    from .console_login import ConsoleLogin

    require(type(world) is StudioStartup and type(port) is int and 1 <= port <= 65535,
            "invalid closed Studio entry point")
    validate_studio_lan(port, world, lan, lan_port)
    # Fail before cognition if credentials, TLS or disclosure do not exist.
    # A LAN session never reuses the PC HTTP cookie namespace or password store.
    lan_auth = None
    tls = None
    if lan is not None:
        tls = lan.tls()
        lan_auth = ConsoleLogin(session_store(root, config, local_http=False), secure_cookie=True)
    auth = ConsoleLogin(session_store(root, config, local_http=True), secure_cookie=False)
    presentation = world.presentation.load(config, root)
    audio = world.phone_audio.load(config, root) if world.phone_audio is not None else None
    model_dir = (config.resolve().parent / world.semantic_recall_model_dir
                 if world.semantic_recall_model_dir is not None else None)
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    ready = loop.create_future()
    body = None
    installed = []
    retirement = None
    speech_epoch = None

    def shutdown():
        nonlocal retirement
        channel = communication_owner(body) if body is not None else None
        if channel is not None and channel.connected and channel.identity is not None:
            epoch = channel.speech_events()["epoch"] or speech_epoch
            channel.stop_studio(channel.identity[1])
        else:
            epoch = speech_epoch
        if audio is not None and epoch is not None and retirement is None:
            retirement = asyncio.create_task(audio.retire(epoch))
        stop.set()

    def active(session):
        on_active(session)
        ready.set_result(session)

    async def manage(request):
        if request == {"op": "status"}:
            channel = communication_owner(body)
            return dict(status="STOPPING" if stop.is_set() else
                        "RUNNING" if ready.done() else "STARTING",
                        session_id=channel.identity[1] if channel.identity else None)
        if request == {"op": "shutdown"}:
            shutdown()
            return dict(status="ACCEPTED")
        return dict(status="REJECTED", reason="LOCAL_DEV_START_REQUIRED")

    try:
        if signals:
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, shutdown)
                installed.append(sig)
        with exclusive(root):
            world.grant().validate(restore(root))
            body = world.body(root=root)
            async with endpoint(root / "launcher.sock", manage):
                runtime_task = asyncio.create_task(start(
                    root, backend, body, stop, active, locked=True, control=runtime_window,
                    interval=interval, backup_options=backup_options,
                    timeout=120 if profile_preparation else (30 if getattr(world.activity, "auth", None) == "microsoft" else 10),
                    profile_preparation=profile_preparation, budget_targets=budget_targets,
                    semantic_recall_model_dir=model_dir, idle_explore_seconds=idle_explore_seconds,
                    explore_regions=explore_regions,
                ))
                serving = lan_serving = None
                try:
                    await asyncio.wait((ready, runtime_task), return_when=asyncio.FIRST_COMPLETED)
                    if runtime_task.done() or stop.is_set():
                        await runtime_task
                        return
                    outlet = communication_owner(body)
                    app = app_for(
                        root, config, port, auth=auth, local_http=True, local_start_only=True,
                        studio_world=outlet, studio_stop=shutdown, studio_presentation=presentation,
                    )
                    # Compose both applications before creating another listener.
                    # The phone receives only the server-authorized audio endpoint,
                    # never local renderer or transport credentials.
                    speech_epoch = outlet.speech_events()["epoch"]
                    phone = None
                    if lan is not None:
                        phone = app_for(
                            root, config, lan_port, auth=lan_auth, lan=lan, local_start_only=True,
                            studio_world=outlet, studio_stop=shutdown, studio_phone=True,
                            studio_phone_audio=audio,
                        )
                    serving = asyncio.create_task(serve(app, port, stop))
                    if phone is not None:
                        lan_serving = asyncio.create_task(serve_lan_listener(phone, lan_port, stop, lan, tls))
                    listeners = tuple(task for task in (runtime_task, serving, lan_serving)
                                      if task is not None)
                    await asyncio.wait(listeners, return_when=asyncio.FIRST_COMPLETED)
                    # Either failure retires the other side; do not reconnect/retry.
                    shutdown()
                    results = await asyncio.gather(*listeners, return_exceptions=True)
                    for result in results:
                        if isinstance(result, BaseException):
                            raise result
                finally:
                    shutdown()
                    tasks = tuple(task for task in (runtime_task, serving, lan_serving) if task is not None)
                    await asyncio.gather(*tasks, return_exceptions=True)
                    if retirement is not None:
                        await asyncio.gather(retirement, return_exceptions=True)
    finally:
        for sig in installed:
            loop.remove_signal_handler(sig)
