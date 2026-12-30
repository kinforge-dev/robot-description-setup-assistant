#!/usr/bin/env python3
"""Open a moved URDF bundle without ROS and check its files and its poses (#247, #266).

    python3 tests/acceptance/check_bundle.py BUNDLE [--expect FILE] [--report FILE]

BUNDLE is the folder <name>/ of rdsa.export.portable, wherever it is now. Needs rdsa/ on the
Python path and the packages of rdsa/requirements.txt, nothing of ROS: the files must all be in
the folder, with the bytes that bundle.json names, and the URDF's frames where FILE says.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rdsa.contracts.diagnostics import overall
from rdsa.export.kinematics import POSITION_M, Pose, compare_poses, link_pose
from rdsa.export.portable import check_bundle


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--expect", type=Path)
    parser.add_argument("--report", type=Path)
    options = parser.parse_args()
    checks = [check_bundle(options.bundle)]
    if options.expect:
        expect = json.loads(options.expect.read_text())
        manifest = json.loads((options.bundle / "bundle.json").read_text())
        urdf = (options.bundle / manifest["urdf"]).read_text()
        for name, case in expect["cases"].items():
            frames = {f: Pose(tuple(v["xyz"]), tuple(v["quat"]))
                      for f, v in case["frames"].items()}
            found = {f: link_pose(urdf, f, case["joints"]) for f in frames}
            # The xacro of RDSA writes angles with 6 digits: 1.5708 for pi / 2, which moves
            # the tool point of a 1.3 m arm by 5 um. So 1e-5 m here, not 1e-4.
            checks.append(compare_poses(frames, found, check_id=f"bundle_pose_{name}",
                                        evidence=manifest["urdf"], position_m=POSITION_M / 10))
    status = overall(checks)
    report = {"bundle": str(options.bundle), "status": status,
              "checks": [check.model_dump(mode="json") for check in checks]}
    text = json.dumps(report, indent=2) + "\n"
    if options.report:
        options.report.write_text(text)
    for check in checks:
        print(f"{check.status:>8}  {check.id}: {check.summary}")
        for diagnostic in check.diagnostics:
            print(f"          {diagnostic.code}: {diagnostic.message}")
    return 0 if status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
