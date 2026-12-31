"""MuJoCo MJCF (#253) and OpenUSD (#255) exports of an analytic fixture, checked from their own
files. Skipped without rdsa/requirements-sim.txt; CI runs them in the job simulator-models."""
from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError, overall
from rdsa.export.kinematics import link_pose
from rdsa.resolve import read_urdf

mujoco = pytest.importorskip("mujoco")
pytest.importorskip("pxr")
pytest.importorskip("trimesh")

from rdsa.export import mjcf, usd  # noqa: E402
from rdsa.verify import mujoco_model, usd_stage  # noqa: E402
from rdsa.verify.poses import compare  # noqa: E402
from sim_fixture import INERTIA, URDF, cube_dae, cube_stl  # noqa: E402


@pytest.fixture
def bundle(tmp_path) -> Path:
    folder = tmp_path / "bundle"
    (folder / "meshes").mkdir(parents=True)
    (folder / "meshes" / "cube_mm.stl").write_bytes(cube_stl())
    (folder / "meshes" / "cube_mm.dae").write_text(cube_dae())
    (folder / "fixture.urdf").write_text(URDF)
    return folder


def export_mjcf(bundle: Path, out: Path, urdf: str = URDF, **options) -> Path:
    mjcf.write(read_urdf(urdf), bundle, out, "fixture", reference=URDF,
               colors={"red": (1, 0, 0, 1)}, **options)
    return out


def export_usd(bundle: Path, out: Path, urdf: str = URDF, **options) -> Path:
    usd.write(read_urdf(urdf), bundle, out, "fixture", reference=URDF, **options)
    return out


def statuses(checks):
    return {check.id: check.status for check in checks}


# MuJoCo ----------------------------------------------------------------------------------------


def test_the_mjcf_compiles_moved_and_matches_the_urdf(bundle, tmp_path):
    out = export_mjcf(bundle, tmp_path / "mj")
    moved = tmp_path / "elsewhere"
    shutil.move(out, moved)
    shutil.rmtree(bundle)  # nothing of the source is needed any more
    checks = mujoco_model.verify(moved, "simulation")
    assert statuses(checks) == dict.fromkeys(mujoco_model.LEVELS["simulation"], "pass"), checks
    text = (moved / "fixture.xml").read_text()
    assert "package://" not in text and 'meshdir="assets"' in text
    manifest = json.loads((moved / "mujoco.json").read_text())
    assert manifest["joints"]["finger_b_joint"]["mimic"] == {
        "joint": "finger_a_joint", "multiplier": -1.0, "offset": 0.1,
        "mjcf": "finger_b_joint_mimic"}
    assert manifest["joints"]["spacer_joint"]["type"] == "fixed"
    assert "Passive model" in manifest["assumptions"][0]


def test_the_mimic_coupling_is_read_back_from_the_compiled_model(bundle, tmp_path):
    out = export_mjcf(bundle, tmp_path / "mj")
    model = mujoco.MjModel.from_xml_path(str(out / "fixture.xml"))
    poses = mujoco_model.pose_function(model, mujoco.MjData(model))
    got = poses({"finger_a_joint": 0.5})["finger_b"]
    want = link_pose(URDF, "finger_b", {"finger_a_joint": 0.5})
    assert math.dist(got.xyz, want.xyz) < 1e-9
    # Without its equality constraint the finger stays at zero, and the poses say so.
    broken = re.sub(r"<equality>.*</equality>", "", (out / "fixture.xml").read_text(),
                    flags=re.S)
    (out / "fixture.xml").write_text(broken)
    checks = mujoco_model.verify(out, "kinematics")
    found = statuses(checks)
    assert found["mjcf_mapping"] == "fail" and found["mjcf_poses"] == "fail"
    codes = {d.code for c in checks for d in c.diagnostics}
    assert {"MIMIC_MISSING", "KINEMATIC_DIVERGENCE"} <= codes


