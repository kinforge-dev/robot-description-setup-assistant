"""The Isaac Sim target (#256) without Isaac Sim: its layer, its CPU stage check, the probe, and
the judgement of runner results, with a fake runner where a process is needed."""
from __future__ import annotations

import json
import math
import stat
import sys
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.export.kinematics import link_pose
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob, Registry

pytest.importorskip("pxr")

import usd_fixture
from rdsa.targets import isaac
from rdsa.verify import isaac as runner

DRIVES = {
    "arm": {"joints": ["shoulder", "elbow"], "mode": "position", "stiffness": 1000.0,
            "damping": 50.0},
    "hand": {"joints": ["finger_a_joint"], "mode": "position", "stiffness": 200.0,
             "damping": 5.0, "max_force": 40.0},
}


@pytest.fixture
def model():
    return read_urdf(usd_fixture.ARM, name="arm")


@pytest.fixture
def registry(monkeypatch):
    usd_fixture.install(monkeypatch)
    registry = Registry()
    registry.register(isaac.isaac_sim_usd())
    return registry


def export(registry, model, tmp_path, **given):
    options = registry.options("isaac_sim_usd", {"drives": DRIVES, **given})
    target = registry.get("isaac_sim_usd")
    out = tmp_path / "out"
    out.mkdir()
    output = target.export(ExportJob(model=model, options=options, destination=out,
                                     source=usd_fixture.source()))
    return output, usd_fixture.stage_folder(out), options


# Options and drive groups -----------------------------------------------------------------------


def test_gains_are_never_made_up(registry):
    for bad in ({"joints": ["shoulder"], "mode": "position"},
                {"joints": ["shoulder"], "mode": "position", "stiffness": 1.0},
                {"joints": ["shoulder"], "mode": "passive", "stiffness": 1.0},
                {"joints": ["("], "mode": "passive"},
                {"joints": [], "mode": "passive"}):
        with pytest.raises(DiagnosticError) as error:
            registry.options("isaac_sim_usd", {"drives": {"g": bad}})
        assert error.value.diagnostics[0].code == "TARGET_OPTIONS_INVALID"
    with pytest.raises(DiagnosticError):
        registry.options("isaac_sim_usd", {"isaac_sim_version": "5.1.0"})
    with pytest.raises(DiagnosticError):
        registry.options("isaac_sim_usd", {"runner": "cloud"})


def test_every_moving_joint_is_in_exactly_one_group(model):
    groups = {
        "arm": isaac.Drive(joints=("shoulder|elbow",), mode="position", stiffness=1, damping=1),
        "again": isaac.Drive(joints=("elbow",), mode="passive"),
        "typo": isaac.Drive(joints=("wrist_.*",), mode="passive"),
        "mimic": isaac.Drive(joints=("finger_b_joint",), mode="passive"),
    }
    owner, problems = isaac.joint_groups(model, groups)
    codes = {(p.code, p.entity) for p in problems}
    assert ("TARGET_DRIVE_OVERLAP", "elbow") in codes
    assert ("TARGET_DRIVE_UNMATCHED", "typo") in codes
    assert ("TARGET_DRIVE_NOT_ACTIVE", "finger_b_joint") in codes
    assert ("TARGET_DRIVE_MISSING", "finger_a_joint") in codes
    assert owner == {"shoulder": "arm", "elbow": "again"} or owner["shoulder"] == "arm"


def test_a_driven_joint_needs_a_known_effort(model):
    no_effort = read_urdf(usd_fixture.ARM.replace('effort="50"', ""), name="arm")
    groups = {"all": isaac.Drive(joints=(".*",), mode="position", stiffness=1, damping=1)}
    _, problems = isaac.joint_groups(no_effort, groups)
    assert [p.entity for p in problems if p.code == "TARGET_DRIVE_EFFORT_UNKNOWN"] == ["elbow"]


def test_partial_names_do_not_match(model):
    _, problems = isaac.joint_groups(model, {"g": isaac.Drive(joints=("should",),
                                                              mode="passive")})
    assert "TARGET_DRIVE_UNMATCHED" in {p.code for p in problems}


# Export -----------------------------------------------------------------------------------------


