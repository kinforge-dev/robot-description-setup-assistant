"""glTF and GLB scenes for viewers (#261): written with the standard library, checked from their
own files, and, with rdsa/requirements-sim.txt, reopened by trimesh. Every expected pose here is
worked out by hand from mesh_fixtures.ARM, not by the exporter's kinematics."""
from __future__ import annotations

import json
import math
import shutil
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from mesh_fixtures import ARM, arm_files, cube_dae, cube_stl
from rdsa.contracts.diagnostics import DiagnosticError, overall
from rdsa.export import gltf
from rdsa.export.portable import License
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob
from rdsa.targets.builtin import default_registry
from rdsa.verify import gltf_scene

POSE = {"shoulder": 0.5, "wrist_joint": 1.0, "finger_a_joint": 0.3}


def packaged(urdf: str, package: str = "acme") -> str:
    return urdf.replace('filename="meshes/', f'filename="package://{package}/meshes/')


def source_of(tmp_path: Path, urdf: str, files: dict[str, bytes], restricted=()):
    """A model source whose package files are in tmp_path/share, licensed BSD unless listed."""
    share = tmp_path / "share"
    for path, data in files.items():
        file = share / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    (share / "acme").mkdir(parents=True, exist_ok=True)
    (share / "acme" / "LICENSE").write_text("BSD-3-Clause")

    def resolve(package: str, relative: str) -> Path | None:
        found = share / package / relative
        return found if found.is_file() else None

    def licenses(package: str, file: Path) -> License:
        if package in restricted:
            return License(False, f"{package} has terms of its own")
        return License(True, "BSD", (("licenses/acme/LICENSE", share / "acme" / "LICENSE"),))

    return SimpleNamespace(urdf=urdf, assembly=None, revision="r7", resolve=resolve,
                           licenses=licenses)


def export(tmp_path: Path, options: dict | None = None, urdf: str = ARM,
           files: dict[str, bytes] | None = None, restricted=(), out: str = "out"):
    urdf = packaged(urdf)
    registry = default_registry()
    files = files if files is not None else {f"acme/{k}": v for k, v in arm_files().items()}
    job = ExportJob(model=read_urdf(urdf, name="arm"), destination=tmp_path / out,
                    options=registry.options("gltf_scene", options or {}),
                    source=source_of(tmp_path, urdf, files, restricted))
    return registry.get("gltf_scene").export(job), tmp_path / out / "arm"


def statuses(checks):
    return {check.id: check.status for check in checks}


# Independent kinematics: rotation matrices by hand -----------------------------------------


def rx(a):
    c, s = math.cos(a), math.sin(a)
    return [[1, 0, 0], [0, c, -s], [0, s, c]]


def ry(a):
    c, s = math.cos(a), math.sin(a)
    return [[c, 0, s], [0, 1, 0], [-s, 0, c]]


def rz(a):
    c, s = math.cos(a), math.sin(a)
    return [[c, -s, 0], [s, c, 0], [0, 0, 1]]


