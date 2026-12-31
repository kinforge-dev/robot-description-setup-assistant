"""Handles of opened projects, for one session and one workspace (#294).

A handle names a project and the revision it was opened at. It lives only in this process: after
a restart every handle is unknown (HANDLE_UNKNOWN) and the caller opens the project again, which
gives a fresh handle for the same digests. Nothing a handle stands for is stored on disk.
"""
from __future__ import annotations

from dataclasses import dataclass

from rdsa.workspace.handles import HandleRegistry

from .store import Opened, ProjectStore


@dataclass(frozen=True)
class Bound:
    name: str
    revision: int
    digest: str


class ProjectSession:
    def __init__(self, store: ProjectStore, session: str,
                 registry: HandleRegistry[Bound] | None = None) -> None:
        self.store = store
        self.session = session
        self.registry: HandleRegistry[Bound] = registry or HandleRegistry()

    def open(self, name: str) -> tuple[str, Opened]:
        opened = self.store.open(name)
        token = self.registry.issue("project", Bound(name, opened.revision, opened.head.digest),
                                    session=self.session, workspace=self.store.workspace.id)
        return token, opened

    def resolve(self, token: str) -> Bound:
        return self.registry.resolve(token, "project", session=self.session,
                                     workspace=self.store.workspace.id)
