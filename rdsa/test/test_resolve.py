"""ResolvedModel (#235). Without ROS, with the URDF that xacro gives for the request written out
here in short; test_resolve_ros.py resolves the real catalog parts where ROS is sourced."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest
from rdsa.assembly.semantics import differences, semantics
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.model import ResolvedModel
from rdsa.contracts.spec import validate
from rdsa.resolve import NOMINAL, override_inertial, read_urdf, resolve, to_semantics
from test_spec import REQUEST, ROOT, catalog  # noqa: F401  # catalog is a fixture

# What xacro makes of the request, in short: the pedestal macro as it is, a two-joint stand-in
# for the UR10e with its link names, and the gripper's base, a finger and a mimic finger.
EXPANDED = """<?xml version="1.0"?>
<robot name="ur10e_robotiq_2f85_pedestal_large">
  <link name="world"/>
  <joint name="pedestal_large_joint" type="fixed">
    <origin xyz="0 0 0" rpy="0 0 0"/><parent link="world"/><child link="pedestal_large"/>
  </joint>
  <link name="pedestal_large">
    <inertial><origin xyz="0 0 0.3" rpy="0 0 0"/><mass value="120"/>
      <inertia ixx="4.8" ixy="0" ixz="0" iyy="4.8" iyz="0" izz="2.4"/></inertial>
    <visual><origin xyz="0 0 0.30"/><geometry><cylinder radius="0.20" length="0.60"/></geometry>
      <material name="pedestal_large_steel"/></visual>
    <collision><origin xyz="0 0 0.30"/><geometry><cylinder radius="0.20" length="0.60"/>
      </geometry></collision>
  </link>
  <link name="mount_point"/>
  <joint name="mount_point_joint" type="fixed">
    <origin xyz="0 0 0.60" rpy="0 0 0"/><parent link="pedestal_large"/><child link="mount_point"/>
  </joint>
  <link name="ur10e_turn"/>
  <joint name="ur10e_turn_joint" type="fixed">
    <parent link="mount_point"/><child link="ur10e_turn"/><origin xyz="0.1 0 0" rpy="0 0 1.5708"/>
  </joint>
  <joint name="base_link-base_link_inertia" type="fixed">
    <parent link="ur10e_turn"/><child link="base_link_inertia"/>
    <origin xyz="0 0 0" rpy="0 0 3.141592653589793"/>
  </joint>
  <link name="base_link_inertia">
    <inertial><mass value="4"/><origin xyz="0 0 0"/>
      <inertia ixx="0.0061063308908" ixy="0" ixz="0" iyy="0.0061063308908" iyz="0"
        izz="0.01125"/></inertial>
    <visual><geometry>
      <mesh filename="package://ur_description/meshes/ur10e/visual/base.dae"/></geometry></visual>
    <collision><geometry>
      <mesh filename="package://ur_description/meshes/ur10e/collision/base.stl"/></geometry>
    </collision>
  </link>
  <joint name="shoulder_pan_joint" type="revolute">
    <parent link="base_link_inertia"/><child link="shoulder_link"/>
    <origin xyz="0 0 0.1807" rpy="0 0 0"/><axis xyz="0 0 1"/>
    <limit lower="-6.283185307179586" upper="6.283185307179586" effort="330.0"
      velocity="2.0943951023931953"/>
  </joint>
  <link name="shoulder_link"/>
  <joint name="flange-tool0" type="fixed">
    <parent link="shoulder_link"/><child link="tool0"/><origin xyz="0 0.2 0" rpy="0 0 0"/>
  </joint>
  <link name="tool0"/>
  <joint name="robotiq_85_base_joint" type="fixed">
    <parent link="tool0"/><child link="robotiq_85_base_link"/><origin xyz="0 0 0" rpy="0 0 0"/>
  </joint>
  <link name="robotiq_85_base_link">
    <inertial><mass value="0.255"/><origin xyz="0 0 0.0423"/>
      <inertia ixx="1e-9" ixy="0" ixz="0" iyy="0.000255" iyz="0" izz="0.000134"/></inertial>
  </link>
  <joint name="robotiq_85_left_knuckle_joint" type="revolute">
    <parent link="robotiq_85_base_link"/><child link="robotiq_85_left_knuckle_link"/>
    <origin xyz="0.0306 0 0.0549"/><axis xyz="0 -1 0"/>
    <limit lower="0.0" upper="0.8" effort="50" velocity="0.5"/>
  </joint>
  <link name="robotiq_85_left_knuckle_link"/>
  <joint name="robotiq_85_right_knuckle_joint" type="revolute">
    <parent link="robotiq_85_base_link"/><child link="robotiq_85_right_knuckle_link"/>
    <origin xyz="-0.0306 0 0.0549" rpy="0 0 3.141592653589793"/><axis xyz="0 -1 0"/>
    <limit lower="-0.8" upper="0.0" effort="50" velocity="0.5"/>
    <mimic joint="robotiq_85_left_knuckle_joint" multiplier="-1" offset="0"/>
  </joint>
  <link name="robotiq_85_right_knuckle_link"/>
  <link name="robotiq_2f85_tcp"/>
  <joint name="robotiq_2f85_tcp_joint" type="fixed">
    <parent link="tool0"/><child link="robotiq_2f85_tcp"/><origin xyz="0 0 0.149" rpy="0 0 0"/>
  </joint>
  <gazebo reference="tool0"><sensor name="ft" type="force_torque"/></gazebo>
