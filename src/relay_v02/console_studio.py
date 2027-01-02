"""Owner-only private Studio view bound to the actual in-process Body."""
from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

from .console_auth import SessionStateError
from .console_login import LOGIN, LOGOUT
from .studio_audio import RATE, AudioUnavailable, PhoneAudioEvent, valid_epoch, valid_sequence

STUDIO_STATUS = "/api/studio/status"
STUDIO_ADMIT = "/api/studio/viewer/admit"
STUDIO_REVOKE = "/api/studio/viewer/revoke"
STUDIO_COMMENT = "/api/studio/comment"
STUDIO_STOP = "/api/studio/stop"
STUDIO_FLOOR = "/api/studio/floor/open"
STUDIO_PRESENTATION = "/api/studio/presentation"
STUDIO_SPEECH_EVENTS = "/api/studio/speech-events"
STUDIO_PORTRAIT = "/api/studio/portrait"
STUDIO_STAGE = "/studio/stage"
STUDIO_SPEAKER = "/studio/speaker"
STUDIO_AUDIO_CAPABILITY = "/api/studio/audio-capability"
STUDIO_AUDIO_STATUS = "/api/studio/audio/status"
STUDIO_AUDIO_PCM = "/api/studio/audio/pcm"
STUDIO_READ_ROUTES = frozenset({STUDIO_STATUS, STUDIO_PRESENTATION, STUDIO_PORTRAIT, STUDIO_STAGE, STUDIO_SPEECH_EVENTS, STUDIO_SPEAKER, STUDIO_AUDIO_CAPABILITY})
STUDIO_WRITE_ROUTES = frozenset({
    STUDIO_ADMIT, STUDIO_REVOKE, STUDIO_COMMENT, STUDIO_STOP, STUDIO_FLOOR,
})
STUDIO_AUDIO_WRITE_ROUTES = frozenset({STUDIO_AUDIO_STATUS, STUDIO_AUDIO_PCM})
STUDIO_ROUTES = STUDIO_READ_ROUTES | STUDIO_WRITE_ROUTES | STUDIO_AUDIO_WRITE_ROUTES
STUDIO_PHONE_WRITE_ROUTES = frozenset({STUDIO_ADMIT, STUDIO_COMMENT})
STUDIO_PHONE_ASSETS = frozenset(("studio-phone.js", "studio-phone.css"))
STUDIO_PHONE_GET_ROUTES = frozenset({"/", "/studio", STUDIO_STATUS, STUDIO_AUDIO_CAPABILITY,
                                      *(f"/assets/{name}" for name in STUDIO_PHONE_ASSETS)})


def phone_route(method, path):
    # A separate closed view. Audio only through per-viewer exact event routes;
    # no lifecycle, execution, raw renderer feed or general Console endpoints.
    return (method == "GET" and path in STUDIO_PHONE_GET_ROUTES
            or method == "POST" and path in STUDIO_PHONE_WRITE_ROUTES | STUDIO_AUDIO_WRITE_ROUTES | {
                LOGIN, LOGOUT,
            })


def _public_fields(snapshot):
    # Only the typed Studio presentation is returned, never a Runtime dump,
    # prompt, audit object or arbitrary nested metadata.
    if not snapshot["connected"]:
        return dict(connected=False, session_id=None, accepting=False, viewers=[], comments=[], outputs=[],
                    floor_open=False)
    return {
        "connected": snapshot["connected"],
        "session_id": snapshot["session_id"],
        "accepting": snapshot["accepting"],
        "floor_open": bool(snapshot.get("floor_open", False)),
        **({"automatic_talk": True} if snapshot.get("automatic_talk") is True else {}),
        "viewers": [
            {key: row[key] for key in ("handle", "display_name")}
            for row in snapshot["viewers"]
        ],
        "comments": [
            {key: row[key] for key in ("sequence", "speech_sequence", "display_name", "text", "status")}
            for row in snapshot["comments"]
        ],
        "outputs": [
            {key: row[key] for key in ("request_id", "response_to", "text", "expression")
             if key in row}
            for row in snapshot["outputs"]
        ],
    }


def _phone_fields(snapshot):
    if not snapshot["connected"] or not snapshot["accepting"]:
        return dict(connected=snapshot["connected"], session_id=None, accepting=False,
                    viewers=[], comments=[], outputs=[])
    projection = _public_fields(snapshot)
    projection.pop("floor_open")
    projection.pop("automatic_talk", None)
    # Reply correspondence remains visible but request capability/IDs used
    # for feedback are unnecessary on the phone view.
    for row in projection["outputs"]:
        row.pop("request_id", None)
    return projection