def test_export_adds_a_layer_and_records_the_choices(registry, model, tmp_path):
    output, folder, _ = export(registry, model, tmp_path)
    assert output.entry == "arm/arm.isaac.usda"
    assert set(output.files) >= {"arm/arm.usda", "arm/names.json", "arm/isaac.json",
                                 "arm/arm.isaac.usda", "arm/reference_poses.json"}
    record = json.loads((folder / "isaac.json").read_text())
    assert record["experimental"] is True
    assert record["versions"] == {"isaac_sim": "6.2.0", "isaac_lab": "3.0"}
    assert record["root_attachment"]["kind"] == "fixed"
    assert record["root_link"] == "base_link"
    shoulder = record["drives"]["shoulder"]
    assert shoulder["si"]["stiffness"] == 1000.0
    assert math.isclose(shoulder["usd"]["stiffness"], 1000.0 * math.pi / 180)
    assert shoulder["usd"]["maxForce"] == 100.0  # the effort limit of the joint
    finger = record["drives"]["finger_a_joint"]
    assert finger["kind"] == "linear" and finger["usd"]["stiffness"] == 200.0
    assert finger["usd"]["maxForce"] == 40.0
    assert record["mimics"] == ["finger_b_joint"]
    assert any(loss.feature == "joint.mimic" and loss.kind == "unchecked"
               for loss in output.losses)
    assert any("EXPERIMENTAL" in a for a in output.assumptions)


def test_the_layer_does_not_edit_the_stage_below(registry, model, tmp_path):
    from pxr import Usd, UsdPhysics

    _, folder, _ = export(registry, model, tmp_path)
    base = Usd.Stage.Open(str(folder / "arm.usda"))
    assert not base.GetPrimAtPath("/arm/joints/shoulder").HasAPI(UsdPhysics.DriveAPI, "angular")
    stage = Usd.Stage.Open(str(folder / "arm.isaac.usda"))
    shoulder = stage.GetPrimAtPath("/arm/joints/shoulder")
    assert shoulder.HasAPI(UsdPhysics.DriveAPI, "angular")
    follower = stage.GetPrimAtPath("/arm/joints/finger_b_joint")
    # usd-core does not know the PhysX schemas, so read the authored list itself.
    spec = stage.GetRootLayer().GetPrimAtPath("/arm/joints/finger_b_joint")
    # The importer's instance is rot<axis> also for a prismatic joint.
    assert "PhysxMimicJointAPI:rotY" in spec.GetInfo("apiSchemas").prependedItems
    assert stage.GetMetadata("metersPerUnit") == 1.0 and stage.GetMetadata("upAxis") == "Z"
    assert stage.GetDefaultPrim().GetPath() == "/arm"
    # PhysX: q + gearing q_ref + offset = 0; URDF multiplier -1 -> gearing +1.
    assert follower.GetAttribute("physxMimicJoint:rotY:gearing").Get() == 1.0
    assert follower.GetAttribute("physxMimicJoint:rotY:offset").Get() == 0.0
    assert [str(t) for t in follower.GetRelationship(
        "physxMimicJoint:rotY:referenceJoint").GetTargets()] == ["/arm/joints/finger_a_joint"]


def test_reference_poses_come_from_the_urdf(registry, model, tmp_path):
    _, folder, _ = export(registry, model, tmp_path)
    poses = json.loads((folder / "reference_poses.json").read_text())
    assert poses["base"] == "base_link" and len(poses["cases"]) == 3
    case = poses["cases"][1]
    assert -3 < case["joints"]["shoulder"] < 3 and "finger_b_joint" not in case["joints"]
    tool = link_pose(usd_fixture.ARM, "tool0", case["joints"], base="base_link").as_dict()
    assert case["poses"]["tool0"] == tool
    assert poses["cases"][0]["poses"]["tool0"]["xyz"] == [0, 0, 1.2]


def test_strict_preflight_refuses_what_isaac_cannot_hold(registry):
    loop = read_urdf(usd_fixture.ARM.replace(
        "</robot>", '<gazebo reference="fore"><material>x</material></gazebo></robot>'),
        name="arm")
    blocked = registry.preflight(loop, "isaac_sim_usd")
    assert [d.observed for d in blocked.blocked] == ["extension.gazebo"]


