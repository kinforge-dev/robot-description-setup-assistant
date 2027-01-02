"""The paired-runtime gate (#316).

Without a runtime: an observation that is the oracle itself passes, and perturbed ones fail
their named checks; a runtime that did not run makes the gate not_run, never pass; the oracle
is frozen and reproduced by its generator; the history keeps every report. With MuJoCo
(rdsa/requirements-sim.txt): the authored #300 robot and the closed-form arm pass, and the
planted faults fail as named. The Jazzy half runs in CI (tests/runtime_gate/ci_matrix.py)."""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose
from rdsa.verify import runtime_gate as gate

ROOT = Path(__file__).resolve().parents[2]
ORACLES = ROOT / "tests" / "runtime_gate" / "oracles"
DEMO = gate.load_oracle(ORACLES / "demo_cell.json")
ARM = gate.load_oracle(ORACLES / "analytic_arm.json")
HAS_MUJOCO = importlib.util.find_spec("mujoco") is not None


def perfect(oracle: gate.Oracle, runtime: str = "tf") -> gate.Observation:
    """A runtime that computes exactly what the oracle says; pads keep the palm's turn."""
    poses = {}
    for case in oracle.cases:
        found = {}
        for key, want in case.frames.items():
            quat = want.get("quat_xyzw") or case.frames.get("palm", {}).get(
                "quat_xyzw", [0.0, 0.0, 0.0, 1.0])
            found[oracle.frame_name(key, runtime)] = Pose(tuple(want["xyz_m"]), tuple(quat))
        poses[case.label] = found
    limits = {name: gate.JointLimit(type=j["type"], lower=j["lower"], upper=j["upper"],
                                    mimic=j.get("mimic")) for name, j in oracle.joints.items()}
    return gate.Observation(runtime=runtime, versions=(Runtime(name=runtime, version="test"),),
                            artifact=None, poses=poses, limits=limits)


def failing(report) -> dict[str, set[str]]:
    return gate.named_failures(report)


def shifted(seen: gate.Observation, name: str, dz: float, labels=None) -> gate.Observation:
    out = copy.deepcopy(seen)
    for label, frames in out.poses.items():
        if labels is None or label in labels:
            for frame in [f for f in frames if f.startswith(tuple(name.split()))]:
                p = frames[frame]
                frames[frame] = Pose((p.xyz[0], p.xyz[1], p.xyz[2] + dz), p.quat)
    return out


