#!/usr/bin/env python3
"""The #300 milestone: a custom arm and gripper from raw geometry and specifications, through a
real MCP client, with no robot XML, catalog arm or browser.

    python3 tests/acceptance/authored_robot.py OUT [--server COMMAND...]

OUT must be empty. It writes the synthetic robot of tools/demo_robot.py to OUT/source, starts
`python -m rdsa.mcp` from the checkout over stdio (or COMMAND, such as an installed
`rdsa-mcp`, #332) with that folder as input and OUT/work as output, and runs the steps
below. Then it moves the urdf_bundle, removes the source folder and checks the moved
bundle again. OUT/report.json holds each call's tool, status and summary, the identities of
the fixture and of every output, and no path outside OUT.

1. inspect_geometry of arm/ and gripper/.
2. create_draft, then draft_generate of the arm from arm/dh.csv and of the jaws from
   gripper/jaws.yaml.
3. One edit_draft batch that binds every mesh and sets the mass properties of masses.yaml.
   link_1's STL is bound without a unit on purpose.
4. draft_questions asks for that unit, and edit_draft answers it.
5. A second server process (a new session) opens the draft and finalizes both components.
6. resolve_assembly with the jaws on the arm's flange, export_model to ros2_description and
   urdf_bundle, and verify_artifact (generated for the package, static for the bundle).

The Jazzy build and the TF poses of the package are checked by authored_robot_ros.py.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import demo_robot  # noqa: E402

ZERO = {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, 0.0]}
WITHHELD = "demo_arm/links/link_1/geometry/body/mesh/unit"
Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def binding_edits(source: Path) -> list[dict[str, Any]]:
    """Mesh bindings and mass properties of every piece, from the fixture's own data."""
    import yaml

    masses = yaml.safe_load((source / "masses.yaml").read_text())
    edits = []
    for component, link, path, unit, _size, _centre in demo_robot.PIECES:
        folder = "arm/" if component == "demo_arm" else "gripper/"
        mesh: dict[str, Any] = {"path": path.removeprefix(folder)}
        if f"{component}/links/{link}/geometry/body/mesh/unit" != WITHHELD:
            mesh["unit"] = unit
        edits.append({"op": "set", "path": f"{component}/links/{link}/geometry", "value": [{
            "id": "body", "role": "both", "shape": "mesh", "mesh": mesh, "origin": ZERO}]})
        edits.append({"op": "set", "path": f"{component}/links/{link}/inertial",
                      "value": masses[f"{component}/{link}"]})
    return edits


def must(answer: dict[str, Any], status: str = "ok") -> dict[str, Any]:
    if answer.get("status") != status:
        raise SystemExit(f"expected {status}: {json.dumps(answer)[:2000]}")
    return answer


async def authoring(call: Call, source: Path) -> dict[str, Any]:
    """Steps 1 to 4: returns the draft's revision after the answered question."""
    for folder in ("arm", "gripper"):
        must(await call("inspect_geometry", {"folder": folder}))
    must(await call("create_draft", {"project": "demo", "id": "demo", "title": "Demo robot"}))
    revision = must(await call("draft_generate", {
        "project": "demo", "expected_revision": 1, "id": "demo_arm", "generator": "dh_table",
        "file": "arm/dh.csv", "base": ZERO}))["result"]["revision"]
    revision = must(await call("draft_generate", {
        "project": "demo", "expected_revision": revision, "id": "demo_jaws",
        "generator": "parallel_jaws", "file": "gripper/jaws.yaml"}))["result"]["revision"]
    revision = must(await call("edit_draft", {
        "project": "demo", "expected_revision": revision, "edits": binding_edits(source),
        "idempotency_key": "demo-bind-0001"}))["result"]["revision"]
    asked = must(await call("draft_questions", {"project": "demo", "component": "demo_arm"}),
                 "needs_input")
    if asked["needs"]["field"] != WITHHELD:
        raise SystemExit(f"asked for {asked['needs']['field']}, not {WITHHELD}")
    revision = must(await call("edit_draft", {
        "project": "demo", "expected_revision": revision, "edits": [
            {"op": "set", "path": asked["needs"]["field"], "value": "mm"}]}))["result"]["revision"]
    for component in ("demo_arm", "demo_jaws"):
        must(await call("draft_questions", {"project": "demo", "component": component}))
    return {"revision": revision, "question": asked["needs"]}