def test_export_fails_before_writing_on_bad_groups(registry, model, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    options = registry.options("isaac_sim_usd", {"drives": {"arm": DRIVES["arm"]}})
    with pytest.raises(DiagnosticError) as error:
        registry.get("isaac_sim_usd").export(ExportJob(model=model, options=options,
                                                       destination=out,
                                                       source=usd_fixture.source()))
    assert error.value.diagnostics[0].code == "TARGET_DRIVE_MISSING"
    assert list(out.iterdir()) == []


def test_without_usd_stage_the_export_says_so(model, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "rdsa.targets.simulators", None)
    registry = Registry()
    registry.register(isaac.isaac_sim_usd())
    options = registry.options("isaac_sim_usd", {"drives": DRIVES})
    with pytest.raises(DiagnosticError) as error:
        registry.get("isaac_sim_usd").export(ExportJob(model=model, options=options,
                                                       destination=tmp_path,
                                                       source=usd_fixture.source()))
    assert error.value.diagnostics[0].code == "TARGET_DEPENDENCY_MISSING"
    capabilities = registry.capabilities()[0]
    assert capabilities["export"]["available"] is False


# The CPU stage check ----------------------------------------------------------------------------


def test_stage_check_passes_on_a_good_stage(registry, model, tmp_path):
    _, folder, options = export(registry, model, tmp_path)
    checks = isaac.isaac_verify(folder.parent, "stage", options)
    assert [(c.id, c.status) for c in checks] == [("isaac_stage", "pass")]
    assert "not an Isaac Sim result" in checks[0].summary


def test_floating_and_fixed_bases_differ(registry, model, tmp_path):
    _, folder, options = export(registry, model, tmp_path, root="floating")
    assert json.loads((folder / "isaac.json").read_text())["root_attachment"] == {
        "kind": "floating"}
    assert isaac.stage_check(folder).status == "pass"


def world_joint(folder: Path) -> str:
    return json.loads((folder / "names.json").read_text())["root_attachment"]["joint"]


def editing_layer_of(folder: Path, path: str):
    """The stage below the Isaac layer, editing the layer that defines the prim at path."""
    from pxr import Usd

    stage = Usd.Stage.Open(str(folder / json.loads((folder / "names.json").read_text())
                               ["stage"]))
    layer = next(spec.layer for spec in stage.GetPrimAtPath(path).GetPrimStack()
                 if spec.specifier == 0)  # the def
    stage.SetEditTarget(Usd.EditTarget(layer))
    return stage, layer


def test_a_missing_root_constraint_is_found(registry, model, tmp_path):
    _, folder, _ = export(registry, model, tmp_path)
    stage, layer = editing_layer_of(folder, world_joint(folder))
    stage.RemovePrim(world_joint(folder))
    layer.Save()
    check = isaac.stage_check(folder)
    assert check.status == "fail"
    assert "ARTIFACT_ROOT_CONSTRAINT_MISSING" in {d.code for d in check.diagnostics}


def test_an_excluded_root_constraint_does_not_count(registry, model, tmp_path):
    from pxr import Sdf

    _, folder, _ = export(registry, model, tmp_path)
    stage, layer = editing_layer_of(folder, world_joint(folder))
    stage.GetPrimAtPath(world_joint(folder)).CreateAttribute(
        "physics:excludeFromArticulation", Sdf.ValueTypeNames.Bool).Set(True)
    layer.Save()
    assert "ARTIFACT_ROOT_CONSTRAINT_MISSING" in {
        d.code for d in isaac.stage_check(folder).diagnostics}


def test_a_broken_reference_is_found(registry, model, tmp_path):
    from pxr import Usd

    _, folder, _ = export(registry, model, tmp_path)
    stage = Usd.Stage.Open(str(folder / "arm.usda"))
    stage.GetPrimAtPath("/arm/fore").GetReferences().AddReference("./assets/fore.usd")
    stage.GetRootLayer().Save()
    check = isaac.stage_check(folder)
    assert check.status == "fail"
    found = [d for d in check.diagnostics if d.code == "ARTIFACT_REFERENCE_UNRESOLVED"]
    assert found and found[0].entity.endswith("fore.usd")


def test_a_deleted_base_layer_is_found(registry, model, tmp_path):
    _, folder, _ = export(registry, model, tmp_path)
    (folder / "arm.usda").unlink()
    assert isaac.stage_check(folder).status == "fail"


def test_a_changed_drive_is_found(registry, model, tmp_path):
    from pxr import Usd, UsdPhysics

    _, folder, _ = export(registry, model, tmp_path)
    stage = Usd.Stage.Open(str(folder / "arm.isaac.usda"))
    UsdPhysics.DriveAPI(stage.GetPrimAtPath("/arm/joints/elbow"), "angular") \
        .GetStiffnessAttr().Set(1.0)
    stage.GetRootLayer().Save()
    assert "JOINT_DRIVE_MISMATCH" in {d.code for d in isaac.stage_check(folder).diagnostics}


def test_a_second_articulation_root_is_found(registry, model, tmp_path):
    from pxr import Usd, UsdPhysics

    _, folder, _ = export(registry, model, tmp_path)
    stage = Usd.Stage.Open(str(folder / "arm.usda"))
    UsdPhysics.ArticulationRootAPI.Apply(stage.GetPrimAtPath("/arm/fore"))
    stage.GetRootLayer().Save()
    assert "ARTIFACT_ARTICULATION_ROOT" in {
        d.code for d in isaac.stage_check(folder).diagnostics}


# Runtime: never claimed without Isaac Sim -------------------------------------------------------


def test_runtime_is_not_run_without_isaac_sim(registry, model, tmp_path, monkeypatch):
    monkeypatch.delenv("RDSA_ISAAC_SIM_PYTHON", raising=False)
    monkeypatch.delenv("ISAAC_PATH", raising=False)
    monkeypatch.delenv("RDSA_ISAAC_FAKE_GPU", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))  # no nvidia-smi
    _, folder, options = export(registry, model, tmp_path)
    checks = isaac.isaac_verify(folder, "runtime", options)
    assert [(c.id, c.status) for c in checks] == [("isaac_stage", "pass"),
                                                  ("isaac_runtime", "not_run")]
    codes = {d.code for d in checks[1].diagnostics}
    assert {"RUNTIME_ISAAC_SIM_MISSING", "RUNTIME_GPU_MISSING"} <= codes
    probe = registry.capabilities()[0]["verify"]
    assert probe["stage"]["available"] is True
    assert probe["runtime"]["available"] is False