def test_the_oracles_are_frozen_and_reproduced_by_their_generator():
    done = subprocess.run([sys.executable, str(ROOT / "tests" / "runtime_gate" / "oracles.py"),
                           "--check"], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert DEMO.digest == gate.oracle_digest(DEMO.data)


def test_an_oracle_edited_after_it_was_frozen_is_refused(tmp_path):
    data = json.loads((ORACLES / "demo_cell.json").read_text())
    data["cases"][0]["frames"]["tcp"]["xyz_m"][2] += 0.001
    (tmp_path / "o.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed after it was frozen"):
        gate.load_oracle(tmp_path / "o.json")
    (tmp_path / "x.json").write_text(json.dumps({"schema": "other"}))
    with pytest.raises(ValueError, match="not an"):
        gate.load_oracle(tmp_path / "x.json")


def test_the_oracle_has_neutral_single_joint_and_combined_states():
    labels = [c.label for c in DEMO.cases]
    assert labels[0] == "neutral"
    assert {f"only demo_arm_j{i} {s}" for i in range(1, 7) for s in "+-"} <= set(labels)
    assert {"combined reach", "combined fold"} <= set(labels)
    for case in DEMO.cases:  # every vector inside the limits
        for joint, value in case.joints.items():
            limits = DEMO.joints[joint]
            assert limits["lower"] <= value <= limits["upper"]
    # The closed form and the DH product are different computations; they meet at zero.
    flange = ARM.cases[0].frames["flange"]["xyz_m"]
    assert flange == pytest.approx([0.5, 0.0, 0.25])


def test_two_runtimes_that_match_the_oracle_pass_paired():
    report = gate.evaluate(DEMO, [perfect(DEMO, "tf"), perfect(DEMO, "mujoco")])
    assert report["status"] == "pass", failing(report)
    assert report["paired"]["status"] == "pass"
    assert report["worst_failing"] is None
    assert gate.as_json(report) == gate.as_json(
        gate.evaluate(DEMO, [perfect(DEMO, "mujoco"), perfect(DEMO, "tf")]))


def test_a_missing_runtime_cannot_give_paired_verification():
    for observations in ([perfect(DEMO, "tf")],
                         [perfect(DEMO, "tf"), gate.not_run("mujoco", "not installed")]):
        report = gate.evaluate(DEMO, observations)
        assert report["status"] == "not_run"
        assert {d["code"] for d in report["paired"]["diagnostics"]} == {
            "PAIRED_RUNTIME_INCOMPLETE"}
        mujoco = next(s for s in report["runtimes"] if s["runtime"] == "mujoco")
        assert {c["status"] for c in mujoco["checks"]} == {"not_run"}


def test_a_failure_wins_over_a_missing_runtime():
    broken = gate.Observation(runtime="mujoco", versions=(), artifact=None, poses=None,
                              failed=True)
    report = gate.evaluate(DEMO, [gate.not_run("tf", "no ROS"), broken])
    assert report["status"] == "fail"
    assert failing(report) == {"mujoco.ran": set()}


def test_a_15mm_shift_fails_frames_at_the_first_wrong_frame():
    seen = shifted(perfect(DEMO, "mujoco"), "demo_jaws_", 0.015)
    report = gate.evaluate(DEMO, [perfect(DEMO), seen])
    assert report["status"] == "fail"
    assert failing(report) == {"mujoco.frames": {"FRAME_POSITION_MISMATCH"}}
    frames = next(c for s in report["runtimes"] for c in s["checks"]
                  if c["id"] == "mujoco.frames")
    assert {d["entity"] for d in frames["diagnostics"]} == {"palm"}
    assert report["worst_failing"]["position_m"] == pytest.approx(0.015)
    assert report["worst_failing"]["runtime"] == "mujoco"
    # pads move together: the opening is still right
    assert "mujoco.jaw_opening" not in failing(report)


def test_a_wrong_yaw_fails_orientation_even_where_positions_are_right():
    seen = perfect(DEMO, "tf")
    turn = (0.0, 0.0, math.sin(math.pi / 4), math.cos(math.pi / 4))
    for frames in seen.poses.values():
        for name in ("demo_jaws_palm", "demo_jaws_tcp"):
            p = frames[name]
            x, y, z, w = p.quat
            a, b, c, d = turn  # p.quat * turn
            frames[name] = Pose(p.xyz, (w * a + x * d + y * c - z * b,
                                        w * b - x * c + y * d + z * a,
                                        w * c + x * b - y * a + z * d,
                                        w * d - x * a - y * b - z * c))
    report = gate.evaluate(DEMO, [seen, perfect(DEMO, "mujoco")])
    assert failing(report) == {"tf.frames": {"FRAME_ORIENTATION_MISMATCH"}}


def test_a_lost_coupling_fails_limits_and_jaw_opening():
    seen = perfect(DEMO, "mujoco")
    seen.limits["demo_jaws_finger_right_joint"] = gate.JointLimit("prismatic", 0.0, 0.04)
    for label, frames in seen.poses.items():  # the right finger stays closed
        neutral = DEMO.cases[0].frames["pad_right"]["xyz_m"]
        case = next(c for c in DEMO.cases if c.label == label)
        if case.joints["demo_jaws_finger_left_joint"] == 0.0:
            continue
        palm = frames["demo_jaws_palm"]
        frames["demo_jaws_pad_right"] = Pose(
            tuple(case.frames["tcp"]["xyz_m"][i] + (case.frames["pad_right"]["xyz_m"][i] +
                  case.frames["pad_left"]["xyz_m"][i]) / 2 - case.frames["tcp"]["xyz_m"][i]
                  for i in range(3)), palm.quat)
        assert neutral
    report = gate.evaluate(DEMO, [perfect(DEMO), seen])
    found = failing(report)
    assert found["mujoco.limits"] == {"MIMIC_MISSING"}
    assert found["mujoco.jaw_opening"] == {"JAW_OPENING_MISMATCH"}


def test_a_reversed_axis_is_named_and_a_still_joint_too():
    seen = perfect(ARM, "mujoco")
    plus, minus = "only analytic_arm_j2 +", "only analytic_arm_j2 -"
    seen.poses[plus], seen.poses[minus] = seen.poses[minus], seen.poses[plus]
    report = gate.evaluate(ARM, [perfect(ARM), seen])
    found = failing(report)
    assert found["mujoco.joint_direction"] == {"JOINT_DIRECTION_REVERSED"}
    assert "FRAME_POSITION_MISMATCH" in found["mujoco.frames"]
    still = perfect(ARM, "tf")
    still.poses["only analytic_arm_j1 -"] = dict(still.poses["only analytic_arm_j1 +"])
    found = failing(gate.evaluate(ARM, [still, perfect(ARM, "mujoco")]))
    assert found["tf.joint_direction"] == {"JOINT_NOT_MOVING"}


def test_a_wrist_joint_is_judged_by_its_turn():
    seen = perfect(DEMO, "mujoco")
    plus, minus = "only demo_arm_j6 +", "only demo_arm_j6 -"
    seen.poses[plus], seen.poses[minus] = seen.poses[minus], seen.poses[plus]
    found = failing(gate.evaluate(DEMO, [perfect(DEMO), seen]))
    assert found["mujoco.joint_direction"] == {"JOINT_DIRECTION_REVERSED"}


def test_limits_types_and_missing_things_are_named():
    seen = perfect(ARM, "tf")
    seen.limits["analytic_arm_j1"] = gate.JointLimit("continuous", None, None)
    del seen.limits["analytic_arm_j3"]
    del seen.poses["combined"]
    seen.poses["neutral"].pop("analytic_arm_flange")
    found = failing(gate.evaluate(ARM, [seen, perfect(ARM, "mujoco")]))
    assert found["tf.limits"] == {"JOINT_TYPE_MISMATCH", "JOINT_LIMIT_MISMATCH",
                                  "JOINT_MISSING"}
    assert found["tf.frames"] == {"CASE_NOT_OBSERVED", "FRAME_MISSING"}
    seen = perfect(ARM, "tf")
    seen.poses["neutral"].pop("analytic_arm_base_link")
    assert "tf.root" in failing(gate.evaluate(ARM, [seen, perfect(ARM, "mujoco")]))
    seen = shifted(perfect(ARM, "tf"), "analytic_arm_base_link analytic_arm_dh_2 "
                   "analytic_arm_flange", 0.01, {"neutral"})
    assert {d["code"] for s in gate.evaluate(ARM, [seen, perfect(ARM, "mujoco")])["runtimes"]
            for c in s["checks"] if c["id"] == "tf.root"
            for d in c["diagnostics"]} == {"ROOT_POSE_MISMATCH"}


def test_captured_tf_is_read_and_a_failed_build_fails():
    seen = perfect(ARM, "tf")
    capture = {"status": "ran", "runtimes": [{"name": "ros2", "version": "jazzy"}],
               "cases": {label: {n: {"xyz": list(p.xyz), "quat": list(p.quat)}
                                 for n, p in frames.items()}
                         for label, frames in seen.poses.items()},
               "joints": {n: {"type": j.type, "lower": j.lower, "upper": j.upper}
                          for n, j in seen.limits.items()}}
    observed = gate.tf_observation(capture, None)
    report = gate.evaluate(ARM, [observed, perfect(ARM, "mujoco")])
    assert report["status"] == "pass"
    assert report["runtimes"][0]["versions"] == [{"name": "ros2", "version": "jazzy",
                                                  "detail": None}]
    failed = gate.tf_observation({"status": "failed", "reason": "colcon build failed",
                                  "log": "x"}, None)
    report = gate.evaluate(ARM, [failed, perfect(ARM, "mujoco")])
    assert report["status"] == "fail"
    assert failing(report) == {"tf.ran": {"TF_BUILD_FAILED"}}
    assert gate.evaluate(ARM, [gate.tf_observation({"status": "not_run"}, None),
                               perfect(ARM, "mujoco")])["status"] == "not_run"


def test_the_history_keeps_failures_after_a_restore(tmp_path):
    history = gate.History(tmp_path / "h")
    good = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco")])
    bad = gate.evaluate(DEMO, [perfect(DEMO), shifted(perfect(DEMO, "mujoco"), "demo_jaws_",
                                                      0.015)])
    for report, label in ((good, "input"), (bad, "shift"), (good, "restored")):
        history.record(report, label)
    entries = history.entries()
    assert [(e["label"], e["status"]) for e in entries] == [
        ("input", "pass"), ("shift", "fail"), ("restored", "pass")]
    assert entries[0]["verdict_sha256"] == entries[2]["verdict_sha256"]
    assert entries[1]["failing"] == ["mujoco.frames"]
    assert (tmp_path / "h" / "0002-fail.json").is_file()
    (tmp_path / "h" / "index.jsonl").write_text("")  # a lost index cannot overwrite a report
    with pytest.raises(FileExistsError):
        history.record(good, "again")


def test_the_verdict_ignores_only_the_identity_of_export_bytes():
    a = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco")],
                      subject={"model_revision": "r", "artifacts": {"mjcf": "sha256:1"}})
    b = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco")],
                      subject={"model_revision": "r", "artifacts": {"mjcf": "sha256:2"}})
    c = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco")],
                      subject={"model_revision": "s", "artifacts": {"mjcf": "sha256:1"}})
    assert a["verdict_sha256"] == b["verdict_sha256"] != c["verdict_sha256"]


