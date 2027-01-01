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

Each case also writes the engineering handover of #475 (OUT/<n>-<case>/handover). Its stages
must match the gate, every planted fault must appear as a finding that names the joint or frame,
the sample, the measured deviation and the tolerance, a report about bytes changed after it was
made must be listed as not applicable, and no file of a bundle may name a path of this run.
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
    ("input", "demo_cell", ["--build"], "pass", {}, ()),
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
    ("gripper_sign_reversed", "demo_cell", ["--fault", "gripper_sign_reversed"], "fail",
     # Both exporters write the reversed finger; only the oracle sees the jaw close.
     {**{f"{r}.jaw_opening": {"JAW_OPENING_MISMATCH"} for r in BOTH},
      **{f"{r}.frames": {"FRAME_POSITION_MISMATCH"} for r in BOTH}},
     ("mujoco.export_parity", "tf.limits", "mujoco.limits")),
    ("mjcf_axis_reversed", "demo_cell", ["--fault", "mjcf_axis_reversed"], "fail",
     {"mujoco.joint_direction": {"JOINT_DIRECTION_REVERSED"}},
     ("tf.frames", "tf.joint_direction", "tf.limits", "tf.jaw_opening", "tf.root")),
    ("without_mujoco", "demo_cell", ["--without", "mujoco"], "not_run", {},
     ("tf.frames", "tf.joint_direction", "tf.limits", "tf.jaw_opening")),
    ("restored", "demo_cell", ["--build"], "pass", {}, ()),
    ("analytic_input", "analytic_arm", [], "pass", {}, ()),
    ("analytic_mjcf_axis_reversed", "analytic_arm", ["--fault", "analytic_mjcf_axis_reversed"],
     "fail", {"mujoco.joint_direction": {"JOINT_DIRECTION_REVERSED"},
              "mujoco.frames": {"FRAME_POSITION_MISMATCH"}}, ("tf.frames",)),
]


def statuses(report: dict) -> dict[str, tuple[str, set[str]]]:
    return {c["id"]: (c["status"], {d["code"] for d in c["diagnostics"]})
            for s in report["runtimes"] for c in s["checks"]}


# case -> (finding code, joint or frame) that the handover must name, with sample and tolerance
FINDINGS = {
    "wrong_yaw": ("FRAME_ORIENTATION_MISMATCH", None),
    "adapter_shift_15mm": ("FRAME_POSITION_MISMATCH", None),
    "gripper_sign_reversed": ("JAW_OPENING_MISMATCH", "pad_left and pad_right"),
    "mjcf_axis_reversed": ("JOINT_DIRECTION_REVERSED", "demo_arm_j2"),
    "analytic_mjcf_axis_reversed": ("JOINT_DIRECTION_REVERSED", "analytic_arm_j2"),
}
# reports that must not apply: the MJCF was changed after verify_artifact read it
NOT_APPLICABLE = {"mjcf_axis_reversed": {"verify-mjcf-compile.json"},
                  "analytic_mjcf_axis_reversed": {"verify-mjcf-compile.json"}}


def handover_problems(case: str, folder: Path, gate_status: str, built: bool) -> list[str]:
    problems = []
    data = json.loads((folder / "handover" / "handover.json").read_text())
    e = data["engineering"]
    stages = {s["id"]: s["status"] for s in e["stages"]}
    if stages["runtime"] != gate_status:
        problems.append(f"handover: runtime stage {stages['runtime']}, gate {gate_status}")
    if stages["static"] != "pass":
        problems.append(f"handover: static stage {stages['static']}")
    if e["status"] == "pass" and "not_run" in stages.values():
        problems.append("handover: pass with a stage not run")
    if e["status"] == "pass" and gate_status != "pass":
        problems.append("handover: pass without a passing gate")
    if built and gate_status == "pass" and e["status"] != "pass":
        problems.append(f"handover: {e['status']} with every stage run and passing: {stages}")
    if not e["approvals"] or not all(a["current"] for a in e["approvals"]):
        problems.append("handover: the approvals are missing or not current")
    if case in FINDINGS:
        code, entity = FINDINGS[case]
        found = [f for f in e["findings"] if f["code"] == code and
                 (entity is None or f["entity"] == entity)]
        if not found:
            problems.append(f"handover: no finding {code} {entity or ''}")
        elif not all(f["sample"] and f["deviation"] is not None and f["tolerance"] is not None
                     and f["deviation"] > f["tolerance"] for f in found):
            problems.append(f"handover: {code} lacks a sample, deviation or tolerance")
    stale = {r["report"] for r in e["evidence"] if not r["applies"] and r["runtime"] is None}
    if stale != NOT_APPLICABLE.get(case, set()):
        problems.append(f"handover: not applicable {sorted(stale)}")
    for path in (folder / "handover").rglob("*"):
        if path.is_file() and str(folder.parent) in path.read_text():
            problems.append(f"handover: {path.name} names a path of this run")
    return problems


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
        problems += handover_problems(case, folder, report["status"], "--build" in arguments)
        handover = json.loads((folder / "handover" / "handover.json").read_text())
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
            "handover": {"digest": handover["digest"],
                         "stages": {s["id"]: s["status"]
                                    for s in handover["engineering"]["stages"]},
                         "findings": len(handover["engineering"]["findings"]),
                         "summary": handover["engineering"]["summary"]},
            "problems": problems})
        wrong += [f"{case}: {p}" for p in problems]
    first, restored = (next(r for r in results if r["case"] == c) for c in ("input", "restored"))
    if first["verdict_sha256"] != restored["verdict_sha256"]:
        wrong.append("restored: the verdict differs from the first passing one")
    if first["handover"]["stages"] != restored["handover"]["stages"]:
        wrong.append("restored: the handover's stages differ from the first one's")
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