def test_another_isaac_version_is_not_run(tmp_path, monkeypatch):
    home = tmp_path / "isaac"
    home.mkdir()
    (home / "python.sh").write_text("#!/bin/sh\n")
    (home / "VERSION").write_text("5.1.0-rc.19+release.26219.9c81211b.gl\n")
    monkeypatch.delenv("RDSA_ISAAC_SIM_PYTHON", raising=False)
    monkeypatch.setenv("ISAAC_PATH", str(home))
    monkeypatch.setenv("RDSA_ISAAC_FAKE_GPU", "NVIDIA RTX 4080, 16376 MiB")
    found = runner.probe("runtime", deep=True)
    assert not found.available
    assert [d.code for d in found.missing] == ["RUNTIME_ISAAC_SIM_VERSION"]
    assert {r.name: r.version for r in found.runtimes}["isaac_sim"] == "5.1.0"


def test_runner_uses_only_names_openusd_has():
    # The runner only runs in Isaac Sim; usd-core has the same pxr classes, so a misspelt one
    # (XFormCache for XformCache cost a GPU run) is caught here.
    import ast

    import pxr
    source = Path(runner.__file__).with_name("isaac_runner.py").read_text(encoding="utf-8")
    used = {(node.value.id, node.attr) for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in ("Gf", "UsdGeom", "UsdPhysics", "Usd", "Sdf")}
    assert used
    missing = [f"{module}.{name}" for module, name in sorted(used)
               if not hasattr(getattr(__import__("pxr", fromlist=[module]), module), name)]
    assert not missing, missing
    assert pxr


@pytest.mark.parametrize(("found", "same"), [("6.2.0", True), ("6.2.0.0", True), ("6.2", True),
                                             ("6.2.0.1", False), ("6.2.1", False),
                                             ("5.1.0", False), (None, False)])
def test_version_ignores_trailing_zeros(found, same):
    assert runner.same_version(found, "6.2.0") is same


def test_wheel_version_with_four_parts_counts(tmp_path, monkeypatch):
    python = tmp_path / "python"
    python.write_text("#!/bin/sh\necho 6.2.0.0\n")
    python.chmod(0o755)
    monkeypatch.setenv("RDSA_ISAAC_SIM_PYTHON", str(python))
    monkeypatch.setenv("RDSA_ISAAC_FAKE_GPU", "NVIDIA L4, 23034 MiB")
    found = runner.probe("runtime", deep=True)
    assert found.available, found.missing
    assert {r.name: r.version for r in found.runtimes}["isaac_sim"] == "6.2.0.0"


