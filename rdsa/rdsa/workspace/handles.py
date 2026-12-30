"""Handles that name a result of this process, for one session and one workspace, for a while.

A handle is a random token. What it stands for stays in this process: after a restart every
handle is unknown, and the caller resolves again. A handle of another session or workspace is
refused as foreign, an old one as expired, so a result is never used where it was not approved.
The value is opaque here; #243 keeps the model revision and snapshot digest in it.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

from rdsa.workspace.errors import WorkspaceError

T = TypeVar("T")
KIND = r"[a-z][a-z0-9_]*"


@dataclass(frozen=True)
class _Held(Generic[T]):
    kind: str
    value: T
    session: str
    workspace: str
    expires: float


class HandleRegistry(Generic[T]):
    def __init__(self, ttl_s: float = 3600.0, maximum: int = 1000,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_s = ttl_s
        self.maximum = maximum
        self.clock = clock
        self._held: OrderedDict[str, _Held[T]] = OrderedDict()
        self._lock = threading.Lock()

    def issue(self, kind: str, value: T, *, session: str, workspace: str,
              ttl_s: float | None = None) -> str:
        """A new handle such as "model_3kQ...". Past the maximum the oldest is forgotten.

        Expired handles are kept until then, so that their caller hears "expired".
        """
        if not re.fullmatch(KIND, kind):
            raise ValueError(f"handle kind {kind!r}")
        token = f"{kind}_{secrets.token_urlsafe(18)}"
        with self._lock:
            while len(self._held) >= self.maximum:
                self._held.popitem(last=False)
            self._held[token] = _Held(kind, value, session, workspace,
                                      self.clock() + (self.ttl_s if ttl_s is None else ttl_s))
        return token

    def resolve(self, token: str, kind: str, *, session: str, workspace: str) -> T:
        with self._lock:
            held = self._held.get(token) if isinstance(token, str) else None
            if held is None or held.kind != kind:
                raise WorkspaceError("HANDLE_UNKNOWN", f"no {kind} handle of this server has "
                                     "this name; it may come from before a restart",
                                     entity=str(token)[:80],
                                     next_action=f"Create a new {kind} handle and use that.")
            if held.session != session or held.workspace != workspace:
                raise WorkspaceError("HANDLE_FOREIGN", f"this {kind} handle belongs to another "
                                     "session or workspace", entity=token,
                                     next_action=f"Create a {kind} handle in this session.")
            if self.clock() >= held.expires:
                raise WorkspaceError("HANDLE_EXPIRED", f"this {kind} handle has expired",
                                     entity=token,
                                     next_action=f"Create a new {kind} handle and use that.")
            return held.value

    def revoke(self, token: str) -> None:
        with self._lock:
            self._held.pop(token, None)
