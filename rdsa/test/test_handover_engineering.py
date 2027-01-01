"""The engineering handover of one workflow (#475). Needs no ROS, runtime or GPU.

Reports apply only to the artifact, producer and revision they are about; stages stay apart, so a
static pass next to a runtime that did not run is never a runtime pass; a reversed axis, a frame
offset and a reversed gripper finger are findings that name the joint or frame, the sample, the
deviation and the tolerance; and the redacted bundle with its evidence opens without the session
that made it. The same, end to end with exporters and runtimes, is in
tests/runtime_gate/ci_matrix.py.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import Check
from rdsa.contracts.evidence import ArtifactIdentity, Subject, producer, report
from rdsa.export.kinematics import Pose
from rdsa.handover import Handover
from rdsa.handover.engineering import Made, Workflow, agent_text, bind, summary, write_evidence
from rdsa.handover.render import html, write
from rdsa.readiness.evidence import physical_report
from rdsa.verify import runtime_gate as gate
from test_handover import assembled
from test_runtime_gate import ARM, DEMO, perfect

REVISION = "sha256:" + "7" * 64
ROS = ArtifactIdentity(kind="directory", digest="sha256:" + "1" * 64, files=9, bytes=900)
MJCF = ArtifactIdentity(kind="directory", digest="sha256:" + "2" * 64, files=4, bytes=400)
OTHER = ArtifactIdentity(kind="directory", digest="sha256:" + "3" * 64, files=9, bytes=901)
ROS_BY = producer("ros2_description", "jazzy", "rdsa.ros2_description/1", {"prefix": ""})
MJCF_BY = producer("mjcf", "3", "rdsa.mjcf/1", {"timestep": 0.002})
APPROVALS = [{"id": "sha256:" + "a" * 64, "component": "arm", "profile": "urdf", "revision": 3,
              "current": True},
             {"id": "sha256:" + "b" * 64, "component": "tool", "profile": "urdf",
              "revision": 3, "current": True}]


def model():
    found = assembled()
    return found.model_copy(update={"identity": found.identity.model_copy(
        update={"model_revision": REVISION})})


def artifacts(ros: ArtifactIdentity = ROS) -> list[Made]:
    return [Made(target="ros2_description", artifact=ros, producer=ROS_BY,
                 model_revision=REVISION),
            Made(target="mjcf", artifact=MJCF, producer=MJCF_BY, model_revision=REVISION)]


def verified(level: str, made_by=ROS_BY, artifact: ArtifactIdentity = ROS, status="pass",
             revision: str = REVISION):
    checks = [Check(id=f"{level}_files", status="pass"), Check(id=f"{level}_main", status=status)]
    return report(level, Subject(artifact=artifact, model_revision=revision), made_by, checks,
                  [c.id for c in checks])


def observed(oracle, runtime, artifact):
    seen = perfect(oracle, runtime)
    seen.artifact = artifact
    return seen


def gated(oracle=DEMO, tf=None, mujoco=None, revision: str = REVISION, ros=ROS, mjcf=MJCF):
    tf = tf if tf is not None else observed(oracle, "tf", ros)
    mujoco = mujoco if mujoco is not None else observed(oracle, "mujoco", mjcf)
    return gate.evaluate(oracle, [tf, mujoco], subject={
        "fixture": oracle.fixture, "model_revision": revision,
        "artifacts": {"ros2_description": ros.digest, "mjcf": mjcf.digest}})


def all_passing(oracle=DEMO, gate_report=None):
    audit = physical_report(type("Audit", (), {
        "profile": "mujoco", "required": ("masses",),
        "checks": (Check(id="masses", status="pass"),)})(), REVISION)
    return [("generated.json", verified("generated")),
            ("compile.json", verified("compile", MJCF_BY, MJCF)),
            ("build.json", verified("build")),
            ("runtime.json", verified("runtime")),
            ("gate.json", gate_report or gated(oracle)),
            ("physical.json", audit)]


def stages(bundle: Handover) -> dict[str, str]:
    return {s.id: s.status for s in bundle.engineering.stages}


def test_every_stage_passing_gives_a_pass_with_its_evidence():
    bundle = bind(model(), artifacts=artifacts(), reports=all_passing(), approvals=APPROVALS,
                  oracles=[DEMO.data], approved_losses=["*"])
    assert stages(bundle) == dict.fromkeys(("static", "build", "launch", "runtime", "physical"),
                                           "pass")
    e = bundle.engineering
    assert e.status == "pass" and not e.findings and all(r.applies for r in e.evidence)
    runtime = next(s for s in e.stages if s.id == "runtime")
    assert "gate.json#tf.frames" in runtime.evidence and \
        "gate.json#mujoco.jaw_opening" in runtime.evidence
    launch = next(s for s in e.stages if s.id == "launch")
    assert {"gate.json#tf.ran", "runtime.json#runtime_main"} <= set(launch.evidence)
    assert bundle.status == "pass" and bundle.version == "1.1"


def test_a_static_pass_and_a_missing_runtime_never_give_a_runtime_pass():
    missing = gate.not_run("tf", "no sourced ROS 2 here")
    reports = [("generated.json", verified("generated")),
               ("gate.json", gated(tf=missing))]
    bundle = bind(model(), artifacts=artifacts(), reports=reports, approvals=APPROVALS,
                  oracles=[DEMO.data])
    assert stages(bundle) == {"static": "pass", "build": "not_run", "launch": "not_run",
                              "runtime": "not_run", "physical": "not_run"}
    assert bundle.engineering.status == "not_run"
    assert "Runtime observation: NOT RUN" in bundle.open_items
    # No gate at all: the same.
    alone = bind(model(), artifacts=artifacts(), reports=reports[:1], approvals=APPROVALS)
    assert stages(alone)["runtime"] == "not_run" and alone.engineering.status == "not_run"


def test_a_report_on_other_bytes_options_or_revision_is_listed_but_never_counted():
    reports = [("changed.json", verified("generated", artifact=OTHER)),
               ("options.json", verified("build", producer("ros2_description", "jazzy",
                                                           "rdsa.ros2_description/1",
                                                           {"prefix": "left_"}))),
               ("revision.json", verified("runtime", revision="sha256:" + "8" * 64)),
               ("nothing-exported.json", verified("stage", producer("usd_stage", "1",
                                                                    "rdsa.usd/1")))]
    bundle = bind(model(), artifacts=artifacts(), reports=reports, approvals=APPROVALS)
    why = {r.report: {d.code for d in r.why_not} for r in bundle.engineering.evidence}
    assert why == {"changed.json": {"REPORT_STALE_BYTES"},
                   "options.json": {"REPORT_PRODUCER_CHANGED"},
                   "revision.json": {"REPORT_STALE_REVISION"},
                   "nothing-exported.json": {"REPORT_NO_ARTIFACT"}}
    assert set(stages(bundle).values()) == {"not_run"}
    assert all(not row.applies for row in bundle.checks)
    assert bundle.status == "not_run" and bundle.counts["checks"] == 0
    assert bundle.counts["checks_not_applicable"] == 8
    assert any("do not apply" in x for x in bundle.open_items)


def test_a_gate_on_other_bytes_another_oracle_or_revision_does_not_apply():
    other_bytes = gated(mjcf=OTHER)
    bundle = bind(model(), artifacts=artifacts(), reports=[("gate.json", other_bytes)],
                  oracles=[DEMO.data])
    rows = {r.runtime: r for r in bundle.engineering.evidence}
    assert rows["tf"].applies and not rows["mujoco"].applies
    assert {d.code for d in rows["mujoco"].why_not} == {"REPORT_STALE_BYTES"}
    assert stages(bundle)["runtime"] == "not_run"  # mujoco's pass does not count
    against_arm = bind(model(), artifacts=artifacts(), reports=[("gate.json", gated())],
                       oracles=[ARM.data])
    assert all("ORACLE_CHANGED" in {d.code for d in r.why_not}
               for r in against_arm.engineering.evidence)
    old = bind(model(), artifacts=artifacts(), reports=[
        ("gate.json", gated(revision="sha256:" + "9" * 64))])
    assert all("REPORT_STALE_REVISION" in {d.code for d in r.why_not}
               for r in old.engineering.evidence)


def test_a_frame_offset_is_found_with_its_frame_sample_deviation_and_tolerance():
    mujoco = observed(DEMO, "mujoco", MJCF)
    for frames in mujoco.poses.values():  # the adapter 15 mm too long: palm and below move
        for name in [n for n in frames if n.startswith("demo_jaws")]:
            p = frames[name]
            frames[name] = Pose((p.xyz[0], p.xyz[1], p.xyz[2] + 0.015), p.quat)
    bundle = bind(model(), artifacts=artifacts(), reports=all_passing(
        gate_report=gated(mujoco=mujoco)), oracles=[DEMO.data])
    found = [f for f in bundle.engineering.findings if f.code == "FRAME_POSITION_MISMATCH"]
    assert found and {f.entity for f in found} == {"palm"}  # the first wrong frame
    neutral = next(f for f in found if f.sample == "neutral")
    assert neutral.runtime == "mujoco" and neutral.check == "mujoco.frames"
    assert neutral.unit == "m" and neutral.tolerance == 1e-06
    assert neutral.deviation == pytest.approx(0.015, abs=1e-9)
    assert stages(bundle)["runtime"] == "fail" and bundle.engineering.status == "fail"


def test_a_reversed_axis_is_found_with_its_joint_and_motion():
    mujoco = observed(ARM, "mujoco", MJCF)
    plus, minus = "only analytic_arm_j2 +", "only analytic_arm_j2 -"
    mujoco.poses[plus], mujoco.poses[minus] = mujoco.poses[minus], mujoco.poses[plus]
    bundle = bind(model(), artifacts=artifacts(), reports=[("gate.json", gated(
        ARM, mujoco=mujoco))], oracles=[ARM.data])
    found = next(f for f in bundle.engineering.findings if f.code == "JOINT_DIRECTION_REVERSED")
    assert found.entity == "analytic_arm_j2" and found.check == "mujoco.joint_direction"
    assert found.sample == "only analytic_arm_j2 + against only analytic_arm_j2 -"
    assert found.deviation == pytest.approx(2.0) and found.tolerance == 0.5
    # The agent summary leads with one finding of each check, so the joint is not hidden
    # behind the frames it moves.
    lead = summary(bundle.engineering, limit=2)["findings"]
    assert {f["code"] for f in lead} == {"JOINT_DIRECTION_REVERSED", "FRAME_POSITION_MISMATCH"} \
        or "JOINT_DIRECTION_REVERSED" in {f["code"] for f in lead}


def test_a_reversed_gripper_finger_is_found_at_the_pads():
    tf = observed(DEMO, "tf", ROS)
    for label, frames in tf.poses.items():  # the right finger moves the other way
        case = next(c for c in DEMO.cases if c.label == label)
        travel = case.joints["demo_jaws_finger_left_joint"]
        if travel:  # the right pad moves with the left one, so the jaw never opens
            p = frames["demo_jaws_pad_right"]
            left, right = (case.frames[k]["xyz_m"] for k in ("pad_left", "pad_right"))
            frames["demo_jaws_pad_right"] = Pose(tuple(left), p.quat)
            assert right != left
    bundle = bind(model(), artifacts=artifacts(), reports=[("gate.json", gated(tf=tf))],
                  oracles=[DEMO.data])
    jaw = [f for f in bundle.engineering.findings if f.code == "JAW_OPENING_MISMATCH"]
    assert jaw and all(f.runtime == "tf" and f.entity == "pad_left and pad_right" and
                       f.sample and f.deviation > f.tolerance == 1e-06 for f in jaw)
    full = next(f for f in jaw if f.sample == "only demo_jaws_finger_left_joint +")
    assert full.expected == pytest.approx(0.032) and full.observed == pytest.approx(0.0)
    assert full.deviation == pytest.approx(0.032)


def test_the_conventions_come_from_the_frozen_oracle():
    conv = gated()["conventions"]
    assert conv["oracle"] == DEMO.digest and conv["units"]["length"] == "m"
    assert conv["coupled"] == ["demo_jaws_finger_right_joint"]
    assert conv["joints"]["demo_jaws_finger_right_joint"]["follows"] == \
        "demo_jaws_finger_left_joint"
    assert {"combined reach", "combined fold"} <= set(conv["asymmetric"])
    assert conv["tolerance"]["tf"] == {"position_m": 1e-06, "angle_rad": 1e-06}
    assert conv["frames"]["tcp"] == {"mujoco": "demo_jaws_tcp", "tf": "demo_jaws_tcp"}
    assert len(conv["samples"]) == len(DEMO.cases)
    # Outside the verdict: a gate report of before #475 has the same verdict.
    report = gated()
    older = {k: v for k, v in report.items() if k != "conventions"}
    assert gate.verdict_digest(older) == report["verdict_sha256"]


def test_approvals_losses_and_outstanding_facts_are_stated():
    stale = [dict(APPROVALS[0], current=False, reason="component_changed")]
    bundle = bind(model(), artifacts=artifacts(), reports=all_passing(), approvals=stale,
                  oracles=[DEMO.data], approved_losses=["geometry.mesh.collision"])
    e = bundle.engineering
    assert "The approval of arm is not current: component_changed" in bundle.open_items
    assert all("geometry.mesh.collision" in x for x in e.approved_losses)
    assert not any("geometry.mesh.collision" in x for x in e.unapproved_losses)
    nothing = bind(model(), artifacts=artifacts(), reports=all_passing(), oracles=[DEMO.data])
    assert "No approval is recorded for this model" in nothing.open_items
    assert nothing.engineering.approvals == ()


def test_the_portable_bundle_opens_without_the_session_and_names_no_private_path(tmp_path):
    secret = str(tmp_path / "customer-acme")
    gate_report = gated()
    gate_report["subject"]["inputs"] = {f"{secret}/arm/dh.csv": "sha256:" + "c" * 64}
    reports = all_passing(gate_report=gate_report)
    bundle = bind(model(), artifacts=artifacts(), reports=reports, approvals=APPROVALS,
                  oracles=[DEMO.data], mode="redacted", private=(secret, "acme"),
                  workflow=Workflow(id="export/demo", plan_sha256="sha256:" + "d" * 64),
                  reproduce=[f"python3 tests/runtime_gate/run_gate.py {secret}/out"])
    out = tmp_path / "handover"
    written = write(bundle, out, private=(secret, "acme"))
    written += write_evidence(bundle, out, reports, private=(secret, "acme"))
    names = {p.relative_to(out).as_posix() for p in written}
    assert {"handover.json", "index.html", "bom.csv", "agent.txt", "evidence/gate.json",
            "evidence/build.json"} <= names
    for path in written:
        text = path.read_text()
        assert secret not in text and "acme" not in text, path.name
    page = (out / "index.html").read_text()
    assert 'id="engineering"' in page and 'href="evidence/gate.json"' in page
    again = Handover.model_validate_json((out / "handover.json").read_text())
    assert again.engineering.workflow.id == "export/demo"
    assert again.digest == bundle.digest and again.reproduce[0].endswith("[private]/out")
    assert agent_text(bundle).startswith(f"Handover {bundle.digest[:19]}")
    # A private value that redaction cannot see stops the writing of evidence.
    import rdsa.handover as module

    original = module.scrub
    module.scrub = lambda text, mode, private=(): text
    try:
        with pytest.raises(ValueError, match="private value"):
            write_evidence(bundle, tmp_path / "x", [("leak.json", {"note": secret})],
                           private=(secret,))
    finally:
        module.scrub = original
    assert not (tmp_path / "x" / "evidence" / "leak.json").exists()


def test_the_same_inputs_give_the_same_handover():
    one = bind(model(), artifacts=artifacts(), reports=all_passing(), approvals=APPROVALS,
               oracles=[DEMO.data], generated_at="2026-12-31T00:00:00Z")
    two = bind(model(), artifacts=artifacts(), reports=copy.deepcopy(all_passing()),
               approvals=APPROVALS, oracles=[DEMO.data], generated_at="2027-01-01T00:00:00Z")
    assert one.digest == two.digest and html(one).replace(
        "2026-12-31T00:00:00Z", "T") == html(two).replace("2027-01-01T00:00:00Z", "T")


def test_an_unknown_report_is_refused():
    from rdsa.contracts.diagnostics import DiagnosticError

    with pytest.raises(DiagnosticError, match="not a VerificationReport"):
        bind(model(), artifacts=artifacts(), reports=[("x.json", {"schema": "other"})])



def test_the_command_binds_a_bundle_to_the_artifacts_it_is_given(tmp_path):
    from rdsa.contracts.evidence import identify
    from rdsa.handover.__main__ import main
    from test_changes import urdf

    (tmp_path / "arm.urdf").write_text(urdf(mesh=False))
    package = tmp_path / "exported" / "demo-ros2"
    package.mkdir(parents=True)
    (package / "package.xml").write_text("<package/>\n")
    mine = identify(package)
    (tmp_path / "generated.json").write_text(verified("generated", artifact=mine,
                                                      revision=None).model_dump_json(
        by_alias=True))
    (tmp_path / "old.json").write_text(verified("generated", artifact=OTHER, revision=None)
                                       .model_dump_json(by_alias=True))
    (tmp_path / "approvals.json").write_text(json.dumps({"result": {"approvals": APPROVALS}}))
    out = tmp_path / "out"
    assert main([str(tmp_path / "arm.urdf"), "--out", str(out),
                 "--artifact", f"ros2_description={package}",
                 "--report", str(tmp_path / "generated.json"),
                 "--report", str(tmp_path / "old.json"),
                 "--oracle", str(Path(gate.__file__).resolve().parents[3] / "tests" /
                                 "runtime_gate" / "oracles" / "demo_cell.json"),
                 "--approvals", str(tmp_path / "approvals.json"), "--workflow", "export/demo",
                 "--redacted", "--step", f"python3 -m rdsa.handover {tmp_path}/arm.urdf"]) == 0
    data = json.loads((out / "handover.json").read_text())
    e = data["engineering"]
    assert {r["report"]: r["applies"] for r in e["evidence"]} == {"generated.json": True,
                                                                   "old.json": False}
    assert e["stages"][0]["status"] == "pass" and e["status"] == "not_run"
    assert (out / "agent.txt").is_file() and (out / "evidence" / "old.json").is_file()
    assert str(tmp_path) not in (out / "handover.json").read_text()
    assert main([str(tmp_path / "arm.urdf"), "--out", str(out), "--artifact", "nothing"]) == 3