# Runtime with a fake runner: judging, identity and cleanup --------------------------------------

FAKE = """#!{python}
import json, os, sys
if sys.argv[1:2] == ["-c"]:
    print("6.2.0"); sys.exit(0)
request = json.load(open(sys.argv[2]))
open(os.environ["FAKE_SEEN"], "w").write(os.getcwd())
lab = "lab" in os.path.basename(sys.argv[1])
answer = json.load(open(os.environ["FAKE_ANSWER_LAB" if lab else "FAKE_ANSWER"]))
if answer.get("same_identity"):
    answer["job_id"], answer["digest"] = request["job_id"], request["digest"]
if answer.get("sleep"):
    import time; time.sleep(answer["sleep"])
print("[Warning] [omni.physx] a warning")
json.dump(answer, open(sys.argv[3], "w"))
"""


def world(case: dict, root_xyz=(1.0, 2.0, 0.0)) -> dict:
    """Reference poses (relative to the root) as an Isaac result: world = root offset + rel."""
    return {k: {"xyz": [a + b for a, b in zip(v["xyz"], root_xyz, strict=True)],
                "quat": v["quat"]} for k, v in case["poses"].items()} | {
        "base_link": {"xyz": list(root_xyz), "quat": [0, 0, 0, 1]}}


def good_result(folder: Path, drift=0.0) -> dict:
    reference = json.loads((folder / "reference_poses.json").read_text())
    names = json.loads((folder / "names.json").read_text())
    dofs = [n for n, j in names["joints"].items() if j["type"] != "fixed"]
    return {
        "same_identity": True, "versions": {"isaac_sim": "6.2.0", "kit": "107.3"},
        "phases": {
            "load": {"ok": True, "dof_names": dofs, "missing_prims": []},
            "kinematics": {"ok": True, "cases": [{"joints": c["joints"], "poses": world(c),
                                                   "finite": True}
                                                  for c in reference["cases"]]},
            "scenario": {"ok": True, "steps": 240, "root_drift_m": drift, "finite": True,
                         "mimics": {"finger_b_joint": {"source": 0.01, "follower": -0.01}}},
        },
    }


