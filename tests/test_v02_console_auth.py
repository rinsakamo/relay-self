"""RC16, IMP28: session lifecycle without a listener or real credentials."""

import json

import pytest

from relay_v02.console_auth import (
    LIFETIME,
    MAX_SESSIONS,
    WRITE_INTERVAL,
    ConsoleSessions,
    SessionStateError,
)


def test_sessions_survive_new_console_and_revoke_independently(tmp_path):
    initial = ConsoleSessions(tmp_path / "auth", clock=lambda: 100)
    pc, mobile = initial.issue(), initial.issue()
    persisted = initial.path.read_text()
    assert pc != mobile and pc not in persisted and mobile not in persisted
    assert len(json.loads(persisted)) == 2
    assert initial.path.stat().st_mode & 0o777 == 0o600
    resumed = ConsoleSessions(tmp_path / "auth", clock=lambda: 200)
    assert resumed.verify(pc) and resumed.verify(mobile)
    resumed.revoke(pc)
    assert not initial.verify(pc) and initial.verify(mobile)
    resumed.revoke_all()
    assert not initial.verify(mobile)


def test_cookie_expiry_batches_and_uses_last_persisted_access(tmp_path):
    now = 100
    account = ConsoleSessions(tmp_path / "auth", clock=lambda: now)
    token = account.issue()
    first = account.path.read_bytes()
    now += WRITE_INTERVAL - 1
    assert account.verify(token) and account.path.read_bytes() == first
    now += 1
    assert account.verify(token) and account.path.read_bytes() != first
    now += LIFETIME
    assert not ConsoleSessions(tmp_path / "auth", clock=lambda: now).verify(token)
    assert not account.verify(None) and not account.verify("wrong")


def test_corrupt_state_fails_closed_without_replacing_it(tmp_path):
    account = ConsoleSessions(tmp_path / "auth")
    token = account.issue()
    account.path.write_text('{"x":0,"x":1}')
    with pytest.raises(SessionStateError):
        account.verify(token)
    with pytest.raises(SessionStateError):
        account.issue()
    assert account.path.read_text() == '{"x":0,"x":1}'
    account.revoke_all()
    assert not account.verify(token)


def test_capacity_does_not_evict_active_clients(tmp_path):
    now = 100
    account = ConsoleSessions(tmp_path / "auth", clock=lambda: now)
    tokens = [account.issue() for _ in range(MAX_SESSIONS)]
    with pytest.raises(SessionStateError, match="limit"):
        account.issue()
    assert all(account.verify(token) for token in tokens)
    now += LIFETIME
    fresh = account.issue()
    assert account.verify(fresh) and not any(account.verify(token) for token in tokens)


@pytest.mark.parametrize("target", ["directory", "file"])
def test_existing_nonprivate_store_is_rejected(tmp_path, target):
    account = ConsoleSessions(tmp_path / "auth")
    token = account.issue()
    unsafe = account.directory if target == "directory" else account.path
    unsafe.chmod(0o750 if target == "directory" else 0o640)
    with pytest.raises(SessionStateError, match="private and locally owned"):
        account.verify(token)
    with pytest.raises(SessionStateError, match="private and locally owned"):
        account.issue()
