"""Every operation, loaded in the order of the tool list (#467).

``rdsa.operations.operations()`` calls ``load()``, so a caller gets the whole registry without
the MCP adapter. The order is the order in which MCP lists the tools: keep a new module's place.
"""
from __future__ import annotations

import importlib

ORDER = (
    "capabilities", "catalog", "applications", "artifacts", "inspection", "policy", "doctor",
    "offline", "guidance", "preview", "local", "components", "readiness",
    # the modules that registered themselves after the others before #467
    "authoring", "axes", "build", "datasheets", "exchange", "jobs", "proxies", "compatibility",
    "workflows",
)


def load() -> None:
    """Import every operation module, then put the registry in the order of ORDER: a module's
    operations stay in the order it registered them, and operations of any other module (a
    test's, say) follow in theirs. The registry stays the same dict."""
    from rdsa.operations import OPERATIONS

    for name in ORDER:
        importlib.import_module(f"rdsa.operations.{name}")
    place = {f"rdsa.operations.{name}": i for i, name in enumerate(ORDER)}
    ordered = sorted(OPERATIONS.values(),
                     key=lambda op: place.get(getattr(op.run, "__module__", ""), len(ORDER)))
    OPERATIONS.clear()
    OPERATIONS.update((op.name, op) for op in ordered)
