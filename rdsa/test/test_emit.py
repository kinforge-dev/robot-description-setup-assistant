"""URDF and xacro of an approved component (#297, #299). xacro from PyPI or ROS, if installed."""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from rdsa.authoring import emit
from rdsa.authoring import gripper as G
from rdsa.authoring.frames import frame_pose, position
from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.spec import Transform
from rdsa.resolve import link_poses, read_urdf

ROOT = Path(__file__).resolve().parents[2]
ARM = ROOT / "schemas" / "examples" / "robot-definition" / "two_link_arm.yaml"
TCP = Transform(translation_m=(0.0, 0.0, 0.15), rpy_rad=(0.0, 0.0, 0.0))


def arm(**change) -> D.Component:
    definition, _ = D.load_file(ARM)
    assert definition is not None
    document = definition.dump()
    document["links"][1]["geometry"][0]["mesh"]["unit"] = "mm"
    document["links"][1]["inertial"] = {
        "mass_kg": 1.25, "center_of_mass": {"translation_m": [0.1, 0, 0], "rpy_rad": [0, 0, 0]},
        "inertia": {"ixx": 1e-9, "ixy": 0, "ixz": 0, "iyy": 2e-9, "iyz": 0, "izz": 2e-9}}
    for key, value in change.items():
        document[key] = value
    again, found = D.validate(document)
    assert again is not None, found
    return D.approve(again, "urdf")


def jaws() -> D.Component:
    definition, _ = G.parallel_jaws("jaws", closed_gap_m=0, open_gap_m=0.085, pad_height_m=0.12,
                                    palm_to_tcp=TCP, effort_n=100, velocity_m_s=0.1)
    assert definition is not None
    return D.approve(definition, "urdf")


def close(a, b, tol=1e-15) -> bool:
    return all(abs(x - y) <= tol for x, y in zip(a, b, strict=True))


def test_the_expanded_urdf_is_the_definition_at_full_precision():
    component = arm()
    urdf = emit.expanded_urdf(component)
    model = read_urdf(urdf)
    assert model.unsupported == ()
    j1 = model.joint("j1")
    source = component.definition.joint("j1")
    assert j1 is not None and source is not None and source.origin is not None
    assert j1.origin.xyz == source.origin.translation_m  # 0.1 exactly, not 0.1000001
    assert j1.axis == (0.0, 0.0, 1.0) and j1.limit.upper == math.pi  # type: ignore[union-attr]
    assert j1.limit.lower == 0.0  # type: ignore[union-attr]
    inertial = model.link("link1").inertial  # type: ignore[union-attr]
    assert inertial is not None and inertial.inertia[0] == 1e-9  # a tiny inertia stays itself
    mesh = model.link("link1").geometry[0]  # type: ignore[union-attr]
    assert mesh.scale == (0.001, 0.001, 0.001)
    assert mesh.uri == "package://rdsa_custom/meshes/two_link_arm/meshes/link1.stl"
    poses = link_poses(model)
    tool = frame_pose(component.definition, "tool")
    assert close(poses["tool"][:3], position(tool))  # the TCP is a link, where FK puts it


def test_the_mount_frame_hangs_the_root():
    component = arm(frames=[
        {"id": "mount", "role": "mount", "link": "base_link",
         "transform": {"translation_m": [0, 0, 0.02], "rpy_rad": [0, 0, math.pi / 2]}},
        {"id": "flange", "role": "flange", "link": "link1",
         "transform": {"translation_m": [0.2, 0, 0], "rpy_rad": [0, 0, 0]}}])
    poses = link_poses(read_urdf(emit.expanded_urdf(component)))
    # The mount is at the world origin: the base is 20 mm below it and turned back by 90 deg.
    assert close(poses["mount"][:3], (0, 0, 0))
    assert close(poses["base_link"][:3], (0, 0, -0.02), 1e-17)
    assert close(poses["base_link"][3:6], (0, 1, 0), 1e-15)  # first row of Rz(-90 deg)


def test_prefixes_keep_two_uses_apart_and_mimics_follow_the_prefix():
    component = jaws()
    left = read_urdf(emit.expanded_urdf(component, prefix="left_"))
    names = {link.name for link in left.links}
    assert {"left_palm", "left_finger_left", "left_pad_left", "left_tcp", "left_mount"} <= names
    assert left.joint("left_finger_right_joint").mimic.joint == "left_finger_left_joint"  # type: ignore
    plain = read_urdf(emit.expanded_urdf(component))
    assert not names & {link.name for link in plain.links} - {"world"}


@pytest.mark.parametrize("path", ["meshes/$(find evil)/x.stl", "../x.stl", "a b.stl",
                                  "meshes/${prefix}.stl"])
def test_strings_cannot_become_xacro_expressions(path):
    definition = arm().definition.dump()
    definition["links"][0]["geometry"][0]["mesh"]["path"] = path
    component = D.approve(D.validate(definition)[0], "urdf")  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError) as raised:
        emit.xacro_macro(component)
    assert raised.value.diagnostics[0].code == "DEFINITION_UNSAFE_PATH"
    with pytest.raises(DiagnosticError):
        emit.expanded_urdf(arm(), prefix="${x}")


def test_only_a_urdf_approved_component_is_written():
    definition = arm().definition
    with pytest.raises(DiagnosticError) as raised:
        emit.expanded_urdf(D.approve(definition, "kinematic"))
    assert raised.value.diagnostics[0].code == "TARGET_PROFILE_NOT_MET"


def semantic(urdf: str) -> dict:
    model = read_urdf(urdf)
    return {"links": sorted(link.model_dump_json(exclude={"instance"}) for link in model.links),
            "joints": sorted(j.model_dump_json(exclude={"trace"}) for j in model.joints)}


@pytest.mark.parametrize("prefix", ["", "left_"])
def test_xacro_expands_to_the_expanded_urdf(tmp_path, prefix):
    xacro = pytest.importorskip("xacro")
    for component in (arm(), jaws()):
        name = component.definition.id
        (tmp_path / f"{name}.macro.xacro").write_text(emit.xacro_macro(component),
                                                     encoding="utf-8")
        entry = tmp_path / f"{name}.urdf.xacro"
        origin = Transform(translation_m=(0.0, 0.0, 0.5), rpy_rad=(0.0, 0.0, 0.25))
        entry.write_text(emit.xacro_entry(component, f"{name}.macro.xacro", prefix=prefix,
                                          origin=origin), encoding="utf-8")
        expanded = xacro.process_file(str(entry)).toxml()
        assert semantic(expanded) == semantic(emit.expanded_urdf(component, prefix=prefix,
                                                                 origin=origin))


def test_the_macro_has_one_parameter_set():
    root = ET.fromstring(emit.xacro_macro(jaws()))
    macro = root[1] if root[0].tag is ET.Comment else root[0]
    assert macro.get("params") == "parent *origin prefix:='' mount_prefix:=''"
