"""Experimental Webots PROTO export (#262): the writer on the analytic fixture of the simulator
tests, and, where Webots R2025a and xvfb-run are installed, the verifier in a fresh headless
Webots. CI runs the Webots half in the job gazebo-models."""
from __future__ import annotations

import importlib.util
import json
import math
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.export import webots
from rdsa.export.portable import License
from rdsa.resolve import read_urdf
from rdsa.verify import webots_model
from sim_fixture import URDF, cube_dae, cube_stl

MIMIC = '<mimic joint="finger_a_joint" multiplier="-1" offset="0.1"/>'
FIXTURE = URDF.replace(MIMIC, "")  # Webots has no joint coupling
webots_here = pytest.mark.skipif(bool(webots_model.missing()),
                                 reason="Webots R2025a and xvfb-run are not installed")


@pytest.fixture
def bundle(tmp_path) -> Path:
    folder = tmp_path / "bundle"
    (folder / "meshes").mkdir(parents=True)
    (folder / "meshes" / "cube_mm.stl").write_bytes(cube_stl())
    return folder


def export(bundle: Path, out: Path, urdf: str = FIXTURE, **options) -> Path:
    webots.write(read_urdf(urdf), bundle, out / "fixture", "fixture", reference=urdf,
                 colors={"red": (1, 0, 0, 1)}, **options)
    return out / "fixture"


def statuses(checks):
    return {check.id: check.status for check in checks}


def codes(checks, check_id=None, warnings=True):
    return {d.code for c in checks if check_id in (None, c.id) for d in c.diagnostics
            if warnings or d.severity != "warning"}


def proto(folder: Path) -> Path:
    return folder / "protos" / "Fixture.proto"


# The writer, without Webots --------------------------------------------------------------------


