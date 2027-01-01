"""The conformance harness of #476: one case, asked of every interface that offers it.

A case of fixtures/conformance/cases-1.json names an operation, its arguments, the steps that
come before it and what the answer must hold. ``run`` asks one interface and returns what it
observed, already reduced to what the case compares:

- status and outcome, and the field ``needs`` asks for,
- each diagnostic's code, category, path, entity and unit (wording is left out, and so are
  observed and expected values, which the MCP server's disclosure policy may withhold),
- the facts: values at paths in the answer, such as ``result.frames[name=arm.tcp].xyz_m``,
- the effects: whether the input and output folders changed,
- and, with ``then``, the facts of one more call afterwards, such as the project's revision.

Only incidental values are normalized: handles become ``<handle:kind>`` and the test's own
folders ``{inputs}`` and ``{outputs}``. ``differences`` compares two observations and names the
interface and the field of the first difference, so a seeded mistake (metres read as
millimetres, a missing diagnostic, a success that should be a refusal) fails with its place.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from local_fixtures import stl

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).with_name("fixtures") / "conformance"
CASES = FIXTURES / "cases-1.json"
CATALOGS = {"conformance": FIXTURES / "catalog.yaml",
            "repository": ROOT / "rdsa_parts" / "catalog.yaml"}
DEFINITIONS = ROOT / "schemas" / "examples" / "robot-definition"
INTERFACES = ("python", "mcp", "cli", "http", "browser")
HANDLE = re.compile(r"^(model|local|artifact|job|proxy)_[A-Za-z0-9_-]{8,}$")
TOLERANCE = 1e-9


def cases() -> dict[str, Any]:
    return json.loads(CASES.read_text(encoding="utf-8"))


def case(name: str) -> dict[str, Any]:
    return next(c for c in cases()["cases"] if c["id"] == name)


def promised(entry: Any) -> bool:
    """Whether an interface entry of a case runs the case; else it is a stated gap."""
    return not (isinstance(entry, str) and entry.startswith("unsupported"))


# Folders --------------------------------------------------------------------------------------

@dataclass
class Folders:
    root: Path
    catalog: Path | None
    inputs: Path | None
    outputs: Path | None

    def replace(self, text: str) -> str:
        for name, path in (("inputs", self.inputs), ("outputs", self.outputs),
                           ("root", self.root)):
            if path is not None:
                text = text.replace(str(path), "{" + name + "}")
        return text


def folders(root: Path, session: dict[str, Any]) -> Folders:
    """The folders of one case, new: the two meshes of the two-link arm under inputs/arm."""
    root.mkdir(parents=True, exist_ok=True)
    inputs = outputs = None
    if session.get("inputs"):
        inputs = root / "in"
        (inputs / "arm" / "meshes").mkdir(parents=True)
        (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
        (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    if session.get("outputs"):
        outputs = root / "out"
        outputs.mkdir()
    catalog = CATALOGS.get(session["catalog"], root / "no" / "catalog.yaml")
    return Folders(root, catalog, inputs, outputs)


def tree(path: Path | None) -> dict[str, str] | None:
    if path is None or not path.exists():
        return None
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()}


# Arguments ------------------------------------------------------------------------------------

def definition(name: str) -> dict[str, Any]:
    return yaml.safe_load((DEFINITIONS / f"{name}.yaml").read_text(encoding="utf-8"))


def fill(value: Any, last: dict[str, Any] | None) -> Any:
    """The arguments with their placeholders filled: $definition:<name>, $repository:<path>
    and $last.<path> (a value of the answer before)."""
    if isinstance(value, dict):
        return {k: fill(v, last) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, last) for v in value]
    if isinstance(value, str) and value.startswith("$definition:"):
        return definition(value.split(":", 1)[1])
    if isinstance(value, str) and value.startswith("$repository:"):
        return str(ROOT / value.split(":", 1)[1])
    if isinstance(value, str) and value.startswith("$last."):
        found = lookup(last or {}, value[len("$last."):])
        if not isinstance(found, str):
            raise LookupError(f"{value}: the answer before has no such value")
        return found
    return value


def steps_of(spec: dict[str, Any], data: dict[str, Any]) -> list[dict[str, Any]]:
    return [step for name in spec.get("setup", []) for step in data["steps"][name]]


# Paths into an answer -------------------------------------------------------------------------

_PART = re.compile(r"([^.\[]+)|\[(\]|[^\]=]+=[^\]]+\])")


def _parts(path: str) -> list[str]:
    out, at = [], 0
    for match in _PART.finditer(path):
        if match.start() != at and path[at] != ".":
            raise ValueError(f"cannot read the path {path}")
        out.append(match.group(1) if match.group(1) is not None else "[" + match.group(2))
        at = match.end()
        if at < len(path) and path[at] == ".":
            at += 1
    return out


class Missing:
    def __repr__(self) -> str:
        return "<missing>"


MISSING = Missing()


def lookup(document: Any, path: str) -> Any:
    """A value of a JSON document at a path: dotted keys, ``[]`` for each item of a list and
    ``[key=value]`` for the item whose key has that value."""
    def walk(node: Any, parts: list[str]) -> Any:
        if not parts:
            return node
        head, rest = parts[0], parts[1:]
        if head == "[]":
            return [walk(item, rest) for item in node] if isinstance(node, list) else MISSING
        if head.startswith("["):
            key, _, wanted = head[1:-1].partition("=")
            items = [i for i in node if isinstance(i, dict) and str(i.get(key)) == wanted] \
                if isinstance(node, list) else []
            return walk(items[0], rest) if len(items) == 1 else MISSING
        if isinstance(node, dict) and head in node:
            return walk(node[head], rest)
        return MISSING
    return walk(document, _parts(path))


# Observations ---------------------------------------------------------------------------------

def normal(value: Any, where: Folders | None) -> Any:
    """Incidental values made comparable: handles by their kind, the test's folders by name."""
    if isinstance(value, dict):
        return {k: normal(v, where) for k, v in value.items()}
    if isinstance(value, list):
        return [normal(v, where) for v in value]
    if isinstance(value, str):
        if HANDLE.match(value):
            return f"<handle:{value.split('_', 1)[0]}>"
        return where.replace(value) if where else value
    if isinstance(value, float) and value == 0:
        return 0.0  # -0.0 and 0.0 are the same angle
    return value