def test_an_inverted_axis_passes_at_zero_and_fails_when_it_moves(bundle, tmp_path):
    wrong = URDF.replace('<axis xyz="0 -1 0"/>', '<axis xyz="0 1 0"/>')
    out = export_mjcf(bundle, tmp_path / "mj", urdf=wrong)
    model = mujoco.MjModel.from_xml_path(str(out / "fixture.xml"))
    poses = mujoco_model.pose_function(model, mujoco.MjData(model))
    zero, _ = compare(URDF, poses, runtime="mujoco", vectors={"zero": {}})
    moved, rows = compare(URDF, poses, runtime="mujoco")
    assert zero.status == "pass" and moved.status == "fail"
    bad = {d.entity for d in moved.diagnostics}
    assert "arm" in bad and "pedestal" not in bad and "spacer" not in bad
    assert any(r["vector"] == "only_shoulder" and r["frame"] for r in rows)


def test_a_wrong_fixed_spacer_is_found_on_its_frame(bundle, tmp_path):
    wrong = URDF.replace('xyz="0.1 0 0.6" rpy="0 0 0.3"', 'xyz="0.1 0 0.0" rpy="0 0 0.3"')
    out = export_mjcf(bundle, tmp_path / "mj", urdf=wrong)
    check = [c for c in mujoco_model.verify(out, "kinematics") if c.id == "mjcf_poses"][0]
    assert check.status == "fail"
    # The shared comparison of #252 names the first joint below which the frames go wrong.
    wrong_joints = {d.entity: d for d in check.diagnostics}
    assert set(wrong_joints) == {"spacer_joint"}
    assert wrong_joints["spacer_joint"].code == "KINEMATIC_DIVERGENCE"
    assert "spacer is 0.600000 m" in wrong_joints["spacer_joint"].message


def test_a_missing_mesh_and_a_massless_moving_body_fail_by_name(bundle, tmp_path):
    out = export_mjcf(bundle, tmp_path / "mj")
    (out / "assets" / "meshes" / "cube_mm.stl").unlink()
    check = [c for c in mujoco_model.verify(out, "compile") if c.id == "mjcf_compile"][0]
    assert check.status == "fail" and "cube_mm" in check.diagnostics[0].observed
    massless = URDF.replace(f'<link name="slider"><inertial><mass value="0.5"/>{INERTIA}'
                            '</inertial></link>', '<link name="slider"/>')
    out = export_mjcf(bundle, tmp_path / "mj2", urdf=massless)
    checks = mujoco_model.verify(out, "simulation")
    compiled = [c for c in checks if c.id == "mjcf_compile"][0]
    assert compiled.status == "fail" and "slider" in compiled.diagnostics[0].observed
    assert statuses(checks)["mjcf_simulation"] == "not_run"
    assert compiled.diagnostics[0].entity == "slider"
    impossible = URDF.replace('ixx="0.01" ixy="0.001" ixz="0" iyy="0.02" iyz="0" izz="0.025"',
                              'ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.05"')
    out = export_mjcf(bundle, tmp_path / "mj3", urdf=impossible)
    compiled = [c for c in mujoco_model.verify(out, "compile") if c.id == "mjcf_compile"][0]
    assert compiled.status == "fail" and compiled.diagnostics[0].entity == "arm"
    assert "A + B >= C" in compiled.diagnostics[0].message


def test_a_fixed_root_stays_and_a_floating_root_falls(bundle, tmp_path):
    fixed = mujoco_model.verify(export_mjcf(bundle, tmp_path / "f"), "simulation")
    floating = mujoco_model.verify(export_mjcf(bundle, tmp_path / "x", root="floating"),
                                   "simulation")
    assert overall(fixed) == "pass" and overall(floating) == "pass"
    assert "root moved 0 m" in fixed[-1].summary
    assert "floating root" in floating[-1].summary and "root moved 0 m" not in \
        floating[-1].summary
    manifest = json.loads((tmp_path / "x" / "mujoco.json").read_text())
    assert manifest["joints"]["pedestal_joint"]["type"] == "free"


def test_without_mujoco_every_check_is_not_run(bundle, tmp_path, monkeypatch):
    out = export_mjcf(bundle, tmp_path / "mj")
    monkeypatch.setattr(mujoco_model, "runtime", lambda: (mujoco_model.Runtime(
        name="mujoco", version=None),))
    checks = mujoco_model.verify(out, "simulation")
    assert {c.status for c in checks} == {"not_run"} and overall(checks) == "not_run"
    assert checks[0].diagnostics[0].code == "RUNTIME_MISSING"


