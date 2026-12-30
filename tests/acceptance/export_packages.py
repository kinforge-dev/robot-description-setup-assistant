#!/usr/bin/env python3
"""Export the packages and bundles that the acceptance checks of #246, #247 and #266 use.

    python3 tests/acceptance/export_packages.py OUT

Needs a sourced workspace with the description packages, rdsa on the Python path and the mcp
package. The arm, the assembly and the bundle are exported by a real MCP client over stdio:
resolve_assembly, export_model, then verify_artifact at the levels that need no network. Each
ROS 2 package must hold the same bytes as the one the app downloads (rdsa.export.package_zip),
file for file. Writes into OUT, which must be empty:

- ur10e_bringup.zip: the arm alone;
- ur10e_robotiq_2f85_pedestal_large_bringup.zip: the assembly of
  ur10e_robotiq_2f85_pedestal_large.json, moved and turned on its pedestal;
- missing_pin/ur10e_robotiq_2f85_pedestal_large_bringup.zip: the same, whose
  dependencies.repos has no entry for the repository of ur_description, which the arm alone
  pins. A clean workspace must fail it, alone or after the arm;
- wrong_turn/ur10e_robotiq_2f85_pedestal_large_bringup.zip: the same with the turn of the arm on
  the pedestal reversed, in its xacro and its URDF alike. Every frame name stays, so only the
  poses can find it;
- bundle/: the assembly as a URDF with its meshes beside it, as export_model wrote it;
- exports.json: the revision and SHA-256 of each, and the MCP calls with their answers.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

import anyio
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from rdsa.assembly import Assembly, revision
from rdsa.catalog import Catalog
from rdsa.export import package_name, package_zip

HERE = Path(__file__).resolve().parent
# The repository that the arm alone needs too: the assembly without it must fail on its own,
# whatever was built before it (#246).
PROVIDED = "UniversalRobots/Universal_Robots_ROS2_Description"
RECIPE = json.loads((HERE / "ur10e_robotiq_2f85_pedestal_large.json").read_text())


def spec(recipe: dict, alone: bool) -> dict:
    """The assembly of the recipe as an assembly spec: the arm on the base's flange, moved and
    turned as the app's offsets (mm, degrees) and turns say, the gripper on the arm's flange."""
    def place(x_mm=0.0, y_mm=0.0, z_mm=0.0, roll=0.0, pitch=0.0, yaw=0.0) -> dict:
        return {"translation_m": [x_mm / 1000, y_mm / 1000, z_mm / 1000],
                "rpy_rad": [math.radians(roll), math.radians(pitch), math.radians(yaw)]}

    arm = recipe["arm"]
    instance = {"id": "arm", "source": {"kind": "catalog", "part": arm}, "transform": place()}
    if alone:
        return {"schema": "rdsa.assembly-spec", "version": "1.0", "id": arm,
                "instances": [instance]}
    x, y, z, roll, pitch = recipe["offsets"].get(arm, [0, 0, 0, 0, 0])
    instance["parent"] = {"instance": "base", "frame": "flange"}
    instance["transform"] = place(x, y, z, roll, pitch, recipe["turns"].get(arm, 0))
    return {"schema": "rdsa.assembly-spec", "version": "1.0", "id": "cell", "instances": [
        {"id": "base", "source": {"kind": "catalog", "part": recipe["base"]},
         "transform": place()},
        instance,
        {"id": "gripper", "source": {"kind": "catalog", "part": recipe["end_effector"]},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": place()}]}


def through_mcp(recipe: dict, outputs: Path) -> list[dict]:
    """The arm and the assembly as ROS 2 packages and the assembly as a URDF bundle, written by
    rdsa-mcp into outputs and verified by it where no network is needed: every call and its
    answer, in order. Stops at the first answer that is not ok or a check that does not pass."""
    log: list[dict] = []
    rdsa = Path(__file__).resolve().parents[2] / "rdsa"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(
        [str(rdsa), *filter(None, [os.environ.get("PYTHONPATH")])])}
    params = StdioServerParameters(command=sys.executable, cwd=str(rdsa), env=env,
                                   args=["-m", "rdsa.mcp", "--output", str(outputs)])

    async def session() -> None:
        async with Client(params) as client:
            async def call(name: str, **arguments) -> dict:
                answer = (await client.call_tool(name, arguments)).structured_content or {}
                log.append({"call": name, "arguments": arguments, "answer": answer})
                if answer.get("status") != "ok":
                    raise SystemExit(f"{name}: {answer.get('summary')} "
                                     f"{answer.get('diagnostics')}")
                return answer["result"]

            for alone in (True, False):
                model = await call("resolve_assembly", spec=spec(recipe, alone))
                targets = [("ros2_description", "generated")]
                if not alone:
                    targets.append(("urdf_bundle", "static"))
                for target, level in targets:
                    written = await call("export_model", model=model["handle"], target=target,
                                         expected_revision=model["model_revision"])
                    found = await call("verify_artifact", artifact=written["artifact"],
                                       level=level)
                    if found["status"] != "pass":
                        raise SystemExit(f"verify_artifact {target} {level}: {found}")

    anyio.run(session)
    return log


def as_zip(folder: Path) -> bytes:
    """The package folder as the app's ZIP holds it: <package>/<file>, sorted."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            archive.writestr(path.relative_to(folder.parent).as_posix(), path.read_bytes())
    return out.getvalue()


