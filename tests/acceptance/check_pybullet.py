#!/usr/bin/env python3
"""Load the moved URDF bundle in PyBullet and report what PyBullet made of it (#260).

    python3 tests/acceptance/check_pybullet.py BUNDLE --expect FILE --report FILE

Needs rdsa/ on the Python path with rdsa/requirements.txt, and PyBullet 3.2.7 in the Python that
RDSA_PYBULLET_PYTHON names (its wheels stop at Python 3.11); no ROS. The bundle is the one the
other runtimes load (tests/acceptance/export_packages.py): nothing is generated for PyBullet.
It is verified at the level ``pybullet`` of urdf_bundle (rdsa.verify.pybullet_bundle) and the
tool poses PyBullet gives are compared with FILE, worked out without the URDF.

Negative controls, each of which must fail for this to pass:
- the turn of the arm on its pedestal reversed in a copy of the bundle: PyBullet loads it, and
  the same run compared with the right URDF names the turned joint;
- a mesh taken out of a copy: the bundle check fails before any success is claimed.

The report (FILE of --report) is the loss report of #260: the import flags, the base, the joint
table, the digest of the URDF and of bundle.json, every importer difference, the pose errors and
the log.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from rdsa.contracts.diagnostics import Check, overall
from rdsa.export.kinematics import POSITION_M, Pose, compare_poses
from rdsa.verify import pybullet_bundle
from rdsa.verify.parity import compare_runtime

TURN = re.compile(r'rpy="0 0 1\.5708"')
POSITION = POSITION_M / 10  # the xacro writes 1.5708 for pi / 2: 5 um at the tool


def negative(check: Check | None, codes: set[str], label: str) -> Check:
    found = {(d.code, d.entity) for d in check.diagnostics} if check else set()
    ok = check is not None and check.status == "fail" and any(c in codes for c, _ in found)
    return Check(id=f"negative_{label}", status="pass" if ok else "fail", summary=(
        f"failed as it must: {', '.join(sorted(f'{c} {e}' for c, e in found))[:300]}" if ok
        else "did not fail: a wrong model would go unnoticed"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expect", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    expect = json.loads(options.expect.read_text())
    manifest = json.loads((options.bundle / "bundle.json").read_text())
    urdf = (options.bundle / manifest["urdf"]).read_text()

    report: dict = {}
    extra = [{"label": f"expect {case}", "values": values["joints"]}
             for case, values in expect["cases"].items()]
    checks = pybullet_bundle.verify(options.bundle, position_m=POSITION, report=report,
                                    extra_vectors=extra)
    result = report.get("result") or {}
    poses = pybullet_bundle.pose_function(result) if result.get("kinematics") else None
    for case, values in expect["cases"].items():
        frames = {f: Pose(tuple(v["xyz"]), tuple(v["quat"])) for f, v in values["frames"].items()}
        got = poses(values["joints"]) if poses else {}
        checks.append(compare_poses(frames, {f: got.get(f) for f in frames},
                                    check_id=f"pybullet_expected_{case}",
                                    evidence=f"pybullet at {case}", position_m=POSITION))

    with tempfile.TemporaryDirectory(prefix="rdsa-wrong-") as scratch:
        wrong = Path(scratch) / "turn"
        shutil.copytree(options.bundle, wrong)
        text, count = TURN.subn('rpy="0 0 -1.5708"', urdf)
        if count != 1:
            raise SystemExit(f"the turn of the arm is in {count} places of the URDF, not one")
        (wrong / manifest["urdf"]).write_text(text)
        turned: dict = {}
        pybullet_bundle.verify(wrong, report=turned)
        parity = compare_runtime(urdf, "pybullet", pybullet_bundle.pose_function(
            turned["result"]), position_m=POSITION, check_id="wrong_turn")
        checks.append(negative(parity.check, {"KINEMATIC_DIVERGENCE"}, "wrong_turn"))
        missing = Path(scratch) / "mesh"
        shutil.copytree(options.bundle, missing)
        sorted((missing / "meshes").rglob("*.stl"))[0].unlink()
        bundle_check = pybullet_bundle.verify(missing)[0]
        checks.append(negative(bundle_check, {"BUNDLE_FILE_MISSING"}, "mesh"))

    status = overall(checks)
    out = {
        "bundle": manifest["name"], "revision": manifest.get("revision"), "status": status,
        "urdf": report.get("urdf"), "urdf_digest": report.get("urdf_digest"),
        "bundle_digest": report.get("bundle_digest"), "versions": report.get("versions"),
        "flags": report.get("flags"),
        "base": (report.get("inventory") or {}).get("base"),
        "joint_table": (report.get("inventory") or {}).get("joints"),
        "links": (report.get("inventory") or {}).get("links"),
        "losses": report.get("losses"),
        "pose_errors": (report.get("parity") or {}).get("worst"),
        "parity": report.get("parity"), "simulation": report.get("simulation"),
        "log": report.get("log"),
        "checks": [check.model_dump(mode="json") for check in checks],
    }
    if options.report:
        options.report.parent.mkdir(parents=True, exist_ok=True)
        options.report.write_text(json.dumps(out, indent=2) + "\n")
    for check in checks:
        print(f"{check.status:>8}  {check.id}: {check.summary}")
        for diagnostic in check.diagnostics[:5]:
            print(f"          {diagnostic.code} {diagnostic.entity}: {diagnostic.message}")
    print(f"overall: {status}")
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