# With MuJoCo -----------------------------------------------------------------------------


@pytest.fixture(scope="module")
def run_gate():
    sys.path.insert(0, str(ROOT / "tests" / "runtime_gate"))
    import run_gate as module

    return module


def gated(run_gate, tmp_path, *arguments):
    out = tmp_path / "out"
    code = run_gate.main([str(out), "--without", "tf", *arguments])
    return code, json.loads((out / "gate.json").read_text())


@pytest.mark.skipif(not HAS_MUJOCO, reason="needs rdsa/requirements-sim.txt")
@pytest.mark.parametrize("fixture", ["demo_cell", "analytic_arm"])
def test_mujoco_matches_the_oracle_and_tf_is_not_claimed(run_gate, tmp_path, fixture):
    code, report = gated(run_gate, tmp_path, "--fixture", fixture)
    assert code == 2 and report["status"] == "not_run"
    mujoco = next(s for s in report["runtimes"] if s["runtime"] == "mujoco")
    assert mujoco["status"] == "pass", failing(report)
    assert mujoco["versions"][0]["version"]
    assert {c["id"]: c["required"] for c in mujoco["checks"]}["mujoco.bounded_step"] is False


@pytest.mark.skipif(not HAS_MUJOCO, reason="needs rdsa/requirements-sim.txt")
@pytest.mark.parametrize(("fault", "check", "code"), [
    ("wrong_yaw", "mujoco.frames", "FRAME_ORIENTATION_MISMATCH"),
    ("missing_mimic", "mujoco.limits", "MIMIC_MISSING"),
    ("adapter_shift_15mm", "mujoco.frames", "FRAME_POSITION_MISMATCH"),
    ("mjcf_axis_reversed", "mujoco.joint_direction", "JOINT_DIRECTION_REVERSED"),
])
def test_planted_faults_fail_their_named_checks(run_gate, tmp_path, fault, check, code):
    exit_code, report = gated(run_gate, tmp_path, "--fault", fault)
    assert exit_code == 1 and report["status"] == "fail"
    assert code in failing(report)[check]
    extra = {c["id"]: c["status"] for s in report["runtimes"] for c in s["checks"]}
    # A mistake in the source passes #252's comparison with the export's own URDF.
    if fault != "mjcf_axis_reversed":
        assert extra["mujoco.export_parity"] == "pass"