def _presentation_fields(snapshot, presentation):
    # A separate projection deliberately omits all owner/identity/request
    # IDs, decision metadata, unseen inputs, and private cognition material.
    # STOP clears the stage even while the owner control page is still
    # waiting for normal Runtime shutdown. A caption is a delivered mock
    # Body output, not a claim of acoustic playback.
    if not snapshot["connected"] or not snapshot["accepting"]:
        return dict(active=False, name=None, portrait_version=None, comments=[], latest=None)
    latest = snapshot["outputs"][-1] if snapshot["outputs"] else None
    result = dict(
        active=True, name=presentation.name, portrait_version=presentation.portrait_version,
        comments=[{key: row[key] for key in ("display_name", "text")}
                  for row in snapshot["comments"][-8:]],
        latest=None if latest is None else {key: latest[key] for key in ("text", "expression")},
    )
    if presentation.renderer_origin is not None:
        result["speaker_available"] = True
    return result


def _rejected(status=400):
    return JSONResponse({"status": "REJECTED"}, status_code=status)


def install_studio(app, studio, stop, auth, assets, presentation, *, phone=False, phone_audio=None):
    """Mount on authenticated Console only. All mutation authority is synchronous."""
    def current(request, issue):
        # The existing auth lock checks the cookie at the final bounded issue
        # point; revocation and mutation cannot race in separate awaits.
        try:
            allowed, result = auth.sessions.while_current(
                request.cookies.get(auth.cookie_name), issue,
            )
        except (OSError, SessionStateError):
            request.state.paper_auth_lost = 503
            return JSONResponse({"status": "UNAVAILABLE"}, status_code=503)
        if not allowed:
            request.state.paper_auth_lost = 401
            return JSONResponse({"status": "LOGIN_REQUIRED"}, status_code=401)
        return result

    @app.get("/studio")
    async def page():
        # Static shell only. Owner auth is mandatory for every data/API request.
        return FileResponse(assets / ("studio-phone.html" if phone else "studio.html"))

    if not phone:
        @app.get(STUDIO_STAGE)
        async def stage(request: Request):
            return current(request, lambda: FileResponse(assets / "stage.html"))

        @app.get(STUDIO_SPEAKER)
        async def speaker(request: Request):
            def issue():
                if presentation.renderer_origin is None:
                    return Response(status_code=404)
                # Origin comes only from validated owner startup configuration.
                html = (assets / "speaker.html").read_text(encoding="utf-8")
                return HTMLResponse(html.replace("__RELAY_RENDERER_ORIGIN__", presentation.renderer_origin, 1))
            return current(request, issue)

        @app.get(STUDIO_PRESENTATION)
        async def read_presentation(request: Request):
            return current(request, lambda: _presentation_fields(studio.studio_status(), presentation))

        @app.get(STUDIO_SPEECH_EVENTS)
        async def read_speech_events(request: Request):
            return current(request, studio.speech_events)

        @app.get(STUDIO_PORTRAIT)
        async def portrait(request: Request):
            def issue():
                snapshot = studio.studio_status()
                if (not snapshot["connected"] or not snapshot["accepting"] or presentation.portrait is None):
                    return Response(status_code=404)
                return Response(presentation.portrait, media_type="image/png",
                                headers={"X-Relay-Studio-Portrait": presentation.portrait_version})

            return current(request, issue)

    if phone:
        @app.get(STUDIO_AUDIO_CAPABILITY)
        async def audio_capability(request: Request):
            return current(request, lambda: {"available": phone_audio is not None})

        def audio_fields(request, *, pcm=False):
            fields = request.state.studio_fields
            keys = {"session_id", "handle"} | ({"epoch", "sequence"} if pcm else set())
            ordered = getattr(studio, "talk_enabled", False) is True and type(fields) is dict and "after" in fields
            if ordered:
                keys |= {"epoch", "after"}
            if (type(fields) is not dict or set(fields) != keys
                    or any(type(fields[k]) is not str or not 1 <= len(fields[k]) <= 128
                           for k in ("session_id", "handle"))
                    or pcm and (not valid_epoch(fields["epoch"]) or not valid_sequence(fields["sequence"]))
                    or ordered and (not valid_epoch(fields["epoch"])
                        or type(fields["after"]) is not int or not 0 <= fields["after"] <= 2**53-1
                        or pcm and fields["sequence"] <= fields["after"])):
                return None
            return fields

        def audio_event(fields):
            if "after" in fields:
                return studio.phone_audio_after(fields["session_id"], fields["handle"],
                                                fields["epoch"], fields["after"])
            return studio.phone_audio(fields["session_id"], fields["handle"])

        @app.post(STUDIO_AUDIO_STATUS)
        async def audio_status(request: Request):
            if phone_audio is None:
                return _rejected(404)
            fields = audio_fields(request)
            if fields is None:
                return _rejected()

            def issue():
                ordered = getattr(studio, "talk_enabled", False) is True
                if ordered and "after" not in fields:
                    # Explicit ON must skip all prior delivery, even unsupported
                    # or expired latest text. Never rewind to an older playable event.
                    active, epoch, sequence = studio.phone_audio_watermark(fields["session_id"], fields["handle"])
                else:
                    active, epoch, event = audio_event(fields)
                    sequence = event.sequence if event else None
                status = {"active": active, "epoch": epoch, "sequence": sequence}
                if ordered:
                    status["ordered"] = True
                return status
            return current(request, issue)

        @app.post(STUDIO_AUDIO_PCM)
        async def audio_pcm(request: Request):
            if phone_audio is None:
                return _rejected(404)
            fields = audio_fields(request, pcm=True)
            if fields is None:
                return _rejected()

            def snapshot():
                _, _, event = audio_event(fields)
                return event if event is not None and event.matches(fields) else _rejected(409)
            event = current(request, snapshot)
            if type(event) is not PhoneAudioEvent:
                return event
            try:
                pcm = await phone_audio.synthesize(event)
            except AudioUnavailable as failure:
                # Revoked authentication must not be masked by a transport error.
                status = failure.status
                return current(request, lambda: _rejected(status))

            def issue():
                _, _, latest = audio_event(fields)
                if latest != event:
                    return _rejected(409)
                # Requalify exact session, actor, epoch and speech at final
                # issuance under the existing auth lock. No credential/text
                # from the phone was forwarded to the synth endpoint.
                return Response(pcm, media_type="application/octet-stream", headers={
                    "X-Sample-Rate": str(RATE), "X-Relay-Epoch": event.epoch,
                    "X-Relay-Sequence": str(event.sequence),
                })
            return current(request, issue)

    @app.get(STUDIO_STATUS)
    async def status(request: Request):
        return current(request, lambda: (_phone_fields if phone else _public_fields)(studio.studio_status()))

    @app.post("/api/studio/{command:path}")
    async def mutate(command: str, request: Request):
        if request.url.path not in (STUDIO_PHONE_WRITE_ROUTES if phone else STUDIO_WRITE_ROUTES):
            return JSONResponse({}, status_code=404)
        fields = request.state.studio_fields
        expected = {
            "viewer/admit": {"session_id", "display_name"},
            "viewer/revoke": {"session_id", "handle"},
            "comment": {"session_id", "handle", "text"},
            "stop": {"session_id"},
            "floor/open": {"session_id"},
        }.get(command)
        optional = {"response_to", "reaction"} if command == "comment" and not phone else (
            {"audience_handles"} if command == "floor/open" and not phone
            and getattr(studio, "talk_enabled", False) is True else set())
        if expected is None or not expected <= fields.keys() <= expected | optional or any(
            type(value) is not str for value in fields.values()
        ):
            return _rejected()

        def issue():
            snapshot = studio.studio_status()
            if (not snapshot["connected"] or not snapshot["accepting"]
                    or snapshot["session_id"] != fields["session_id"]):
                return _rejected(409)
            session = fields["session_id"]
            try:
                if command == "viewer/admit":
                    handle = studio.admit_viewer(fields["display_name"], session_id=session)
                    return {"status": "ACCEPTED", "handle": handle}
                if command == "viewer/revoke":
                    if studio.revoke_viewer(fields["handle"], session_id=session):
                        return {"status": "ACCEPTED"}
                    return _rejected(409)
                if command == "comment":
                    sequence = studio.submit_comment(
                        fields["handle"], fields["text"], session_id=session,
                        response_to=fields.get("response_to"), reaction=fields.get("reaction"),
                    )
                    return {"status": "ACCEPTED", "sequence": sequence}
                if command == "floor/open":
                    observe = getattr(studio, "open_floor", None)
                    if observe is None:
                        return _rejected(409)
                    kwargs = {}
                    if "audience_handles" in fields:
                        handles = fields["audience_handles"].split(",")
                        if not 1 <= len(handles) <= 8 or any(not h for h in handles):
                            return _rejected()
                        kwargs["audience_handles"] = tuple(handles)
                    return {"status": "ACCEPTED", "sequence": observe(session_id=session, **kwargs)}
                if studio.stop_studio(session):
                    # Closes the intake boundary, not acoustic playback proof.
                    stop()
                    return {"status": "STOPPING"}
                return _rejected(409)
            except (ValueError, RuntimeError, TypeError):
                return _rejected(409)

        return current(request, issue)