</robot>
"""
DIGESTS = {"package://ur_description/meshes/ur10e/visual/base.dae": "1" * 64,
           "package://ur_description/meshes/ur10e/collision/base.stl": "2" * 64}


class Source:
    def __init__(self, commit: str) -> None:
        self.repository = "https://example.com/repo"
        self.commit = commit


def resolved(parts_catalog, urdf=EXPANDED, digests=None, request=REQUEST) -> ResolvedModel:
    spec, found = validate(request, parts_catalog)
    assert spec is not None, found
    return resolve(spec, parts_catalog, urdf=urdf, digests=dict(digests or DIGESTS),
                   sources=lambda package: Source("c" * 40), licenses=lambda _p: "BSD-3-Clause")


def close(a, b, tolerance=1e-12) -> bool:
    return all(abs(x - y) <= tolerance for x, y in zip(a, b, strict=True))


def test_the_same_inputs_give_the_same_model(parts_catalog):
    first, second = resolved(parts_catalog), resolved(parts_catalog)
    assert first.model_dump_json() == second.model_dump_json()
    assert first.identity.recipe_sha256 and first.identity.assets_sha256
    assert first.identity.urdf_sha256 != first.identity.assets_sha256


def test_a_changed_mesh_changes_the_assets_but_not_the_xml(parts_catalog):
    first = resolved(parts_catalog)
    edited = resolved(parts_catalog, digests={**DIGESTS, next(iter(DIGESTS)): "3" * 64})
    assert edited.identity.urdf_sha256 == first.identity.urdf_sha256
    assert edited.identity.assets_sha256 != first.identity.assets_sha256
    assert edited.snapshot != first.snapshot
    # A mesh that was not read leaves the assets unknown, not empty.
    unread = resolved(parts_catalog, digests={**DIGESTS, next(iter(DIGESTS)): None})
    assert unread.identity.assets_sha256 is None


def test_the_placement_keeps_full_precision(parts_catalog):
    model = resolved(parts_catalog)
    joint = model.joint("ur10e_turn_joint")
    assert joint is not None
    assert joint.origin.xyz == (0.1, 0.0, 0.0)
    assert joint.origin.rpy == (0.0, 0.0, math.pi / 2)  # not the 1.5708 of the xacro text
    assert joint.trace.provenance == "user"
    mount = model.frame("arm.mount")
    assert mount is not None and mount.link == "ur10e_turn"
    # x, y, z, then the rotation by rows: 0.6 m up, 0.1 m along x, turned by +90 degrees.
    assert close(mount.pose_at_zero, (0.1, 0, 0.6, 0, -1, 0, 1, 0, 0, 0, 0, 1), 1e-15)


def test_the_flange_and_tool_point_survive(parts_catalog):
    model = resolved(parts_catalog)
    flange, tcp = model.frame("arm.flange"), model.frame("gripper.tcp")
    assert flange is not None and tcp is not None
    assert flange.link == "tool0" and tcp.link == "robotiq_2f85_tcp"
    # The stand-in's flange is 0.2 m along its own y, which the turn makes -x in world.
    base = model.frame("pedestal.flange")
    assert base is not None and close(base.pose_at_zero[:3], (0, 0, 0.6))
    # base_link_inertia is turned by pi more, so the stand-in has turned 3 pi / 2 in all.
    yaw = math.pi / 2 + math.pi
    expected = (0.1 + 0.2 * -math.sin(yaw), 0.2 * math.cos(yaw), 0.6 + 0.1807)
    assert close(flange.pose_at_zero[:3], expected, 1e-12)
    assert close(tcp.pose_at_zero[:3], (expected[0], expected[1], expected[2] + 0.149), 1e-12)
    assert tcp.trace.source and "0 0 0.149" in tcp.trace.source


def test_links_and_joints_belong_to_their_instances(parts_catalog):
    model = resolved(parts_catalog)
    owner = {link.name: link.instance for link in model.links}
    assert owner["world"] is None
    assert owner["pedestal_large"] == owner["mount_point"] == "pedestal"
    assert owner["ur10e_turn"] == owner["shoulder_link"] == owner["tool0"] == "arm"
    assert owner["robotiq_85_base_link"] == owner["robotiq_2f85_tcp"] == "gripper"
    assert model.joint("robotiq_85_right_knuckle_joint").instance == "gripper"  # type: ignore


def test_the_nominal_pedestal_stays_nominal(parts_catalog):
    model = resolved(parts_catalog)
    pedestal = model.link("pedestal_large")
    assert pedestal is not None and pedestal.inertial is not None
    assert pedestal.inertial.mass_kg == 120
    trace = pedestal.inertial.trace
    assert (trace.provenance, trace.confidence) == ("sourced", "nominal")
    assert trace.source == f"rdsa_parts@{'c' * 12}" and "120 kg" in (trace.note or "")
    # Other inertials are in a source, which says nothing about how they were found.
    arm = model.link("base_link_inertia")
    assert arm is not None and arm.inertial is not None
    assert arm.inertial.trace.confidence == "unqualified"
    # A user's value is kept beside it, and only the user can call it measured.
    changed = override_inertial(model, "pedestal_large", mass_kg=95.5,
                                inertia=(4, 0, 0, 4, 0, 2), measured=True, by="Shah")
    after = changed.link("pedestal_large")
    assert after is not None and after.inertial is not None and after.inertial.override
    assert after.inertial.mass_kg == 120 and after.inertial.trace == trace
    assert after.inertial.override.mass_kg == 95.5
    assert after.inertial.override.trace.provenance == "user"
    assert after.inertial.override.trace.confidence == "measured"
    # Through JSON, as an evidence record keeps it, nothing is upgraded.
    again = ResolvedModel.model_validate_json(changed.model_dump_json(by_alias=True))
    kept = again.link("pedestal_large")
    assert kept and kept.inertial and kept.inertial.trace.confidence == "nominal"


def test_every_nominal_comment_of_rdsa_parts_is_mapped():
    comments = {path.name.removesuffix("_macro.xacro")
                for path in (ROOT / "rdsa_parts" / "urdf").glob("*_macro.xacro")
                if re.search(r"<!--\s*Nominal:", path.read_text(encoding="utf-8"))}
    assert comments == {link for package, link in NOMINAL if package == "rdsa_parts"}


def test_data_sheet_values_are_traced(parts_catalog):
    arm = next(i for i in resolved(parts_catalog).instances if i.id == "arm")
    assert arm.part == "ur10e" and arm.commit == "c" * 40 and arm.license == "BSD-3-Clause"
    payload = arm.specifications["rated_payload"]
    assert (payload.value, payload.unit, payload.trace.confidence) == (12.5, "kg", "datasheet")
    assert arm.specifications["reach"].value == 1.3
    pedestal = next(i for i in resolved(parts_catalog).instances if i.id == "pedestal")
    assert pedestal.specifications["rated_payload"].value is None  # unknown, not 0
    assert pedestal.specifications["rated_payload"].trace.provenance == "unknown"


def test_small_inertias_zero_limits_and_mimics_are_kept(parts_catalog):
    model = resolved(parts_catalog)
    base = model.link("robotiq_85_base_link")
    assert base and base.inertial and base.inertial.inertia[0] == 1e-9
    left = model.joint("robotiq_85_left_knuckle_joint")
    right = model.joint("robotiq_85_right_knuckle_joint")
    assert left and left.limit and left.limit.lower == 0.0 and left.limit.upper == 0.8
    assert right and right.mimic and (right.mimic.joint, right.mimic.multiplier) == (
        "robotiq_85_left_knuckle_joint", -1.0)
    shoulder = model.joint("shoulder_pan_joint")
    assert shoulder and shoulder.limit and shoulder.limit.velocity == 2.0943951023931953


def test_extensions_are_kept_not_converted(parts_catalog):
    model = resolved(parts_catalog)
    assert [(e.tag, e.name) for e in model.extensions] == [("gazebo", "tool0")]
    assert "force_torque" in model.extensions[0].xml


LOOP = """<robot name="loop">
  <link name="a"/><link name="b"/><link name="c"/>
  <joint name="ab" type="revolute"><parent link="a"/><child link="b"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <joint name="ac" type="revolute"><parent link="a"/><child link="c"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <joint name="bc" type="fixed"><parent link="b"/><child link="c"/></joint>
  <transmission name="t"><type>simple</type></transmission>
  <weird_tool_extension/>
