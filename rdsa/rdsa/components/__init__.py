"""Versioned components, their dependencies and the lock of a workcell (#320).

``manifest`` reads and seals a release, ``providers`` offers releases from the catalog and from
directory registries, ``solver`` chooses releases and explains conflicts, and ``workcell``
writes and checks the lock. ``python -m rdsa.components`` (``rdsa-components``) is the CLI; the
MCP server has the same operations as tools.
"""
from .manifest import Component, ComponentError, seal
from .providers import CatalogProvider, DirectoryProvider, Registry
from .solver import solve
from .workcell import LOCK, WORKCELL, Plan, Workcell

__all__ = ["CatalogProvider", "Component", "ComponentError", "DirectoryProvider", "LOCK",
           "Plan", "Registry", "WORKCELL", "Workcell", "seal", "solve"]
