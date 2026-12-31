"""What rdsa promises to its callers today (#465): MCP tools, CLI commands and exit codes, the
Python Client, HTTP routes and console scripts, against fixtures/surface/public-surface.json.

Read in a fresh interpreter. A change to any of them fails here until the fixture is written
again, so that it shows in the pull request:

    RDSA_UPDATE_SURFACE=1 python -m pytest test/test_public_surface.py

Schemas are recorded by field names and required fields, which do not depend on the pydantic
version, so the same fixture holds on Jazzy, Humble and a plain virtual environment.
"""
from __future__ import annotations

import inspect
import json
import os
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).with_name("fixtures") / "surface" / "public-surface.json"
ROOT = Path(__file__).resolve().parents[2]


def _fields(model: Any) -> dict[str, list[str]]:
    schema = model.model_json_schema(by_alias=True)
    return {"fields": sorted(schema.get("properties", {})),
            "required": sorted(schema.get("required", []))}


def _tools() -> dict[str, Any]:
    from rdsa.mcp.tools import TOOLS, VERSION

    return {"version": VERSION, "tools": {
        name: {"title": tool.title, "read_only": tool.read_only, "slow": tool.slow,
               "input": _fields(tool.input), "output": _fields(tool.output)}
        for name, tool in sorted(TOOLS.items())}}


def _options(parser: Any) -> list[str]:
    return sorted(option for action in parser._actions for option in action.option_strings
                  if option not in ("-h", "--help")) + sorted(
        action.dest for action in parser._actions
        if not action.option_strings and action.dest not in ("help", "command"))


def _cli() -> dict[str, Any]:
    import argparse

    from rdsa.api import OUTCOMES
    from rdsa.cli import COMMANDS, parser

    top = parser()
    sub = next(a for a in top._actions if isinstance(a, argparse._SubParsersAction))
    return {"options": _options(top),
            "commands": {name: _options(command) for name, command in sorted(sub.choices.items())},
            "command_tools": dict(sorted(COMMANDS.items())),
            "exit_codes": dict(sorted(OUTCOMES.items(), key=lambda item: item[1]))}


def _python() -> dict[str, Any]:
    import rdsa.api as api

    client = sorted(name for name, _ in inspect.getmembers(api.Client, inspect.isfunction)
                    if not name.startswith("_") or name in ("__enter__", "__exit__"))
    names = sorted(name for name, value in vars(api).items()
                   if not name.startswith("_") and getattr(value, "__module__", None) == "rdsa.api")
    return {"rdsa.api": names, "rdsa.api.Client": client}


def _http() -> list[str]:
    from rdsa.catalog import Catalog
    from rdsa.server.app import create_app

    app = create_app(Catalog([], []))
    routes = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if path.startswith(("/docs", "/redoc", "/openapi")):
            continue  # FastAPI's own pages
        methods = sorted(getattr(route, "methods", None) or {"WEBSOCKET"})
        routes += [f"{method} {path}" for method in methods if method != "HEAD"]
    return sorted(routes)


def _scripts() -> dict[str, str]:
    """[project.scripts] of rdsa/pyproject.toml, read by hand: Humble's Python 3.10 has no
    tomllib."""
    found, inside = {}, False
    for line in (ROOT / "rdsa" / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            inside = line.strip() == "[project.scripts]"
        elif inside and "=" in line:
            name, target = (part.strip().strip('"') for part in line.split("=", 1))
            found[name] = target
    return dict(sorted(found.items()))


def surface() -> dict[str, Any]:
    return {"mcp": _tools(), "cli": _cli(), "python": _python(), "http": _http(),
            "console_scripts": _scripts()}


def surface_of_a_fresh_interpreter() -> dict[str, Any]:
    """surface() in a process of its own: other tests register tools of their own in TOOLS."""
    import subprocess
    import sys

    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
            "from test_public_surface import surface; print(json.dumps(surface()))")
    done = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent)],
                          cwd=ROOT / "rdsa", capture_output=True, text=True, check=True)
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_public_surface_is_the_recorded_one():
    found = surface_of_a_fresh_interpreter()
    text = json.dumps(found, indent=1, sort_keys=True) + "\n"
    if os.environ.get("RDSA_UPDATE_SURFACE") == "1":
        FIXTURE.parent.mkdir(parents=True, exist_ok=True)
        FIXTURE.write_text(text, encoding="utf-8")
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    changed = [key for key in sorted(set(found) | set(recorded))
               if found.get(key) != recorded.get(key)]
    detail = []
    for key in changed:
        mine, theirs = found.get(key), recorded.get(key)
        if key == "mcp" and isinstance(mine, dict) and isinstance(theirs, dict):
            a, b = mine["tools"], theirs["tools"]
            detail += [f"  tool added: {n}" for n in sorted(set(a) - set(b))]
            detail += [f"  tool removed: {n}" for n in sorted(set(b) - set(a))]
            detail += [f"  tool changed: {n}" for n in sorted(set(a) & set(b)) if a[n] != b[n]]
            if mine["version"] != theirs["version"]:
                detail.append(f"  tools VERSION {theirs['version']} -> {mine['version']}")
        else:
            detail.append(f"  {key} changed")
    assert not changed, ("the public surface changed (docs/decisions/0003-shared-engineering-"
                         "core.md). If that is intended, write the fixture again with "
                         "RDSA_UPDATE_SURFACE=1 and say so in the pull request:\n"
                         + "\n".join(detail))


def test_every_cli_command_names_a_tool_that_exists():
    from rdsa.cli import COMMANDS
    from rdsa.mcp.tools import TOOLS

    assert set(COMMANDS.values()) <= set(TOOLS)