def diagnostics(found: list[dict[str, Any]], keep_environment: bool) -> list[dict[str, Any]]:
    return [{key: d.get(key) for key in ("code", "category", "path", "entity", "unit")}
            for d in found if keep_environment or d.get("category") != "environment"]


def observe(spec: dict[str, Any], document: dict[str, Any], where: Folders | None,
            facts: dict[str, Any] | None = None) -> dict[str, Any]:
    """What a case compares, from an operation's answer as JSON (an envelope with outcome)."""
    expect = spec["expect"]
    document = normal(document, where)
    seen: dict[str, Any] = {"facts": {p: lookup(document, p) for p in (facts or expect.get(
        "facts", {}))}}
    if "status" in expect:
        seen["status"] = document.get("status")
    seen["outcome"] = document.get("outcome")
    if "needs" in expect:
        seen["needs"] = (document.get("needs") or {}).get("field")
    if "diagnostics" in expect:
        seen["diagnostics"] = diagnostics(document.get("diagnostics") or [],
                                          spec.get("keep_environment", False))
    return seen


def expected(spec: dict[str, Any]) -> dict[str, Any]:
    expect = spec["expect"]
    out: dict[str, Any] = {"facts": dict(expect.get("facts", {})), "outcome": expect["outcome"]}
    for key in ("status", "needs", "diagnostics"):
        if key in expect:
            out[key] = expect[key]
    if "effects" in expect:
        out["effects"] = expect["effects"]
    if "then" in expect:
        out["then"] = expect["then"]["facts"]
    return out


