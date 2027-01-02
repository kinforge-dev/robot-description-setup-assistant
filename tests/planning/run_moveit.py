#!/usr/bin/env python3
"""The MoveIt 2 configuration of #257 on the synthetic #300 robot, against hand-derived poses.

    python3 tests/planning/run_moveit.py OUT [--turn RAD] [--skip-negative]

OUT must not exist. Needs a sourced ROS 2 Jazzy with MoveIt and colcon (the Python of the
environment runs rdsa; rdsa/rdsa/verify/moveit_check.py runs with python3 of ROS).

1. Write the raw inputs of tools/demo_robot.py and author the arm and the jaws in process, as
   #300 does. The jaws go on the flange turned by --turn about its z axis (default 90°).
2. export_model to moveit_config, with the proposed exclusion of the coupled fingers accepted.
3. Expected poses: the frozen, hand-derived oracle of #316 (tests/runtime_gate/oracles), with
   the turn applied to the TCP here: TCP = flange * Rz(turn) * (flange^-1 * TCP of the oracle).
   Never the forward kinematics of RDSA or of MoveIt. One control case keeps the oracle's TCP
   unturned and must NOT match: it shows that a wrongly turned tool is caught.
4. moveit_check.py builds both packages with one worker and runs move_group without a prefix
   and with left_: compute_fk against the oracle, a plan from the neutral pose to the TCP pose
   of "combined reach" in a reference scene (a floor and a post), every waypoint checked for
   collision, a goal 10 m away that must be refused, and a box around the goal that must make
   it refused.
5. Timed: the same cell exported with acceleration limits given as test values must give a
   plan with a duration; without them (step 4) plans are paths without timing.
6. Negative: the same package with a kinematics plugin that does not exist must fail with
   PLANNING_PLUGIN_MISSING (--skip-negative leaves it out).

Writes OUT/cases.json, OUT/report.json and OUT/summary.json. Exits 0 when every expectation
held, 1 otherwise, 2 when ROS or MoveIt is missing.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "rdsa"), str(ROOT / "tools"), str(ROOT / "tests" / "runtime_gate")]

import demo_robot  # noqa: E402
import run_gate  # noqa: E402

ORACLE = ROOT / "tests" / "runtime_gate" / "oracles" / "demo_cell.json"
SCRIPT = ROOT / "rdsa" / "rdsa" / "verify" / "moveit_check.py"
PREFIXES = ["", "left_"]
# The reference scene, in world: a floor under the base and a post beside the arm. Neither
# touches the neutral pose or the goal; the plan must stay clear of both.
# The fixture's box of link_2 reaches 0.1 m below the base, so the floor lies lower.
SCENE = [{"id": "floor", "size": [2.0, 2.0, 0.02], "xyz": [0.0, 0.0, -0.2]},
         {"id": "post", "size": [0.1, 0.1, 1.0], "xyz": [-0.5, -0.5, 0.5]}]
# The boxes of the synthetic fixture overlap at the shoulder in every pose of j2 near zero: the
# box of link_2 hangs from joint 2 towards the base. A user's own review would disable it too.
DECLARED = {"link1": "demo_arm_base_link", "link2": "demo_arm_link_2",
            "why": "the synthetic fixture's boxes overlap at the shoulder; not a real robot"}
FK_CASES = ("neutral", "only demo_arm_j1 +", "only demo_arm_j2 -", "only demo_arm_j4 +",
            "only demo_arm_j6 -", "combined reach", "combined fold")


# Quaternions x y z w, by hand -----------------------------------------------------------------

def qmul(a, b):
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz)


def qconj(q):
    return (-q[0], -q[1], -q[2], q[3])


def rotate(q, v):
    x, y, z, _ = qmul(qmul(q, (*v, 0.0)), qconj(q))
    return (x, y, z)


def turned_tcp(flange: dict, tcp: dict, turn: float) -> dict:
    """The TCP when the tool is turned by turn about the flange's z axis."""
    qf, pf = tuple(flange["quat_xyzw"]), tuple(flange["xyz_m"])
    qt, pt = tuple(tcp["quat_xyzw"]), tuple(tcp["xyz_m"])
    local_q = qmul(qconj(qf), qt)  # the TCP in the flange frame
    local_p = rotate(qconj(qf), tuple(a - b for a, b in zip(pt, pf, strict=False)))
    rz = (0.0, 0.0, math.sin(turn / 2), math.cos(turn / 2))
    q = qmul(qf, qmul(rz, local_q))
    p = tuple(a + b for a, b in zip(pf, rotate(qmul(qf, rz), local_p), strict=False))
    return {"xyz": list(p), "quat": list(q)}


