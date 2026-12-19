"""Opt-in Console password and HTTP session boundary; no listener setup."""

import asyncio
import hashlib
import hmac
import json
import secrets
from dataclasses import dataclass, field
from time import monotonic

from fastapi.responses import JSONResponse

from .console_auth import LIFETIME, ConsoleSessions, SessionStateError, _object
from .persistence import joined_io

COOKIE = "__Host-relay_console"
HTTP_COOKIE = "relay_console_local_http"
LOGIN = "/api/auth/login"
LOGOUT = "/api/auth/logout"


def _credential_bytes(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 512:
        return None
    try:
        result = value.encode("utf-8")
    except UnicodeError:
        return None
    return result if len(result) <= 512 else None


@dataclass(frozen=True)
class PasswordVerifier:
    salt: bytes = field(repr=False)
    digest: bytes = field(repr=False)

    def __post_init__(self):
        if type(self.salt) is not bytes or len(self.salt) != 32:
            raise ValueError("invalid Console password salt")
        if type(self.digest) is not bytes or len(self.digest) != 32:
            raise ValueError("invalid Console password digest")

    @staticmethod
    def hash_password(password, salt):
        return hashlib.scrypt(password, salt=salt, n=16384, r=8, p=1, dklen=32)

    def accepts(self, password):
        return hmac.compare_digest(self.hash_password(password, self.salt), self.digest)


def set_password(sessions, value):
    encoded = _credential_bytes(value)
    if encoded is None or len(value.strip()) < 12:
        raise ValueError("Console password must be at least 12 characters and at most 512 bytes")
    salt = secrets.token_bytes(32)
    digest = PasswordVerifier.hash_password(encoded, salt)
    with sessions._locked() as fd:
        # Even an interrupted change must not leave pre-change sessions valid.
        sessions._write({}, fd)
        sessions._write(
            dict(salt=salt.hex(), digest=digest.hex()),
            fd,
            path=sessions.directory / "password.json",
        )


def _stored_verifier(sessions):
    data = sessions._read_document(sessions.directory / "password.json")
    if not isinstance(data, dict) or data.keys() != {"salt", "digest"}:
        raise SessionStateError("set the Console password before enabling LAN access")
    try:
        return PasswordVerifier(bytes.fromhex(data["salt"]), bytes.fromhex(data["digest"]))
    except (TypeError, ValueError) as exc:
        raise SessionStateError("invalid Console password verifier") from exc


class ConsoleLogin:
    def __init__(
        self,
        sessions: ConsoleSessions,
        verifier: PasswordVerifier | None = None,
        *,
        clock=monotonic,
        secure_cookie: bool = True,
    ):
        if not isinstance(sessions, ConsoleSessions) or (
            verifier is not None and not isinstance(verifier, PasswordVerifier)
        ):
            raise ValueError("Console authentication requires session store and password verifier")
        if verifier is None:
            with sessions._locked():
                _stored_verifier(sessions)
                sessions._read()
        self.sessions, self.verifier, self.clock = sessions, verifier, clock
        self.secure_cookie = secure_cookie
        self.cookie_name = COOKIE if secure_cookie else HTTP_COOKIE
        self._attempt = asyncio.Lock()
        self._failures, self._retry_after = 0, 0

    def refresh_cookie(self, reply, token):
        reply.set_cookie(
            self.cookie_name, token, max_age=LIFETIME, path="/", secure=self.secure_cookie, httponly=True, samesite="strict"
        )

    async def verify(self, token):
        return await joined_io(self.sessions.verify, token)

    async def logout(self, token):
        await joined_io(self.sessions.revoke, token)
        reply = JSONResponse({"status": "OK"})
        reply.delete_cookie(self.cookie_name, path="/", secure=self.secure_cookie, httponly=True, samesite="strict")
        return reply

    async def login(self, body):
        try:
            document = json.loads(body, object_pairs_hook=_object)
            password = (
                _credential_bytes(document["password"])
                if isinstance(document, dict) and document.keys() == {"password"}
                else None
            )
        except (ValueError, RecursionError):
            password = None
        if password is None:
            return JSONResponse({"status": "REJECTED"}, status_code=400)
        if self._attempt.locked() or self.clock() < self._retry_after:
            return JSONResponse({"status": "WAIT"}, status_code=429)
        async with self._attempt:
            token = await joined_io(
                self.sessions.issue,
                authorize=lambda: (self.verifier or _stored_verifier(self.sessions)).accepts(
                    password
                ),
            )
            if token is None:
                self._failures += 1
                if self._failures >= 3:
                    self._retry_after = self.clock() + 10
                    self._failures = 0
                return JSONResponse({"status": "LOGIN_REQUIRED"}, status_code=401)
            self._failures = 0
        reply = JSONResponse({"status": "OK"})
        self.refresh_cookie(reply, token)
        return reply