def effects(spec: dict[str, Any], before: dict[str, Any], after: dict[str, Any]) -> dict:
    out = {}
    for name in spec["expect"].get("effects", {}):
        if before[name] is None and after[name] is None:
            out[name] = "none"
        else:
            out[name] = "unchanged" if before[name] == after[name] else "changed"
    return out


def differences(want: Any, got: Any, path: str = "") -> list[str]:
    """Every place where got differs from want, as 'field: expected X, observed Y'."""
    if isinstance(want, dict) and isinstance(got, dict):
        out = []
        for key in sorted(set(want) | set(got), key=str):
            if key not in got:
                out.append(f"{path}/{key}: expected {want[key]!r}, observed nothing")
            elif key not in want:
                out.append(f"{path}/{key}: not expected, observed {got[key]!r}")
            else:
                out += differences(want[key], got[key], f"{path}/{key}")
        return out
    if isinstance(want, list) and isinstance(got, list):
        if len(want) != len(got):
            return [f"{path}: expected {len(want)} items {want!r}, observed {len(got)} {got!r}"]
        return [d for i, (w, g) in enumerate(zip(want, got, strict=True)) for d in
                differences(w, g, f"{path}[{i}]")]
    if isinstance(want, (int, float)) and isinstance(got, (int, float)) \
            and not isinstance(want, bool) and not isinstance(got, bool):
        if math.isclose(want, got, rel_tol=TOLERANCE, abs_tol=TOLERANCE):
            return []
    elif want == got and type(want) is type(got):
        return []
    return [f"{path or '/'}: expected {want!r}, observed {got!r}"]


@dataclass
class Report:
    rows: list[dict[str, Any]] = field(default_factory=list)

    def add(self, case_id: str, interface: str, status: str, detail: str = "") -> None:
        self.rows.append({"case": case_id, "interface": interface, "status": status,
                          "detail": detail})


# The interfaces -------------------------------------------------------------------------------

Calls = Callable[[list[tuple[str, dict[str, Any]]]], list[dict[str, Any]]]


def _python(where: Folders) -> Any:
    from rdsa.api import Client

    return Client([where.catalog] if where.catalog else [], where.inputs, where.outputs)


def _envelope(envelope: Any) -> dict[str, Any]:
    from rdsa.api import OUTCOMES, outcome

    found = outcome(envelope)
    return {"outcome": found, "exit_code": OUTCOMES[found],
            **envelope.model_dump(mode="json", by_alias=True)}


def run_python(spec: dict[str, Any], data: dict[str, Any], where: Folders) -> dict[str, Any]:
    with _python(where) as client:
        def one(op: str, args: dict[str, Any]) -> dict[str, Any]:
            if op == "replay":
                return client.replay(args["recipe"], dry_run=args.get("dry_run", False)
                                     ).model_dump(mode="json", by_alias=True)
            return _envelope(client.call(op, args))
        return _sequence(spec, data, where, one)