def cases(oracle: dict, turn: float, links: dict[str, str]) -> dict[str, Any]:
    by_label = {case["label"]: case for case in oracle["cases"]}
    tolerance = oracle["tolerance"]["tf"]

    def expected(case: dict, turned: bool = True) -> dict:
        frames = case["frames"]
        tcp = turned_tcp(frames["flange"], frames["tcp"], turn if turned else 0.0)
        return {links["flange"]: {"xyz": frames["flange"]["xyz_m"],
                                  "quat": frames["flange"]["quat_xyzw"]},
                links["tcp"]: tcp}

    jaw = "demo_jaws_finger_left_joint"
    fk = [{"label": label, "joints": by_label[label]["joints"],
           "expected": expected(by_label[label])} for label in FK_CASES]
    fk.append({"label": "control: the unturned TCP of combined reach (must not match)",
               "joints": by_label["combined reach"]["joints"],
               "expected": expected(by_label["combined reach"], turned=False),
               "expect_mismatch": True})
    start = {**by_label["neutral"]["joints"], jaw: 0.02}
    goal = expected(by_label["combined reach"])[links["tcp"]]
    return {
        "prefixes": PREFIXES, "tcp_link": links["tcp"], "flange_link": links["flange"],
        "tip_link": links["tip"],
        "base_link": links["base"], "gripper": True, "root": oracle["root_frame"],
        "tolerance": {"position_m": tolerance["position_m"], "angle_rad": tolerance["angle_rad"],
                      "goal_position_m": 1e-3, "goal_angle_rad": 1e-2},
        "fk": fk,
        "plan": {"start": start, "goal": {"tcp": goal}, "scene": SCENE,
                 "goal_joints": by_label["combined reach"]["joints"]},
        "unreachable": {"xyz": [10.0, 0.0, 0.75], "quat": goal["quat"]},
        "attempts": 3,
        "oracle": {"file": ORACLE.relative_to(ROOT).as_posix(), "digest": oracle["digest"],
                   "turn_rad": turn},
    }


def author(source: Path, work: Path, turn: float):
    """Returns export(target, **options): an export of the authored cell, moveit_config by
    default."""
    from rdsa.api import Client

    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], source, work)

    def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return run_gate.must(client.call(name, arguments).model_dump(mode="json"))

    zero = run_gate.ZERO
    call("create_draft", {"project": "plan", "id": "demo_cell", "title": "demo_cell"})
    revision = call("draft_generate", {
        "project": "plan", "expected_revision": 1, "id": "demo_arm", "generator": "dh_table",
        "file": "arm/dh.csv", "base": zero})["result"]["revision"]
    revision = call("draft_generate", {
        "project": "plan", "expected_revision": revision, "id": "demo_jaws",
        "generator": "parallel_jaws", "file": "gripper/jaws.yaml"})["result"]["revision"]
    edits = []
    for component, link, path, unit, inertial in run_gate.pieces("demo_cell", source):
        edits.append({"op": "set", "path": f"{component}/links/{link}/geometry", "value": [{
            "id": "body", "role": "both", "shape": "mesh",
            "mesh": {"path": path, "unit": unit}, "origin": zero}]})
        edits.append({"op": "set", "path": f"{component}/links/{link}/inertial",
                      "value": inertial})
    call("edit_draft", {"project": "plan", "expected_revision": revision, "edits": edits})
    handles = {c: call("finalize_draft", {"project": "plan", "component": c, "folder": f})[
        "result"]["handle"] for c, f in (("demo_arm", "arm"), ("demo_jaws", "gripper"))}
    model = call("resolve_assembly", {"spec": {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": handles["demo_arm"]},
         "transform": zero},
        {"id": "gripper", "source": {"kind": "local", "handle": handles["demo_jaws"]},
         "parent": {"instance": "arm", "frame": "flange"},
         "transform": {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, turn]}}]}})
    names = iter(range(100))

    def export(target: str = "moveit_config", **more: Any) -> dict[str, Any]:
        options = {"accept_collision_exclusions": ["Coupled"],
                   "disable_collisions": [DECLARED]} if target == "moveit_config" else {}
        exported = call("export_model", {
            "model": model["result"]["handle"], "target": target,
            "output_name": f"demo_cell-{target}-{next(names)}",
            "options": {**options, **more}})["result"]
        def verify_at(level: str) -> dict[str, Any]:
            return call("verify_artifact", {"artifact": exported["artifact"],
                                            "level": level})["result"]

        return {"path": work / exported["path"], "digest": exported["digest"],
                "verify": verify_at("generated"), "verify_at": verify_at}

    return export


