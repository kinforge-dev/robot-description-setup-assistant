#!/usr/bin/env python3
"""ros2_control with mock hardware (#258) on the synthetic #300 robot, in Jazzy.

    python3 tests/planning/run_control.py OUT

OUT must not exist. Needs a sourced ROS 2 Jazzy with ros2_control, ros2_controllers and colcon.

1. Author the #300 cell in process (as tests/planning/run_moveit.py), the jaws turned 90°.
2. export_model to ros2_control_mock; verify_artifact at the level generated.
3. rdsa/rdsa/verify/control_check.py builds both packages with one worker, starts the controller
   manager on mock hardware without a prefix and with left_, and checks: every controller
   active; the command interfaces are exactly the position of each actuated joint, all
   claimed, none for the mimic finger; each controller moves to its target within 1e-3 and
   stays between start and target and within limits; the right finger follows the left at
   multiplier * leader + offset of the URDF; /joint_states has the broadcaster as its only
   publisher; a second controller on the arm's interfaces is refused.
4. Negative fixtures, without ROS: a hardware other than mock is refused with
   CONTROL_DRIVER_UNSUPPORTED before anything is written, and a controllers.yaml edited to
   command an arm joint twice gives CONTROL_INTERFACE_DUPLICATE.

The targets are fixed here, not derived from RDSA: a quarter of the way from home to each upper
limit, read from the URDF. Writes OUT/cases.json, OUT/report.json and OUT/summary.json. Exits 0
when every expectation held.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(ROOT / "rdsa"), str(ROOT / "tools"),
                str(ROOT / "tests" / "runtime_gate")]

import demo_robot  # noqa: E402
import run_moveit  # noqa: E402

SCRIPT = ROOT / "rdsa" / "rdsa" / "verify" / "control_check.py"


def cases(urdf: str, manifest: dict) -> dict[str, Any]:
    joints = {j.get("name"): j for j in ET.fromstring(urdf).iter("joint")}
    targets, limits, mimic = {}, {}, {}
    for controller, names in manifest["controllers"].items():
        targets[controller] = {}
        for name in names:
            limit = joints[name].find("limit")
            lower, upper = float(limit.get("lower")), float(limit.get("upper"))
            home = min(max(0.0, lower), upper)
            limits[name] = [lower, upper]
            targets[controller][name] = home + 0.25 * (upper - home)
    for name, joint in joints.items():
        found = joint.find("mimic")
        if found is not None:
            mimic[name] = [found.get("joint"), float(found.get("multiplier", 1)),
                           float(found.get("offset", 0))]
    commanded = [n for names in manifest["controllers"].values() for n in names]
    return {"prefixes": ["", "left_"], "commanded": commanded, "states_only": sorted(mimic),
            "controllers": manifest["controllers"], "targets": targets, "limits": limits,
            "mimic": mimic, "tolerance": {"position": 1e-3}, "duration_s": 2.0}


def negative(export: Path, out: Path) -> dict[str, Any]:
    """The fixtures that need no ROS."""
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.export import control

    found: dict[str, Any] = {}
    try:
        control.refuse_driver("ur_driver")
        found["driver"] = None
    except DiagnosticError as error:
        found["driver"] = error.diagnostics[0].code
    broken = out / "broken"
    shutil.copytree(export, broken)
    package = next(broken.glob("*_control"))
    path = package / "config" / "controllers.yaml"
    import yaml

    data = yaml.safe_load(path.read_text())
    arm = data["arm_controller"]["ros__parameters"]["joints"]
    if "gripper_controller" in data:
        data["gripper_controller"]["ros__parameters"]["joints"].append(arm[0])
    path.write_text(yaml.safe_dump(data))
    urdf = next(broken.glob("*_description/urdf/*.urdf")).read_text()
    found["duplicate"] = sorted({p.code for p in control.check_static(package, urdf)})
    return found


def main(argv: list[str] | None = None) -> int:
    out = Path((argv or sys.argv[1:])[0]).resolve()
    out.mkdir(parents=True)
    if not os.environ.get("ROS_DISTRO") or shutil.which("colcon") is None:
        (out / "summary.json").write_text(json.dumps({"status": "not_run"}) + "\n")
        return 2
    source, work = out / "source", out / "work"
    source.mkdir()
    work.mkdir()
    demo_robot.write(source)
    export = run_moveit.author(source, work, run_moveit.math.pi / 2)
    exported = export("ros2_control_mock")
    manifest = json.loads(next(exported["path"].glob("*_control/rdsa_control.json"))
                          .read_text())
    urdf = next(exported["path"].glob("*_description/urdf/*.urdf")).read_text()
    planned = cases(urdf, manifest)
    (out / "cases.json").write_text(json.dumps(planned, indent=1) + "\n")
    python = shutil.which("python3") or sys.executable
    subprocess.run([python, str(SCRIPT), str(exported["path"]), str(out / "ws"),
                    str(out / "cases.json"), str(out / "report.json")], check=False)
    report = json.loads((out / "report.json").read_text())
    expected = {"build", "controllers", "interfaces", "trajectory", "mimic", "publishers",
                "duplicate"}
    failed = [f"{s['id']} (prefix {s.get('prefix')!r})" for s in report["steps"]
              if s["status"] != "pass" and s["id"] != "hardware"]
    absent = sorted(expected - {s["id"] for s in report["steps"]})
    negatives = negative(exported["path"], out)
    if negatives["driver"] != "CONTROL_DRIVER_UNSUPPORTED":
        failed.append("negative: a real driver was not refused")
    if "CONTROL_INTERFACE_DUPLICATE" not in negatives["duplicate"]:
        failed.append("negative: a joint commanded twice was not found")
    inventory = next((s["inventory"] for s in report["steps"] if s["id"] == "interfaces"), None)
    summary = {"export_digest": exported["digest"], "generated": exported["verify"]["status"],
               "failed": failed, "absent": absent, "negative": negatives,
               "interfaces": inventory, "versions": report.get("versions"),
               "trajectory": [r for s in report["steps"] if s["id"] == "trajectory"
                              for r in s["results"]],
               "mimic": [m for s in report["steps"] if s["id"] == "mimic"
                         for m in s.get("followers", [])]}
    ok = not failed and not absent and exported["verify"]["status"] == "pass"
    summary["status"] = "pass" if ok else "fail"
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({k: summary[k] for k in ("status", "failed", "absent", "negative")},
                     indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