def test_joints_become_hinges_and_sliders_with_axes_and_anchors_in_the_parent(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    manifest = json.loads((folder / "webots.json").read_text())
    assert manifest["format"] == "rdsa.webots/0" and manifest["experimental"] is True
    assert {n for n, e in manifest["links"].items() if e["static"]} == {
        "world", "pedestal", "spacer"}
    assert manifest["links"]["world"]["kind"] == "robot"
    shoulder = manifest["joints"]["shoulder"]
    # Origin rpy 0.2 about X turns the axis 0 -1 0 into 0 -cos 0.2 -sin 0.2 of the spacer.
    assert shoulder["webots"] == "HingeJoint"
    assert shoulder["axis_in_parent"] == pytest.approx([0, -math.cos(0.2), -math.sin(0.2)])
    assert shoulder["anchor"] == [0, 0, 0.05]
    assert (shoulder["lower"], shoulder["upper"]) == (-2, 2)
    assert manifest["joints"]["slide"]["webots"] == "SliderJoint"
    assert manifest["joints"]["spacer_joint"]["webots"] is None
    text = proto(folder).read_text()
    assert text.startswith("#VRML_SIM R2025a utf8\n") and "PROTO Fixture [" in text
    assert 'controller  "<none>"' in text  # no controller is chosen
    assert 'RotationalMotor { name "shoulder" minPosition -2 maxPosition 2 maxVelocity 1 ' \
           'maxTorque 10 }' in text
    assert 'LinearMotor { name "slide" minPosition 0 maxPosition 0.1' in text
    # Static links carry no Physics: only the four that move. The massless TCP fixed to the
    # slider is a Pose in the slider's body: a Solid without Physics there would cut loose any
    # body below it.
    assert text.count("physics Physics") == 4
    assert manifest["links"]["tcp"] | {"def": None} == {
        "kind": "pose", "static": False, "joint": "tcp_joint", "body": "slider",
        "physics": False, "def": None}
    assert "DEF L_tcp Pose {" in text and "DEF L_spacer Solid {" in text
    world = (folder / "worlds" / "fixture.wbt").read_text()
    assert 'EXTERNPROTO "../protos/Fixture.proto"' in world and "Fixture { }" in world


def test_the_inertia_is_turned_into_the_link_axes(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    text = proto(folder).read_text()
    block = text[text.index("mass 2\n"):]  # the arm's Physics, after its children
    block = block[block.index("inertiaMatrix [") + 15:]
    values = [float(v) for v in block[:block.index("]")].replace(",", " ").split()]
    ixx, iyy, izz, ixy, ixz, iyz = values
    turned = [[ixx, ixy, ixz], [ixy, iyy, iyz], [ixz, iyz, izz]]
    # Invariants of the URDF tensor (0.01, 0.001; 0.02; 0.025): the trace and the determinant.
    assert ixx + iyy + izz == pytest.approx(0.055)
    det = lambda m: (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])  # noqa: E731
                     - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                     + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    assert det(turned) == pytest.approx(det([[0.01, 0.001, 0], [0.001, 0.02, 0],
                                             [0, 0, 0.025]]))
    assert abs(ixz) > 1e-4  # the rpy of the inertial turned it
    assert "centerOfMass [ 0.2 0 0 ]" in text[text.index("mass 2\n"):]


def test_a_scaled_collision_stl_is_written_as_a_scaled_copy(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    manifest = json.loads((folder / "webots.json").read_text())
    scaled = [m for m in manifest["meshes"] if "scale" in m]
    assert len(scaled) == 1 and scaled[0]["scale"] == [0.001] * 3
    triangles = webots.read_stl((folder / scaled[0]["file"]).read_bytes())
    corners = {c for t in triangles for c in t}
    assert max(v for c in corners for v in c) == pytest.approx(0.05)
    assert (folder / "protos" / "meshes" / "cube_mm.stl").read_bytes() == cube_stl()
    text = proto(folder).read_text()
    assert "Transform { scale 0.001 0.001 0.001 children [ Shape" in text  # the visual
    assert f'boundingObject Mesh {{ url [ "{scaled[0]["file"][len("protos/"):]}" ] }}' in text
    # ASCII STL is read too, and a mirror keeps the faces outward.
    ascii_stl = b"solid a\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\n" \
                b"vertex 0 1 0\nendloop\nendfacet\nendsolid a\n"
    assert webots.read_stl(ascii_stl) == [((0, 0, 0), (1, 0, 0), (0, 1, 0))]
    mirrored = webots.read_stl(webots.scaled_stl(ascii_stl, (-1, 1, 1)))
    assert mirrored == [((0, 0, 0), (0, 1, 0), (-1, 0, 0))]


def test_a_scaled_dae_collision_is_refused(bundle, tmp_path):
    (bundle / "meshes" / "cube.dae").write_text(cube_dae())
    urdf = FIXTURE.replace('<collision><geometry><mesh filename="meshes/cube_mm.stl"',
                           '<collision><geometry><mesh filename="meshes/cube.dae"')
    with pytest.raises(DiagnosticError) as error:
        export(bundle, tmp_path, urdf)
    assert {d.code for d in error.value.diagnostics} == {"COLLISION_SCALE_UNSUPPORTED"}


def test_a_dae_visual_without_a_colour_keeps_its_own(bundle, tmp_path):
    (bundle / "meshes" / "cube.dae").write_text(cube_dae())
    urdf = FIXTURE.replace('<visual><geometry><mesh filename="meshes/cube_mm.stl" '
                           'scale="0.001 0.001 0.001"/>',
                           '<visual><geometry><mesh filename="meshes/cube.dae"/>')
    text = proto(export(bundle, tmp_path, urdf)).read_text()
    assert 'CadShape { url [ "meshes/cube.dae" ] }' in text


def test_a_mimic_joint_is_refused_in_strict_mode_and_a_loss_otherwise(bundle, tmp_path):
    with pytest.raises(DiagnosticError) as error:
        export(bundle, tmp_path / "strict", URDF)
    assert {(d.code, d.entity) for d in error.value.diagnostics} == {
        ("MIMIC_UNSUPPORTED", "finger_b_joint")}
    folder = export(bundle, tmp_path / "loose", URDF, strict=False)
    manifest = json.loads((folder / "webots.json").read_text())
    assert manifest["joints"]["finger_b_joint"]["mimic_dropped"] == {
        "joint": "finger_a_joint", "multiplier": -1.0, "offset": 0.1}
    assert [(loss["kind"], loss["feature"]) for loss in manifest["losses"]] == [
        ("unsupported", "joint.mimic")]


def test_a_moving_link_without_an_inertial_is_refused(bundle, tmp_path):
    urdf = FIXTURE.replace('<link name="finger_a"><inertial><mass value="0.05"/>'
                           '<inertia ixx="0.001" ixy="0" ixz="0" iyy="0.001" iyz="0" '
                           'izz="0.001"/></inertial></link>', '<link name="finger_a"/>')
    assert urdf != FIXTURE
    with pytest.raises(DiagnosticError) as error:
        export(bundle, tmp_path, urdf)
    assert {(d.code, d.entity) for d in error.value.diagnostics} == {
        ("INERTIAL_MISSING", "finger_a")}
    planar = FIXTURE.replace('type="prismatic"', 'type="planar"')
    with pytest.raises(DiagnosticError) as error:
        export(bundle, tmp_path / "planar", planar)
    assert "JOINT_TYPE_UNSUPPORTED" in {d.code for d in error.value.diagnostics}


def test_the_files_check_finds_missing_and_absolute_meshes(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    assert statuses(webots_model.verify(folder, "files")) == {"wb_files": "pass"}
    for mesh in (folder / "protos" / "meshes" / "scaled").glob("*.stl"):
        mesh.unlink()
    assert codes(webots_model.verify(folder, "files")) == {"MESH_MISSING"}
    text = proto(folder).read_text().replace('url [ "meshes/cube_mm.stl" ]',
                                             'url [ "/home/me/cube_mm.stl" ]')
    proto(folder).write_text(text)
    assert "ASSET_PATH_NOT_RELATIVE" in codes(webots_model.verify(folder, "files"))
    world = folder / "worlds" / "fixture.wbt"
    world.write_text(world.read_text().replace("../protos/Fixture.proto", "Other.proto"))
    assert "WORLD_PROTO_MISMATCH" in codes(webots_model.verify(folder, "files"))
    assert codes(webots_model.verify(tmp_path / "nothing", "files")) == {"ARTIFACT_NOT_FOUND"}
    (folder / "webots.json").write_text(json.dumps({"proto": "protos/Gone.proto",
                                                    "world": "worlds/fixture.wbt"}))
    assert codes(webots_model.verify(folder, "files")) == {"ARTIFACT_NOT_FOUND"}
    with pytest.raises(ValueError):
        webots_model.verify(folder, "articulation")


def test_without_webots_the_runtime_checks_are_not_run(bundle, tmp_path, monkeypatch):
    folder = export(bundle, tmp_path)
    monkeypatch.setenv("RDSA_WEBOTS_HOME", str(tmp_path / "nothing"))
    checks = webots_model.verify(folder, "simulation")
    assert statuses(checks) == {"wb_files": "pass", **dict.fromkeys(
        webots_model.LEVELS["simulation"][1:], "not_run")}
    assert "RUNTIME_MISSING" in codes(checks, "wb_load")
    assert webots_model.version() is None and webots_model.runtime()[0].version is None
    assert webots_model.run(folder, {"name": "fixture"}, [], [])[2] == \
        "Webots is not installed"


def test_the_expected_rays_hit_primitives_where_geometry_says(bundle, tmp_path):
    numpy = pytest.importorskip("numpy")

    turned = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    box = ("a", "box", {"size": (0.2, 0.4, 0.6)}, (turned, (1.0, 0.0, 0.0)))
    assert webots_model._hit(numpy, box, (0, 0, 0), (1, 0, 0)) == pytest.approx(0.9)
    assert webots_model._hit(numpy, box, (1, 0, 0), (0, 0, 1)) == pytest.approx(0.3)  # inside
    assert webots_model._hit(numpy, box, (0, 5, 0), (1, 0, 0)) == math.inf
    cylinder = ("a", "cylinder", {"radius": (0.1,), "length": (0.6,)}, (turned, (0, 0, 0)))
    assert webots_model._hit(numpy, cylinder, (1, 0, 0), (-1, 0, 0)) == pytest.approx(0.9)
    assert webots_model._hit(numpy, cylinder, (0, 0, 1), (0, 0, -1)) == pytest.approx(0.7)
    sphere = ("a", "sphere", {"radius": (0.5,)}, (turned, (0, 0, 2)))
    assert webots_model._hit(numpy, sphere, (0, 0, 0), (0, 0, 1)) == pytest.approx(1.5)
    capsule = ("a", "capsule", {"radius": (0.1,), "length": (0.6,)}, (turned, (0, 0, 0)))
    assert webots_model._hit(numpy, capsule, (0, 0, 1), (0, 0, -1)) == pytest.approx(0.6)
    assert webots_model._hit(numpy, ("a", "plane", {}, (turned, (0, 0, 0))), (0, 0, 0),
                             (1, 0, 0)) == math.inf
    folder = export(bundle, tmp_path)
    manifest = json.loads((folder / "webots.json").read_text())
    if importlib.util.find_spec("trimesh") is None:  # no mesh reader (Humble's Python 3.10)
        assert webots_model.expected_rays((folder / "reference" / "fixture.urdf").read_text(),
                                          folder, manifest) is None
        return
    rays = webots_model.expected_rays((folder / "reference" / "fixture.urdf").read_text(),
                                      folder, manifest)
    assert rays and {r["link"] for r in rays} <= {"pedestal", "arm"}
    hits = [r for r in rays if r["struck"] is not None]
    assert hits and all(r["expected"] < webots_model.RANGE_M for r in hits)


def test_the_registry_lists_the_target_as_experimental_and_refuses_mimic(tmp_path,
                                                                           monkeypatch):
    from rdsa.targets import ExportJob
    from rdsa.targets.builtin import default_registry

    registry = default_registry()
    target = registry.get("webots_proto")
    assert "experimental" in target.format and target.version == "rdsa.webots/0"
    listed = {c["id"]: c for c in registry.capabilities()}["webots_proto"]
    assert set(listed["verify"]) == set(webots_model.LEVELS)
    blocked = registry.preflight(read_urdf(URDF), "webots_proto")
    assert {(d.code, d.observed) for d in blocked.blocked} == {
        ("TARGET_FEATURE_UNSUPPORTED", "joint.mimic")}
    assert registry.preflight(read_urdf(URDF), "webots_proto", strict=False).ok
    monkeypatch.setenv("RDSA_WEBOTS_HOME", str(tmp_path / "nothing"))
    assert target.verifier.probe("load").available is False

    source = tmp_path / "source"
    (source / "meshes").mkdir(parents=True)
    (source / "meshes" / "cube_mm.stl").write_bytes(cube_stl())
    (source / "LICENSE").write_text("BSD")
    urdf = URDF.replace('filename="meshes/', 'filename="package://fixture_parts/meshes/')
    job = SimpleNamespace(
        urdf=urdf, assembly=None, revision="r1",
        resolve=lambda package, relative: source / relative,
        licenses=lambda package, file: License(True, "BSD", (("fixture_parts/LICENSE",
                                                              source / "LICENSE"),)))
    out = tmp_path / "out"
    output = target.export(ExportJob(model=read_urdf(urdf, name="fixture"), destination=out,
                                     options=registry.options("webots_proto", {}), source=job))
    assert output.entry == "fixture/worlds/fixture.wbt"
    assert {"fixture/protos/Fixture.proto", "fixture/physical.json", "fixture/webots.json",
            "fixture/reference/fixture.urdf"} <= set(output.files)
    assert all((out / path).is_file() for path in output.files)
    manifest = json.loads((out / "fixture" / "webots.json").read_text())
    assert manifest["physical"] == "physical.json"
    assert [(loss.kind, loss.feature) for loss in output.losses] == [
        ("unsupported", "joint.mimic")]


def test_a_body_that_falls_off_its_joint_is_named():
    def pose(x, z):
        return [x, 0.0, z, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]

    manifest = {"links": {"base": {"static": True}, "arm": {"static": False},
                          "hand": {"static": False}},
                "joints": {"shoulder": {"webots": "HingeJoint", "parent": "base",
                                        "child": "arm"},
                           "wrist": {"webots": None, "parent": "arm", "child": "hand"}}}
    start = {"base": pose(0, 0), "arm": pose(0, 0.5), "hand": pose(0.3, 0.5)}
    held = {"steps": 10, "step_s": 0.002, "finite": True, "start": start,
            "end": {**start, "hand": pose(0.3, 0.5 - 1e-4)}}
    assert webots_model._simulation_check({"simulation": held}, manifest).status == "pass"
    fell = held | {"end": {**start, "hand": pose(0.3, -0.7)}}
    check = webots_model._simulation_check({"simulation": fell}, manifest)
    assert [(d.code, d.entity, d.path) for d in check.diagnostics] == [
        ("LINK_DETACHED", "hand", "wrist")]
    moved = held | {"end": {**start, "base": pose(0.01, 0)}, "finite": False}
    assert {d.code for d in webots_model._simulation_check({"simulation": moved},
                                                           manifest).diagnostics} >= {
        "MOUNT_MOVED", "SIMULATION_NOT_FINITE"}
    assert webots_model._simulation_check({}, manifest).status == "fail"


# In Webots ---------------------------------------------------------------------------------


@webots_here
def test_the_fixture_matches_the_urdf_in_webots_after_it_is_moved(bundle, tmp_path):
    folder = export(bundle, tmp_path / "made")
    moved = tmp_path / "moved here" / "fixture"
    shutil.copytree(folder, moved)
    shutil.rmtree(folder)
    report: dict = {}
    checks = webots_model.verify(moved, "simulation", report=report)
    assert set(statuses(checks).values()) == {"pass"}, [
        (c.id, [d.message for d in c.diagnostics]) for c in checks]
    assert report["version"] == "R2025a" and report["digest"].startswith("sha256:")
    assert report["parity"]["rows"] and report["inventory"]["joints"]["shoulder"][
        "motor"]["name"] == "shoulder"
    assert any(ray["struck"] == "arm" for ray in report["rays"])


@webots_here
def test_webots_finds_a_wrong_axis_a_wrong_scale_a_wrong_mass_and_a_lost_mesh(bundle,
                                                                               tmp_path):
    made = export(bundle, tmp_path / "made")

    def variant(tag: str) -> Path:
        folder = tmp_path / tag / "fixture"
        shutil.copytree(made, folder)
        return folder

    axis = variant("axis")
    proto(axis).write_text(proto(axis).read_text().replace(
        "axis 0 0 1 anchor 0.05 0.02 0", "axis 0 0 -1 anchor 0.05 0.02 0"))
    checks = webots_model.verify(axis, "kinematics")
    assert "JOINT_AXIS_MISMATCH" in codes(checks, "wb_inventory")
    assert "KINEMATIC_DIVERGENCE" in codes(checks, "wb_poses")

    scale = variant("scale")
    for mesh in (scale / "protos" / "meshes" / "scaled").glob("*.stl"):
        mesh.write_bytes(webots.scaled_stl(cube_stl(), (0.0015,) * 3))
    checks = webots_model.verify(scale, "load")
    assert codes(checks, "wb_scale") == {"GEOMETRY_SCALE_MISMATCH"}
    assert statuses(checks)["wb_inventory"] == "pass"

    mass = variant("mass")
    proto(mass).write_text(proto(mass).read_text().replace("mass 2\n", "mass 3\n"))
    assert codes(webots_model.verify(mass, "load"), "wb_inventory") == {"INERTIAL_MISMATCH"}

    lost = variant("lost")
    for mesh in (lost / "protos" / "meshes" / "scaled").glob("*.stl"):
        mesh.unlink()
    checks = webots_model.verify(lost, "load")
    assert "MESH_MISSING" in codes(checks, "wb_files")
    assert "MESH_NOT_LOADED" in codes(checks, "wb_load")


@webots_here
def test_a_mimic_joint_made_independent_is_a_named_limitation(bundle, tmp_path):
    folder = export(bundle, tmp_path, URDF.replace(
        '<limit lower="-0.8" upper="0" effort="1" velocity="1"/>',
        '<limit lower="-0.8" upper="0.2" effort="1" velocity="1"/>'), strict=False)
    checks = webots_model.verify(folder, "kinematics")
    found = {c.id: c for c in checks}
    assert found["wb_inventory"].status == "pass"
    assert [(d.code, d.entity) for d in found["wb_inventory"].diagnostics] == [
        ("MIMIC_NOT_SUPPORTED", "finger_b_joint")]
    assert found["wb_poses"].status == "pass"
    assert "1 mimic joints commanded by the probe" in found["wb_poses"].summary
