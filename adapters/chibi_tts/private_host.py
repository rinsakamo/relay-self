"""Serve the sealed private ReLM presentation stage and mount only its TTS routes.

This is a local transport host, not a renderer or an identity/permission source.
It never serves a workspace, arbitrary models, config secrets, vendor source
tree or external URLs. The owner-authenticated Console remains the parent of
the existing E4 renderer MessagePort; local OS processes remain trusted.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout, web
from local_bridge import (
    FORWARDED,
    LOOPBACK,
    MAX_PCM,
    RATE,
    _json_unique,
    _origin,
    _read_token,
    _token,
)
from relm_bundle import (
    E4_PATCH_SHA256,
    ENGINE_REVISION,
    ENGINE_TREE,
    SEALED_STATIC_SHA256,
    V6_PATCH_SHA256,
)

MODEL = "relm_preview_v6"
ASSET_SHA = "77bf13c86a8d31775ae0862975f0295d9942bde846851f68674bdeac7bfafbe6"
MODEL_SHA = "7aaa586e66b8b21a2db5f6108c39712e7b66843fb6577ce4f756052cf98c0ec9"
MODEL_MANIFEST_SHA = "a7907bb2c0ed502bfaa5ef99290c0e65f98542f15b59c3c982eaa691e3b2a7ff"
ENGINE_PINS = {
    "js/avatar.js": "cfe4c0ba7d93805a2adc8bc312d06edb670e53325881ab301a5651649afb99cd",
    "js/neutral-face-reference.js": "ac87fcae4c253ee6735092d6df90ffae63769cd7b71378a326e4157bec21c312",
    "js/relay-speech.js": "3ad1c0a618a776039a5337751f4808e737cc27a1a6203d6cf6cf06febe0a8988",
}
VOICE_PIN = {"profile_id": "relm-ja-111000", "voice": "relay", "language": "ja",
             "sample_rate": 24000,
             "config_sha256": "0b8351f65a5379075301b8904874447797116d1ef969a1ced13e5b5befcfa8af",
             "model_sha256": "ddf0cc0912f0042f9c1b37a22536f37ce10f88c6fbfa98ba74513c833396b6d9"}
MAX_STATIC = 64 * 1024 * 1024
MAX_FILE = 8 * 1024 * 1024
SHA = re.compile(r"[0-9a-f]{64}\Z")
JS_FILE = re.compile(r"js/[A-Za-z0-9_.-]+\.js\Z")
PART = re.compile(r"models/" + MODEL + r"/parts/[A-Za-z0-9_.-]+\.png\Z")
STATIC_NAMES = {"index.html", "models/index.json", f"models/{MODEL}/model.json",
                f"models/{MODEL}/relm-build-manifest.json", "relay-speech.html",
                "relay-speech.css", "relay-speech-page.mjs", "renderer_link.mjs",
                "relay-speech-local-config.mjs", "client_provider.mjs",
                "LICENSE", "THIRD_PARTY_NOTICES.md"}
REQUIRED = {"index.html", f"models/{MODEL}/model.json", f"models/{MODEL}/relm-build-manifest.json", "js/avatar.js",
            "js/neutral-face-reference.js", "js/relay-speech.js",
            f"models/{MODEL}/parts/ReLM-original-neutral-reference.png",
            f"models/{MODEL}/parts/ReLM-closed-eyelid-keyframe.png",
            f"models/{MODEL}/parts/ReLM-iris-free-sclera.png",
            "relay-speech.html", "relay-speech-page.mjs", "renderer_link.mjs",
            "relay-speech-local-config.mjs", "client_provider.mjs"}


def _allowed_static(name):
    return (type(name) is str and ".." not in name and "\\" not in name and
            (name in STATIC_NAMES or JS_FILE.fullmatch(name) is not None or
             PART.fullmatch(name) is not None))


@dataclass(frozen=True, slots=True)
class Stage:
    renderer_origin: str
    parent_origin: str
    files: dict[str, bytes] = field(repr=False)

    @property
    def csp(self):
        # The pinned official index has one inline module import. Permit only
        # its exact bytes instead of enabling arbitrary inline scripts.
        inline = re.findall(rb"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script\s*>",
                            self.files["index.html"], re.I | re.S)
        hashes = ["'sha256-" + base64.b64encode(hashlib.sha256(data).digest()).decode("ascii") + "'"
                  for data in inline]
        return ("default-src 'none'; script-src 'self' " + " ".join(hashes) +
                "; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:;"
                " media-src 'self' blob:; connect-src 'self'; frame-src 'self';"
                " frame-ancestors 'self' " + self.parent_origin +
                "; base-uri 'none'; object-src 'none'; form-action 'none'")


def load_stage(root: Path):
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Expected a sealed staged directory")
    root = root.resolve(strict=True)

    def read_file(name):
        p = root / name
        if p.resolve(strict=True) != p or not p.is_file() or p.is_symlink():
            raise ValueError("Invalid staged path")
        with p.open("rb") as f:
            data = f.read(MAX_FILE + 1)
        if len(data) > MAX_FILE:
            raise ValueError("Oversized staged file")
        return data

    manifest = _json_unique(read_file("bundle-manifest.json"))
    if (manifest.get("model") != MODEL or manifest.get("asset_zip_sha256") != ASSET_SHA
            or manifest.get("voice_profile") != VOICE_PIN
            or manifest.get("engine_revision") != ENGINE_REVISION or manifest.get("engine_tree") != ENGINE_TREE
            or manifest.get("e4_patch_sha256") != E4_PATCH_SHA256
            or manifest.get("v6_patch_sha256") != V6_PATCH_SHA256
            or manifest.get("schema") != 1 or type(manifest.get("muted")) is not bool):
        raise ValueError("Unapproved avatar/voice bundle")
    renderer_origin = manifest.get("renderer_origin", "")
    parent_origin = manifest.get("parent_origin", "")
    if (not isinstance(renderer_origin, str) or not _origin(renderer_origin, "localhost")
            or not isinstance(parent_origin, str) or not _origin(parent_origin, "127.0.0.1")
            or renderer_origin.rsplit(":",1)[1] == parent_origin.rsplit(":",1)[1]):
        raise ValueError("Invalid private origins")
    specs = manifest.get("files")
    if not isinstance(specs, dict) or set(specs) != set(SEALED_STATIC_SHA256) | {"relay-speech-local-config.mjs"}:
        raise ValueError("Incomplete stage manifest")
    if any(specs[name] != digest for name, digest in SEALED_STATIC_SHA256.items()):
        raise ValueError("Unapproved sealed static file manifest")
    files = {}
    total = 0
    for path, digest in specs.items():
        if not _allowed_static(path) or not isinstance(digest, str) or not SHA.fullmatch(digest):
            raise ValueError("Invalid static manifest entry")
        data = read_file(path)
        total += len(data)
        if total > MAX_STATIC or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Static stage integrity mismatch")
        files[path] = data
    if hashlib.sha256(files[f"models/{MODEL}/model.json"]).hexdigest() != MODEL_SHA:
        raise ValueError("Unapproved model.json")
    raw = files[f"models/{MODEL}/relm-build-manifest.json"]
    if hashlib.sha256(raw).hexdigest() != MODEL_MANIFEST_SHA:
        raise ValueError("Unapproved asset manifest")
    assets = _json_unique(raw)["files"]
    if set(f"models/{MODEL}/{name}" for name in assets) != {
            p for p in files if p.startswith(f"models/{MODEL}/") and not p.endswith("/relm-build-manifest.json")}:
        raise ValueError("Unexpected model asset set")
    if any(hashlib.sha256(files[f"models/{MODEL}/{name}"]).hexdigest() != expected
           for name, expected in assets.items()):
        raise ValueError("Unapproved model texture")
    if any(hashlib.sha256(files[name]).hexdigest() != expected for name, expected in ENGINE_PINS.items()):
        raise ValueError("Unapproved renderer patch")
    # The trusted generated config has no credential and selects only the
    # accepted model. All other bytes match the independent seal.
    import json
    cfg = json.dumps({"parentOrigin":parent_origin,"model":MODEL,"muted":manifest["muted"]},ensure_ascii=False,separators=(",",":"))
    expected = chr(10).join([
        'import {createChibiProvider} from "./client_provider.mjs";',
        'export const config=Object.freeze(' + cfg + ');',
        'export function createProvider(){return createChibiProvider();}',
        '',
    ]).encode()
    if files["relay-speech-local-config.mjs"] != expected:
        raise ValueError("Unexpected local renderer configuration")
    return Stage(renderer_origin, parent_origin, files)


def _mime(path):
    ext = Path(path).suffix
    return {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
            ".mjs": "text/javascript", ".json": "application/json", ".png": "image/png",
            ".md": "text/plain"}.get(ext, "text/plain")


def make_host(stage: Stage, bridge_origin: str, mount_token: str, *, deadline=65):
    if (not _origin(bridge_origin, "127.0.0.1") or not _token(mount_token)
            or bridge_origin.rsplit(":", 1)[1] in
            {stage.renderer_origin.rsplit(":", 1)[1], stage.parent_origin.rsplit(":", 1)[1]}
            or not 0 < deadline <= 65):
        raise ValueError("Invalid private bridge configuration")
    app = web.Application(client_max_size=16384)
    session_key = web.AppKey("client", ClientSession)

    async def lifespan(app):
        async with ClientSession(trust_env=False, auto_decompress=False,
                                 timeout=ClientTimeout(total=deadline)) as session:
            app[session_key] = session
            yield
    app.cleanup_ctx.append(lifespan)

    # Snapshot verified assets: no file reads from untrusted request paths.
    files = dict(stage.files)
    static_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                      "Referrer-Policy": "no-referrer", "Content-Security-Policy": stage.csp,
                      "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}

    def allowed_local(req):
        return (req.remote in LOOPBACK
                and req.headers.get("Host") == stage.renderer_origin.removeprefix("http://")
                and not any(h in req.headers for h in FORWARDED)
                and len(req.headers.getall("Host", [])) == 1)

    def fail(status):
        return web.json_response({"error": "private_tts_host"}, status=status,
                                 headers={"Cache-Control": "no-store"})

    async def static(req):
        if not allowed_local(req):
            return fail(403)
        path = req.match_info["path"] or "relay-speech.html"
        # The authenticated Console intentionally lives on 127.0.0.1,
        # while its child renderer is localhost. That frame navigation is
        # cross-site and uses no-referrer. CSP frame-ancestors restricts it
        # to the exact owner Console; other cross-site asset loads fail.
        if req.headers.get("Sec-Fetch-Site") == "cross-site" and not (
                path == "relay-speech.html" and req.headers.get("Sec-Fetch-Dest") == "iframe"
                and req.headers.get("Sec-Fetch-Mode") == "navigate"):
            return fail(403)
        if path not in files:
            return fail(404)
        return web.Response(body=files[path], content_type=_mime(path), headers=static_headers)

    async def proxy(req):
        # Mount token is kept here. Do not forward caller credentials or accept
        # arbitrary browser routes/destinations. Same-origin JSON POST only.
        if (not allowed_local(req) or req.headers.get("Origin") != stage.renderer_origin
                or len(req.headers.getall("Origin", [])) != 1 or "Authorization" in req.headers
                or req.headers.get("Sec-Fetch-Site") != "same-origin"
                or req.headers.get("Sec-Fetch-Mode") not in (None, "same-origin")
                or req.content_type != "application/json" or req.query_string):
            return fail(403)
        try:
            async with asyncio.timeout(5):
                data = await req.read()
                obj = _json_unique(data)
        except (ValueError, RecursionError, UnicodeError, TimeoutError, web.HTTPRequestEntityTooLarge):
            return fail(400)
        control = req.path in ("/relay-tts/stop", "/relay-tts/cancel")
        expected_fields = ({"epoch"} if req.path == "/relay-tts/stop" else
                           {"epoch", "sequence"} if control else
                           {"epoch", "sequence", "text", "language"})
        # Exact bridge owns further validation and authorization; use a tiny
        # allowlist here to prevent host route confusion.
        if set(obj) != expected_fields:
            return fail(400)
        try:
            client = req.app[session_key]
            async with client.post(bridge_origin + req.path, json=obj, allow_redirects=False,
                headers={"Host": stage.renderer_origin.removeprefix("http://"),
                         "Origin": stage.renderer_origin, "Authorization": "Bearer " + mount_token,
                         "Accept-Encoding": "identity", "Sec-Fetch-Site": "same-origin"}) as up:
                if up.status != 200:
                    return fail(up.status if up.status in (400, 401, 403, 409, 429, 503, 504) else 502)
                if up.headers.get("Content-Encoding") not in (None, "identity"):
                    return fail(502)
                limit = 4096 if control else MAX_PCM
                if up.content_length is not None and not 0 < up.content_length <= limit:
                    return fail(502)
                body = bytearray()
                async for part in up.content.iter_chunked(65536):
                    body.extend(part)
                    if len(body) > limit:
                        return fail(502)
                if not body:
                    return fail(502)
                if control:
                    if up.content_type != "application/json":
                        return fail(502)
                    result = _json_unique(body)
                    disposition = "STOP_REQUESTED" if req.path == "/relay-tts/stop" else "CANCEL_REQUESTED"
                    if (result.get("status") != disposition
                            or type(result.get("upstream_idle")) is not bool
                            or result.get("playback_confirmed") is not False):
                        return fail(502)
                    return web.json_response({"status": disposition,
                                              "upstream_idle": result["upstream_idle"],
                                              "playback_confirmed": False},
                                             headers={"Cache-Control": "no-store"})
                if (up.content_type != "application/octet-stream" or len(body) % 2
                        or up.headers.get("X-Sample-Rate") != str(RATE)
                        or up.headers.get("X-Relay-Voice-Profile") != VOICE_PIN["profile_id"]
                        or up.headers.get("X-Relay-Epoch") != obj["epoch"]
                        or up.headers.get("X-Relay-Sequence") != str(obj["sequence"])):
                    return fail(502)
                return web.Response(body=bytes(body), content_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "X-Sample-Rate": str(RATE), "X-Relay-Epoch": obj["epoch"],
                             "X-Relay-Sequence": str(obj["sequence"])})
        except TimeoutError:
            return fail(504)
        except asyncio.CancelledError:
            raise
        except Exception:
            return fail(502)

    app.router.add_post("/relay-tts/synthesize", proxy)
    app.router.add_post("/relay-tts/stop", proxy)
    app.router.add_post("/relay-tts/cancel", proxy)
    app.router.add_get("/{path:.*}", static)
    return app


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stage", type=Path, required=True)
    p.add_argument("--bridge-origin", required=True)
    p.add_argument("--mount-token-file", type=Path, required=True)
    p.add_argument("--serve", action="store_true", help="Explicitly start private loopback host")
    a = p.parse_args(argv)
    stage = load_stage(a.stage)
    app = make_host(stage, a.bridge_origin, _read_token(a.mount_token_file))
    if not a.serve:
        print("Sealed private stage and host configuration verified; no service started.")
        return
    port = int(stage.renderer_origin.rsplit(":", 1)[1])
    web.run_app(app, host="127.0.0.1", port=port, handler_cancellation=True,
                access_log=None, print=None, shutdown_timeout=20)


if __name__ == "__main__":
    main()
