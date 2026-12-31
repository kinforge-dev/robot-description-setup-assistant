#!/usr/bin/env python3
"""Talk to an installed rdsa-mcp through a real MCP stdio client (#265).

Starts COMMAND, which must be the server, with {input} and {output} in its arguments replaced
by two new folders. The input folder holds a plain URDF with relative meshes and a copy of it
whose collision mesh is missing. Then it initializes, lists the tools, asks for the
capabilities, inspects both URDFs, and checks that the server stays usable after a call that
needs ROS. With --catalog it also searches the catalog and exports a package, and checks that
the export is only in the output folder and that the files belong to whoever runs this.

    python3 tests/mcp_smoke.py --ros-free -- rdsa-mcp --input {input} --output {output}
    python3 tests/mcp_smoke.py --catalog -- docker run -i --rm --user "$(id -u):$(id -g)" \\
        -v {input}:/in:ro -v {output}:/out rdsa rdsa-mcp --input /in --output /out

Needs the MCP SDK (rdsa/requirements-mcp.txt). --transcript writes every call and answer as
JSON lines, with the two folders written as <input> and <output>.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path
from typing import Any

import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters

TOOLS = {"get_capabilities", "search_parts", "describe_part", "resolve_assembly",
         "inspect_description", "diagnose_description", "export_model", "verify_artifact",
         "readiness_matrix", "search_guidance", "get_guidance"}
INERTIAL = ('<inertial><mass value="2"/><inertia ixx="0.1" ixy="0" ixz="0" iyy="0.1" iyz="0" '
            'izz="0.1"/></inertial>')


def stl(size: float) -> bytes:
    triangle = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, size, 0, 0, 0, size, size, 0)
    return b"\0" * 80 + struct.pack("<I", 1) + triangle


def urdf(collision: str) -> str:
    def link(name: str, visual: str, coll: str) -> str:
        return (f'<link name="{name}"><visual><geometry><mesh filename="{visual}"/></geometry>'
                f'</visual><collision><geometry><mesh filename="{coll}"/></geometry></collision>'
                f"{INERTIAL}</link>")
    return ('<?xml version="1.0"?>\n<robot name="arm">'
            + link("base", "meshes/base.stl", "meshes/base_collision.stl")
            + link("tool", "meshes/tool.stl", collision)
            + '<joint name="j1" type="revolute"><parent link="base"/><child link="tool"/>'
            '<axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="10" velocity="1"/></joint>'
            "</robot>")


def example(folder: Path) -> None:
    (folder / "meshes").mkdir(parents=True)
    for mesh in ("base", "base_collision", "tool", "tool_collision"):
        (folder / "meshes" / f"{mesh}.stl").write_bytes(stl(0.1))
    (folder / "plain.urdf").write_text(urdf("meshes/tool_collision.stl"))
    (folder / "missing_collision.urdf").write_text(urdf("meshes/gone.stl"))


class Check:
    def __init__(self, transcript: Path | None, folders: dict[str, str]):
        self.lines: list[str] = []
        self.transcript = transcript
        self.folders = folders
        self.failed: list[str] = []

    def redact(self, value: Any) -> Any:
        text = json.dumps(value, default=str)
        for name, path in self.folders.items():
            text = text.replace(json.dumps(path)[1:-1], f"<{name}>")
        return json.loads(text)

    def log(self, call: str, arguments: dict, answer: Any) -> None:
        self.lines.append(json.dumps({"call": call, "arguments": arguments,
                                      "answer": self.redact(answer)}))

    def expect(self, ok: bool, what: str) -> None:
        print(("PASS " if ok else "FAIL ") + what, file=sys.stderr)
        if not ok:
            self.failed.append(what)

    def save(self) -> None:
        if self.transcript:
            self.transcript.write_text("\n".join(self.lines) + "\n")


def codes(envelope: dict) -> set[str]:
    found = {d["code"] for d in envelope.get("diagnostics", [])}
    result = envelope.get("result") or {}
    found |= {d["code"] for d in result.get("diagnostics", []) if isinstance(d, dict)}
    for check in result.get("checks", []) or []:
        found |= {d["code"] for d in check.get("diagnostics", []) if isinstance(d, dict)}
    return found


async def session(params: StdioServerParameters, check: Check, options: argparse.Namespace,
                  outputs: Path) -> None:
    async with Client(params) as client:
        async def call(name: str, arguments: dict) -> dict:
            answer = await client.call_tool(name, arguments)
            data = answer.structured_content or {}
            check.log(name, arguments, data)
            return data

        server = client.server_info
        check.log("initialize", {}, {"protocol_version": client.protocol_version,
                                     "server_info": server.model_dump(mode="json",
                                                                      exclude_none=True)})
        check.expect(server.name == "rdsa", "initialize names the server rdsa")
        names = {tool.name for tool in (await client.list_tools()).tools}
        check.log("tools/list", {}, sorted(names))
        check.expect(TOOLS <= names, f"tools/list has the {len(TOOLS)} tools")

        capabilities = await call("get_capabilities", {})
        check.expect(capabilities.get("status") == "ok", "get_capabilities answers ok")

        plain = await call("inspect_description", {"path": "plain.urdf"})
        check.expect(plain.get("status") == "ok"
                     and (plain.get("result") or {}).get("status") == "pass",
                     "a plain URDF with relative meshes passes")
        missing = await call("inspect_description", {"path": "missing_collision.urdf"})
        check.expect((missing.get("result") or {}).get("status") == "fail"
                     and "MESH_MISSING" in codes(missing),
                     "a missing collision mesh fails with MESH_MISSING")

        search = await call("search_parts", {"text": "ur10e"})
        if options.ros_free:
            check.expect(search.get("status") == "error"
                         and "RUNTIME_CATALOG_UNAVAILABLE" in codes(search),
                         "without ROS, search_parts says RUNTIME_CATALOG_UNAVAILABLE")
        again = await call("get_capabilities", {})
        check.expect(again.get("status") == "ok", "the server stays usable afterwards")

        if options.catalog:
            ids = [p["id"] for p in (search.get("result") or {}).get("items", [])]
            check.expect("ur10e" in ids, "search_parts finds the UR10e")
            resolved = await call("resolve_assembly", {"spec": {
                "schema": "rdsa.assembly-spec", "version": "1.0", "instances": [
                    {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
                     "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]}})
            handle = (resolved.get("result") or {}).get("handle")
            check.expect(resolved.get("status") == "ok" and bool(handle),
                         "resolve_assembly gives a handle for a UR10e")
            exported = await call("export_model", {"model": handle, "target": "ros2_description",
                                                   "output_name": "smoke_arm"}) if handle else {}
            check.expect(exported.get("status") == "ok", "export_model writes a package")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ros-free", action="store_true",
                        help="expect no catalog and check that a ROS call fails cleanly")
    parser.add_argument("--catalog", action="store_true",
                        help="expect the catalog, and export a UR10e")
    parser.add_argument("--transcript", type=Path)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args(argv)
    command = [c for c in options.command if c != "--"]
    if not command:
        parser.error("give the server's command after --")
    root = Path(tempfile.mkdtemp(prefix="rdsa mcp smoke "))  # a space, on purpose
    try:
        inputs, outputs = root / "in", root / "out"
        example(inputs)
        outputs.mkdir()
        os.chmod(outputs, 0o777)  # a container user of another id may write here
        before = sorted(p.relative_to(inputs).as_posix() for p in inputs.rglob("*"))
        filled = [c.replace("{input}", str(inputs)).replace("{output}", str(outputs))
                  for c in command]
        # Without ROS, nothing may come from a source tree: only what the install put there.
        env = {k: v for k, v in os.environ.items()
               if not (options.ros_free and k == "PYTHONPATH")}
        params = StdioServerParameters(command=filled[0], args=filled[1:], env=env,
                                       cwd=tempfile.gettempdir())
        check = Check(options.transcript, {"input": str(inputs), "output": str(outputs)})
        try:
            anyio.run(session, params, check, options, outputs)
        finally:
            check.save()
        if options.catalog:  # the server has ended, and a container is gone
            written = list(outputs.rglob("*"))
            # .rdsa-staging is where an export is built before it is published, left empty.
            check.expect((outputs / "smoke_arm").is_dir()
                         and {p.relative_to(outputs).parts[0] for p in written}
                         <= {"smoke_arm", ".rdsa-staging"}
                         and not any((outputs / ".rdsa-staging").glob("*")),
                         "the export is in the output folder, and nothing else is")
            check.expect(all(p.stat().st_uid == os.getuid() for p in written),
                         "the export belongs to whoever runs the server")
        after = sorted(p.relative_to(inputs).as_posix() for p in inputs.rglob("*"))
        check.expect(before == after, "the input folder is unchanged")
        if check.failed:
            print(f"{len(check.failed)} check(s) failed", file=sys.stderr)
            return 1
        print("all checks passed", file=sys.stderr)
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
