"""Offline, inert fixtures for private ReLM staging and exact asset checks."""
import io
import json
import stat
import zipfile

import pytest

from adapters.chibi_tts import relm_bundle as bundle


def zip_bytes(items):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, mode, body in items:
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = mode << 16
            archive.writestr(info, body)
    return data.getvalue()


def test_pinned_approved_kit():
    assert bundle.MODEL == "relm_preview_v6"
    assert bundle.ENGINE_REVISION == "ff2cfd99816e11b31e4f81f14c95241a310e6765"
    assert bundle.ASSET_ZIP_SHA256 == "77bf13c86a8d31775ae0862975f0295d9942bde846851f68674bdeac7bfafbe6"
    assert bundle.E4_PATCH_SHA256 == "dee47e1a24e37d7516041f5fc15e5ea8dc5796fb51ffb5fc01a186701c500742"
    assert bundle.V6_PATCH_SHA256 == "aa0e6100a2ec684dde07529ba27fae280bf2368fd0cba73ceb2ea3df3d27ef89"
    assert bundle.MODEL_SHA256 == "7aaa586e66b8b21a2db5f6108c39712e7b66843fb6577ce4f756052cf98c0ec9"
    assert bundle.VOICE_PROFILE["profile_id"] == "relm-ja-111000"
    assert len(bundle.MODEL_MEMBERS) == 25 and len(bundle.STATIC_FILES) == 45


@pytest.mark.parametrize("origin,host", [
    ("http://localhost", "localhost"), ("http://localhost:443", "localhost"),
    ("https://localhost:18781", "localhost"), ("http://localhost:65536", "localhost"),
    ("http://localhost:18781/path", "localhost"), ("http://localhost:018781", "localhost"),
    ("http://localhost.evil:18781", "localhost"), ("http://127.0.0.1:18781", "localhost"),
    ("http://localhost:8765", "127.0.0.1"), ("http://[::1]:8765", "127.0.0.1"),
])
def test_only_explicit_exact_loopback_high_ports(origin, host):
    with pytest.raises(ValueError):
        bundle.origin_checked(origin, host)


def test_no_symlinks_or_hash_mismatch(tmp_path):
    p = tmp_path / "source"
    p.write_bytes(b"yes")
    assert bundle.read_checked(p, 3, bundle.sha256(b"yes")) == b"yes"
    with pytest.raises(ValueError):
        bundle.read_checked(p, 2)
    with pytest.raises(ValueError):
        bundle.read_checked(p, 10, bundle.sha256(b"wrong"))
    link = tmp_path / "link"
    link.symlink_to(p)
    with pytest.raises(ValueError):
        bundle.read_checked(link, 10)
    folder = tmp_path / "dir"
    folder.mkdir()
    (folder / "file").write_bytes(b"test")
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    with pytest.raises(ValueError):
        bundle.read_checked(alias / "file", 10)


def test_unzip_exact_rejects_unknown_duplicate_symlink_and_empty():
    regular = stat.S_IFREG | 0o644
    good = zip_bytes([("x", regular, b"ok")])
    assert bundle.unzip_exact(good, {"x"}) == {"x": b"ok"}
    for entries in [
        [("x", regular, b"ok"), ("../unexpected", regular, b"no")],
        [("x", stat.S_IFLNK | 0o777, b"target")],
        [("x", regular, b"")],
        [("x", stat.S_IFDIR | 0o755, b"yes")],
        [("x", regular, b"a"), ("y", regular, b"b")],
    ]:
        with pytest.raises(ValueError):
            bundle.unzip_exact(zip_bytes(entries), {"x"})
    with pytest.warns(UserWarning):
        duplicate = zip_bytes([("x", regular, b"a"), ("x", regular, b"b")])
    with pytest.raises(ValueError):
        bundle.unzip_exact(duplicate, {"x"})
    with pytest.raises(ValueError):
        bundle.unzip_exact(good, {"x", "missing"})


def test_changed_archive_rejected_before_extraction(tmp_path):
    src = tmp_path / "changed.zip"
    src.write_bytes(b"tampered archive")
    with pytest.raises(ValueError, match="hash"):
        bundle.approved_model(src)
    assert src.read_bytes() == b"tampered archive"