def test_unsupported_joints_stop_the_export(bundle, tmp_path):
    planar = URDF.replace('name="slide" type="prismatic"', 'name="slide" type="planar"')
    with pytest.raises(DiagnosticError) as error:
        export_mjcf(bundle, tmp_path / "mj", urdf=planar)
    assert error.value.diagnostics[0].code == "JOINT_TYPE_UNSUPPORTED"


# USD -------------------------------------------------------------------------------------------


def test_the_usd_stage_resolves_moved_and_its_joints_match_the_urdf(bundle, tmp_path):
    out = export_usd(bundle, tmp_path / "usd")
    moved = tmp_path / "elsewhere"
    shutil.move(out, moved)
    shutil.rmtree(bundle)
    checks = usd_stage.verify(moved, "articulation")
    assert statuses(checks) == dict.fromkeys(usd_stage.LEVELS["articulation"], "pass"), checks
    names = json.loads((moved / "names.json").read_text())
    assert names["schema"] == "rdsa.usd-names/1" and names["default_prim"] == "/fixture"
    assert names["links"]["spacer"] == {"prim": "/fixture/pedestal/spacer", "kind": "merged",
                                        "merged_into": "/fixture/pedestal"}
    assert names["links"]["world"]["kind"] == "static"
    shoulder = names["joints"]["shoulder"]
    assert shoulder["axis"] == [0.0, -1.0, 0.0] and shoulder["axis_token"] == "Y"
    assert (shoulder["lower"], shoulder["upper"]) == (-2.0, 2.0)
    assert names["joints"]["spacer_joint"]["prim"] is None
    assert names["joints"]["finger_b_joint"]["mimic"] == {
        "joint": "finger_a_joint", "multiplier": -1.0, "offset": 0.1}
    assert names["root_attachment"] == {"kind": "fixed",
                                        "joint": "/fixture/joints/pedestal_joint"}
    assert names["root_link"] == "/fixture/pedestal" and names["stage"] == "fixture.usda"
    assert names["collision_approximations"] == {"/fixture/arm/collisions/c1": "convexHull"}


def test_usd_keeps_units_limits_in_degrees_and_measures_100_mm(bundle, tmp_path):
    from pxr import Gf, Usd, UsdGeom, UsdPhysics

    out = export_usd(bundle, tmp_path / "usd")
    stage = Usd.Stage.Open(str(out / "fixture.usda"))
    assert UsdGeom.GetStageMetersPerUnit(stage) == 1.0
    assert UsdPhysics.GetStageKilogramsPerUnit(stage) == 1.0
    joint = UsdPhysics.RevoluteJoint(stage.GetPrimAtPath("/fixture/joints/shoulder"))
    assert joint.GetUpperLimitAttr().Get() == pytest.approx(math.degrees(2.0))
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_])
    for path in ("/fixture/pedestal/visuals/v0", "/fixture/arm/visuals/v0/part0"):
        # The edges of the box of each gprim, turned into world as the stage composes it.
        box = cache.ComputeWorldBound(stage.GetPrimAtPath(path))
        low, high, matrix = box.GetRange().GetMin(), box.GetRange().GetMax(), box.GetMatrix()
        corner = matrix.Transform(low)
        edges = [(matrix.Transform(Gf.Vec3d(*[high[j] if j == i else low[j] for j in range(3)]))
                  - corner).GetLength() for i in range(3)]
        assert [round(edge, 6) for edge in edges] == [0.1, 0.1, 0.1], path
    mass = UsdPhysics.MassAPI(stage.GetPrimAtPath("/fixture/arm"))
    assert mass.GetMassAttr().Get() == 2.0
    assert sorted(mass.GetDiagonalInertiaAttr().Get()) == pytest.approx(
        sorted(__import__("numpy").linalg.eigvalsh([[0.01, 0.001, 0], [0.001, 0.02, 0],
                                                      [0, 0, 0.025]])), rel=1e-6)


