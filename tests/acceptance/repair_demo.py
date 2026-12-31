#!/usr/bin/env python3
"""The second first-time demo of #332: recover from a missing collision mesh without changing
the original files, through a real MCP client.

    python3 tests/acceptance/repair_demo.py OUT [--server COMMAND...]

OUT must be empty. It writes a synthetic three-link arm package (rdsa/test/local_fixtures.py)
to OUT/in, with the collision mesh of my_link_2 named under a folder that was renamed
(`mesh/` for `meshes/`). It starts `python -m rdsa.mcp` from the checkout over stdio (or
COMMAND, such as an installed `rdsa-mcp`) with OUT/in as input and OUT/out as output, and:

1. inspect_description finds the missing collision mesh (MESH_MISSING).
2. plan_repair maps it to the one file with that folder and name, and changes nothing.
3. apply_repair writes the repaired copy to the output folder and inspects it again.

Then it checks that every original file has the bytes it had before, and that the copy
differs from the original only in that one mesh address. OUT/report.json holds each call's
tool, status and summary, and the digests of the original files before and after.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "rdsa" / "test"))

import local_fixtures  # noqa: E402

GOOD = "package://my_arm/meshes/collision/link_2.stl"
MOVED = "package://my_arm/mesh/collision/link_2.stl"
Call = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


def digests(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def must(answer: dict[str, Any], status: str = "ok") -> dict[str, Any]:
    if answer.get("status") != status:
        raise SystemExit(f"expected {status}: {json.dumps(answer)[:2000]}")
    return answer


def codes(findings: list[dict[str, Any]]) -> set[str]:
    return {f["code"] for f in findings}


async def steps(call: Call) -> dict[str, Any]:
    inspected = must(await call("inspect_description", {"path": "my_arm"}))
    if "MESH_MISSING" not in json.dumps(inspected):
        raise SystemExit(f"inspection missed the mesh: {json.dumps(inspected)[:2000]}")
    planned = must(await call("plan_repair", {"path": "my_arm"}))["result"]
    edits = planned["plan"]["edits"]
    if planned["plan"]["needs"] or planned["plan"]["unaddressed"]:
        raise SystemExit(f"the plan leaves something open: {planned['plan']}")
    if len(edits) != 1 or edits[0]["before"] != MOVED or edits[0]["after"] != GOOD \
            or edits[0]["confidence"] != "unambiguous":
        raise SystemExit(f"expected one unambiguous edit {MOVED} -> {GOOD}: {edits}")
    applied = must(await call("apply_repair", {
        "plan": planned["handle"], "decision": "apply", "output_name": "my_arm_repaired"}))
    result = applied["result"]
    if result["status"] != "repaired" or result["comparison"]["status"] != "pass" \
            or result["new"] or result["verification"] != "complete" \
            or "MESH_MISSING" not in codes(result["removed"]):
        raise SystemExit(f"the copy is not repaired: {json.dumps(result)[:2000]}")
    return {"edit": {k: edits[0][k] for k in ("before", "after", "confidence")},
            "status": result["status"], "comparison": result["comparison"]["status"],
            "removed": sorted(codes(result["removed"]))}


def main(out: Path, command: list[str] | None = None) -> dict[str, Any]:
    import anyio
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    if out.exists() and any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    inputs, outputs = out / "in", out / "out"
    original = local_fixtures.ARM.replace(GOOD, MOVED)
    assert original.count(MOVED) == 1
    local_fixtures.arm_package(inputs / "my_arm", original)
    outputs.mkdir(parents=True)
    before = digests(inputs)
    folders = ["--input", str(inputs), "--output", str(outputs)]
    if command:  # an installed server, run from outside the checkout
        server = StdioServerParameters(command=command[0], args=[*command[1:], *folders],
                                       cwd=str(out))
    else:
        server = StdioServerParameters(command=sys.executable,
                                       args=["-m", "rdsa.mcp", *folders], cwd=str(ROOT / "rdsa"))
    calls: list[dict[str, Any]] = []

    async def session() -> dict[str, Any]:
        async with Client(server) as client:
            async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
                answer = (await client.call_tool(name, arguments)).structured_content or {}
                calls.append({"tool": name, "status": answer.get("status"),
                              "summary": answer.get("summary")})
                return answer
            return await steps(call)

    report: dict[str, Any] = {"repair": anyio.run(session)}
    after = digests(inputs)
    if after != before:
        raise SystemExit("an original file changed")
    copy = (outputs / "my_arm_repaired" / "urdf" / "my_arm.urdf").read_text()
    changed = [line for line in difflib.unified_diff(original.splitlines(), copy.splitlines(),
                                                     lineterm="", n=0)
               if line[:1] in "+-" and line[:3] not in ("+++", "---")]
    if copy != original.replace(MOVED, GOOD):
        raise SystemExit(f"the copy differs in more than the mesh address: {changed}")
    report.update(originals={"before": before, "after": after, "unchanged": True}, calls=calls)
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    args = sys.argv[1:]
    if len(args) < 1 or (len(args) > 1 and (args[1] != "--server" or len(args) < 3)):
        sys.exit(__doc__)
    result = main(Path(args[0]).resolve(), args[2:] or None)
    print(json.dumps({**result["repair"], "originals_unchanged": True}))
