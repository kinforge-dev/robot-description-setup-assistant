"""Import rules of rdsa (#465, docs/decisions/0003-shared-engineering-core.md).

- The core is every module of rdsa except the interface adapters (ADAPTERS) and the command-line
  front ends of single packages (``__main__``, ``cli``). It imports no transport (FastAPI,
  Starlette, uvicorn, the MCP SDK, an HTTP client) and no adapter, not even inside a function.
- At import time the core loads no runtime (ROS, simulators, CAD kernels, mesh libraries): those
  are optional and imported where they are used. A clean interpreter checks it.
- The Python API and the CLI do not import the MCP adapter.

EXCEPTIONS lists every place that breaks a rule today, each with its reason and the issue that
removes it. A new break fails, and so does an exception that no longer happens: take it out.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "rdsa"
PROBE = Path(__file__).with_name("boundary_probe.py")

ADAPTERS = ("rdsa.mcp", "rdsa.server", "rdsa.api", "rdsa.cli")
FRONT_ENDS = ("__main__", "cli")  # rdsa.doctor.cli, rdsa.readiness.__main__ and the like
PROGRAMS = {  # files run as programs of their own, in another Python, never imported by rdsa
    "rdsa.verify.check_package": "runs in the Python of ROS after a build (clean_workspace)",
}
TRANSPORTS = {"fastapi", "starlette", "uvicorn", "mcp", "httpx", "websockets"}
RUNTIMES = {"rclpy", "ament_index_python", "launch", "launch_ros", "xacro", "mujoco", "pxr",
            "OCP", "trimesh", "collada", "numpy", "pybullet", "PIL"}

# (module, what it imports) -> (why, the issue that removes it, or "kept" with the reason).
EXCEPTIONS: dict[tuple[str, str], tuple[str, str]] = {
    ("rdsa.guidance.index", "rdsa.mcp.tools"): (
        "checks guidance pages against the tool names", "#467"),
    ("rdsa.guidance.run", "rdsa.mcp"): ("runs a guidance example through the tools", "#467"),
    ("rdsa.guidance.run", "rdsa.mcp.tools"): ("runs a guidance example through the tools",
                                               "#467"),
    ("rdsa.operations", "rdsa.mcp.tools"): (
        "operations() loads the operations not moved out of rdsa.mcp.tools yet", "#467"),
    ("rdsa.api", "rdsa.mcp.tools"): ("the Python Client dispatches through the MCP tools",
                                     "#467"),
    ("rdsa.cli", "rdsa.mcp.tools"): ("the CLI takes its commands and help from the MCP tools",
                                     "#467"),
    ("rdsa.preview.meshes", "numpy"): (
        "the optional preview renderer; loaded only by render_preview", "kept"),
    ("rdsa.preview.raster", "numpy"): (
        "the optional preview renderer; loaded only by render_preview", "kept"),
}


def module_name(path: Path, top: Path = PACKAGE) -> str:
    parts = list(path.relative_to(top.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def is_adapter(module: str) -> bool:
    return module.startswith(ADAPTERS) or module.split(".")[-1] in FRONT_ENDS


def core_files(top: Path = PACKAGE) -> Iterator[tuple[str, Path]]:
    for path in sorted(top.rglob("*.py")):
        module = module_name(path, top)
        if not is_adapter(module) and module not in PROGRAMS:
            yield module, path


def imports(module: str, path: Path) -> Iterator[tuple[str, int, bool]]:
    """Every module that ``path`` imports, its line, and whether it runs when the module is
    imported (not inside a function)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    lazy: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            lazy |= {id(inner) for inner in ast.walk(node) if inner is not node}
    package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                names = [node.module or ""]
            else:
                base = package[:len(package) - (node.level - 1)]
                names = [".".join([*base, *([node.module] if node.module else [])])]
        for name in names:
            yield name, node.lineno, id(node) not in lazy


def breaks(module: str, path: Path) -> Iterator[tuple[str, str, int]]:
    """(rule, imported module, line) of each import of a core module that breaks a rule."""
    for name, line, eager in imports(module, path):
        root = name.split(".")[0]
        if root in TRANSPORTS or name.startswith(ADAPTERS):
            yield "transport or adapter", name, line
        elif eager and root in RUNTIMES:
            yield "runtime at import time", name, line


def found_breaks(files: Iterable[tuple[str, Path]], top: Path = PACKAGE
                 ) -> dict[tuple[str, str], str]:
    return {(module, name): f"{path.relative_to(top.parent)}:{line}: {rule}"
            for module, path in files for rule, name, line in breaks(module, path)}


