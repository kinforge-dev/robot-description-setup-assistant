"""Gazebo SDF model directories (#254): the writer on the analytic fixture of the simulator
tests, and, where Gazebo Harmonic's Python bindings are installed, the verifier in a fresh
headless world. CI runs the Gazebo half in the job gazebo-models."""
from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.export import sdf
from rdsa.resolve import read_urdf
from rdsa.verify import gazebo_model
from sim_fixture import URDF, cube_stl  # the known transforms of the simulator tests

# In the fixture the mimic finger's offset puts it at 0.1 rad when its joint is at zero, past
# its upper limit of 0: MuJoCo does not mind, Gazebo's physics pushes it back. Here the limits
# hold every value the coupling gives.
FIXTURE = URDF.replace('<limit lower="-0.8" upper="0" effort="1" velocity="1"/>',
                       '<limit lower="-0.8" upper="0.2" effort="1" velocity="1"/>')
gazebo = pytest.mark.skipif(gazebo_model.python() is None,
                            reason="Gazebo Harmonic's Python bindings are not installed")


@pytest.fixture
def bundle(tmp_path) -> Path:
    folder = tmp_path / "bundle"
    (folder / "meshes").mkdir(parents=True)
    (folder / "meshes" / "cube_mm.stl").write_bytes(cube_stl())
    return folder


def export(bundle: Path, out: Path, urdf: str = FIXTURE, **options) -> Path:
    sdf.write(read_urdf(urdf), bundle, out / "fixture", "fixture", reference=urdf,
              colors={"red": (1, 0, 0, 1)}, **options)
    return out / "fixture"


def statuses(checks):
    return {check.id: check.status for check in checks}


def codes(checks, check_id=None):
    return {d.code for c in checks if check_id in (None, c.id) for d in c.diagnostics}


# The writer, without Gazebo --------------------------------------------------------------------


