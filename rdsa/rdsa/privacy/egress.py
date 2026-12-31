"""Record, and refuse, attempts of this Python process to reach another computer (#319).

A Python audit hook sees every socket connect, name lookup and datagram, and every program the
process starts. With egress off, a connection to anything but this computer raises
PermissionError before a packet leaves, and the attempt is recorded. Local IPC (Unix sockets,
the socketpair of the event loop) and loopback stay allowed.

What it does not see: programs RDSA starts. Those get only the operations the runner declares,
and a verification that fetches sources needs the operator's --allow-network (policy.py).
An audit hook cannot be removed, so the guard lasts as long as the process.
"""
from __future__ import annotations

import ipaddress
import sys
import threading
from dataclasses import dataclass, field
from typing import Any

LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", ""})
EVENTS = ("socket.connect", "socket.sendto", "socket.sendmsg", "socket.getaddrinfo",
          "socket.gethostbyname", "socket.gethostbyaddr", "urllib.Request")


def _local_host(host: Any) -> bool:
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode(errors="replace")
    if not isinstance(host, str):
        return False
    name = host.strip("[]").split("%", 1)[0].lower()
    if name in LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _address_host(address: Any) -> tuple[bool, str]:
    """(local, shown) for the address of socket.connect or sendto."""
    if isinstance(address, (str, bytes)):  # AF_UNIX
        return True, "unix socket"
    if isinstance(address, tuple) and address:
        return _local_host(address[0]), str(address[0])
    return False, repr(address)[:100]


@dataclass
class Egress:
    """The attempts seen since the guard was installed."""

    block: bool
    attempts: list[dict[str, str]] = field(default_factory=list)
    processes: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def hook(self, event: str, args: tuple[Any, ...]) -> None:
        if event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
            with self.lock:
                self.processes.append(str(args[0])[:200] if args else event)
            return
        if event not in EVENTS:
            return
        if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
            local, shown = _address_host(args[1] if len(args) > 1 else None)
        elif event == "urllib.Request":
            local, shown = False, str(args[0])[:200] if args else "?"
        else:
            local, shown = _local_host(args[0] if args else None), str(args[0] if args else "")
        if local:
            return
        with self.lock:
            self.attempts.append({"event": event, "host": shown[:200],
                                  "refused": str(self.block).lower()})
        if self.block:
            raise PermissionError(f"RDSA egress is disabled: {event} to {shown[:100]} refused; "
                                  "restart with --allow-network to allow it")

    def state(self) -> dict[str, Any]:
        with self.lock:
            return {"enforced": self.block, "external_attempts": len(self.attempts),
                    "refused": sum(a["refused"] == "true" for a in self.attempts),
                    "last": self.attempts[-5:]}


_installed: Egress | None = None


def install(block: bool) -> Egress:
    """Install the guard once per process. A second call returns the first guard."""
    global _installed
    if _installed is None:
        _installed = Egress(block=block)
        sys.addaudithook(_installed.hook)
    return _installed


def installed() -> Egress | None:
    return _installed
