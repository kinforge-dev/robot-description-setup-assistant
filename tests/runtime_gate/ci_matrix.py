#!/usr/bin/env python3
"""The CI matrix of the paired-runtime gate (#316): every failure mode, and what it must give.

    python3 tests/runtime_gate/ci_matrix.py OUT

Runs tests/runtime_gate/run_gate.py once per case below into OUT/<n>-<case>, in this order, with
one history per fixture in OUT/history-<fixture>. Each case states the gate status it must reach
and, for a failure, the named checks that must fail in each runtime (and those that must pass).
Writes OUT/matrix.json: per case the expected and observed outcome, the worst failing frame and
the report's sha256. Exits 1 if any case is not as stated.

The restored case runs the original input again after the faults: its verdict (the report
without the identities of the session's export bytes) must be the first one's, and the history
must still list every failure before it.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_gate  # noqa: E402

BOTH = ("tf", "mujoco")
# (case, fixture, arguments, status, {check: codes it must include}, checks that must pass)
CASES = [
    ("input", "demo_cell", [], "pass", {}, ()),
    ("wrong_yaw", "demo_cell", ["--fault", "wrong_yaw"], "fail",
     {f"{r}.frames": {"FRAME_ORIENTATION_MISMATCH"} for r in BOTH},
     ("mujoco.export_parity",)),
    ("missing_mimic", "demo_cell", ["--fault", "missing_mimic"], "fail",
     # MuJoCo holds the uncoupled finger at 0; robot_state_publisher has no state for it, so
     # TF has no right pad at all.
     {"mujoco.jaw_opening": {"JAW_OPENING_MISMATCH"}, "tf.jaw_opening": {"JAW_NOT_MEASURED"},
      "tf.frames": {"FRAME_MISSING"}, **{f"{r}.limits": {"MIMIC_MISSING"} for r in BOTH}},
     ("mujoco.export_parity",)),
    ("adapter_shift_15mm", "demo_cell", ["--fault", "adapter_shift_15mm"], "fail",
     {f"{r}.frames": {"FRAME_POSITION_MISMATCH"} for r in BOTH}, ("mujoco.export_parity",)),
    ("mjcf_axis_reversed", "demo_cell", ["--fault", "mjcf_axis_reversed"], "fail",
     {"mujoco.joint_direction": {"JOINT_DIRECTION_REVERSED"}},
     ("tf.frames", "tf.joint_direction", "tf.limits", "tf.jaw_opening", "tf.root")),
    ("without_mujoco", "demo_cell", ["--without", "mujoco"], "not_run", {},
     ("tf.frames", "tf.joint_direction", "tf.limits", "tf.jaw_opening")),
    ("restored", "demo_cell", [], "pass", {}, ()),
    ("analytic_input", "analytic_arm", [], "pass", {}, ()),
    ("analytic_mjcf_axis_reversed", "analytic_arm", ["--fault", "analytic_mjcf_axis_reversed"],
     "fail", {"mujoco.joint_direction": {"JOINT_DIRECTION_REVERSED"},
              "mujoco.frames": {"FRAME_POSITION_MISMATCH"}}, ("tf.frames",)),
]


def statuses(report: dict) -> dict[str, tuple[str, set[str]]]:
    return {c["id"]: (c["status"], {d["code"] for d in c["diagnostics"]})
            for s in report["runtimes"] for c in s["checks"]}


def main(out: Path) -> int:
    out.mkdir(parents=True)
    results, wrong = [], []
    for number, (case, fixture, arguments, status, fails, passes) in enumerate(CASES, 1):
        folder = out / f"{number:02d}-{case}"
        run_gate.main([str(folder), "--fixture", fixture, *arguments,
                       "--history", str(out / f"history-{fixture}"), "--label", case])
        text = (folder / "gate.json").read_text()
        report = json.loads(text)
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
        worst = report["worst_failing"]
        results.append({
            "case": case, "fixture": fixture, "arguments": arguments,
            "expected": {"status": status, "fail": {k: sorted(v) for k, v in fails.items()},
                         "pass": list(passes)},
            "observed": {"status": report["status"],
                         "failing": {k: sorted(v[1]) for k, v in found.items()
                                     if v[0] == "fail"}},
            "worst_failing": worst and {k: worst.get(k) for k in (
                "runtime", "case", "frame", "position_m", "angle_rad", "expected",
                "observed")},
            "versions": {s["runtime"]: s["versions"] for s in report["runtimes"]},
            "report_sha256": hashlib.sha256(text.encode()).hexdigest(),
            "verdict_sha256": report["verdict_sha256"],
            "model_revision": report["subject"].get("model_revision"),
            "problems": problems})
        wrong += [f"{case}: {p}" for p in problems]
    first, restored = (next(r for r in results if r["case"] == c) for c in ("input", "restored"))
    if first["verdict_sha256"] != restored["verdict_sha256"]:
        wrong.append("restored: the verdict differs from the first passing one")
    history = [json.loads(line) for line in
               (out / "history-demo_cell" / "index.jsonl").read_text().splitlines()]
    if [h["status"] for h in history] != [c[3] for c in CASES if c[1] == "demo_cell"]:
        wrong.append(f"history: {[h['status'] for h in history]}")
    summary = {"cases": results, "history": history, "problems": wrong}
    (out / "matrix.json").write_text(json.dumps(summary, indent=1, sort_keys=True) + "\n")
    for result in results:
        mark = "ok  " if not result["problems"] else "FAIL"
        print(f"{mark} {result['case']}: {result['observed']['status']} "
              f"{sorted(result['observed']['failing'])}")
    for problem in wrong:
        print(f"problem: {problem}", file=sys.stderr)
    return 1 if wrong else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(Path(sys.argv[1]).resolve()))