def test_reduced_links_stay_as_frames_and_the_mount_is_a_fixed_joint(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    manifest = json.loads((folder / "gazebo.json").read_text())
    kinds = {name: entry["kind"] for name, entry in manifest["links"].items()}
    assert kinds == {"world": "world", "pedestal": "link", "spacer": "frame", "arm": "link",
                     "slider": "link", "finger_a": "link", "finger_b": "link", "tcp": "frame"}
    assert manifest["links"]["spacer"]["attached_to"] == "pedestal"
    assert manifest["joints"]["pedestal_joint"] == {
        "type": "fixed", "sdf": "pedestal_joint", "parent": "world", "child": "pedestal",
        "mount": True}
    root = ET.parse(folder / "model.sdf").getroot()
    assert root.get("version") == "1.11"
    frame = root.find("model/frame[@name='spacer']")
    assert frame.get("attached_to") == "pedestal"
    assert frame.find("pose").get("relative_to") == "pedestal"
    arm = root.find("model/link[@name='arm']")
    assert arm.find("pose").get("relative_to") == "spacer"
    mimic = root.find("model/joint[@name='finger_b_joint']/axis/mimic")
    assert mimic.get("joint") == "finger_a_joint" and mimic.findtext("offset") == "0.1"
    assert [m.text for m in root.iter("uri")] == ["meshes/cube_mm.stl"] * 2
    assert (folder / "meshes" / "cube_mm.stl").read_bytes() == cube_stl()
    assert any(loss["feature"] == "joint.mimic" and loss["kind"] == "approximated"
               for loss in manifest["losses"])
    config = ET.parse(folder / "model.config").getroot()
    assert config.findtext("sdf") == "model.sdf" and config.find("sdf").get("version") == "1.11"


def test_a_floating_root_has_no_mount(bundle, tmp_path):
    folder = export(bundle, tmp_path, root="floating")
    manifest = json.loads((folder / "gazebo.json").read_text())
    assert not any(entry.get("mount") for entry in manifest["joints"].values())
    assert manifest["joints"]["pedestal_joint"]["type"] == "free"
    assert ET.parse(folder / "model.sdf").getroot().find(
        "model/joint[@name='pedestal_joint']") is None


def test_a_root_without_a_world_link_is_mounted_by_a_joint_of_its_own(bundle, tmp_path):
    no_world = re.sub(r'<joint name="pedestal_joint".*?</joint>', "",
                      FIXTURE.replace('<link name="world"/>', ""), flags=re.S)
    folder = export(bundle, tmp_path, urdf=no_world)
    manifest = json.loads((folder / "gazebo.json").read_text())
    assert manifest["joints"]["pedestal_world"]["mount"] is True
    assert manifest["links"]["pedestal"]["welded"] is True


def test_a_moving_link_without_an_inertial_is_refused(bundle, tmp_path):
    massless = FIXTURE.replace('<link name="slider"><inertial><mass value="0.5"/>', '<link '
                               'name="slider"><!--').replace(
        '</inertial></link>\n  <joint name="slide"', '--></link>\n  <joint name="slide"')
    with pytest.raises(DiagnosticError) as raised:
        export(bundle, tmp_path, urdf=massless)
    assert [(d.code, d.entity) for d in raised.value.diagnostics] == [
        ("INERTIAL_MISSING", "slider")]


def test_a_mesh_outside_the_bundle_is_refused(bundle, tmp_path):
    outside = FIXTURE.replace('filename="meshes/cube_mm.stl"', 'filename="/etc/cube.stl"')
    with pytest.raises(DiagnosticError) as raised:
        export(bundle, tmp_path, urdf=outside)
    assert raised.value.diagnostics[0].code == "MESH_NOT_RELATIVE"
    (bundle / "meshes" / "cube_mm.stl").unlink()
    with pytest.raises(DiagnosticError) as raised:
        export(bundle, tmp_path / "again")
    assert raised.value.diagnostics[0].code == "MESH_MISSING"


def test_a_missing_or_absolute_file_fails_before_gazebo_runs(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    assert statuses(gazebo_model.verify(folder, "files")) == {"sdf_files": "pass"}
    (folder / "meshes" / "cube_mm.stl").unlink()
    checks = gazebo_model.verify(folder, "files")
    assert statuses(checks) == {"sdf_files": "fail"} and codes(checks) == {"MESH_MISSING"}
    text = (folder / "model.sdf").read_text().replace("meshes/cube_mm.stl",
                                                      "package://ur/cube.stl", 1)
    (folder / "model.sdf").write_text(text)
    assert "ASSET_PATH_NOT_RELATIVE" in codes(gazebo_model.verify(folder, "files"))


def test_without_gazebo_every_runtime_check_is_not_run(bundle, tmp_path, monkeypatch):
    folder = export(bundle, tmp_path)
    monkeypatch.setenv("RDSA_GAZEBO_PYTHON", str(tmp_path / "no-python"))
    checks = gazebo_model.verify(folder, "simulation")
    assert statuses(checks) == {"sdf_files": "pass", "gz_load": "not_run",
                                "gz_inventory": "not_run", "gz_scale": "not_run",
                                "gz_poses": "not_run", "gz_simulation": "not_run"}
    assert gazebo_model.runtime()[0].version is None


def _cube_obj(normals: bool) -> str:
    h = 50
    corners = [(x, y, z) for x in (-h, h) for y in (-h, h) for z in (-h, h)]
    faces = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1),
             (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4), (1, 5, 7), (1, 7, 3)]
    lines = [f"v {x} {y} {z}" for x, y, z in corners]
    lines += ["vn 0 0 1"] if normals else []
    # the top as one quad with negative indices and texture slots, as OBJ allows
    lines += [f"f {a + 1} {b + 1} {c + 1}" for a, b, c in faces[:-2]]
    lines += ["f -7/1 -3/2 -1/3 -5/4"]
    return "\n".join(lines) + "\n"


def test_collision_meshes_without_normals_get_a_copy_with_them(tmp_path):
    from sim_fixture import cube_dae

    folder = tmp_path / "m"
    folder.mkdir()
    (folder / "plain.obj").write_text(_cube_obj(False))
    (folder / "normals.obj").write_text(_cube_obj(True))
    (folder / "cube.stl").write_bytes(cube_stl())  # Gazebo's STL reader makes normals
    (folder / "broken.obj").write_text("v 0 0 0\nf 1 x 2\n")
    (folder / "outside.obj").write_text("v 0 0 0\nf 1 2 3\n")
    (folder / "shaded.dae").write_text(cube_dae().replace(
        '<input semantic="VERTEX"', '<input semantic="NORMAL" source="#n" offset="0"/>'
        '<input semantic="VERTEX"'))
    plain = sdf._triangles_without_normals(folder / "plain.obj")
    assert len(plain) == 12 and plain[-2:] == [
        ((-50.0, -50.0, 50.0), (50.0, -50.0, 50.0), (50.0, 50.0, 50.0)),
        ((-50.0, -50.0, 50.0), (50.0, 50.0, 50.0), (-50.0, 50.0, 50.0))]
    assert sdf._triangles_without_normals(folder / "normals.obj") is None
    for name in ("cube.stl", "broken.obj", "outside.obj", "shaded.dae"):
        assert sdf._triangles_without_normals(folder / name) is None, name
    text = sdf._obj_with_normals([((0, 0, 0), (1, 0, 0), (0, 1, 0))], "a")
    assert "vn 0 0 1" in text and "f 1//1 2//1 3//1" in text
    degenerate = sdf._obj_with_normals([((0, 0, 0), (0, 0, 0), (0, 0, 0))], "a")
    assert "vn 0 0 1" in degenerate


