"""inspect_description over a real MCP stdio client (#248): a broken package, a folder with two
descriptions, and a path that leaves the input folder."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio
from conftest import with_path
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from test_inspection import GOOD, PACKAGE, joint, link, robot, stl, write

ROOT = Path(__file__).resolve().parents[1]
# A joint to a link that does not exist, and a mesh that is not in the package.
BROKEN = robot(link("base", "package://broken_arm/meshes/missing.stl"),
               joint("j1", "base", "nowhere"))


def package(folder: Path, name: str, urdfs: dict[str, str]) -> None:
    write(folder / "package.xml", PACKAGE.format(name=name, depends=""))
    write(folder / "CMakeLists.txt", "cmake_minimum_required(VERSION 3.8)\n")
    for file, text in urdfs.items():
        write(folder / "urdf" / file, text)


def test_inspects_a_broken_package_over_stdio(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    package(inputs / "broken_arm", "broken_arm", {"arm.urdf": BROKEN})
    package(inputs / "two_arms", "two_arms", {"a.urdf": GOOD, "b.urdf": GOOD})
    write(inputs / "good.urdf", GOOD)
    for mesh in ("visual/base.stl", "collision/base.stl", "visual/tool.stl",
                 "collision/tool.stl"):
        write(inputs / "meshes" / mesh, stl(0.1))
    outputs.mkdir()
    before = sorted(p.relative_to(inputs).as_posix() for p in inputs.rglob("*"))

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--input", str(inputs),
                                          "--output", str(outputs)],
            cwd=str(ROOT), env=with_path(ROOT))
        async with Client(params) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            broken = await client.call_tool("inspect_description", {"path": "broken_arm"})
            choose = await client.call_tool("inspect_description", {"path": "two_arms"})
            chosen = await client.call_tool("inspect_description",
                                            {"path": "two_arms", "entry": "urdf/a.urdf"})
            escape = await client.call_tool("inspect_description", {"path": "../out"})
            return names, broken, choose, chosen, escape

    names, broken, choose, chosen, escape = anyio.run(main)
    assert "inspect_description" in names
    data = broken.structured_content
    assert data["status"] == "ok" and data["result"]["status"] == "fail"
    codes = {d["code"] for d in data["result"]["diagnostics"]}
    assert {"JOINT_LINK_MISSING", "MESH_MISSING"} <= codes, codes
    missing = next(d for d in data["result"]["diagnostics"] if d["code"] == "MESH_MISSING")
    assert missing["entity"] == "link:base" and missing["category"] == "artifact"
    assert data["result"]["inputs"] and data["result"]["input_digest"].startswith("sha256:")
    assert choose.structured_content["status"] == "needs_input"
    assert choose.structured_content["needs"]["field"] == "entry"
    assert len(choose.structured_content["needs"]["options"]) == 2
    assert chosen.structured_content["result"]["entry"].endswith("a.urdf")
    assert escape.is_error
    assert escape.structured_content["diagnostics"][0]["category"] == "policy"
    # Nothing in the input folder was changed or added.
    assert sorted(p.relative_to(inputs).as_posix() for p in inputs.rglob("*")) == before


def test_without_an_input_folder_it_says_so(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS, Context

    context = Context(load_catalog=lambda: None)
    answer = server.call(context, TOOLS["inspect_description"], {"path": "x.urdf"})
    assert answer.status == "blocked"
    assert answer.diagnostics[0].code == "WORKSPACE_NO_INPUT"