def test_without_a_runtime_installed_mujoco_is_not_run(monkeypatch, tmp_path):
    from rdsa.verify import mujoco_model, mujoco_observe

    monkeypatch.setattr(mujoco_model, "runtime",
                        lambda: (Runtime(name="mujoco", version=None, detail="pip"),))
    seen = mujoco_observe.observe(tmp_path, DEMO)
    assert seen.poses is None and seen.diagnostics[0].code == "RUNTIME_NOT_RUN"


# Gazebo (#495): an optional runtime, required once asked for ---------------------------------


def test_without_gazebo_installed_gazebo_is_not_run(monkeypatch, tmp_path):
    from rdsa.contracts.diagnostics import Diagnostic
    from rdsa.verify import gazebo_model, gazebo_observe

    monkeypatch.setattr(gazebo_model, "missing", lambda: [Diagnostic(
        code="RUNTIME_MISSING", category="environment", entity="gazebo",
        message="no gz.sim8", next_action="Install Gazebo Harmonic.")])
    seen = gazebo_observe.observe(tmp_path, DEMO)
    assert seen.runtime == "gazebo" and seen.poses is None
    assert seen.diagnostics[0].code == "RUNTIME_NOT_RUN"
    report = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco"), seen],
                           required=(*gate.REQUIRED_RUNTIMES, "gazebo"))
    assert report["status"] == "not_run"  # never a pass without Gazebo