def test_a_dae_without_normals_is_copied_in_metres(tmp_path):
    pytest.importorskip("trimesh")
    pytest.importorskip("collada")
    from sim_fixture import cube_dae

    (tmp_path / "bare.dae").write_text(cube_dae())  # 100 mm, unit 0.001, no NORMAL input
    triangles = sdf._triangles_without_normals(tmp_path / "bare.dae")
    assert len(triangles) == 12
    assert max(abs(v) for t in triangles for p in t for v in p) == pytest.approx(0.05)


def test_without_the_mesh_reader_a_bare_dae_is_kept_with_an_assumption(bundle, tmp_path,
                                                                       monkeypatch):
    from sim_fixture import cube_dae

    (bundle / "meshes" / "cube.dae").write_text(cube_dae())
    monkeypatch.setattr(sdf, "_dae_triangles", lambda path: None)
    urdf = FIXTURE.replace('<collision><geometry><mesh filename="meshes/cube_mm.stl"',
                           '<collision><geometry><mesh filename="meshes/cube.dae"', 1)
    folder = export(bundle, tmp_path, urdf)
    root = ET.parse(folder / "model.sdf").getroot()
    assert "meshes/cube.dae" in [m.text for m in root.iter("uri")]
    manifest = json.loads((folder / "gazebo.json").read_text())
    assert any("cube.dae has no normals" in a for a in manifest["assumptions"])


# In Gazebo Harmonic ---------------------------------------------------------------------------


@gazebo
def test_the_moved_model_loads_spawns_and_matches_the_urdf(bundle, tmp_path):
    folder = export(bundle, tmp_path / "made")
    moved = tmp_path / "elsewhere" / "fixture"
    moved.parent.mkdir()
    shutil.move(folder, moved)
    shutil.rmtree(bundle)
    report: dict = {}
    checks = gazebo_model.verify(moved, "simulation", report=report)
    assert statuses(checks) == dict.fromkeys(gazebo_model.LEVELS["simulation"], "pass"), checks
    assert "MIMIC_NOT_ENFORCED" in codes(checks, "gz_load")  # Gazebo says so, as a warning
    assert report["versions"]["gz-sim"] and report["digest"].startswith("sha256:")
    assert report["parity"]["worst"]["position_m"] < 1e-9
    assert set(report["inventory"]["frames"]) == {"spacer", "tcp"}


