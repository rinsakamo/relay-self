"""Verify admission/staging on inert synthetic bytes, without any engine imports."""
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from adapters.chibi_tts.voice_profile import VoiceProfile

PROFILE = Path(__file__).resolve().parents[1] / "adapters/chibi_tts/relm-ja-111000.json"


@pytest.fixture
def voice_export(tmp_path):
    source = tmp_path / "approved-export"
    source.mkdir()
    config = {"format": 1, "model": "chibi-tts", "step": 111000,
              "sample_rate": 24000, "voices": ["yamato", "mio", "relay"],
              "phase_noise": [1.2, 0, 0.4]}
    config_bytes = json.dumps(config).encode()
    weights = b"inert test weights, never opened by a real engine"
    (source / "config.json").write_bytes(config_bytes)
    (source / "model.safetensors").write_bytes(weights)
    profile = replace(VoiceProfile.load(PROFILE), config_bytes=len(config_bytes),
                      config_sha256=sha256(config_bytes).hexdigest(),
                      model_bytes=len(weights), model_sha256=sha256(weights).hexdigest())
    return profile, source, config


def test_approved_profile_is_fixed():
    p = VoiceProfile.load(PROFILE)
    assert p.profile_id == "relm-ja-111000"
    assert p.engine_revision == "00266a2db566cfd335278b7a91e7ea3b7fd276a2"
    assert p.trainer_revision == "3434ee5d6ce0ce844a524ae7e73387c321b34867"
    assert (p.step, p.voice, p.voice_index, p.phase_noise, p.sample_rate) == (111000, "relay", 2, .4, 24000)
    assert (p.config_bytes, p.config_sha256) == (
        3357, "0b8351f65a5379075301b8904874447797116d1ef969a1ced13e5b5befcfa8af")
    assert (p.model_bytes, p.model_sha256) == (
        18152428, "ddf0cc0912f0042f9c1b37a22536f37ce10f88c6fbfa98ba74513c833396b6d9")
    assert (p.workers, p.threads, p.queue_size, p.capacity) == (1, 2, 0, 1)
    assert p.voice_manifest() == {"voice": "relay", "name": "ReLM",
                                  "aliases": ["tts-1", "relm-ja-111000"],
                                  "default_language": "ja", "laugh": "off"}


def test_verify_only_staging_and_pinned_argv(voice_export, tmp_path):
    p, source, _ = voice_export
    original = {f.name: f.read_bytes() for f in source.iterdir()}
    assert p.verify_source(source) == source
    assert {f.name: f.read_bytes() for f in source.iterdir()} == original
    destination = tmp_path / "isolated"
    assert p.stage_voice(source, destination) == destination
    assert p.verify_voice(destination) == destination
    assert {f.name for f in destination.iterdir()} == {"config.json", "model.safetensors", "voice.json"}
    assert {f.name: f.read_bytes() for f in source.iterdir()} == original
    with pytest.raises(ValueError):
        p.stage_voice(source, destination)
    with pytest.raises(ValueError):
        p.stage_voice(source, source / "subdir")
    server = tmp_path / "server"
    token_file = tmp_path / "secret"
    reader = tmp_path / "yomi"
    server.write_bytes(b"do not execute")
    token_file.write_bytes(b"secret" * 8 + b"\n")
    reader.mkdir()
    for name in ("config.json", "model.safetensors", "words.tsv"):
        (reader / name).write_bytes(b"inert")
    argv = p.startup_argv(server, voice_dir=destination, token_file=token_file, yomi=reader)
    assert argv == (str(server), str(destination), "--host", "127.0.0.1", "--port", "8765",
                    "--token-file", str(token_file), "--voice", "relay", "--default-language", "ja",
                    "--workers", "1", "--threads", "2", "--queue-size", "0", "--yomi", str(reader))
    assert "secret"*8 not in " ".join(argv)
    with pytest.raises(ValueError):
        p.startup_argv(server, voice_dir=destination, token_file=token_file, yomi=reader, port=False)
    token_file.write_bytes(b"bad token")
    with pytest.raises(ValueError, match="token"):
        p.startup_argv(server, voice_dir=destination, token_file=token_file, yomi=reader)


@pytest.mark.parametrize("field,value", [
    ("format", 2), ("format", True), ("model", "other"), ("step", 110100),
    ("sample_rate", 48000), ("voices", ["relay", "mio", "yamato"]),
    ("phase_noise", [1.2, 0, .2]), ("phase_noise", [1.2, 0, True]),
])
def test_even_rehashed_wrong_identity_refused(voice_export, field, value):
    p, source, config = voice_export
    config[field] = value
    payload = json.dumps(config).encode()
    (source / "config.json").write_bytes(payload)
    p = replace(p, config_bytes=len(payload), config_sha256=sha256(payload).hexdigest())
    with pytest.raises(ValueError, match="identity"):
        p.verify_source(source)


def test_hash_size_and_symlink_fail_closed(voice_export, tmp_path):
    p, source, _ = voice_export
    model = source / "model.safetensors"
    original = model.read_bytes()
    model.write_bytes(original[:-1])
    with pytest.raises(ValueError, match="size"):
        p.verify_source(source)
    model.write_bytes(b"z" + original[1:])
    with pytest.raises(ValueError, match="hash"):
        p.verify_source(source)
    model.unlink()
    other = tmp_path / "other"
    other.write_bytes(original)
    model.symlink_to(other)
    with pytest.raises(ValueError, match="symbolic"):
        p.verify_source(source)
    model.unlink()
    model.write_bytes(original)
    alias = tmp_path / "alias"
    alias.symlink_to(source, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic"):
        p.verify_source(alias)
    staged = p.stage_voice(source, tmp_path / "stage")
    (staged / "en.pt").write_bytes(b"not approved")
    with pytest.raises(ValueError, match="unexpected"):
        p.verify_voice(staged)
    (staged / "en.pt").unlink()
    (staged / "voice.json").write_text(json.dumps({**p.voice_manifest(), "voice": "mio"}))
    with pytest.raises(ValueError, match="manifest"):
        p.verify_voice(staged)


@pytest.mark.parametrize("patch", [
    {"voice": "absent"}, {"language": "en"}, {"sample_rate": 48000},
    {"aliases": ("mio",)}, {"config_sha256": "zz"}, {"workers": True},
    {"phase_noise": float("nan")},
])
def test_malformed_profile_refused(patch):
    with pytest.raises(ValueError):
        replace(VoiceProfile.load(PROFILE), **patch)