def test_a_model_gazebo_cannot_load_fails_the_gazebo_run(monkeypatch, tmp_path):
    from rdsa.verify import gazebo_model, gazebo_observe

    model = tmp_path / "demo_cell"
    model.mkdir()
    (model / "gazebo.json").write_text(json.dumps({"name": "demo_cell"}))
    (model / "model.sdf").write_text("<sdf/>")
    monkeypatch.setattr(gazebo_model, "missing", lambda: [])
    monkeypatch.setattr(gazebo_model, "run", lambda *a, **k: (
        None, "line one\nODE INTERNAL ERROR 1: assertion\n", "Gazebo stopped with exit code -6"))
    seen = gazebo_observe.observe(model, DEMO)
    assert seen.failed and seen.diagnostics[0].code == "SDF_LOAD_FAILED"
    assert "ODE INTERNAL ERROR" in seen.diagnostics[0].message
    report = gate.evaluate(DEMO, [perfect(DEMO), perfect(DEMO, "mujoco"), seen],
                           required=(*gate.REQUIRED_RUNTIMES, "gazebo"))
    assert report["status"] == "fail" and "gazebo.ran" in failing(report)


def test_the_sdf_fault_needs_gazebo(run_gate, tmp_path):
    with pytest.raises(SystemExit, match="needs --with gazebo"):
        run_gate.main([str(tmp_path / "out"), "--fault", "sdf_axis_reversed"])


@pytest.mark.skipif(not HAS_MUJOCO, reason="needs rdsa/requirements-sim.txt")
def test_withheld_gazebo_is_a_required_runtime_that_did_not_run(run_gate, tmp_path):
    code, report = gated(run_gate, tmp_path, "--without", "gazebo")
    gazebo = next(s for s in report["runtimes"] if s["runtime"] == "gazebo")
    assert code == 2 and gazebo["required"] and gazebo["status"] == "not_run"
