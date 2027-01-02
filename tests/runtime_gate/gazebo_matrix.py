#!/usr/bin/env python3
"""Gazebo in the paired-runtime gate (#495): every failure mode, and what Gazebo must give.

    python3 tests/runtime_gate/gazebo_matrix.py OUT

Runs tests/runtime_gate/run_gate.py once per case below into OUT/<n>-<case>, with TF withheld
(it needs a ROS workspace, and ci_matrix.py already covers it) and Gazebo asked for beside
MuJoCo, as a required runtime. Each case states the gate status it must reach (not_run when
nothing fails, since TF is withheld; fail when a runtime fails), the checks that must fail, with
the codes they must include, and the checks that must pass. The SDF fault (sdf_axis_reversed)
must be seen by Gazebo alone, and the MJCF fault by MuJoCo alone. Writes OUT/matrix.json and
exits 1 if any case is not as stated.

Needs Gazebo Harmonic (rdsa.verify.gazebo_model: RDSA_GAZEBO_PYTHON, or /usr/bin/python3 with
gz.sim8) and MuJoCo with the mesh readers (rdsa/requirements-sim.txt).
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_gate  # noqa: E402

WITH = ["--without", "tf", "--with", "gazebo"]
GAZEBO = ("gazebo.ran", "gazebo.root", "gazebo.frames", "gazebo.joint_direction",
          "gazebo.limits", "gazebo.jaw_opening")
# (case, arguments, status, {check: codes it must include}, checks that must pass, not run)
CASES = [
    ("input", WITH, "not_run", {}, (*GAZEBO, "gazebo.export_parity", "mujoco.frames"), ()),
    ("wrong_yaw", [*WITH, "--fault", "wrong_yaw"], "fail",
     {"gazebo.frames": {"FRAME_ORIENTATION_MISMATCH"}},
     ("gazebo.export_parity",), ()),
    ("missing_mimic", [*WITH, "--fault", "missing_mimic"], "fail",
     {"gazebo.limits": {"MIMIC_MISSING"}, "gazebo.jaw_opening": {"JAW_OPENING_MISMATCH"}},
     ("gazebo.export_parity",), ()),
    ("adapter_shift_15mm", [*WITH, "--fault", "adapter_shift_15mm"], "fail",
     {"gazebo.frames": {"FRAME_POSITION_MISMATCH"}}, ("gazebo.export_parity",), ()),
    ("gripper_sign_reversed", [*WITH, "--fault", "gripper_sign_reversed"], "fail",
     {"gazebo.jaw_opening": {"JAW_OPENING_MISMATCH"},
      "gazebo.frames": {"FRAME_POSITION_MISMATCH"}},
     ("gazebo.export_parity", "gazebo.limits"), ()),
    ("mjcf_axis_reversed", [*WITH, "--fault", "mjcf_axis_reversed"], "fail",
     {"mujoco.joint_direction": {"JOINT_DIRECTION_REVERSED"}}, GAZEBO, ()),
    ("sdf_axis_reversed", [*WITH, "--fault", "sdf_axis_reversed"], "fail",
     # The SDF alone is changed after export: its comparison with the URDF it was written
     # from sees the joint too, and MuJoCo, which reads the MJCF, does not.
     {"gazebo.joint_direction": {"JOINT_DIRECTION_REVERSED"},
      "gazebo.export_parity": {"KINEMATIC_DIVERGENCE"}},
     ("mujoco.frames", "mujoco.joint_direction", "gazebo.limits", "gazebo.root"), ()),
    ("without_gazebo", ["--without", "tf", "--without", "gazebo"], "not_run", {},
     ("mujoco.frames",), ("gazebo.ran",)),
]


def statuses(report: dict) -> dict[str, tuple[str, set[str]]]:
    return {c["id"]: (c["status"], {d["code"] for d in c["diagnostics"]})
            for s in report["runtimes"] for c in s["checks"]}


def problems_of(report: dict, status: str, fails: dict, passes: tuple, skipped: tuple
                ) -> list[str]:
    found = statuses(report)
    problems = []
    if report["status"] != status:
        problems.append(f"status {report['status']}, not {status}")
    for check, codes in fails.items():
        got = found.get(check, ("absent", set()))
        if got[0] != "fail" or not codes <= got[1]:
            problems.append(f"{check} is {got[0]} with {sorted(got[1])}, must fail with "
                            f"{sorted(codes)}")
    for check in passes:
        if found.get(check, ("absent",))[0] != "pass":
            problems.append(f"{check} is {found.get(check, ('absent',))[0]}, must pass")
    for check in skipped:
        if found.get(check, ("absent",))[0] != "not_run":
            problems.append(f"{check} is {found.get(check, ('absent',))[0]}, must be not_run")
    gazebo = next((s for s in report["runtimes"] if s["runtime"] == "gazebo"), None)
    if gazebo is None or not gazebo["required"]:
        problems.append("gazebo is not a required runtime of the report")
    return problems


def main(out: Path) -> int:
    out.mkdir(parents=True)
    results, wrong = [], []
    for number, (case, arguments, status, fails, passes, skipped) in enumerate(CASES, 1):
        folder = out / f"{number:02d}-{case}"
        run_gate.main([str(folder), *arguments, "--label", case])
        text = (folder / "gate.json").read_text()
        report = json.loads(text)
        problems = problems_of(report, status, fails, passes, skipped)
        results.append({
            "case": case, "arguments": arguments,
            "expected": {"status": status, "fail": {k: sorted(v) for k, v in fails.items()},
                         "pass": list(passes), "not_run": list(skipped)},
            "observed": {"status": report["status"],
                         "failing": {k: sorted(v[1]) for k, v in statuses(report).items()
                                     if v[0] == "fail"}},
            "versions": {s["runtime"]: s["versions"] for s in report["runtimes"]},
            "report_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "problems": problems})
        wrong += [f"{case}: {p}" for p in problems]
    (out / "matrix.json").write_text(json.dumps({"cases": results, "problems": wrong},
                                                indent=1, sort_keys=True) + "\n")
    for result in results:
        mark = "ok  " if not result["problems"] else "FAIL"
        print(f"{mark} {result['case']}: {sorted(result['observed']['failing'])}")
    for problem in wrong:
        print(f"problem: {problem}", file=sys.stderr)
    return 1 if wrong else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]).resolve()))