</robot>"""


def test_a_closed_loop_is_reported_and_kept():
    model = read_urdf(LOOP)
    assert [d.code for d in model.unsupported] == ["KINEMATIC_LOOP_UNSUPPORTED",
                                                   "URDF_ELEMENT_UNKNOWN"]
    assert model.unsupported[0].observed == ["ac", "bc"]
    assert {j.name for j in model.joints} == {"ab", "ac", "bc"}  # nothing was dropped
    assert [e.tag for e in model.extensions] == ["transmission"]


def test_bad_numbers_are_refused():
    with pytest.raises(DiagnosticError) as error:
        read_urdf('<robot name="x"><link name="a"/><link name="b"/><joint name="j" '
                  'type="fixed"><parent link="a"/><child link="b"/><origin xyz="0 nan 0"/>'
                  "</joint></robot>")
    assert error.value.diagnostics[0].code == "URDF_NOT_A_NUMBER"


CASES = json.loads((ROOT / "frontend/src/__tests__/semanticsCases.json").read_text())


@pytest.mark.parametrize("name", ["tool", "request"])
def test_the_model_means_what_the_comparator_of_233_reads(name):
    urdf = CASES["tool"]["urdf"] if name == "tool" else EXPANDED
    assert differences(semantics(urdf), to_semantics(read_urdf(urdf))) == []
    if name == "tool":
        assert to_semantics(read_urdf(urdf)) == CASES["tool"]["semantics"]


def test_a_deliberate_axis_mismatch_is_found():
    urdf = CASES["tool"]["urdf"]
    wrong = urdf.replace('<axis xyz="1 0 0"/>', '<axis xyz="0 1 0"/>', 1)
    found = differences(semantics(urdf), to_semantics(read_urdf(wrong)))
    assert found and all(line.startswith("joints finger_a axis") for line in found)


def test_resolved_placements_agree_with_the_text_within_its_digits(parts_catalog):
    """The xacro prints six digits; the model keeps the spec. They differ by less than 4e-6."""
    found = differences(semantics(EXPANDED), to_semantics(resolved(parts_catalog)), tolerance=4e-6)
    assert found == []
    assert differences(semantics(EXPANDED), to_semantics(resolved(parts_catalog))) != []


def test_the_schema_file_is_current():
    path = Path(ROOT / "schemas" / "resolved-model-1.schema.json")
    document = ResolvedModel.model_json_schema(by_alias=True)
    text = json.dumps(document, indent=2) + "\n"
    import os
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


def test_a_mesh_edit_of_the_same_size_and_time_is_seen(tmp_path):
    """The digests of a snapshot are read again: not taken from a cache keyed by size and time."""
    import os

    from rdsa.resolve import fresh_digests

    mesh = tmp_path / "part.stl"
    mesh.write_bytes(b"solid a\nendsolid a\n")
    os.utime(mesh, ns=(1_000_000_000, 1_000_000_000))
    urdf = (f'<robot name="r"><link name="a"><visual><geometry><mesh filename="file://{mesh}"/>'
            "</geometry></visual></link></robot>")
    before = fresh_digests(urdf)
    mesh.write_bytes(b"solid b\nendsolid b\n")  # the same size
    os.utime(mesh, ns=(1_000_000_000, 1_000_000_000))  # and the same time
    after = fresh_digests(urdf)
    assert before != after and None not in before.values()
    assert read_urdf(urdf, digests=before).identity.assets_sha256 != \
        read_urdf(urdf, digests=after).identity.assets_sha256
