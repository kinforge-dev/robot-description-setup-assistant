"""Persistent engineering projects: revisions, undo, recovery, relinking, archives (#294).

docs/projects.md explains the layout and the rules. MCP, the HTTP API, the CLI and the page use
these services; none of them writes a project by itself.
"""
from __future__ import annotations

from .archive import describe, export_archive, import_archive, migrate
from .session import Bound, ProjectSession
from .store import (
    Asset,
    AssetStatus,
    Opened,
    ProjectError,
    ProjectStore,
    Revision,
    Saved,
)

__all__ = ["Asset", "AssetStatus", "Bound", "Opened", "ProjectError", "ProjectSession",
           "ProjectStore", "Revision", "Saved", "describe", "export_archive", "import_archive",
           "migrate"]
