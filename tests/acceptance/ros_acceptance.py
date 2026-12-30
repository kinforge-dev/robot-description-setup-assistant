#!/usr/bin/env python3
"""The packages of export_packages.py in clean Jazzy workspaces: what must pass and fail (#246).

    python3 tests/acceptance/ros_acceptance.py EXPORTS REPORTS

A is the arm alone, which pins the repository of ur_description. B is the assembly without that
pin. In one shared workspace, B after A would find ur_description from A and pass. Each package
has a workspace of its own, so:

- B alone, A then B, and B then A: B fails with DEPENDENCY_PIN_MISSING and DEPENDENCY_MISSING,
  and A passes;
- with its pin back, the assembly passes after A and before it, its poses checked against
  ur10e_robotiq_2f85_pedestal_large.json, with and without the prefix left_;
- the assembly with its turn reversed has every frame in TF, and fails on its poses with
  FRAME_POSE_MISMATCH.

Writes the reports of each run to REPORTS/<run>/ and what was wanted and found to
REPORTS/ros_acceptance.json. Exits 1 if anything is not as wanted.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parent / "clean_workspace.py"
EXPECT = HERE / "ur10e_robotiq_2f85_pedestal_large.json"
ARM = "ur10e_bringup"
ASSEMBLY = "ur10e_robotiq_2f85_pedestal_large_bringup"
PASS: dict = {"status": "pass"}
NO_PIN = {"status": "fail", "codes": {"DEPENDENCY_PIN_MISSING", "DEPENDENCY_MISSING"}}
WRONG_POSE = {"status": "fail", "codes": {"FRAME_POSE_MISMATCH"},
              "passed": {"tf_frames", "tf_frames_left", "xacro", "meshes"}}


def run(name: str, zips: list[Path], reports: Path) -> dict[str, dict]:
    folder = reports / name
    folder.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix=f"{name}-") as workspace:
        done = subprocess.run([sys.executable, str(RUNNER), "--workspace", workspace,
                               "--reports", str(folder), "--expect", str(EXPECT),
                               *map(str, zips)], capture_output=True, text=True, check=False)
    (folder / "output.log").write_text(done.stdout + done.stderr)
    print(done.stdout, flush=True)
    return {path.stem: json.loads(path.read_text()) for path in folder.glob("*.json")}


def found(report: dict) -> dict:
    checks = [*report["checks"], *(c for step in report["checks"] for c in step.get("checks", []))]
    return {"status": report["status"],
            "codes": sorted({d["code"] for c in checks for d in c["diagnostics"]}),
            "passed": sorted(c["id"] for c in checks if c["status"] == "pass")}


def main() -> int:
    exports, reports = Path(sys.argv[1]), Path(sys.argv[2])
    a, fixed = exports / f"{ARM}.zip", exports / f"{ASSEMBLY}.zip"
    b = exports / "missing_pin" / f"{ASSEMBLY}.zip"
    turned = exports / "wrong_turn" / f"{ASSEMBLY}.zip"
    runs = {
        "b_alone": ([b], {ASSEMBLY: NO_PIN}),
        "a_then_b": ([a, b], {ARM: PASS, ASSEMBLY: NO_PIN}),
        "b_then_a": ([b, a], {ARM: PASS, ASSEMBLY: NO_PIN}),
        "a_then_fixed": ([a, fixed], {ARM: PASS, ASSEMBLY: PASS}),
        "fixed_then_a": ([fixed, a], {ARM: PASS, ASSEMBLY: PASS}),
        "wrong_turn": ([turned], {ASSEMBLY: WRONG_POSE}),
    }
    summary, wrong = {}, []
    for name, (zips, wanted) in runs.items():
        reports_of_run = {package: found(report)
                          for package, report in run(name, zips, reports).items()}
        summary[name] = reports_of_run
        for package, want in wanted.items():
            got = reports_of_run.get(package)
            if got is None:
                wrong.append(f"{name}: {package} has no report")
            elif got["status"] != want["status"] \
                    or not want.get("codes", set()) <= set(got["codes"]) \
                    or not want.get("passed", set()) <= set(got["passed"]) \
                    or (want["status"] == "pass" and got["codes"] and
                        any(code != "DEPENDENCY_NOT_REPRODUCIBLE" for code in got["codes"])):
                wrong.append(f"{name}: {package} should be {want}, is {got}")
    (reports / "ros_acceptance.json").write_text(json.dumps(
        {"runs": summary, "wrong": wrong}, indent=2) + "\n")
    for line in wrong:
        print(f"WRONG: {line}", file=sys.stderr)
    print(f"{len(runs)} runs, {len(wrong)} not as wanted")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