@gazebo
def test_a_dropped_frame_inertial_or_scale_is_named(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    text = (folder / "model.sdf").read_text()
    broken = re.sub(r'<frame name="spacer".*?</frame>', "", text, flags=re.S)
    broken = broken.replace('relative_to="spacer"', 'relative_to="pedestal"')
    broken = re.sub(r'(<link name="finger_a">\s*<pose[^>]*>[^<]*</pose>)\s*<inertial>.*?'
                    r'</inertial>', r"\1", broken, flags=re.S)
    broken = broken.replace("<scale>0.001 0.001 0.001</scale>", "<scale>1 1 1</scale>")
    (folder / "model.sdf").write_text(broken)
    checks = gazebo_model.verify(folder, "load")
    found = statuses(checks)
    assert found["gz_inventory"] == "fail" and found["gz_scale"] == "fail"
    by_code = {(d.code, d.entity) for c in checks for d in c.diagnostics}
    assert {("FRAME_MISSING", "spacer"), ("INERTIAL_MISSING", "finger_a"),
            ("GEOMETRY_SCALE_MISMATCH", "arm")} <= by_code


@gazebo
def test_a_reversed_axis_is_right_at_zero_and_named_when_it_moves(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    text = (folder / "model.sdf").read_text()
    (folder / "model.sdf").write_text(text.replace("<xyz>0 -1 0</xyz>", "<xyz>0 1 0</xyz>"))
    gazebo_json = json.loads((folder / "gazebo.json").read_text())
    gazebo_json["joints"]["shoulder"]["axis"] = [0, 1, 0]  # the manifest agrees with the file
    (folder / "gazebo.json").write_text(json.dumps(gazebo_json))
    checks = gazebo_model.verify(folder, "kinematics")
    poses = next(c for c in checks if c.id == "gz_poses")
    assert poses.status == "fail"
    assert ("JOINT_DIRECTION_REVERSED", "shoulder") in {(d.code, d.entity)
                                                       for d in poses.diagnostics}


@gazebo
def test_a_mimic_offset_past_a_limit_is_named(bundle, tmp_path):
    folder = export(bundle, tmp_path, urdf=URDF)  # upper limit 0, offset 0.1
    checks = gazebo_model.verify(folder, "kinematics")
    poses = next(c for c in checks if c.id == "gz_poses")
    assert poses.status == "fail"
    assert ("JOINT_VALUE_OUTSIDE_LIMITS", "finger_b_joint") in {
        (d.code, d.entity) for d in poses.diagnostics}


@gazebo
def test_a_mesh_gazebo_cannot_read_fails_the_load(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    (folder / "meshes" / "cube_mm.stl").write_bytes(b"not a mesh")
    checks = gazebo_model.verify(folder, "load")
    assert statuses(checks)["gz_load"] == "fail" or statuses(checks)["gz_scale"] == "fail"


@gazebo
def test_a_run_that_does_not_finish_is_stopped(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    checks = gazebo_model.verify(folder, "kinematics", timeout_s=0.01)
    load = next(c for c in checks if c.id == "gz_load")
    assert load.status == "fail" and load.diagnostics[0].code == "GAZEBO_RUN_FAILED"
    assert "did not finish" in load.diagnostics[0].message
    assert statuses(checks)["gz_poses"] == "not_run"


def test_the_files_check_names_a_bad_config_and_a_file_outside(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    with pytest.raises(ValueError):
        gazebo_model.verify(folder, "compile")
    assert gazebo_model.folder_of(tmp_path) == folder  # the parent of one model is enough
    (folder / "model.config").write_text("<model><sdf>other.sdf</sdf></model>")
    text = (folder / "model.sdf").read_text().replace("meshes/cube_mm.stl", "../cube.stl", 1)
    (folder / "model.sdf").write_text(text)
    assert {"MODEL_CONFIG_INVALID", "ASSET_OUTSIDE_ARTIFACT"} <= codes(
        gazebo_model.verify(folder, "files"))
    (folder / "model.config").unlink()
    (folder / "model.sdf").unlink()
    assert {"MODEL_CONFIG_MISSING", "ARTIFACT_NOT_FOUND"} <= codes(
        gazebo_model.verify(folder, "files"))
    (folder / "gazebo.json").unlink()
    assert codes(gazebo_model.verify(folder, "simulation")) == {"ARTIFACT_NOT_FOUND"}


@gazebo
def test_a_changed_mass_limit_or_mimic_is_named(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    text = (folder / "model.sdf").read_text()
    text = text.replace("<mass>2</mass>", "<mass>3</mass>", 1)  # the arm
    text = text.replace("<upper>0.1</upper>", "<upper>0.2</upper>", 1)  # the slide
    text = re.sub(r"<mimic .*?</mimic>", "", text, flags=re.S)
    (folder / "model.sdf").write_text(text)
    manifest = json.loads((folder / "gazebo.json").read_text())
    manifest["joints"]["pedestal_joint"]["mount"] = False
    manifest["joints"]["shoulder"]["axis"] = [0, 0, 1]
    (folder / "gazebo.json").write_text(json.dumps(manifest))
    checks = gazebo_model.verify(folder, "load")
    found = {(d.code, d.entity) for d in next(c for c in checks
                                              if c.id == "gz_inventory").diagnostics}
    assert {("INERTIAL_MISMATCH", "arm"), ("JOINT_LIMIT_MISMATCH", "slide"),
            ("MIMIC_MISSING", "finger_b_joint"), ("JOINT_AXIS_MISMATCH", "shoulder"),
            ("MOUNT_MISSING", "fixture")} <= found


@gazebo
def test_an_invalid_model_is_named_by_libsdformat(bundle, tmp_path):
    folder = export(bundle, tmp_path)
    text = (folder / "model.sdf").read_text()
    (folder / "model.sdf").write_text(text.replace("<parent>pedestal</parent>",
                                                   "<parent>nowhere</parent>", 1))
    checks = gazebo_model.verify(folder, "simulation")
    load = next(c for c in checks if c.id == "gz_load")
    assert load.status == "fail" and "SDF_INVALID" in {d.code for d in load.diagnostics}


@gazebo
def test_primitives_and_a_missing_reference(bundle, tmp_path):
    shapes = FIXTURE.replace(
        '<link name="slider"><inertial><mass value="0.5"/>',
        '<link name="slider"><collision><geometry><sphere radius="0.03"/></geometry>'
        '</collision><collision><origin xyz="0 0 0.1" rpy="0 1.5708 0"/><geometry>'
        '<cylinder radius="0.02" length="0.1"/></geometry></collision>'
        '<inertial><mass value="0.5"/>')
    folder = export(bundle, tmp_path, urdf=shapes)
    checks = gazebo_model.verify(folder, "load")
    assert statuses(checks)["gz_scale"] == "pass", checks
    (folder / "reference" / "fixture.urdf").unlink()
    checks = gazebo_model.verify(folder, "kinematics")
    assert statuses(checks)["gz_poses"] == "fail"
    assert "REFERENCE_MISSING" in codes(checks, "gz_poses")


TOUCHING = """<robot name="touching">
  <link name="world"/>
  <joint name="mount" type="fixed"><parent link="world"/><child link="a"/></joint>
  <link name="a"><inertial><mass value="1"/>
    <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/></inertial>
    <collision><geometry><mesh filename="meshes/cube.obj" scale="0.001 0.001 0.001"/>
    </geometry></collision></link>
  <joint name="j" type="revolute"><parent link="a"/><child link="b"/><origin xyz="0 0 0.05"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <link name="b"><inertial><mass value="1"/>
    <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/></inertial>
    <collision><geometry><mesh filename="meshes/cube.obj" scale="0.001 0.001 0.001"/>
    </geometry></collision></link>
  <joint name="k" type="revolute"><parent link="b"/><child link="c"/><origin xyz="0 0 0.05"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <link name="c"><inertial><mass value="1"/>
    <inertia ixx="0.01" ixy="0" ixz="0" iyy="0.01" iyz="0" izz="0.01"/></inertial>
    <collision><geometry><mesh filename="meshes/cube.obj" scale="0.001 0.001 0.001"/>
    </geometry></collision></link>
</robot>
"""


@gazebo
def test_links_whose_obj_collisions_touch_step_in_gazebo(bundle, tmp_path):
    """#568: Gazebo's own OBJ reader gives no normals for an OBJ without vn lines, DART drops
    such a collision mesh, and two of them that touch abort the simulator. The copy with
    normals is used instead."""
    (bundle / "meshes" / "cube.obj").write_text(_cube_obj(False))
    sdf.write(read_urdf(TOUCHING), bundle, tmp_path / "touching", "touching",
              reference=TOUCHING)
    result, log, problem = gazebo_model.run(
        tmp_path / "touching", "touching", [{"label": "zero", "values": {"j": 0.0, "k": 0.0}}],
        None, steps=5)
    assert result is not None and not problem, log[-2000:]
    assert "does not have a normal count" not in log
    assert set(result["kinematics"]["boxes"]) == {"a", "b", "c"}
    assert "meshes/cube.collision.obj" in (tmp_path / "touching" / "model.sdf").read_text()


def test_an_obj_collision_without_normals_points_at_the_copy(bundle, tmp_path):
    (bundle / "meshes" / "cube.obj").write_text(_cube_obj(False))
    urdf = FIXTURE.replace('<collision><geometry><mesh filename="meshes/cube_mm.stl"',
                           '<collision><geometry><mesh filename="meshes/cube.obj"', 1)
    folder = export(bundle, tmp_path, urdf)
    uris = [m.text for m in ET.parse(folder / "model.sdf").getroot().iter("uri")]
    assert "meshes/cube.collision.obj" in uris and "meshes/cube.obj" not in uris
    assert (folder / "meshes" / "cube.obj").read_text() == _cube_obj(False)  # kept as it was
    derived = (folder / "meshes" / "cube.collision.obj").read_text().splitlines()
    assert sum(line.startswith("v ") for line in derived) == 36
    assert sum(line.startswith("vn ") for line in derived) == 12
    manifest = json.loads((folder / "gazebo.json").read_text())
    assert {"source": "meshes/cube.obj", "file": "meshes/cube.collision.obj", "format": "obj",
            "role": "collision", "derived_from": "meshes/cube.obj",
            "reason": "Gazebo drops collision meshes without normals"} in manifest["meshes"]
