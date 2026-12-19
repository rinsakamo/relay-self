"""Bind exactly one HTTPS endpoint on an explicitly selected home network."""

import hashlib
import os
import ssl
import stat
import subprocess
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from pathlib import Path

from .console_auth import ConsoleSessions
from .state import nonempty, require

_HOME = tuple(IPv4Network(net) for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


@dataclass(frozen=True)
class LanEndpoint:
    address: IPv4Interface
    cert: Path
    key: Path
    ca: Path

    def permits(self, client):
        try:
            ip = IPv4Address(client)
        except ValueError:
            return False
        subnet = self.address.network
        return ip in subnet and ip not in (subnet.network_address, subnet.broadcast_address)

    def tls(self):
        info = self.key.lstat()
        ConsoleSessions._require_private(info)
        require(stat.S_ISREG(info.st_mode), "Console TLS key must be a private regular file")
        require(
            all(path.is_file() for path in (self.cert, self.ca)), "missing Console TLS certificate"
        )
        try:
            # Check validity, usage and SAN against the configured local CA, not system roots.
            subprocess.run(
                [
                    "openssl",
                    "verify",
                    "-no-CApath",
                    "-no-CAstore",
                    "-purpose",
                    "sslserver",
                    "-verify_ip",
                    str(self.address.ip),
                    "-CAfile",
                    str(self.ca),
                    str(self.cert),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=5,
            )
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(
                self.cert, self.key, password=lambda: b""
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(
                "invalid Console certificate, local CA, private key or address"
            ) from exc
        return dict(ssl_certfile=str(self.cert), ssl_keyfile=str(self.key))


def require_home_bind(address):
    require(
        type(address) is IPv4Interface
        and 16 <= address.network.prefixlen <= 30
        and any(address.network.subnet_of(block) for block in _HOME)
        and address.ip not in (address.network.network_address, address.network.broadcast_address),
        "Console requires a specific private IPv4 address and home subnet",
    )


def console_endpoint(settings, base):
    require(isinstance(settings, dict), "invalid console settings")
    if settings.get("access", "local") == "local":
        require(settings.keys() <= {"access"}, "local Console is loopback only")
        return None
    require(
        settings.get("access") == "lan"
        and settings.keys() == {"access", "address", "cert", "key", "ca"}
        and all(nonempty(v) for v in settings.values())
        and "/" in settings["address"],
        "LAN Console requires an IPv4 interface, local CA, certificate and key paths",
    )
    address = IPv4Interface(settings["address"])
    require_home_bind(address)
    paths = (base / settings[key] for key in ("cert", "key", "ca"))
    return LanEndpoint(address, *paths)


def session_store(root, config, *, local_http=False):
    config, root = config.resolve(), root.resolve()
    scope = hashlib.sha256(os.fsencode(config) + b"\0" + os.fsencode(root)).hexdigest()[:32]
    suffix = "-pc-http" if local_http else ""
    directory = config.parent / f".relay-console-{scope}{suffix}"
    require(
        not directory.resolve().is_relative_to(root.resolve()),
        "Console credentials must be outside the individual directory",
    )
    return ConsoleSessions(directory)