@pytest.fixture
def fake(tmp_path, monkeypatch):
    script = tmp_path / "fake_isaac_python"
    script.write_text(FAKE.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("RDSA_ISAAC_SIM_PYTHON", str(script))
    monkeypatch.setenv("RDSA_ISAAC_FAKE_GPU", "NVIDIA RTX 4080, 16376 MiB")
    monkeypatch.setenv("FAKE_SEEN", str(tmp_path / "seen"))
    monkeypatch.setenv("FAKE_ANSWER", str(tmp_path / "answer.json"))
    monkeypatch.setenv("RDSA_ISAAC_EVIDENCE", str(tmp_path / "evidence"))

    monkeypatch.setenv("FAKE_ANSWER_LAB", str(tmp_path / "answer_lab.json"))

    def answer(value: dict, lab: bool = False) -> None:
        (tmp_path / ("answer_lab.json" if lab else "answer.json")).write_text(json.dumps(value))
    return answer


def test_a_completed_run_on_the_same_bytes_passes(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    fake(good_result(folder))
    checks = isaac.isaac_verify(folder, "runtime", options)
    assert [c.status for c in checks] == ["pass", "pass"], checks[1].diagnostics
    assert "mimic finger_b_joint follows finger_a_joint" in checks[1].summary
    assert "1 warnings" in checks[1].summary
    job = Path((tmp_path / "seen").read_text())
    assert not job.exists()  # the job folder is gone
    assert (tmp_path / "evidence" / "result.json").is_file()


def test_a_result_for_other_bytes_cannot_verify(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    result = good_result(folder)
    del result["same_identity"]
    result |= {"job_id": "x", "digest": "sha256:0"}
    fake(result)
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert check.status == "fail"
    assert check.diagnostics[0].code == "JOB_RESULT_MISMATCH"


def test_a_wrong_pose_fails_with_the_link(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    result = good_result(folder)
    result["phases"]["kinematics"]["cases"][1]["poses"]["tool0"]["xyz"][2] += 0.01
    fake(result)
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert check.status == "fail"
    assert [(d.code, d.entity) for d in check.diagnostics] == [
        ("FRAME_POSITION_MISMATCH", "tool0")]


def test_fixed_base_drift_and_held_floating_base_fail(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    fake(good_result(folder, drift=0.05))
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert [d.code for d in check.diagnostics] == ["KINEMATIC_ROOT_DRIFT"]

    other = tmp_path / "floating"
    other.mkdir()
    _, folder, options = export(registry, model, other, root="floating")
    fake(good_result(folder, drift=0.0))
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert [d.code for d in check.diagnostics] == ["KINEMATIC_ROOT_HELD"]
    fake(good_result(folder, drift=0.4))
    assert isaac.isaac_verify(folder, "runtime", options)[1].status == "pass"


def test_wrong_dofs_and_a_broken_mimic_fail(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    result = good_result(folder)
    result["phases"]["load"]["dof_names"].remove("elbow")
    result["phases"]["scenario"]["mimics"]["finger_b_joint"]["follower"] = 0.01
    fake(result)
    codes = [d.code for d in isaac.isaac_verify(folder, "runtime", options)[1].diagnostics]
    assert codes == ["JOINT_DOF_MISMATCH", "JOINT_MIMIC_MISMATCH"]


def test_an_unmeasured_mimic_is_named_unverified(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    result = good_result(folder)
    result["phases"]["scenario"]["mimics"] = {}
    fake(result)
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert "mimic finger_b_joint UNVERIFIED" in check.summary


def test_a_runner_error_is_unknown_not_pass(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    fake({"same_identity": True, "error": "Traceback: ImportError isaacsim.core.prims"})
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert check.status == "unknown" and check.diagnostics[0].code == "JOB_RUNNER_ERROR"


def test_a_timeout_is_unknown_and_cleans_up(registry, model, tmp_path, fake):
    _, folder, _ = export(registry, model, tmp_path)
    result = good_result(folder) | {"sleep": 5}
    fake(result)
    options = isaac.IsaacOptions(drives={k: isaac.Drive(**v) for k, v in DRIVES.items()},
                                 timeout_s=1)
    check = isaac.isaac_verify(folder, "runtime", options)[1]
    assert check.status == "unknown" and check.diagnostics[0].code == "JOB_TIMEOUT"
    job = Path((tmp_path / "seen").read_text())
    assert not job.exists()


def test_a_failed_stage_check_skips_the_runtime(registry, model, tmp_path, fake):
    _, folder, options = export(registry, model, tmp_path)
    (folder / "arm.usda").unlink()
    checks = isaac.isaac_verify(folder, "runtime", options)
    assert [c.status for c in checks] == ["fail", "not_run"]
    assert not (tmp_path / "seen").exists()


def test_the_runner_imports_nothing_of_rdsa():
    source = Path(runner.RUNNER).read_text()
    assert "import rdsa" not in source and "from rdsa" not in source
    compile(source, "isaac_runner.py", "exec")


def test_the_default_registry_has_the_target_without_isaac(monkeypatch):
    from rdsa.targets.builtin import default_registry

    registry = default_registry()
    assert "isaac_sim_usd" in registry.ids()
    entry = next(c for c in registry.capabilities() if c["id"] == "isaac_sim_usd")
    assert entry["target_version"] == "6.2.0"
    assert set(entry["verify"]) == {"stage", "runtime"}


def test_relative_pose_handles_a_turned_root():
    half = math.sqrt(0.5)
    base = {"xyz": [1, 0, 0], "quat": [0, 0, half, half]}  # 90 degrees about z
    pose = {"xyz": [1, 1, 0], "quat": [0, 0, half, half]}
    rel = runner._relative(pose, base)
    assert [round(v, 9) for v in rel.xyz] == [1, 0, 0]
    assert abs(rel.quat[3]) == pytest.approx(1)



def test_convex_hull_collisions_need_consent(registry):
    meshed = read_urdf(usd_fixture.ARM.replace(
        '<link name="tool0"/>',
        '<link name="tool0"><collision><geometry><mesh filename="package://x/tool.stl"/>'
        '</geometry></collision></link>'), name="arm")
    blocked = registry.preflight(meshed, "isaac_sim_usd")
    assert [d.code for d in blocked.blocked] == ["TARGET_APPROXIMATION_NEEDS_CONSENT"]
    allowed = registry.preflight(meshed, "isaac_sim_usd", allow=("geometry.mesh.collision",))
    assert allowed.ok