async def delivery(call: Call) -> dict[str, Any]:
    """Steps 5 and 6, in a new session."""
    opened = must(await call("open_draft", {"project": "demo"}))["result"]
    handles = {}
    for component, folder in (("demo_arm", "arm"), ("demo_jaws", "gripper")):
        handles[component] = must(await call("finalize_draft", {
            "project": "demo", "component": component, "folder": folder}))["result"]["handle"]
    spec = {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": handles["demo_arm"]},
         "transform": ZERO},
        {"id": "gripper", "source": {"kind": "local", "handle": handles["demo_jaws"]},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": ZERO}]}
    resolved = must(await call("resolve_assembly", {"spec": spec}))["result"]
    out = {"opened_revision": opened["revision"], "model_revision": resolved["revision"]
           if "revision" in resolved else None, "frames": {
               f["name"]: f["xyz_m"] for f in resolved["frames"]}}
    for target, level in (("ros2_description", "generated"), ("urdf_bundle", "static")):
        exported = must(await call("export_model", {"model": resolved["handle"],
                                                    "target": target}))["result"]
        verified = must(await call("verify_artifact", {"artifact": exported["artifact"],
                                                       "level": level}))["result"]
        out[target] = {"path": exported["path"], "digest": exported["digest"],
                       "files": exported["files"], "level": level,
                       "status": verified["status"]}
    return out


def main(out: Path, command: list[str] | None = None) -> dict[str, Any]:
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    source, work = out / "source", out / "work"
    demo_robot.write(source)
    work.mkdir(parents=True)
    calls: list[dict[str, Any]] = []

    def server() -> StdioServerParameters:
        # No --catalog-file: an assembly of local components needs no catalog (#451).
        folders = ["--input", str(source), "--output", str(work)]
        if command:  # an installed server, run from outside the checkout
            return StdioServerParameters(command=command[0], args=[*command[1:], *folders],
                                         cwd=str(out))
        return StdioServerParameters(command=sys.executable,
                                     args=["-m", "rdsa.mcp", *folders], cwd=str(ROOT / "rdsa"))

    async def session(steps: Callable[[Call], Awaitable[dict[str, Any]]]) -> dict[str, Any]:
        async with Client(server()) as client:
            async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
                answer = (await client.call_tool(name, arguments)).structured_content or {}
                calls.append({"tool": name, "status": answer.get("status"),
                              "summary": answer.get("summary")})
                return answer
            return await steps(call)

    report: dict[str, Any] = {
        "fixture": {p.relative_to(source).as_posix(): sha256(p)
                    for p in sorted(source.rglob("*")) if p.is_file()}}
    report["authoring"] = anyio.run(session, lambda call: authoring(call, source))
    report["delivery"] = anyio.run(session, delivery)
    bundle = work / report["delivery"]["urdf_bundle"]["path"]
    moved = out / "moved_bundle"
    shutil.copytree(bundle, moved)
    shutil.rmtree(source)  # the source folder is gone before the moved bundle is checked
    from rdsa.export.portable import check_bundle

    folder = next(p for p in moved.iterdir() if p.is_dir())
    report["moved_bundle"] = check_bundle(folder).status
    report["calls"] = calls
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def outcome(result: dict[str, Any]) -> dict[str, Any]:
    return {"moved_bundle": result["moved_bundle"], "verified": {
        t: [result["delivery"][t]["level"], result["delivery"][t]["status"]]
        for t in ("ros2_description", "urdf_bundle")}}


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 1 or (len(args) > 1 and (args[1] != "--server" or len(args) < 3)):
        sys.exit(__doc__)
    result = main(Path(args[0]).resolve(), args[2:] or None)
    found = outcome(result)
    print(json.dumps(found))
    # Both levels read files only, so anything but pass is a fault here, not a missing runtime.
    sys.exit(0 if found["moved_bundle"] == "pass" and all(
        status == "pass" for _, status in found["verified"].values()) else 1)