def check(export: Path, case_file: Path, out: Path) -> dict[str, Any]:
    python = shutil.which("python3") or sys.executable  # the Python of ROS
    workspace = out.parent / f"ws-{out.stem}"
    done = subprocess.run([python, str(SCRIPT), str(export), str(workspace), str(case_file),
                           str(out)], capture_output=True, text=True, check=False)
    if not out.is_file():
        raise SystemExit(f"moveit_check.py wrote nothing:\n{(done.stdout + done.stderr)[-4000:]}")
    return json.loads(out.read_text())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--turn", type=float, default=math.pi / 2)
    parser.add_argument("--skip-negative", action="store_true")
    options = parser.parse_args(argv)
    out = options.out.resolve()
    out.mkdir(parents=True)
    if not os.environ.get("ROS_DISTRO") or shutil.which("colcon") is None:
        (out / "summary.json").write_text(json.dumps({"status": "not_run",
                                                      "reason": "no sourced ROS 2"}) + "\n")
        return 2
    source, work = out / "source", out / "work"
    source.mkdir()
    work.mkdir()
    demo_robot.write(source)
    export = author(source, work, options.turn)
    exported = export()
    manifest = json.loads(next(exported["path"].glob("*_moveit_config/rdsa_moveit.json"))
                          .read_text())
    links = {"flange": manifest["tcp"]["rigid_to"],
             "tip": manifest["groups"]["arm"]["chain"]["tip_link"],
             "base": manifest["groups"]["arm"]["chain"]["base_link"],
             "tcp": manifest["tcp"]["link"]}
    planned = cases(json.loads(ORACLE.read_text()), options.turn, links)
    (out / "cases.json").write_text(json.dumps(planned, indent=1) + "\n")
    report = check(exported["path"], out / "cases.json", out / "report.json")
    statuses = {(s["id"], s.get("prefix")): s["status"] for s in report["steps"]}
    failed = [f"{k[0]} (prefix {k[1]!r})" for k, v in statuses.items()
              if v != "pass" and k[0] != "execution"]
    expected_ids = {"build", "plugins", "load", "groups", "fk", "plan", "unreachable",
                    "collision"}
    absent = sorted(expected_ids - {k[0] for k in statuses})
    summary: dict[str, Any] = {
        "export_digest": exported["digest"], "generated": exported["verify"]["status"],
        "failed": failed, "absent": absent, "execution": statuses.get(("execution", None)),
        "versions": report.get("versions"),
    }
    if not options.skip_negative:
        broken = out / "broken"
        shutil.copytree(exported["path"], broken)
        kinematics = next(broken.glob("*_moveit_config/config/kinematics.yaml"))
        kinematics.write_text(kinematics.read_text().replace(
            "kdl_kinematics_plugin/KDLKinematicsPlugin", "rdsa_missing_kinematics/Nothing"))
        one = {**planned, "prefixes": [""]}
        (out / "cases-broken.json").write_text(json.dumps(one, indent=1) + "\n")
        negative = check(broken, out / "cases-broken.json", out / "report-broken.json")
        plugins = next((s for s in negative["steps"] if s["id"] == "plugins"), {})
        codes = [d["code"] for d in plugins.get("diagnostics", [])]
        summary["negative_plugin"] = {"status": plugins.get("status"), "codes": codes}
        if plugins.get("status") != "fail" or "PLANNING_PLUGIN_MISSING" not in codes:
            failed.append("negative: a missing kinematics plugin was not diagnosed")
    # Timed: the same cell with accelerations the user gives. They are test values, not of a
    # robot; with them MoveIt's time parameterization runs and the plan has a duration.
    timed = export(acceleration_limits={name: 2.0 for name in manifest["limits"]})
    one = {**planned, "prefixes": [""]}
    (out / "cases-timed.json").write_text(json.dumps(one, indent=1) + "\n")
    timed_report = check(timed["path"], out / "cases-timed.json", out / "report-timed.json")
    plan = next((s for s in timed_report["steps"] if s["id"] == "plan"), {})
    summary["timed_plan"] = {"status": plan.get("status"), "duration_s": plan.get("duration_s")}
    if plan.get("status") != "pass" or not (plan.get("duration_s") or 0) > 0:
        failed.append("timed: no timed plan with the given accelerations")
    path_only = next((s for s in report["steps"] if s["id"] == "plan"), {})
    summary["path_plan"] = {"status": path_only.get("status"),
                            "duration_s": path_only.get("duration_s"),
                            "position_error_m": path_only.get("position_error_m"),
                            "angle_error_rad": path_only.get("angle_error_rad"),
                            "waypoints": path_only.get("waypoints")}
    ok = not failed and not absent and exported["verify"]["status"] == "pass"
    summary["status"] = "pass" if ok else "fail"
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