def test_a_missing_usd_dependency_is_found(bundle, tmp_path):
    out = export_usd(bundle, tmp_path / "usd")
    (out / "assets" / "meshes" / "cube_mm.stl.usdc").unlink()
    checks = usd_stage.verify(out, "articulation")
    assert checks[0].status == "fail"
    assert checks[0].diagnostics[0].code == "USD_DEPENDENCY_UNRESOLVED"
    assert "cube_mm" in checks[0].diagnostics[0].entity
    assert {c.status for c in checks[1:]} == {"not_run"}


def test_a_visual_stage_claims_no_simulator(bundle, tmp_path):
    out = export_usd(bundle, tmp_path / "usd", profile="visual")
    assert not (out / "layers" / "physics.usda").exists()
    checks = usd_stage.verify(out, "articulation")
    found = statuses(checks)
    assert found["usd_poses_zero"] == "pass"
    assert found["usd_physics"] == found["usd_poses"] == "not_run"
    assert overall(checks) == "not_run"
    assert checks[-1].diagnostics[0].code == "PHYSICS_NOT_AUTHORED"


def test_a_moving_link_without_inertial_stops_the_articulated_stage(bundle, tmp_path):
    massless = URDF.replace(f'<link name="slider"><inertial><mass value="0.5"/>{INERTIA}'
                            '</inertial></link>', '<link name="slider"/>')
    with pytest.raises(DiagnosticError) as error:
        export_usd(bundle, tmp_path / "usd", urdf=massless)
    assert [(d.code, d.entity) for d in error.value.diagnostics] == [
        ("INERTIAL_MISSING", "slider")]
    export_usd(bundle, tmp_path / "visual", urdf=massless, profile="visual")  # no physics


def test_names_that_collide_stay_apart_and_map_back(bundle, tmp_path):
    clashing = URDF.replace('"finger_a"', '"finger-a"').replace(
        'child link="finger_a"', 'child link="finger-a"')
    clashing = clashing.replace('<link name="finger_b">', '<link name="finger_a">').replace(
        '<child link="finger_b"/>', '<child link="finger_a"/>')
    reference = clashing
    out = tmp_path / "usd"
    usd.write(read_urdf(clashing), bundle, out, "fixture", reference=reference)
    names = json.loads((out / "names.json").read_text())
    prims = {names["links"][link]["prim"] for link in ("finger-a", "finger_a")}
    assert len(prims) == 2
    assert overall(usd_stage.verify(out, "articulation")) == "pass"


def test_a_wrong_usd_joint_frame_fails_the_poses(bundle, tmp_path):
    out = export_usd(bundle, tmp_path / "usd")
    physics = out / "layers" / "physics.usda"
    text = physics.read_text()
    assert "physics:axis = \"Y\"" in text
    physics.write_text(text.replace('uniform token physics:axis = "Y"',
                                    'uniform token physics:axis = "Z"', 1))
    checks = usd_stage.verify(out, "articulation")
    found = statuses(checks)
    assert found["usd_poses_zero"] == "pass" and found["usd_poses"] == "fail"


# Through the registry, from a model whose meshes are in a ROS package --------------------------