def caller_breaks() -> dict[tuple[str, str], str]:
    """The Python API and the CLI importing the MCP adapter, lazily or not."""
    found = {}
    for module in ("rdsa.api", "rdsa.cli"):
        path = PACKAGE / f"{module.split('.')[1]}.py"
        for name, line, _eager in imports(module, path):
            if name.startswith("rdsa.mcp"):
                found[(module, name)] = f"{path.relative_to(PACKAGE.parent)}:{line}"
    return found


def probe(modules: list[str], forbidden: Iterable[str], cwd: Path,
          path: str | None = None) -> dict[str, dict[str, object]]:
    env = None
    if path is not None:
        import os

        env = {**os.environ, "PYTHONPATH": path}
    done = subprocess.run(
        [sys.executable, str(PROBE), json.dumps({"modules": modules,
                                                 "forbidden": sorted(forbidden)})],
        cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_core_imports_no_transport_and_no_runtime_at_import_time():
    found = {**found_breaks(core_files()), **caller_breaks()}
    new = {key: where for key, where in found.items() if key not in EXCEPTIONS}
    gone = sorted(key for key in EXCEPTIONS if key not in found)
    assert not new, ("imports that break the rules of rdsa/test/test_boundaries.py "
                     "(docs/decisions/0003-shared-engineering-core.md):\n"
                     + "\n".join(f"  {where}: {m} imports {n}" for (m, n), where in new.items()))
    assert not gone, f"these exceptions no longer happen; remove them from EXCEPTIONS: {gone}"


def test_a_clean_interpreter_loads_the_core_without_adapters_or_runtimes():
    """Every core module, the ones with a runtime exception aside."""
    eager = {module for (module, name), _ in EXCEPTIONS.items()
             if name.split(".")[0] in RUNTIMES}
    modules = [module for module, _path in core_files() if module not in eager]
    seen = probe(modules, TRANSPORTS | RUNTIMES, PACKAGE.parent)
    assert not seen["failed"], seen["failed"]
    assert not seen["chains"], "loaded by the core (outermost module first):\n" + "\n".join(
        f"  {' -> '.join(chain)}" for chain in seen["chains"].values())  # type: ignore[arg-type]
    loaded = subprocess.run(
        [sys.executable, "-c", "import importlib, json, sys; "
         f"[importlib.import_module(m) for m in {modules!r}]; "
         "print(json.dumps(sorted(m for m in sys.modules if m.startswith("
         f"{ADAPTERS!r}))))"], cwd=PACKAGE.parent, capture_output=True, text=True, check=True)
    assert json.loads(loaded.stdout) == []


def test_the_mcp_tools_need_no_mcp_sdk():
    """rdsa.mcp.tools is shared by the CLI and the Python API, so it must not need the SDK."""
    seen = probe(["rdsa.mcp.tools"], {"mcp", "fastapi", "starlette", "uvicorn"}, PACKAGE.parent)
    assert not seen["failed"] and not seen["chains"], seen


def test_a_forbidden_import_is_found_with_its_chain(tmp_path):
    (tmp_path / "fixture_core").mkdir()
    (tmp_path / "fixture_core" / "__init__.py").write_text("from . import middle\n")
    (tmp_path / "fixture_core" / "middle.py").write_text("import fixture_runtime\n")
    (tmp_path / "fixture_runtime.py").write_text("")
    seen = probe(["fixture_core"], {"fixture_runtime"}, tmp_path, str(tmp_path))
    assert seen["chains"] == {"fixture_runtime": ["fixture_core", "fixture_core.middle",
                                                  "fixture_runtime"]}


def test_a_lazy_transport_import_is_found_with_its_line(tmp_path):
    top = tmp_path / "rdsa"
    (top / "service").mkdir(parents=True)
    (top / "__init__.py").write_text("")
    (top / "service" / "__init__.py").write_text("")
    (top / "service" / "bad.py").write_text(
        "import os\n\n\ndef late():\n    from rdsa.mcp.tools import TOOLS\n    import numpy\n"
        "    return TOOLS\n")
    (top / "service" / "eager.py").write_text("import mujoco\n")
    found = {key: where.split(": ")[1]
             for key, where in found_breaks(core_files(top), top).items()}
    assert found == {("rdsa.service.bad", "rdsa.mcp.tools"): "transport or adapter",
                     ("rdsa.service.eager", "mujoco"): "runtime at import time"}
