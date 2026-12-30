#!/usr/bin/env python3
"""Export the packages and bundles that the acceptance checks of #246, #247 and #266 use.

    python3 tests/acceptance/export_packages.py OUT

Needs a sourced workspace with the description packages, and rdsa on the Python path. Writes
into OUT, which must be empty:

- ur10e_bringup.zip: the arm alone;
- ur10e_robotiq_2f85_pedestal_large_bringup.zip: the assembly of
  ur10e_robotiq_2f85_pedestal_large.json, moved and turned on its pedestal;
- missing_pin/ur10e_robotiq_2f85_pedestal_large_bringup.zip: the same, whose
  dependencies.repos has no entry for the repository of ur_description, which the arm alone
  pins. A clean workspace must fail it, alone or after the arm;
- wrong_turn/ur10e_robotiq_2f85_pedestal_large_bringup.zip: the same with the turn of the arm on
  the pedestal reversed, in its xacro and its URDF alike. Every frame name stays, so only the
  poses can find it;
- bundle/: the assembly as a URDF with its meshes beside it (rdsa.export.portable);
- exports.json: the revision and SHA-256 of each.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

from rdsa.assembly import Assembly, revision
from rdsa.catalog import Catalog
from rdsa.export import package_name, package_zip
from rdsa.export.portable import portable_bundle

HERE = Path(__file__).resolve().parent
# The repository that the arm alone needs too: the assembly without it must fail on its own,
# whatever was built before it (#246).
PROVIDED = "UniversalRobots/Universal_Robots_ROS2_Description"
RECIPE = json.loads((HERE / "ur10e_robotiq_2f85_pedestal_large.json").read_text())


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
    full = Assembly.of(*(catalog.get(parts[kind]) for kind in ("arm", "end_effector", "base")),
                       turns=parts["turns"], offsets={k: tuple(v) for k, v in
                                                       parts["offsets"].items()})
    report = {}
    for assembly in (bare, full):
        urdf = assembly.urdf()
        data = package_zip(assembly, urdf)
        name = f"{package_name(assembly)}.zip"
        (out / name).write_bytes(data)
        report[name] = {"revision": revision(urdf), "sha256": hashlib.sha256(data).hexdigest()}
    urdf = full.urdf()
    broken = without_pin(package_zip(full, urdf), PROVIDED)
    (out / "missing_pin").mkdir()
    name = f"missing_pin/{package_name(full)}.zip"
    (out / name).write_bytes(broken)
    report[name] = {"revision": revision(urdf), "sha256": hashlib.sha256(broken).hexdigest()}
    wrong = reversed_turn(package_zip(full, urdf))
    (out / "wrong_turn").mkdir()
    name = f"wrong_turn/{package_name(full)}.zip"
    (out / name).write_bytes(wrong)
    report[name] = {"sha256": hashlib.sha256(wrong).hexdigest()}
    bundle = portable_bundle(urdf, full.id, revision=revision(urdf))
    bundle.write(out / "bundle")
    report["bundle"] = {"revision": revision(urdf), "complete": bundle.complete,
                        "diagnostics": [d.model_dump(exclude_none=True)
                                        for d in bundle.diagnostics]}
    (out / "exports.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