def test_the_targets_export_a_licensed_package_and_verify_it(workspace, tmp_path):
    from types import SimpleNamespace

    from rdsa.targets import ExportJob
    from rdsa.targets.builtin import default_registry

    share = workspace / "share" / "acme_descriptions"
    (share / "LICENSE").write_text("BSD")
    (share / "package.xml").write_text("<package/>")
    (share / "meshes" / "base.stl").write_bytes(cube_stl())
    urdf = URDF.replace('filename="meshes/cube_mm.stl"',
                        'filename="package://acme_descriptions/meshes/base.stl"')
    registry = default_registry()
    source = SimpleNamespace(urdf=urdf, assembly=None, revision="r1")
    from rdsa.verify import gazebo_model

    # Gazebo's level stops before the poses: this fixture's mimic offset is past its limit,
    # which only Gazebo minds (test_gazebo.py).
    gazebo_level = "load" if gazebo_model.python() else "files"
    for target_id, level in (("mjcf", "simulation"), ("usd_stage", "articulation"),
                             ("sdf", gazebo_level)):
        target = registry.get(target_id)
        out = tmp_path / target_id
        output = target.export(ExportJob(model=read_urdf(urdf, name="fixture"),
                                         destination=out, options=registry.options(target_id, {}),
                                         source=source))
        assert "fixture/licenses/acme_descriptions/LICENSE" in output.files
        assert output.entry in ("fixture/fixture.xml", "fixture/fixture.usda",
                                "fixture/model.sdf")
        assert all((out / path).is_file() for path in output.files)
        # #251's record of where each inertial came from goes with every export.
        assert "fixture/physical.json" in output.files
        record = json.loads((out / "fixture" / "physical.json").read_text())
        assert record["schema"] == "rdsa.physical-record"
        assert record["links"]["arm"]["provenance"] != "unknown"
        manifest = {"mjcf": "mujoco.json", "usd_stage": "names.json", "sdf": "gazebo.json"}
        assert json.loads((out / "fixture" / manifest[target_id]).read_text())[
            "physical"] == "physical.json"
        checks = target.verifier.verify(out, level, registry.options(target_id, {}))
        assert overall(checks) == "pass", checks
    usd_losses = {loss["feature"] for loss in json.loads(
        (tmp_path / "usd_stage" / "fixture" / "names.json").read_text())["losses"]}
    assert "geometry.mesh.collision" in usd_losses


def test_a_package_without_a_license_gives_no_simulator_model(workspace, tmp_path):
    from types import SimpleNamespace

    from rdsa.targets import ExportJob
    from rdsa.targets.builtin import default_registry

    share = workspace / "share" / "acme_descriptions"
    (share / "meshes" / "base.stl").write_bytes(cube_stl())
    urdf = URDF.replace('filename="meshes/cube_mm.stl"',
                        'filename="package://acme_descriptions/meshes/base.stl"')
    registry = default_registry()
    with pytest.raises(DiagnosticError) as error:
        registry.get("mjcf").export(ExportJob(
            model=read_urdf(urdf), destination=tmp_path / "out",
            options=registry.options("mjcf", {}),
            source=SimpleNamespace(urdf=urdf, assembly=None, revision="r1")))
    assert error.value.diagnostics[0].code == "ASSET_NOT_REDISTRIBUTABLE"
    assert not (tmp_path / "out").exists()


# Meshes ----------------------------------------------------------------------------------------

DAE_ARM = URDF.replace(
    '<visual><geometry><mesh filename="meshes/cube_mm.stl" scale="0.001 0.001 0.001"/>',
    '<visual><geometry><mesh filename="meshes/cube_mm.dae"/>')


def test_a_dae_in_millimetres_is_scaled_by_its_unit_and_keeps_its_colour(bundle, tmp_path):
    from pxr import Gf, Usd, UsdGeom

    out = tmp_path / "mj"
    result = mjcf.write(read_urdf(DAE_ARM), bundle, out, "fixture", reference=DAE_ARM)
    [conversion] = result.conversions
    assert conversion["unit_m"] == 0.001 and conversion["rgba"] == [0.0, 0.0, 1.0, 1.0]
    assert overall(mujoco_model.verify(out, "kinematics")) == "pass"
    model = mujoco.MjModel.from_xml_path(str(out / "fixture.xml"))
    mesh = model.mesh(next(i for i in range(model.nmesh)
                           if "cube_mm_dae" in model.mesh(i).name or "cube_mm_0" in
                           model.mesh(i).name))
    vertices = model.mesh_vert[mesh.vertadr[0]:mesh.vertadr[0] + mesh.vertnum[0]]
    assert (vertices.max(axis=0) - vertices.min(axis=0)).tolist() == pytest.approx([0.1] * 3)
    out = tmp_path / "usd"
    usd.write(read_urdf(DAE_ARM), bundle, out, "fixture", reference=DAE_ARM)
    stage = Usd.Stage.Open(str(out / "fixture.usda"))
    part = UsdGeom.Mesh(stage.GetPrimAtPath("/fixture/arm/visuals/v0/part0"))
    assert part.GetDisplayColorAttr().Get()[0] == Gf.Vec3f(0, 0, 1)
    size = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_]
                             ).ComputeUntransformedBound(part.GetPrim()).GetRange().GetSize()
    assert list(size) == pytest.approx([0.1] * 3)


