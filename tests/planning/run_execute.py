#!/usr/bin/env python3
"""MoveIt plans and moves the synthetic #300 robot on mock controllers (#463), in Jazzy.

    python3 tests/planning/run_execute.py OUT

OUT must not exist. Needs a sourced ROS 2 Jazzy with MoveIt, ros2_control, ros2_controllers and
colcon.

1. Author the #300 cell in process (as tests/planning/run_moveit.py), the jaws turned 90°.
2. export_model to moveit_config with execution mock and an acceleration limit of 2.0 on every
   planned joint. That is a test value, not a property of any robot. The same export without
   acceleration limits must be refused with PLANNING_EXECUTION_UNTIMED.
3. rdsa/rdsa/verify/execute_check.py builds the three packages with one worker, starts
   execute.launch.py without a prefix and with left_, and through move_group's MoveGroup action
   (plan and execute) moves the arm to a goal and back home, and the gripper to a quarter of its
   range. After each motion it compares /joint_states with the goal within 2e-3. It also
   requires a single publisher of /robot_description and of /joint_states, no description
   without its ros2_control tag in the log, and a failed execution once arm_controller is
   deactivated.
4. verify_artifact at the level execution must pass, with RDSA's own cases.

The goals are fixed here from the URDF, not derived by RDSA: home is each joint's limit nearest
zero, the arm goal is a quarter of the way from home to each upper limit, and the mimic finger
follows multiplier * leader + offset. Writes OUT/cases.json, OUT/report.json and
OUT/summary.json. Exits 0 when every expectation held.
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

SCRIPT = ROOT / "rdsa" / "rdsa" / "verify" / "execute_check.py"
TEST_ACCELERATION = 2.0  # rad/s² or m/s²: a test value, not a property of the robot
EXPECTED = {"build", "plugins", "load", "controllers", "execute", "gripper", "publishers",
            "description", "inactive"}


def cases(urdf: str, manifest: dict) -> dict[str, Any]:
    joints = {j.get("name"): j for j in ET.fromstring(urdf).iter("joint")}

    def bounds(name: str) -> tuple[float, float]:
        limit = joints[name].find("limit")
        return float(limit.get("lower")), float(limit.get("upper"))

    home, goal = {}, {}
    for name in manifest["groups"]["arm"]["joints"]:
        lower, upper = bounds(name)
        home[name] = min(max(0.0, lower), upper)
        goal[name] = home[name] + 0.25 * (upper - home[name])
    gripper = manifest["groups"].get("gripper")
    grip = None
    if gripper and gripper["joints"]:
        leader = gripper["joints"][0]
        lower, upper = bounds(leader)
        mimic = {}
        for name, joint in joints.items():
            found = joint.find("mimic")
            if found is not None and found.get("joint") == leader:
                mimic[name] = [leader, float(found.get("multiplier", 1)),
                               float(found.get("offset", 0))]
        grip = {"goal": {leader: lower + 0.25 * (upper - lower)}, "mimic": mimic}
    return {"prefixes": ["", "left_"], "controllers": manifest["execution"]["controllers"],
            "arm": {"home": home, "goal": goal}, "gripper": grip,
            "tolerance": {"position": 2e-3}, "velocity_scaling": 0.5,
            "acceleration_scaling": 0.5}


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
    failed: list[str] = []
    try:
        export(execution="mock")
        failed.append("negative: execution without acceleration limits was exported")
        untimed = None
    except SystemExit as refused:  # run_gate.must stops on a refusal; read its code
        untimed = "PLANNING_EXECUTION_UNTIMED" if "PLANNING_EXECUTION_UNTIMED" in str(
            refused) else str(refused)[:300]
        if untimed != "PLANNING_EXECUTION_UNTIMED":
            failed.append(f"negative: refused for another reason: {untimed}")
    plain = export()
    names = list(json.loads(next(plain["path"].glob("*_moveit_config/rdsa_moveit.json"))
                            .read_text())["limits"])
    exported = export(execution="mock",
                      acceleration_limits={n: TEST_ACCELERATION for n in names})
    manifest = json.loads(next(exported["path"].glob("*_moveit_config/rdsa_moveit.json"))
                          .read_text())
    urdf = next(exported["path"].glob("*_description/urdf/*.urdf")).read_text()
    planned = cases(urdf, manifest)
    (out / "cases.json").write_text(json.dumps(planned, indent=1) + "\n")
    python = shutil.which("python3") or sys.executable  # the Python of ROS
    subprocess.run([python, str(SCRIPT), str(exported["path"]), str(out / "ws"),
                    str(out / "cases.json"), str(out / "report.json")], check=False)
    report = json.loads((out / "report.json").read_text())
    failed += [f"{s['id']} (prefix {s.get('prefix')!r}): {s['summary']}"
               for s in report["steps"] if s["status"] != "pass" and s["id"] != "hardware"]
    absent = sorted(EXPECTED - {s["id"] for s in report["steps"]})
    verified = exported["verify_at"]("execution")
    if verified["status"] != "pass":
        failed.append(f"verify_artifact at the level execution: {verified['status']}")
    summary = {"export_digest": exported["digest"], "generated": exported["verify"]["status"],
               "execution_level": verified["status"], "failed": failed, "absent": absent,
               "negative": {"untimed": untimed}, "versions": report.get("versions"),
               "acceleration_limits": {"value": TEST_ACCELERATION, "source": "test value"},
               "runs": [{k: v for k, v in s.items() if k not in ("log",)}
                        for s in report["steps"] if s["id"] in ("execute", "gripper",
                                                                "inactive", "publishers")]}
    ok = not failed and not absent and exported["verify"]["status"] == "pass"
    summary["status"] = "pass" if ok else "fail"
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({k: summary[k] for k in ("status", "failed", "absent", "negative")},
                     indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