@pytest.fixture
def synthetic_sources(tmp_path, monkeypatch):
    # Fixtures never execute an external engine or actual patch. The pinned
    # production path is independently exercised with real existing assets.
    engine = tmp_path / "source"
    engine.mkdir()
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    model = assets_dir / "model.zip"
    patch = assets_dir / "e4.patch"
    model.write_bytes(b"not actual vendor or model")
    patch.write_bytes(b"fake patch")
    monkeypatch.setattr(bundle, "E4_PATCH_SHA256", bundle.sha256(patch.read_bytes()))
    data = {bundle.PREFIX + n: f"model:{n}".encode() for n in bundle.MODEL_MEMBERS}
    data[bundle.ASSET_PATCH_PATH] = b"fake v6 patch"
    monkeypatch.setattr(bundle, "MODEL_SHA256", bundle.sha256(data[bundle.PREFIX + "model.json"]))
    monkeypatch.setattr(bundle, "approved_model", lambda p: data)
    monkeypatch.setattr(bundle, "engine_from_git", lambda p: {n: b"inert" for n in bundle.ENGINE_FILES})
    pinned = {n: bundle.sha256(b"inert") for n in bundle.ENGINE_FILES}
    pinned.update({n: bundle.sha256(v) for n,v in data.items() if n != bundle.ASSET_PATCH_PATH})
    pinned["js/relay-speech.js"]=bundle.sha256(b"fake patch")
    pinned["js/neutral-face-reference.js"]=bundle.sha256(b"fake v6 patch")
    pinned.update({bundle.Path(n).name: v for n,v in bundle.ADAPTER_FILES.items()})
    pinned["models/index.json"]=bundle.sha256(json.dumps({"models":[{"name":bundle.MODEL,"label":"ReLM / リルム"}]}, ensure_ascii=False).encode())
    monkeypatch.setattr(bundle, "SEALED_STATIC_SHA256", pinned)
    calls = []

    def patch_apply(root, content, label):
        calls.append((content, label))
        name = "js/relay-speech.js" if label == "e4" else "js/neutral-face-reference.js"
        bundle.write_new(root, name, content)

    monkeypatch.setattr(bundle, "install_patch", patch_apply)
    return engine, model, patch, calls


def make_bundle(sources, dest, **kwargs):
    engine, model, patch, _ = sources
    options = {"renderer_origin": "http://localhost:18781",
               "parent_origin": "http://127.0.0.1:8765"}
    options.update(kwargs)
    return bundle.build_bundle(engine, model, patch, dest, **options)


def test_manifest_exact_file_allowlist_no_source_writes(synthetic_sources, tmp_path):
    engine, model, patch, calls = synthetic_sources
    dest = tmp_path / "new-stage"
    manifest = make_bundle(synthetic_sources, dest)
    assert manifest["model"] == "relm_preview_v6"
    assert manifest["muted"] is True
    assert manifest["asset_zip_sha256"] == bundle.ASSET_ZIP_SHA256
    assert manifest["renderer_origin"] == "http://localhost:18781"
    assert manifest["parent_origin"] == "http://127.0.0.1:8765"
    assert manifest["files"].keys() == bundle.STATIC_FILES
    actual = {
        p.relative_to(dest).as_posix(): bundle.sha256(p.read_bytes())
        for p in dest.rglob("*") if p.is_file() and p.name != "bundle-manifest.json"
    }
    assert manifest["files"] == actual
    assert json.loads((dest / "bundle-manifest.json").read_text()) == manifest
    assert calls == [(b"fake patch", "e4"), (b"fake v6 patch", "v6")]
    config = (dest / "relay-speech-local-config.mjs").read_text()
    assert '"parentOrigin":"http://127.0.0.1:8765"' in config
    assert '"model":"relm_preview_v6","muted":true' in config
    assert "'Bearer" not in config and "token" not in config.lower()
    assert "./client_provider.mjs" in config
    assert json.loads((dest / "models/index.json").read_text())["models"] == [
        {"name": "relm_preview_v6", "label": "ReLM / リルム"}
    ]
    assert not list(engine.iterdir())
    assert model.read_bytes() == b"not actual vendor or model"
    assert patch.read_bytes() == b"fake patch"
    assert not list(tmp_path.glob(".relm-bundle-*"))
    with pytest.raises(FileExistsError):
        make_bundle(synthetic_sources, dest)
    assert json.loads((dest / "bundle-manifest.json").read_text()) == manifest


def test_source_nesting_symlinked_destination_and_same_port_refused(synthetic_sources, tmp_path):
    engine, model, _, _ = synthetic_sources
    with pytest.raises(ValueError, match="independent"):
        make_bundle(synthetic_sources, engine / "nested")
    with pytest.raises(ValueError, match="independent"):
        make_bundle(synthetic_sources, model.parent / "nested")
    with pytest.raises(ValueError, match="distinct"):
        make_bundle(synthetic_sources, tmp_path / "same", renderer_origin="http://localhost:8765")
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path / "absent")
    with pytest.raises(FileExistsError):
        make_bundle(synthetic_sources, linked)
    assert linked.is_symlink()


def test_failed_patch_never_publishes_and_staging_removed(synthetic_sources, tmp_path, monkeypatch):
    def fail(root, data, label):
        bundle.write_new(root, "unexpected.txt", data)
        raise RuntimeError("patch failed")

    monkeypatch.setattr(bundle, "install_patch", fail)
    dest = tmp_path / "failed"
    with pytest.raises(RuntimeError, match="patch failed"):
        make_bundle(synthetic_sources, dest)
    assert not dest.exists()
    assert not list(tmp_path.glob(".relm-bundle-*"))


def test_json_duplicate_keys_are_refused():
    with pytest.raises(ValueError, match="duplicate"):
        bundle.unique_json(b'{"x":1,"x":2}')


def test_bundle_rejects_self_consistent_but_nonsealed_build(synthetic_sources, tmp_path, monkeypatch):
    data = dict(bundle.SEALED_STATIC_SHA256)
    data["js/avatar.js"] = bundle.sha256(b"tampered")
    monkeypatch.setattr(bundle,"SEALED_STATIC_SHA256",data)
    with pytest.raises(ValueError,match="sealed build"):
        make_bundle(synthetic_sources,tmp_path/"bad-stage")
    assert not (tmp_path/"bad-stage").exists()