def _sequence(spec: dict[str, Any], data: dict[str, Any], where: Folders,
              one: Callable[[str, dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """The setup steps, then the case's call between two looks at the folders, then ``then``."""
    last: dict[str, Any] | None = None
    for step in steps_of(spec, data):
        last = one(step["op"], fill(step["args"], last))
        if last.get("status", "ok") != "ok" and last.get("outcome") != "ok":
            raise AssertionError(f"{spec['id']}: the step {step['op']} answered "
                                 f"{last.get('outcome')}: {last.get('diagnostics')}")
    before = {"inputs": tree(where.inputs), "outputs": tree(where.outputs)}
    answer = one(spec["op"], fill(spec["args"], last))
    after = {"inputs": tree(where.inputs), "outputs": tree(where.outputs)}
    seen = observe(spec, answer, where)
    if "effects" in spec["expect"]:
        seen["effects"] = effects(spec, before, after)
    then = spec["expect"].get("then")
    if then:
        seen["then"] = observe(spec, one(then["op"], then["args"]), where,
                               then["facts"])["facts"]
    return seen


def run_mcp(spec: dict[str, Any], data: dict[str, Any], where: Folders) -> dict[str, Any]:
    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters
    from rdsa.api import Outcome

    argv = ["-m", "rdsa.mcp", "--catalog-file", str(where.catalog)]
    if where.inputs:
        argv += ["--input", str(where.inputs)]
    if where.outputs:
        argv += ["--output", str(where.outputs)]
    rdsa = ROOT / "rdsa"

    async def session() -> dict[str, Any]:
        params = StdioServerParameters(command=sys.executable, args=argv, cwd=str(rdsa),
                                       env=with_path(rdsa))
        async with Client(params) as client:
            async def one(op: str, args: dict[str, Any]) -> dict[str, Any]:
                got = (await client.call_tool(op, args)).structured_content or {}
                return {"outcome": _outcome(got), **got}

            return await _async_sequence(spec, data, where, one)

    def _outcome(envelope: dict[str, Any]) -> Outcome:
        from rdsa.api import outcome
        from rdsa.operations import Envelope

        return outcome(Envelope.model_validate(envelope))

    return anyio.run(session)


async def _async_sequence(spec: dict[str, Any], data: dict[str, Any], where: Folders,
                          one: Any) -> dict[str, Any]:
    last: dict[str, Any] | None = None
    for step in steps_of(spec, data):
        last = await one(step["op"], fill(step["args"], last))
        if last.get("status") != "ok":
            raise AssertionError(f"{spec['id']}: the step {step['op']} answered "
                                 f"{last.get('outcome')}: {last.get('diagnostics')}")
    before = {"inputs": tree(where.inputs), "outputs": tree(where.outputs)}
    answer = await one(spec["op"], fill(spec["args"], last))
    after = {"inputs": tree(where.inputs), "outputs": tree(where.outputs)}
    seen = observe(spec, answer, where)
    if "effects" in spec["expect"]:
        seen["effects"] = effects(spec, before, after)
    then = spec["expect"].get("then")
    if then:
        seen["then"] = observe(spec, await one(then["op"], then["args"]), where,
                               then["facts"])["facts"]
    return seen


def run_cli(spec: dict[str, Any], data: dict[str, Any], where: Folders) -> dict[str, Any]:
    from rdsa.cli import COMMANDS

    command = {tool: name for name, tool in COMMANDS.items()}

    def one(op: str, args: dict[str, Any]) -> dict[str, Any]:
        argv = [sys.executable, "-m", "rdsa.cli", "--catalog-file", str(where.catalog)]
        if where.inputs:
            argv += ["--input", str(where.inputs)]
        if where.outputs:
            argv += ["--output", str(where.outputs)]
        if op == "replay":
            argv += ["validate" if args.get("dry_run") else "replay", args["recipe"]]
        else:
            argv += [command[op], "--args", json.dumps(args)]
        done = subprocess.run(argv, cwd=ROOT / "rdsa", capture_output=True, text=True,
                              check=False)
        document = json.loads(done.stdout)
        if done.returncode != document["exit_code"]:
            raise AssertionError(f"{spec['id']}: rdsa exited {done.returncode}, its JSON says "
                                 f"{document['exit_code']}")
        return document
    return _sequence(spec, data, where, one)


def run_http(spec: dict[str, Any], data: dict[str, Any], where: Folders) -> dict[str, Any]:
    """A route of the web server for the operation: its own request, its status code and the
    facts read from its answer by the case's mapping (header:<name> or a path)."""
    from fastapi.testclient import TestClient
    from rdsa.operations.session import load_catalog
    from rdsa.server.app import create_app

    route = spec["interfaces"]["http"]
    client = TestClient(create_app(load_catalog([where.catalog])))
    answer = client.request(route["method"], route["path"], json=route.get("body"))
    seen: dict[str, Any] = {"status_code": answer.status_code, "facts": {}}
    body = answer.json()
    for fact, source in route["facts"].items():
        if source.startswith("header:"):
            raw = answer.headers.get(source[len("header:"):])
            seen["facts"][fact] = int(raw) if raw is not None and raw.isdigit() else raw
        else:
            seen["facts"][fact] = lookup(body, source)
    return seen


def expected_http(spec: dict[str, Any]) -> dict[str, Any]:
    route = spec["interfaces"]["http"]
    return {"status_code": route["status_code"],
            "facts": {k: spec["expect"]["facts"][k] for k in route["facts"]}}


RUNNERS = {"python": run_python, "mcp": run_mcp, "cli": run_cli, "http": run_http}


def run(interface: str, spec: dict[str, Any], data: dict[str, Any], root: Path) -> dict:
    where = folders(root, data["sessions"][spec["session"]])
    return RUNNERS[interface](spec, data, where)


def want(interface: str, spec: dict[str, Any]) -> dict[str, Any]:
    return expected_http(spec) if interface == "http" else expected(spec)


# The browser's cases --------------------------------------------------------------------------

def browser_cases(data: dict[str, Any] | None = None) -> dict[str, Any]:
    """What frontend/src/__tests__/conformance.test.ts needs of each case it runs: the input in
    the browser's own form, made here by RDSA's Python readers, and the expected facts."""
    from rdsa.catalog.answers import part_json
    from rdsa.contracts import definition as D
    from rdsa.operations.session import load_catalog

    data = data or cases()
    out = []
    for spec in data["cases"]:
        entry = spec["interfaces"].get("browser")
        if not promised(entry):
            continue
        expect = spec["expect"]
        item: dict[str, Any] = {"id": spec["id"], "kind": entry["kind"],
                                "outcome": expect["outcome"]}
        if entry["kind"] == "filter":
            catalog = load_catalog([CATALOGS[data["sessions"][spec["session"]]["catalog"]]])
            item |= {"robots": [part_json(p) for p in catalog.parts], "filter": entry["filter"],
                     "facts": {k: expect["facts"][k] for k in entry["facts"]}}
        elif entry["kind"] == "spec":
            item |= {"spec": spec["args"]["spec"],
                     "diagnostics": [{k: d[k] for k in entry["compare"]}
                                     for d in expect["diagnostics"]]}
        else:
            component = draft_definition(spec, data)
            item["definition"] = json.loads(D.to_json(component))
            item["component"] = component.id
            if entry["kind"] == "questions":
                item |= {"profile": entry["profile"],
                         "diagnostics": [{k: d[k] for k in entry["compare"]}
                                         for d in expect["diagnostics"]]}
            elif entry["kind"] == "edit":
                item |= {"edits": spec["args"]["edits"],
                         "diagnostics": [{k: d[k] for k in entry["compare"]}
                                         for d in expect["diagnostics"]]}
            elif entry["kind"] == "poses":
                item |= {"frames": entry["frames"],
                         "facts": {k: expect["facts"][k] for k in entry["facts"]}}
        out.append(item)
    return {"schema": "rdsa.conformance-browser-cases", "version": data["version"],
            "written_by": "rdsa/test/test_conformance.py from fixtures/conformance/cases-1.json",
            "cases": out}


def draft_definition(spec: dict[str, Any], data: dict[str, Any]) -> Any:
    """The component as the draft holds it when the case's call is made: the edit steps of
    the setup applied by RDSA's own draft code, in memory."""
    from rdsa.authoring import drafts
    from rdsa.contracts import definition as D

    documents: dict[str, dict[str, Any]] = {}
    for step in steps_of(spec, data):
        if step["op"] == "edit_draft":
            edits = drafts.edits_of(fill(step["args"], None)["edits"])
            documents, _, refused = drafts.apply(documents, edits)
            assert not refused, refused
    (key, document), = documents.items()
    component, found = D.validate(document)
    assert component is not None, (spec["id"], found)
    return component