def mm(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def mv(a, v):
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def chain(steps):
    r, p = [[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0.0, 0.0, 0.0]
    for rotation, offset in steps:
        p = [p[i] + mv(r, offset)[i] for i in range(3)]
        r = mm(r, rotation)
    return r, p


def expected_tcp(shoulder: float, wrist: float):
    # world -> pedestal (0.1 0 0.6, yaw 0.3) -> upper (0 0 0.6, roll 0.2, then about 0 -1 0)
    # -> wrist (0.4 0 0, pitch pi/2, then about z) -> tcp (0.12 0.01 -0.02)
    return chain([(rz(0.3), [0.1, 0, 0.6]), (rx(0.2), [0, 0, 0.6]), (ry(-shoulder), [0, 0, 0]),
                  (ry(math.pi / 2), [0.4, 0, 0]), (rz(wrist), [0, 0, 0]),
                  ([[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0.12, 0.01, -0.02])])


# Export --------------------------------------------------------------------------------------


def test_a_glb_holds_everything_and_still_checks_when_moved_alone(tmp_path):
    output, folder = export(tmp_path, {"pose": POSE})
    assert output.entry == "arm/arm.glb"
    assert "arm/licenses/acme/LICENSE" in output.files
    alone = tmp_path / "elsewhere"
    alone.mkdir()
    shutil.copy(folder / "arm.glb", alone / "moved.glb")  # no sidecar, no licenses beside it
    checks = gltf_scene.verify(alone / "moved.glb", "generated")
    assert statuses(checks) == {"gltf_structure": "pass", "gltf_frames": "pass"}, checks
    assert "no other file" in checks[0].summary
    document, _buffers, needed = gltf_scene.read(alone / "moved.glb")
    assert needed == [] and "uri" not in document["buffers"][0]
    rdsa = document["asset"]["extras"]["rdsa"]
    assert rdsa["scope"] == "visualization" and rdsa["revision"] == "r7"
    assert rdsa["licenses"] == ["licenses/acme/LICENSE"]


def test_a_gltf_folder_resolves_its_buffer_after_a_move_and_not_without_it(tmp_path):
    _output, folder = export(tmp_path, {"container": "gltf", "pose": POSE})
    moved = tmp_path / "moved here" / "scene"
    shutil.copytree(folder, moved)
    checks = gltf_scene.verify(moved, "generated")
    assert overall(checks) == "pass", checks
    document = json.loads((moved / "arm.gltf").read_text())
    assert document["buffers"][0]["uri"] == "arm.bin"
    (moved / "arm.bin").unlink()
    broken = gltf_scene.verify(moved, "generated")
    assert broken[0].status == "fail"
    assert broken[0].diagnostics[0].code == "GLTF_REFERENCE_MISSING"


def test_an_offset_pedestal_and_a_turned_wrist_keep_the_tcp(tmp_path):
    _output, folder = export(tmp_path, {"pose": POSE})
    frames = json.loads((folder / "arm.frames.json").read_text())
    r, p = expected_tcp(POSE["shoulder"], POSE["wrist_joint"])
    pose = frames["links"]["tcp"]["pose_m"]
    assert pose[:3] == pytest.approx(p, abs=1e-12)
    assert pose[3:] == pytest.approx([v for row in r for v in row], abs=1e-12)
    # The same from the file's own node transforms, back in the model's axes.
    document, _buffers, _needed = gltf_scene.read(folder / "arm.glb")
    worlds = gltf_scene.world_matrices(document)
    tcp = gltf_scene.as_pose(worlds[frames["links"]["tcp"]["node_index"]])
    assert tcp[:3] == pytest.approx(p, abs=1e-12)
    # glTF is +Y up: model +Z is glTF +Y, model +Y is glTF -Z.
    root = document["nodes"][document["scenes"][0]["nodes"][0]]
    assert root["name"] == "arm"
    assert root["rotation"] == pytest.approx([-math.sqrt(0.5), 0, 0, math.sqrt(0.5)])
    assert frames["joints"]["finger_b_joint"]["value"] == pytest.approx(-0.3 + 0.1)


def test_a_100_mm_dae_and_two_meshes_of_the_same_name_keep_their_sizes(tmp_path):
    _output, folder = export(tmp_path, {"collision": True})
    document, _buffers, _needed = gltf_scene.read(folder / "arm.glb")
    meshes = {mesh["name"]: mesh for mesh in document["meshes"]}
    assert {"meshes/acme/meshes/cube.dae", "meshes/acme/meshes/a/part.stl",
            "meshes/acme/meshes/b/part.stl"} <= set(meshes)

    def extent(name):
        accessor = document["accessors"][meshes[name]["primitives"][0]["attributes"]["POSITION"]]
        return [h - lo for lo, h in zip(accessor["min"], accessor["max"], strict=True)]

    assert extent("meshes/acme/meshes/cube.dae") == pytest.approx([0.1] * 3, abs=1e-7)  # m
    assert extent("meshes/acme/meshes/a/part.stl") == pytest.approx([100.0] * 3)  # file units
    assert extent("meshes/acme/meshes/b/part.stl") == pytest.approx([20.0] * 3)
    nodes = {node["name"]: node for node in document["nodes"]}
    assert nodes["wrist/visual/0"]["scale"] == [0.001, 0.002, 0.001]
    assert nodes["upper/collision/0"]["scale"] == [0.001, 0.001, 0.001]
    frames = json.loads((folder / "arm.frames.json").read_text())
    wrist = next(g for g in frames["geometry"] if g["node"] == "wrist/visual/0")
    # By hand: the wrist frame at zero, the 0.05 m visual offset, a 20 mm cube with y doubled.
    r, p = chain([(rz(0.3), [0.1, 0, 0.6]), (rx(0.2), [0, 0, 0.6]),
                  (ry(math.pi / 2), [0.4, 0, 0])])
    corners = [[p[i] + mv(r, [0.05 + x, y, z])[i] for i in range(3)]
               for x in (-0.01, 0.01) for y in (-0.02, 0.02) for z in (-0.01, 0.01)]
    low, high = wrist["bounds_m"]
    assert low == pytest.approx([min(c[i] for c in corners) for i in range(3)], abs=1e-9)
    assert high == pytest.approx([max(c[i] for c in corners) for i in range(3)], abs=1e-9)
    assert frames["meshes"]["meshes/acme/meshes/cube.dae"]["unit_m"] == 0.001


def test_collision_stays_out_unless_asked_and_then_is_a_separate_overlay(tmp_path):
    _output, plain = export(tmp_path, {}, out="plain")
    names = [n["name"] for n in gltf_scene.read(plain / "arm.glb")[0]["nodes"]]
    assert not any("/collision/" in name for name in names)
    _output, overlay = export(tmp_path, {"collision": True}, out="overlay")
    document = gltf_scene.read(overlay / "arm.glb")[0]
    collision = [n for n in document["nodes"] if "/collision/" in n["name"]]
    assert {n["extras"]["rdsa"]["role"] for n in collision} == {"collision"}
    material = document["materials"][document["meshes"][collision[0]["mesh"]]["primitives"][0]
                                     ["material"]]
    assert material["name"] == "rdsa_collision" and material["alphaMode"] == "BLEND"
    assert document["asset"]["extras"]["rdsa"]["collision_overlay"] is True


def test_the_capability_and_report_say_visualization_only(tmp_path):
    registry = default_registry()
    entry = next(t for t in registry.capabilities() if t["id"] == "gltf_scene")
    assert "visualization only" in entry["title"]
    assert entry["verify"]["generated"]["available"] is True
    preflight = registry.preflight(read_urdf(packaged(ARM)), "gltf_scene")
    assert preflight.ok, preflight.blocked  # masses and joints are mapped as data, not dropped
    kinds = {loss.feature: loss.kind for loss in preflight.losses}
    assert kinds["inertial"] == "mapped" and kinds["joint.revolute"] == "mapped"
    output, folder = export(tmp_path)
    assert any("Visualization only" in a for a in output.assumptions)
    frames = json.loads((folder / "arm.frames.json").read_text())
    assert "collision model" in frames["not"] and frames["pose"] == "reference"


def test_a_restricted_mesh_never_enters_the_scene(tmp_path):
    urdf = ARM.replace('filename="meshes/cube.dae"',
                       'filename="package://closed/meshes/arm.dae"')
    files = {**{f"acme/{k}": v for k, v in arm_files().items()},
             "closed/meshes/arm.dae": cube_dae().encode()}
    # An optimized copy of the restricted mesh, as tools/optimize_meshes.py writes one: the
    # export reads only the bundle, so it cannot slip in.
    (tmp_path / "meshes-opt" / "closed" / "meshes").mkdir(parents=True)
    (tmp_path / "meshes-opt" / "closed" / "meshes" / "arm.glb").write_bytes(b"glTF optimized")
    with pytest.raises(DiagnosticError) as error:
        export(tmp_path, {}, urdf=urdf, files=files, restricted=("closed",))
    assert error.value.diagnostics[0].code == "ASSET_NOT_REDISTRIBUTABLE"
    assert not (tmp_path / "out").exists()


def test_a_restricted_collision_mesh_is_left_out_with_the_overlay_off(tmp_path):
    urdf = ARM.replace('filename="meshes/a/part.stl"', 'filename="package://closed/c.stl"')
    secret = cube_stl(99.0)
    files = {**{f"acme/{k}": v for k, v in arm_files().items()}, "closed/c.stl": secret}
    output, folder = export(tmp_path, {}, urdf=urdf, files=files, restricted=("closed",))
    assert all(secret not in (tmp_path / "out" / f).read_bytes() for f in output.files)
    with pytest.raises(DiagnosticError) as error:
        export(tmp_path, {"collision": True}, urdf=urdf, files=files, restricted=("closed",),
               out="with")
    assert error.value.diagnostics[0].code == "ASSET_NOT_REDISTRIBUTABLE"


def test_an_unavailable_texture_is_a_loss_not_a_failure(tmp_path):
    files = {f"acme/{k}": v for k, v in arm_files().items()}
    files["acme/meshes/cube.dae"] = cube_dae(texture="skin.png").encode()
    output, _folder = export(tmp_path, {}, files=files)
    texture = [loss for loss in output.losses if loss.feature == "material.texture"]
    assert any("not available" in (loss.detail or "") for loss in texture)
    assert not any(loss.feature == "material.mesh_color" for loss in output.losses)
    document = gltf_scene.read(_folder / "arm.glb")[0]
    blue = next(m for m in document["materials"] if m["name"].startswith("dae:"))
    assert blue["pbrMetallicRoughness"]["baseColorFactor"] == [0.0, 0.0, 1.0, 1.0]


def test_a_dae_of_several_colours_loses_them_by_name(tmp_path):
    files = {f"acme/{k}": v for k, v in arm_files().items()}
    two = cube_dae().replace("</library_effects>", '<effect id="r"><profile_COMMON><technique '
                             'sid="c"><phong><diffuse><color>1 0 0 1</color></diffuse></phong>'
                             "</technique></profile_COMMON></effect></library_effects>")
    files["acme/meshes/cube.dae"] = two.encode()
    output, _folder = export(tmp_path, {}, files=files)
    assert [loss.source_entities for loss in output.losses
            if loss.feature == "material.mesh_color"] == [("meshes/acme/meshes/cube.dae",)]


@pytest.mark.parametrize(("pose", "code"), [
    ({"shoulder": 2.5}, "GLTF_POSE_OUT_OF_LIMITS"),
    ({"finger_b_joint": 0.1}, "GLTF_POSE_JOINT_MIMIC"),
    ({"tcp_joint": 0.0}, "GLTF_POSE_JOINT_UNKNOWN"),
    ({"elbow": 0.0}, "GLTF_POSE_JOINT_UNKNOWN"),
])
def test_a_pose_outside_the_model_is_refused_before_writing(tmp_path, pose, code):
    with pytest.raises(DiagnosticError) as error:
        export(tmp_path, {"pose": pose})
    assert error.value.diagnostics[0].code == code
    assert not (tmp_path / "out").exists()


def test_unknown_options_are_refused():
    with pytest.raises(DiagnosticError) as error:
        default_registry().options("gltf_scene", {"physics": True})
    assert error.value.diagnostics[0].code == "TARGET_OPTIONS_INVALID"


# Checks of a wrong scene ---------------------------------------------------------------------


def test_a_moved_node_fails_the_frames(tmp_path):
    _output, folder = export(tmp_path, {"container": "gltf", "pose": POSE})
    document = json.loads((folder / "arm.gltf").read_text())
    upper = next(n for n in document["nodes"] if n["name"] == "upper")
    upper["translation"] = [v + 0.001 for v in upper.get("translation", [0, 0, 0])]
    (folder / "arm.gltf").write_text(json.dumps(document))
    checks = gltf_scene.verify(folder, "generated")
    assert statuses(checks) == {"gltf_structure": "pass", "gltf_frames": "fail"}
    assert {d.code for d in checks[1].diagnostics} >= {"GLTF_POSE_MISMATCH"}
    assert "upper" in {d.entity for d in checks[1].diagnostics}


def test_a_changed_colour_a_physics_extension_or_no_scope_fails_the_structure(tmp_path):
    _output, folder = export(tmp_path, {"container": "gltf"})
    document = json.loads((folder / "arm.gltf").read_text())
    document["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"] = [0, 0, 1, 1]
    document["extensionsUsed"] = ["KHR_physics_rigid_bodies"]
    del document["asset"]["extras"]["rdsa"]["scope"]
    (folder / "arm.gltf").write_text(json.dumps(document))
    codes = {d.code for d in gltf_scene.verify(folder, "generated")[0].diagnostics}
    assert {"GLTF_MATERIAL_MISMATCH", "GLTF_PHYSICS_PRESENT", "GLTF_SCOPE_MISSING"} <= codes


def test_a_buffer_outside_the_folder_or_a_glb_with_a_reference_is_refused(tmp_path):
    _output, folder = export(tmp_path, {"container": "gltf"})
    document = json.loads((folder / "arm.gltf").read_text())
    document["buffers"][0]["uri"] = "../arm.bin"
    (folder / "arm.gltf").write_text(json.dumps(document))
    assert gltf_scene.verify(folder, "generated")[0].diagnostics[0].code \
        == "GLTF_REFERENCE_OUTSIDE"
    document["buffers"][0]["uri"] = "arm.bin"
    data = gltf.glb(document, b"")
    (tmp_path / "ref.glb").write_bytes(data)
    assert gltf_scene.verify(tmp_path / "ref.glb", "generated")[0].diagnostics[0].code \
        == "GLTF_EXTERNAL_FILE"


def test_a_file_that_is_not_a_scene_fails_by_name(tmp_path):
    (tmp_path / "x.glb").write_bytes(b"nope" + struct.pack("<II", 2, 12))
    assert gltf_scene.verify(tmp_path / "x.glb", "generated")[0].diagnostics[0].code \
        == "GLTF_MALFORMED"
    empty = tmp_path / "empty"
    empty.mkdir()
    assert gltf_scene.verify(empty, "generated")[0].diagnostics[0].code == "ARTIFACT_NOT_FOUND"
    with pytest.raises(ValueError):
        gltf_scene.verify(empty, "runtime")


def test_without_trimesh_the_reload_is_not_run(tmp_path, monkeypatch):
    import builtins

    _output, folder = export(tmp_path)
    real = builtins.__import__

    def without(name, *args, **kwargs):
        if name == "trimesh":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without)
    checks = gltf_scene.verify(folder, "reload")
    assert statuses(checks) == {"gltf_reload": "not_run"}
    assert gltf_scene.runtime()[0].version is None


# The independent loader ----------------------------------------------------------------------


@pytest.mark.parametrize("container", ["glb", "gltf"])
def test_trimesh_reopens_the_scene_with_the_same_poses_bounds_and_colours(tmp_path, container):
    pytest.importorskip("trimesh")
    _output, folder = export(tmp_path, {"container": container, "pose": POSE,
                                        "collision": True})
    checks = gltf_scene.verify(folder, "reload")
    assert statuses(checks) == {"gltf_reload": "pass"}, checks
    assert "trimesh" in checks[0].summary


def test_trimesh_sees_a_moved_node(tmp_path):
    pytest.importorskip("trimesh")
    _output, folder = export(tmp_path, {"container": "gltf", "pose": POSE})
    document = json.loads((folder / "arm.gltf").read_text())
    wrist = next(n for n in document["nodes"] if n["name"] == "wrist")
    wrist["translation"] = [0.0, 0.0, 0.0]
    (folder / "arm.gltf").write_text(json.dumps(document))
    checks = gltf_scene.verify(folder, "reload")
    assert checks[0].status == "fail"
    assert "GLTF_POSE_MISMATCH" in {d.code for d in checks[0].diagnostics}


def test_trimesh_sees_a_changed_colour_and_an_unreadable_file(tmp_path):
    pytest.importorskip("trimesh")
    _output, folder = export(tmp_path, {"container": "gltf"})
    document = json.loads((folder / "arm.gltf").read_text())
    document["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"] = [0, 0, 1, 1]
    document["meshes"].append(dict(document["meshes"][0], name="extra"))
    (folder / "arm.gltf").write_text(json.dumps(document))
    codes = {d.code for d in gltf_scene.verify(folder, "reload")[0].diagnostics}
    assert "GLTF_MATERIAL_MISMATCH" in codes
    (tmp_path / "bad.glb").write_bytes(b"glTF" + b"\0" * 40)
    from rdsa.verify import gltf_reload

    broken = gltf_reload.check(tmp_path / "bad.glb", {"links": {}})
    assert broken.status == "fail" and broken.diagnostics[0].code == "GLTF_RELOAD_FAILED"
