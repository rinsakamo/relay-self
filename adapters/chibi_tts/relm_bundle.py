"""Prepare the exact *private* ReLM E5 static renderer bundle, offline.

Only the pinned public engine source and two approved local patches, the
approved model ZIP, and existing Relay adapters are used. Nothing is executed
except local Git object reads and patch application in a new isolated staging
directory. Never installs or launches an engine, synthesizer or browser.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

ENGINE_REVISION = "ff2cfd99816e11b31e4f81f14c95241a310e6765"
ENGINE_TREE = "a32b48438e969875cd04994abbcedf7fa7d974a6"
MODEL = "relm_preview_v6"
ASSET_ZIP_SHA256 = "77bf13c86a8d31775ae0862975f0295d9942bde846851f68674bdeac7bfafbe6"
E4_PATCH_SHA256 = "dee47e1a24e37d7516041f5fc15e5ea8dc5796fb51ffb5fc01a186701c500742"
V6_PATCH_SHA256 = "aa0e6100a2ec684dde07529ba27fae280bf2368fd0cba73ceb2ea3df3d27ef89"
MODEL_SHA256 = "7aaa586e66b8b21a2db5f6108c39712e7b66843fb6577ce4f756052cf98c0ec9"
VOICE_PROFILE = {
    "profile_id": "relm-ja-111000",
    "voice": "relay",
    "language": "ja",
    "sample_rate": 24000,
    "config_sha256": "0b8351f65a5379075301b8904874447797116d1ef969a1ced13e5b5befcfa8af",
    "model_sha256": "ddf0cc0912f0042f9c1b37a22536f37ce10f88c6fbfa98ba74513c833396b6d9",
}
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
PREFIX = f"models/{MODEL}/"
MODEL_MEMBERS = {
    "model.json", "relm-build-manifest.json",
    *(f"parts/L{i:03}.png" for i in range(20)),
    "parts/ReLM-closed-eyelid-keyframe.png",
    "parts/ReLM-iris-free-sclera.png",
    "parts/ReLM-original-neutral-reference.png",
}
ASSET_PATCH_PATH = "engine/relay-rigid-eye-v6.patch"
ZIP_MEMBERS = {
    *(PREFIX + name for name in MODEL_MEMBERS),
    ASSET_PATCH_PATH, "engine/v5-to-v6.patch", "README-ja.md",
    "verification/report.json", "preview/ReLM-v5-v6-eye-comparison.png",
}
ENGINE_FILES = {
    "index.html", "LICENSE", "THIRD_PARTY_NOTICES.md",
    *(f"js/{name}.js" for name in (
        "avatar", "clip", "hands", "keyshape", "liplook", "lipsync", "toon", "twin",
    )),
}
ADAPTER_FILES = {
    "keshin2d/relay-speech-page.mjs": "e8090ec8dd79ac4fa86ae00d3571f8925f3b2322e09a06b153ad4da61bab8a1d",
    "keshin2d/relay-speech.css": "6b8491db1131ecfa7b330ae7c51e24f5c7358b16c89f5bd776e79e9d72138fff",
    "keshin2d/relay-speech.html": "fd609432d8e5af1efa9069ae113a85c89cdda027d8f42b50731ccf220c430aef",
    "keshin2d/renderer_link.mjs": "1632f6e625f956c30877abe106726e5d96028d207da8db19d3b350debf9f38b5",
    "chibi_tts/client_provider.mjs": "bf8e8806580d062d12d8a92d95b93f4de606f133f36d1bda08b098ef245fdc89",
}
STATIC_FILES = {
    *ENGINE_FILES, *(PREFIX + name for name in MODEL_MEMBERS),
    *(Path(name).name for name in ADAPTER_FILES),
    "js/relay-speech.js", "js/neutral-face-reference.js",
    "models/index.json", "relay-speech-local-config.mjs",
}

# Exact stage pin set, independent of the untrusted stage manifest. Only the
# generated loopback origin/mute configuration may vary.
SEALED_STATIC_SHA256 = {
    "LICENSE": "31589b8bf677e699cba9e646ae4b88dd76fb502dccf47cfa9482d0aad1ad2f4a",
    "THIRD_PARTY_NOTICES.md": "bf605cfa91c8bdae1c8684faead171f3cbe3b966278a45a5be8741804be9b28f",
    "client_provider.mjs": "bf8e8806580d062d12d8a92d95b93f4de606f133f36d1bda08b098ef245fdc89",
    "index.html": "bdbc1937e7c8c8dcac6c3d5da3a74f5aa198c0cc818bfbcc8b9f8e9b393d95c7",
    "js/avatar.js": "cfe4c0ba7d93805a2adc8bc312d06edb670e53325881ab301a5651649afb99cd",
    "js/clip.js": "490314d15907226fcda65a26c6cb7ac13e3fbe764221c3db6f26a5bb411a4451",
    "js/hands.js": "1b342ebf6f564b38a940407bd932b5a8612eec55eb891dea51f80ee4840628dd",
    "js/keyshape.js": "10b60c7d3fa0f83cd177c2b3b9f861ac4ce5f641dc5445ed338887098fc5c02f",
    "js/liplook.js": "2bc9a0e239f886d2c5c045e0d6ff91b40b1529153f9a6d9296e544900df8e8a1",
    "js/lipsync.js": "9ef7dd4c0f0c1f82619246a5fab235c1d238237e1ca00139122259c6f8f73d89",
    "js/neutral-face-reference.js": "ac87fcae4c253ee6735092d6df90ffae63769cd7b71378a326e4157bec21c312",
    "js/relay-speech.js": "3ad1c0a618a776039a5337751f4808e737cc27a1a6203d6cf6cf06febe0a8988",
    "js/toon.js": "60347390cea953dfa2cb4148c1561f31452421b5a32003cb25dc495cc41e56c7",
    "js/twin.js": "5f454b8ae1b1c51c77971c2cb17a0c67e0ee120f3ab3a5c89b18d68237972321",
    "models/index.json": "503ba26c9a16231daa48f50e3b943ae65742394babaa67517b1be76a095c58b5",
    "models/relm_preview_v6/model.json": "7aaa586e66b8b21a2db5f6108c39712e7b66843fb6577ce4f756052cf98c0ec9",
    "models/relm_preview_v6/parts/L000.png": "97ffa2b226025d644a0e559e71b7daae949c67819e219a96d7ee773731e82e6e",
    "models/relm_preview_v6/parts/L001.png": "18eeca6d1f6d73e7a6c6953495c4e353479d19552ee220d22ed974d360a990b1",
    "models/relm_preview_v6/parts/L002.png": "2bfa8eb9d8eb495e8608d01ad9bf2156bbca0ab8a6fe7523ab86971b3796d14a",
    "models/relm_preview_v6/parts/L003.png": "bbd13d1d19385e4a5f93b49a7a1ba93990b4f7043600aad8493526a7a10b2d7e",
    "models/relm_preview_v6/parts/L004.png": "6fa466e21df6bf014ed03517399a711777f572b1f0be6a561b947790cda9f634",
    "models/relm_preview_v6/parts/L005.png": "6fa466e21df6bf014ed03517399a711777f572b1f0be6a561b947790cda9f634",
    "models/relm_preview_v6/parts/L006.png": "bb3f07ef466422e340e4f60b2a17f3f665aa490428c236d0f9c4c7dfcc5cbf86",
    "models/relm_preview_v6/parts/L007.png": "6fa466e21df6bf014ed03517399a711777f572b1f0be6a561b947790cda9f634",
    "models/relm_preview_v6/parts/L008.png": "096155c708c481ac2f0d575ded402f2f667ce243c45476aea9c1997bfaa5b556",
    "models/relm_preview_v6/parts/L009.png": "1f7bd7d624855e15ef170269113c59a5a350ba4f8f51811f5f871f024fb985d5",
    "models/relm_preview_v6/parts/L010.png": "5366afa0433c65f5be2da2c3af0c759690bf9c27426ba5344bd4993d873caec9",
    "models/relm_preview_v6/parts/L011.png": "1aebe7cbedce37a449ec656c4696bcbc2e0e3ba1a5a4709517dd56eba737623d",
    "models/relm_preview_v6/parts/L012.png": "706b336dd38b4e4a0dea073cc6837426f608458292127a4737a737a3b050b920",
    "models/relm_preview_v6/parts/L013.png": "d9239f6602f9cd78c9d85443041a5ffdd18effcbf5f22259a267fa9559c9105f",
    "models/relm_preview_v6/parts/L014.png": "a4a8c509e13053ff83352b5056188c595614e6b5bf3709ad9b7aa646da160b4d",
    "models/relm_preview_v6/parts/L015.png": "4b89643fdbd876ffcab5d7557c6f5be78a974a69627dd8b9c724d81672d17740",
    "models/relm_preview_v6/parts/L016.png": "227fa7d736323f90b41e60db9d9a8d1ade49cfb8ddb57301b23e9b585fc3b784",
    "models/relm_preview_v6/parts/L017.png": "43a206ea0b341ddfef0ed8ee5edb700612ea3b12fe749f1a15a47caaf755fa70",
    "models/relm_preview_v6/parts/L018.png": "bb812a3c40ee80cbf5926c6b95847712e4a88598bffcbc434f9c94a0522e45ea",
    "models/relm_preview_v6/parts/L019.png": "bf834dd6b337109b1695fa1622a17b1eb5dd84032fbea7659c394a22ec362758",
    "models/relm_preview_v6/parts/ReLM-closed-eyelid-keyframe.png": "4e4bff15661c5ab4638f75dfad1ededa743b773c461ff91776d5886dcb9a85a7",
    "models/relm_preview_v6/parts/ReLM-iris-free-sclera.png": "61819b2954c9f83427ba7617b9237b5cd0b0e5be400d062de5559dcb2550a3f6",
    "models/relm_preview_v6/parts/ReLM-original-neutral-reference.png": "61bfdff71c404c7de4ae3e2f73aec78c8448bb3c73434b2f182736b946b08b88",
    "models/relm_preview_v6/relm-build-manifest.json": "a7907bb2c0ed502bfaa5ef99290c0e65f98542f15b59c3c982eaa691e3b2a7ff",
    "relay-speech-page.mjs": "e8090ec8dd79ac4fa86ae00d3571f8925f3b2322e09a06b153ad4da61bab8a1d",
    "relay-speech.css": "6b8491db1131ecfa7b330ae7c51e24f5c7358b16c89f5bd776e79e9d72138fff",
    "relay-speech.html": "fd609432d8e5af1efa9069ae113a85c89cdda027d8f42b50731ccf220c430aef",
    "renderer_link.mjs": "1632f6e625f956c30877abe106726e5d96028d207da8db19d3b350debf9f38b5",
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def unique_json(data: bytes):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate bundle JSON key")
            out[key] = value
        return out

    return json.loads(data, object_pairs_hook=pairs)


def absolute_path(path: Path) -> Path:
    return Path(os.path.abspath(path))


def existing_path(path: Path, *, directory: bool = False) -> Path:
    path = absolute_path(path)
    # Reject symlinks both at the leaf and in every containing directory.
    if path.resolve(strict=True) != path:
        raise ValueError("symlinked bundle input is forbidden")
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("unexpected bundle input type")
    return path


def read_checked(path: Path, size_limit: int, expected: str | None = None) -> bytes:
    path = existing_path(path)
    if path.stat().st_size > size_limit:
        raise ValueError("oversized bundle input")
    with path.open("rb") as handle:
        data = handle.read(size_limit + 1)
    if len(data) > size_limit or (expected is not None and sha256(data) != expected):
        raise ValueError("bundle input hash or size mismatch")
    return data


def origin_checked(origin: str, host: str) -> str:
    match = re.fullmatch(rf"http://{re.escape(host)}:([1-9][0-9]{{0,4}})", origin)
    if not match or not 1024 <= int(match[1]) <= 65535:
        raise ValueError(f"expected explicit owner loopback origin for {host}")
    return origin


def unzip_exact(data: bytes, allowed: set[str]) -> dict[str, bytes]:
    out: dict[str, bytes] = {}
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) != len(allowed) or {info.filename for info in entries} != allowed:
            raise ValueError("unexpected, duplicate or missing ZIP member")
        for info in entries:
            # Approved artifact uses ordinary POSIX files, never directories,
            # symlinks, devices or encrypted members.
            if ((info.external_attr >> 16) & 0o170000) != 0o100000 or info.is_dir() or info.flag_bits & 1:
                raise ValueError("unsafe ZIP member")
            if not 0 < info.file_size <= MAX_MEMBER_BYTES:
                raise ValueError("oversized or empty ZIP member")
            total += info.file_size
            if total > MAX_ARCHIVE_BYTES:
                raise ValueError("oversized unpacked ZIP")
            with archive.open(info) as member:
                body = member.read(info.file_size + 1)
            if len(body) != info.file_size:
                raise ValueError("ZIP size disagrees")
            out[info.filename] = body
    return out


def approved_model(model_zip: Path) -> dict[str, bytes]:
    data = read_checked(model_zip, MAX_ARCHIVE_BYTES, ASSET_ZIP_SHA256)
    out = unzip_exact(data, ZIP_MEMBERS)
    if sha256(out[ASSET_PATCH_PATH]) != V6_PATCH_SHA256 or sha256(out[PREFIX + "model.json"]) != MODEL_SHA256:
        raise ValueError("model or patch pin disagrees")
    manifest = unique_json(out[PREFIX + "relm-build-manifest.json"])
    if manifest.get("schema") != 1 or manifest.get("model") != MODEL:
        raise ValueError("wrong approved model")
    want = MODEL_MEMBERS - {"relm-build-manifest.json"}
    files = manifest.get("files")
    if not isinstance(files, dict) or files.keys() != want:
        raise ValueError("model asset manifest does not cover exact files")
    if any(sha256(out[PREFIX + name]) != expected for name, expected in files.items()):
        raise ValueError("model member hash mismatch")
    model = unique_json(out[PREFIX + "model.json"])
    if not isinstance(model.get("layers"), list) or len(model["layers"]) != 20:
        raise ValueError("wrong approved layer count")
    if {layer["src"] for layer in model["layers"]} != {f"L{i:03}.png" for i in range(20)}:
        raise ValueError("unexpected layer asset reference")
    return out


def git_call(cwd: Path, args: list[str], *, binary: bool = False):
    env = dict(os.environ)
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    # No repository/working-tree redirects inherited from the caller.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG_COUNT"):
        env.pop(name, None)
    return subprocess.check_output(
        ["git", "-C", str(cwd), *args], env=env, stderr=subprocess.PIPE,
        text=not binary, timeout=30,
    )


def engine_from_git(engine: Path) -> dict[str, bytes]:
    engine = existing_path(engine, directory=True)
    if (git_call(engine, ["rev-parse", "--show-toplevel"]).strip() != str(engine) or
            git_call(engine, ["rev-parse", "HEAD"]).strip() != ENGINE_REVISION or
            git_call(engine, ["rev-parse", "HEAD^{tree}"]).strip() != ENGINE_TREE):
        raise ValueError("Keshin2D repository is not the pinned exact checkout")
    # We deliberately read the immutable Git objects, not possibly edited
    # working files. No sample model, camera assets, or vendor source copying.
    data = git_call(engine, ["archive", "--format=tar", ENGINE_REVISION, *sorted(ENGINE_FILES)], binary=True)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("oversized engine source")
    out = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for member in archive.getmembers():
            if member.isdir() and member.name == "js":
                continue
            if (not member.isfile() or member.name not in ENGINE_FILES or member.name in out or
                    not 0 < member.size <= MAX_MEMBER_BYTES):
                raise ValueError("unexpected engine archive member")
            handle = archive.extractfile(member)
            if handle is None:
                raise ValueError("missing engine archive member")
            with handle:
                body = handle.read(member.size + 1)
            if len(body) != member.size:
                raise ValueError("engine archive size mismatch")
            out[member.name] = body
    if out.keys() != ENGINE_FILES:
        raise ValueError("engine archive missing source")
    return out


def write_new(root: Path, name: str, data: bytes) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as handle:
        handle.write(data)


def install_patch(root: Path, patch: bytes, label: str) -> None:
    # Temporary patch lives outside the served static tree. The input is an
    # approved exact digest and git apply rejects unsafe paths by default.
    with tempfile.NamedTemporaryFile(prefix=f"relm-{label}-", suffix=".patch", dir=root.parent) as fp:
        fp.write(patch)
        fp.flush()
        git_call(root, ["apply", "--check", fp.name])
        git_call(root, ["apply", fp.name])


def build_bundle(
    engine: Path, model_zip: Path, e4_patch: Path, destination: Path,
    *, renderer_origin: str, parent_origin: str, muted: bool = True,
) -> dict:
    renderer = origin_checked(renderer_origin, "localhost")
    parent = origin_checked(parent_origin, "127.0.0.1")
    if renderer.split(":")[-1] == parent.split(":")[-1]:
        raise ValueError("renderer and Console require distinct loopback ports")
    if type(muted) is not bool:
        raise ValueError("invalid muted setting")
    dest = absolute_path(destination)
    parent_dir = existing_path(dest.parent, directory=True)
    if os.path.lexists(dest):
        raise FileExistsError("refusing to replace existing bundle")
    engine = existing_path(engine, directory=True)
    model_zip = existing_path(model_zip)
    e4_patch = existing_path(e4_patch)
    adapter_root = Path(__file__).resolve().parent.parent
    if any(dest.is_relative_to(root) for root in
           (engine, model_zip.parent, e4_patch.parent, adapter_root.parent)):
        raise ValueError("bundle must be an independent directory outside source checkouts")
    original = engine_from_git(engine)
    assets = approved_model(model_zip)
    e4 = read_checked(e4_patch, MAX_MEMBER_BYTES, E4_PATCH_SHA256)
    adapter_data = {
        Path(name).name: read_checked(adapter_root / name, MAX_MEMBER_BYTES, digest)
        for name, digest in ADAPTER_FILES.items()
    }
    stage = Path(tempfile.mkdtemp(prefix=".relm-bundle-", dir=parent_dir))
    try:
        for name, data in original.items():
            write_new(stage, name, data)
        install_patch(stage, e4, "e4")
        install_patch(stage, assets[ASSET_PATCH_PATH], "v6")
        for name in MODEL_MEMBERS:
            write_new(stage, PREFIX + name, assets[PREFIX + name])
        for name, data in adapter_data.items():
            write_new(stage, name, data)
        write_new(stage, "models/index.json", json.dumps(
            {"models": [{"name": MODEL, "label": "ReLM / リルム"}]}, ensure_ascii=False,
        ).encode("utf-8"))
        config = {"parentOrigin": parent, "model": MODEL, "muted": muted}
        # Trusted same-origin provider; no API token, dynamic URL or fallback.
        text = (
            'import {createChibiProvider} from "./client_provider.mjs";\n'
            f"export const config=Object.freeze({json.dumps(config, separators=(',', ':'))});\n"
            "export function createProvider(){return createChibiProvider();}\n"
        )
        write_new(stage, "relay-speech-local-config.mjs", text.encode("utf-8"))
        files = {}
        for item in stage.rglob("*"):
            if item.is_symlink():
                raise ValueError("unexpected symlink after staging")
            if item.is_dir():
                continue
            name = item.relative_to(stage).as_posix()
            if name not in STATIC_FILES or not item.is_file():
                raise ValueError("unexpected static file after staging")
            files[name] = sha256(read_checked(item, MAX_MEMBER_BYTES))
        if files.keys() != STATIC_FILES:
            raise ValueError("missing staged static file")
        if set(files) != set(SEALED_STATIC_SHA256) | {"relay-speech-local-config.mjs"} or any(
                files[name] != digest for name, digest in SEALED_STATIC_SHA256.items()):
            raise ValueError("staged static bytes differ from sealed build")
        if files[PREFIX + "model.json"] != MODEL_SHA256:
            raise ValueError("staged model bytes changed")
        manifest = {
            "schema": 1,
            "model": MODEL,
            "asset_zip_sha256": ASSET_ZIP_SHA256,
            "engine_revision": ENGINE_REVISION,
            "engine_tree": ENGINE_TREE,
            "e4_patch_sha256": E4_PATCH_SHA256,
            "v6_patch_sha256": V6_PATCH_SHA256,
            "renderer_origin": renderer,
            "parent_origin": parent,
            "muted": muted,
            "voice_profile": VOICE_PROFILE,
            "files": dict(sorted(files.items())),
        }
        write_new(stage, "bundle-manifest.json", (json.dumps(
            manifest, ensure_ascii=False, indent=2, sort_keys=True,
        ) + "\n").encode("utf-8"))
        # Exclusively reserve the new directory; never let POSIX rename
        # replace a concurrent empty destination. Publish the manifest last so
        # the host cannot serve an incomplete stage as an admitted bundle.
        dest.mkdir(mode=0o700)
        try:
            for item in stage.iterdir():
                if item.name != "bundle-manifest.json":
                    item.rename(dest / item.name)
            (stage / "bundle-manifest.json").rename(dest / "bundle-manifest.json")
        except BaseException:
            shutil.rmtree(dest)
            raise
        return manifest
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--model-zip", type=Path, required=True)
    parser.add_argument("--e4-patch", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--renderer-origin", required=True)
    parser.add_argument("--parent-origin", required=True)
    # Explicit owner choice only. Creating a config does not emit audio.
    parser.add_argument("--audible", action="store_true")
    args = parser.parse_args()
    manifest = build_bundle(
        args.engine, args.model_zip, args.e4_patch, args.destination,
        renderer_origin=args.renderer_origin, parent_origin=args.parent_origin, muted=not args.audible,
    )
    print(json.dumps({"destination": str(absolute_path(args.destination)), "model": MODEL,
                      "files": len(manifest["files"]), "muted": manifest["muted"]}))


if __name__ == "__main__":
    main()
