#!/usr/bin/env python3
"""A catalog arm with a linkage gripper plans from home (#461), in Jazzy.

    python3 tests/planning/run_catalog.py OUT

OUT must not exist. Needs a sourced ROS 2 Jazzy with MoveIt, colcon, and the packages
ur_description and robotiq_description (apt: ros-jazzy-ur-description,
ros-jazzy-robotiq-description).

The catalog's UR10e with a Robotiq 2F-85 on its flange is resolved and exported to
moveit_config twice, then verified at the level planning (move_group with and without a prefix:
FK, a plan from home, an unreachable goal, a goal in a box):

1. With accept_collision_exclusions ["Coupled"]: every check must pass. Before #461 the policy
   did not propose the pairs of the 2F-85's four-bar linkage (inner knuckle and finger tip),
   which touch in every pose, so move_group refused to plan from home.
2. Without accepting them (the deliberately incomplete configuration): the plan must fail
   with the start state in collision.
3. With them accepted, execution mock (#463) and an acceleration limit of 1.0 on every planned
   joint (a test value, not UR's or Robotiq's): the level execution must pass, so MoveIt moves
   the arm and the gripper on the mock controllers.

Writes OUT/summary.json. Exits 0 when both held.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "rdsa"), str(ROOT / "tests" / "runtime_gate")]

import run_gate  # noqa: E402

ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
LINKAGE = {"robotiq_85_left_finger_tip_link|robotiq_85_left_inner_knuckle_link",
           "robotiq_85_right_finger_tip_link|robotiq_85_right_inner_knuckle_link"}


def main(argv: list[str] | None = None) -> int:
    from rdsa.api import Client

    out = Path((argv or sys.argv[1:])[0]).resolve()
    out.mkdir(parents=True)
    if not os.environ.get("ROS_DISTRO") or shutil.which("colcon") is None:
        (out / "summary.json").write_text(json.dumps({"status": "not_run"}) + "\n")
        return 2
    source, work = out / "source", out / "work"
    source.mkdir()
    work.mkdir()
    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], source, work)

    def call(name: str, arguments: dict[str, Any], status: str = "ok") -> dict[str, Any]:
        return run_gate.must(client.call(name, arguments).model_dump(mode="json"), status)

    model = call("resolve_assembly", {"spec": {"schema": "rdsa.assembly-spec", "version": "1.0",
                                               "id": "ur10e_2f85", "instances": [
        {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"}, "transform": ZERO},
        {"id": "gripper", "source": {"kind": "catalog", "part": "robotiq_2f85"},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": ZERO}]}})
    handle = model["result"]["handle"]
    found: dict[str, Any] = {}
    joints = ["shoulder_pan_joint", "shoulder_lift_joint", "elbow_joint", "wrist_1_joint",
              "wrist_2_joint", "wrist_3_joint", "robotiq_85_left_knuckle_joint"]
    runs = (("accepted", "planning", {"accept_collision_exclusions": ["Coupled"]}),
            ("not_accepted", "planning", {}),
            ("execution", "execution", {"accept_collision_exclusions": ["Coupled"],
                                        "execution": "mock",
                                        "acceleration_limits": dict.fromkeys(joints, 1.0)}))
    for label, level, options in runs:
        exported = call("export_model", {"model": handle, "target": "moveit_config",
                                         "options": options, "output_name": label})["result"]
        manifest = json.loads(next((work / exported["path"]).glob(
            "*_moveit_config/rdsa_moveit.json")).read_text())
        pairs = {f"{p['link1']}|{p['link2']}" for p in manifest["collisions"]["applied"]}
        proposed = {p["key"] for p in manifest["collisions"]["proposed"]}
        verified = client.call("verify_artifact", {"artifact": exported["artifact"],
                                                   "level": level}).model_dump(mode="json")
        checks = {c["id"]: c for c in verified["result"]["checks"]}
        found[label] = {"status": verified["result"]["status"],
                        "checks": {k: {"status": v["status"], "summary": v["summary"][:600]}
                                   for k, v in checks.items()},
                        "linkage_applied": sorted(LINKAGE & pairs),
                        "linkage_proposed": sorted(LINKAGE & proposed)}
    failed = []
    accepted, missing = found["accepted"], found["not_accepted"]
    if accepted["status"] != "pass" or sorted(LINKAGE) != accepted["linkage_applied"]:
        failed.append("with Coupled accepted, planning did not pass or the linkage pairs "
                      "were not applied")
    plan = missing["checks"].get("plan", {})
    if sorted(LINKAGE) != missing["linkage_proposed"] or plan.get("status") != "fail" or \
            "start state is in collision" not in plan.get("summary", ""):
        failed.append("without them, the linkage was not proposed or the plan did not fail "
                      "with the start state in collision")
    if found["execution"]["status"] != "pass":
        failed.append("execution on the mock controllers did not pass")
    summary = {"status": "fail" if failed else "pass", "failed": failed, **found}
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({"status": summary["status"], "failed": failed,
                      "accepted": accepted["status"], "not_accepted_plan": plan,
                      "execution": found["execution"]["status"]}, indent=1))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