@pytest.mark.parametrize(("content", "code"), [
    (cube_dae(up="Y_UP"), "MESH_UP_AXIS_UNSUPPORTED"),
    ("<COLLADA>not a mesh", "MESH_UNREADABLE"),
    (None, "MESH_MISSING"),
])
def test_a_mesh_that_cannot_be_converted_is_named(bundle, tmp_path, content, code):
    dae = bundle / "meshes" / "cube_mm.dae"
    if content is None:
        dae.unlink()
    else:
        dae.write_text(content)
    for writer in (mjcf.write, usd.write):
        with pytest.raises(DiagnosticError) as error:
            writer(read_urdf(DAE_ARM), bundle, tmp_path / writer.__module__, "fixture")
        assert [(d.code, d.entity) for d in error.value.diagnostics] == [
            (code, "meshes/cube_mm.dae")]


def test_a_mesh_outside_the_bundle_is_refused(bundle, tmp_path):
    outside = URDF.replace('filename="meshes/cube_mm.stl"', 'filename="package://x/m.stl"')
    for writer in (mjcf.write, usd.write):
        with pytest.raises(DiagnosticError) as error:
            writer(read_urdf(outside), bundle, tmp_path / writer.__module__, "fixture")
        assert error.value.diagnostics[0].code == "MESH_NOT_RELATIVE"


def test_a_tcp_frame_becomes_a_site_where_the_urdf_has_it(bundle, tmp_path):
    from rdsa.contracts.model import Trace
    from rdsa.resolve import place_frames

    model = read_urdf(URDF)
    trace = Trace(provenance="sourced")
    model = model.model_copy(update={"frames": place_frames(
        model, [("gripper.tcp", "gripper", "tcp", trace), ("gripper.flange", "gripper",
                                                             "slider", trace)])})
    out = tmp_path / "mj"
    mjcf.write(model, bundle, out, "fixture", reference=URDF)
    compiled = mujoco.MjModel.from_xml_path(str(out / "fixture.xml"))
    data = mujoco.MjData(compiled)
    mujoco.mj_kinematics(compiled, data)
    assert compiled.nsite == 1 and compiled.site(0).name == "gripper.tcp"
    want = link_pose(URDF, "tcp")
    assert data.site_xpos[0].tolist() == pytest.approx(list(want.xyz), abs=1e-9)


def test_a_root_body_without_a_world_link_is_fixed_to_the_world(bundle, tmp_path):
    from pxr import Usd, UsdPhysics

    no_world = URDF.replace('<link name="world"/>', '').replace(
        '<joint name="pedestal_joint" type="fixed"><parent link="world"/><child link="pedestal"/>'
        '\n  </joint>', '')
    assert "world" not in no_world
    out = tmp_path / "usd"
    usd.write(read_urdf(no_world), bundle, out, "fixture", reference=no_world)
    names = json.loads((out / "names.json").read_text())
    assert names["root_attachment"] == {"kind": "fixed", "joint": "/fixture/joints/pedestal_world"}
    stage = Usd.Stage.Open(str(out / "fixture.usda"))
    joint = UsdPhysics.FixedJoint(stage.GetPrimAtPath("/fixture/joints/pedestal_world"))
    assert not joint.GetBody0Rel().GetTargets()
    assert [str(t) for t in joint.GetBody1Rel().GetTargets()] == ["/fixture/pedestal"]
    assert overall(usd_stage.verify(out, "articulation")) == "pass"
    floating = tmp_path / "floating"
    usd.write(read_urdf(no_world), bundle, floating, "fixture", root="floating",
              reference=no_world)
    names = json.loads((floating / "names.json").read_text())
    assert names["root_attachment"] == {"kind": "floating"}
    assert "pedestal_world" not in names["joints"]