def same_files(made: bytes, direct: bytes) -> None:
    """Exits unless the two ZIPs hold the same files with the same bytes."""
    with zipfile.ZipFile(io.BytesIO(made)) as one, zipfile.ZipFile(io.BytesIO(direct)) as two:
        mine = {name: one.read(name) for name in one.namelist() if not name.endswith("/")}
        theirs = {name: two.read(name) for name in two.namelist() if not name.endswith("/")}
    if mine != theirs:
        differ = sorted(n for n in mine.keys() | theirs.keys() if mine.get(n) != theirs.get(n))
        raise SystemExit(f"export_model and the app's package differ in {differ}")


def without_pin(archive: bytes, repository: str) -> bytes:
    """The ZIP with the entry of this repository (owner/name) taken out of dependencies.repos."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename.endswith("/dependencies.repos"):
                entry = re.compile(rf"^  {re.escape(repository)}:\n(    [^\n]*\n)+", re.M)
                text, count = entry.subn("", data.decode())
                if count != 1:
                    raise SystemExit(f"no single entry for {repository} in dependencies.repos")
                data = text.encode()
            target.writestr(info, data)
    return out.getvalue()


def reversed_turn(archive: bytes) -> bytes:
    """The ZIP with the +90 degrees of the arm's turn made -90, in a copy of its own."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(archive)) as source, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        changed = 0
        for info in source.infolist():
            data = source.read(info)
            if "/urdf/" in info.filename:
                text, count = re.subn(r'rpy="0 0 1\.5708"', 'rpy="0 0 -1.5708"', data.decode())
                changed += count
                data = text.encode()
            target.writestr(info, data)
    if changed != 2:
        raise SystemExit(f"the turn is in {changed} places, not in the xacro and the URDF")
    return out.getvalue()


def main() -> int:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise SystemExit(f"{out} is not empty")
    catalog = Catalog.installed()
    parts = RECIPE["assembly"]
    bare = Assembly.of(catalog.get(parts["arm"]))
    # Turns and offsets are floats, as the app has them: assembly.json shows 90.0, not 90.
    full = Assembly.of(*(catalog.get(parts[kind]) for kind in ("arm", "end_effector", "base")),
                       turns={k: float(v) for k, v in parts["turns"].items()},
                       offsets={k: tuple(map(float, v)) for k, v in parts["offsets"].items()})
    with tempfile.TemporaryDirectory() as folder:
        outputs = Path(folder)
        log = through_mcp(parts, outputs)
        written = [entry["answer"]["result"] for entry in log if entry["call"] == "export_model"]
        report: dict = {}
        for assembly, result in zip((bare, full), written[:2], strict=True):
            urdf = assembly.urdf()
            data = as_zip(outputs / result["path"] / result["entry"])
            same_files(data, package_zip(assembly, urdf))
            name = f"{package_name(assembly)}.zip"
            if result["entry"] != package_name(assembly):
                raise SystemExit(f"export_model wrote {result['entry']}, not {name}")
            (out / name).write_bytes(data)
            report[name] = {"revision": revision(urdf), "sha256": hashlib.sha256(data).hexdigest(),
                            "mcp_digest": result["digest"]}
        made = (out / f"{package_name(full)}.zip").read_bytes()
        broken = without_pin(made, PROVIDED)
        (out / "missing_pin").mkdir()
        name = f"missing_pin/{package_name(full)}.zip"
        (out / name).write_bytes(broken)
        report[name] = {"sha256": hashlib.sha256(broken).hexdigest()}
        wrong = reversed_turn(made)
        (out / "wrong_turn").mkdir()
        name = f"wrong_turn/{package_name(full)}.zip"
        (out / name).write_bytes(wrong)
        report[name] = {"sha256": hashlib.sha256(wrong).hexdigest()}
        bundle = written[2]
        shutil.copytree(outputs / bundle["path"], out / "bundle")
        report["bundle"] = {"revision": bundle["model_revision"], "mcp_digest": bundle["digest"]}
        text = json.dumps({**report, "mcp": log}, indent=1, default=str)
        (out / "exports.json").write_text(text.replace(str(outputs), "<outputs>") + "\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
