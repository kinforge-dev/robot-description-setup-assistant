"""Import modules in this interpreter and print, as JSON, how each forbidden module got loaded
(#465). A program of its own, so that it starts from a clean interpreter:

    python boundary_probe.py '{"modules": [...], "forbidden": [...]}'

For every forbidden top-level module that some import asks for, it prints the chain of modules
being executed at that moment, outermost first, ending in the forbidden name. Asking counts, so a
module that is not installed is found too. Modules that fail to import are listed with the error.
"""
from __future__ import annotations

import importlib
import json
import sys
from typing import Any


class Watch:
    """A finder that only looks: it records who asked for a forbidden module, then lets the
    normal finders load it (or fail to)."""

    def __init__(self, forbidden: set[str]) -> None:
        self.forbidden = forbidden
        self.chains: dict[str, list[str]] = {}

    def find_spec(self, name: str, path: Any = None, target: Any = None) -> None:
        root = name.split(".")[0]
        if root in self.forbidden and root not in self.chains:
            stack: list[str] = []
            frame = sys._getframe(1)
            while frame is not None:
                if frame.f_code.co_name == "<module>":
                    module = frame.f_globals.get("__name__", "")
                    if module and not module.startswith(("importlib", "__main__")) and \
                            (not stack or stack[-1] != module):
                        stack.append(module)
                frame = frame.f_back  # type: ignore[assignment]
            self.chains[root] = [*reversed(stack), name]
        return None


def main() -> int:
    request = json.loads(sys.argv[1])
    watch = Watch(set(request["forbidden"]))
    sys.meta_path.insert(0, watch)  # type: ignore[arg-type]
    failed = {}
    for module in request["modules"]:
        try:
            importlib.import_module(module)
        except Exception as error:  # reported, not hidden
            failed[module] = f"{type(error).__name__}: {error}"[:300]
    print(json.dumps({"chains": watch.chains, "failed": failed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
