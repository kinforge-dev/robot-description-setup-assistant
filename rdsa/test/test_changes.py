"""Mechanical comparison of robot revisions (#312). Needs no ROS.

The fixture is a synthetic six-axis arm with a spacer, a palm and two moving fingers, written
here from a joint table. Every expected pose below is worked out by hand from that table, not by
the code under test: with every joint above joint_2 at zero the arm is a straight column, so the
TCP is at z = 0.4 + 0.5 + 0.4 + 0.1 + 0.1 + spacer + 0.1 m, and joint_2 = pi/2 about +y lays the
column along +x from (0, 0, 0.4).
"""
from __future__ import annotations

import json
import math
import os
import random
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from rdsa.changes import Tolerances, compare_models, compare_urdf
from rdsa.changes.__main__ import main, mesh_digests
from rdsa.changes.mechanical import ModelDiff
from rdsa.contracts.model import Trace
from rdsa.resolve import place_frames, read_urdf

ROOT = Path(__file__).resolve().parents[2]
COLUMN = 0.4 + 0.5 + 0.4 + 0.1 + 0.1 + 0.1  # m, without the spacer
SPACER = 0.020  # m
HOME = {"joint_2": math.pi / 2}

# name, parent, child, type, xyz, rpy, axis
TABLE = [
    ("mount", "world", "base_link", "fixed", (0, 0, 0), (0, 0, 0), None),
    ("joint_1", "base_link", "link_1", "revolute", (0, 0, 0.4), (0, 0, 0), (0, 0, 1)),
    ("joint_2", "link_1", "link_2", "revolute", (0, 0, 0), (0, 0, 0), (0, 1, 0)),
    ("joint_3", "link_2", "link_3", "revolute", (0, 0, 0.5), (0, 0, 0), (0, 1, 0)),
    ("joint_4", "link_3", "link_4", "revolute", (0, 0, 0.4), (0, 0, 0), (0, 0, 1)),
    ("joint_5", "link_4", "link_5", "revolute", (0, 0, 0.1), (0, 0, 0), (0, 1, 0)),
    ("joint_6", "link_5", "link_6", "revolute", (0, 0, 0.1), (0, 0, 0), (0, 0, 1)),
    ("flange_joint", "link_6", "flange", "fixed", (0, 0, 0), (0, 0, 0), None),
    ("adapter_joint", "flange", "adapter", "fixed", (0, 0, 0), (0, 0, 0), None),
    ("palm_joint", "adapter", "palm", "fixed", (0, 0, SPACER), (0, 0, 0), None),
    ("finger_left_joint", "palm", "finger_left", "prismatic", (0, 0.01, 0.05), (0, 0, 0),
     (0, 1, 0)),
    ("finger_right_joint", "palm", "finger_right", "prismatic", (0, -0.01, 0.05), (0, 0, 0),
     (0, -1, 0)),
    ("tcp_joint", "palm", "tcp", "fixed", (0, 0, 0.1), (0, 0, 0), None),
]
INERTIA = {"link_2": (4.0, (0.0, 0.0, 0.25), (0.09, 0.0, 0.0, 0.09, 0.0, 0.004)),
           "palm": (0.6, (0.0, 0.0, 0.03), (1e-3, 0.0, 0.0, 1e-3, 0.0, 5e-4)),
           "finger_left": (0.05, (0.0, 0.0, 0.02), (1e-5, 0.0, 0.0, 1e-5, 0.0, 2e-6))}


def fmt(values) -> str:
    return " ".join(repr(float(v)) for v in values)


def urdf(table=None, inertia=None, reverse=False, mesh=True, extra="") -> str:
    """The fixture arm as URDF text."""
    table = table or TABLE
    inertia = INERTIA if inertia is None else inertia
    links = sorted({row[1] for row in table} | {row[2] for row in table})
    parts = []
    for link in links:
        body = []
        if link in inertia:
            mass, com, (ixx, ixy, ixz, iyy, iyz, izz), *rpy = inertia[link]
            rpy = rpy[0] if rpy else (0, 0, 0)
            body.append(f'<inertial><origin xyz="{fmt(com)}" rpy="{fmt(rpy)}"/>'
                        f'<mass value="{mass!r}"/><inertia ixx="{ixx!r}" ixy="{ixy!r}" '
                        f'ixz="{ixz!r}" iyy="{iyy!r}" iyz="{iyz!r}" izz="{izz!r}"/></inertial>')
        if mesh and link.startswith(("link_", "palm", "finger")):
            for role in ("visual", "collision"):
                body.append(f'<{role}><geometry><mesh filename="meshes/{role}/{link}.stl"/>'
                            f'</geometry></{role}>')
        parts.append(f'<link name="{link}">{"".join(body)}</link>')
    for name, parent, child, kind, xyz, rpy, axis in table:
        body = [f'<parent link="{parent}"/>', f'<child link="{child}"/>',
                f'<origin xyz="{fmt(xyz)}" rpy="{fmt(rpy)}"/>']
        if axis is not None:
            body.append(f'<axis xyz="{fmt(axis)}"/>')
        if kind == "revolute":
            body.append('<limit lower="-3.0" upper="3.0" effort="150.0" velocity="2.0"/>')
        if kind == "prismatic":
            body.append('<limit lower="0.0" upper="0.04" effort="40.0" velocity="0.1"/>')
        if name == "finger_right_joint":
            body.append('<mimic joint="finger_left_joint" multiplier="1.0" offset="0.0"/>')
        parts.append(f'<joint name="{name}" type="{kind}">{"".join(body)}</joint>')
    if reverse:
        parts.reverse()
    return f'<?xml version="1.0"?>\n<robot name="arm">{"".join(parts)}{extra}</robot>\n'


def digests(text: str, changed: dict[str, str] | None = None) -> dict[str, str | None]:
    found = {m.get("filename"): "0" * 63 + "1" for m in ET.fromstring(text).iter("mesh")}
    found.update(changed or {})
    return found


def edited(**rows) -> list:
    """TABLE with some rows replaced: name=(xyz, rpy, axis)."""
    out = []
    for row in TABLE:
        if row[0] in rows:
            xyz, rpy, axis = rows[row[0]]
            row = (*row[:4], xyz, rpy, axis)
        out.append(row)
    return out


def diff(before: str, after: str, *, da=None, db=None, **options) -> ModelDiff:
    return compare_urdf(before, after, before_digests=da or digests(before),
                        after_digests=db or digests(after), **options)


def codes(result: ModelDiff) -> list[str]:
    return [c.code for c in result.changes]


# Equivalence --------------------------------------------------------------------------------


def test_the_same_text_is_equivalent_and_has_no_changes():
    result = diff(urdf(), urdf())
    assert result.status == "equivalent" and result.complete and result.changes == ()
    assert all(p.status == "unchanged" for p in result.poses)


def test_reordered_xml_and_equivalent_rotations_are_not_a_mechanical_change():
    # rpy (pi, 0, 0) and (-pi, 0, 0) are one rotation; so are (0, pi, 0) and (pi, 0, pi).
    flip = {"flange_joint": ((0, 0, 0), (math.pi, 0, 0), None),
            "adapter_joint": ((0, 0, 0), (math.pi, 0, 0), None)}
    flip_other = {"flange_joint": ((0, 0, 0), (-math.pi, 0, 0), None),
                  "adapter_joint": ((0, 0, 0), (0, math.pi, math.pi), None)}
    # An inertia written in other axes: a quarter turn about z swaps ixx and iyy.
    turned = dict(INERTIA)
    turned["palm"] = (0.6, (0.0, 0.0, 0.03), (2e-3, 0.0, 0.0, 1e-3, 0.0, 5e-4))
    turned_back = dict(INERTIA)
    turned_back["palm"] = (0.6, (0.0, 0.0, 0.03), (1e-3, 0.0, 0.0, 2e-3, 0.0, 5e-4),
                           (0, 0, math.pi / 2))
    before = urdf(edited(**flip), inertia=turned)
    after = urdf(edited(**flip_other), inertia=turned_back, reverse=True)
    result = diff(before, after, configurations={"zero": {}, "home": HOME},
                  frames=["tcp", "finger_left"], relative_to="flange")
    assert result.status == "equivalent", [c.message for c in result.mechanical()]
    assert result.complete
    assert {c.category for c in result.changes} == {"representation"}
    assert set(codes(result)) == {"ROTATION_REWRITTEN", "INERTIAL_AXES_REWRITTEN"}
    assert all(p.status == "unchanged" for p in result.poses)


def test_text_that_only_changes_formatting_is_reported_as_formatting():
    after = urdf(reverse=True).replace("><", ">\n  <")
    result = diff(urdf(), after)
    assert result.status == "equivalent"
    assert codes(result) == ["TEXT_ONLY_CHANGED"]
    assert result.counts == {"formatting": 1}


def test_an_axis_of_another_length_is_the_same_direction():
    after = urdf(edited(joint_1=((0, 0, 0.4), (0, 0, 0), (0, 0, 2))))
    result = diff(urdf(), after, configurations={"home": {"joint_1": 0.7}})
    assert result.status == "equivalent"
    assert codes(result) == ["JOINT_AXIS_REWRITTEN"]


def test_the_output_is_stable_across_runs_and_element_order():
    after = urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)))
    shuffled = ET.fromstring(after)
    children = list(shuffled)
    random.Random(7).shuffle(children)
    for child in list(shuffled):
        shuffled.remove(child)
    shuffled.extend(children)
    shuffled_text = ET.tostring(shuffled, encoding="unicode")
    one = diff(urdf(), after, configurations={"zero": {}, "home": HOME})
    two = diff(urdf(), after, configurations={"zero": {}, "home": HOME})
    three = diff(urdf(), shuffled_text, configurations={"zero": {}, "home": HOME})
    assert one.model_dump_json() == two.model_dump_json()
    assert one.digest == two.digest
    assert [c.model_dump() for c in one.changes] == [c.model_dump() for c in three.changes]
    assert [p.model_dump() for p in one.poses] == [p.model_dump() for p in three.poses]


# The 15 mm spacer ---------------------------------------------------------------------------


def test_a_15_mm_spacer_moves_the_tcp_by_15_mm_relative_to_the_flange_at_two_poses():
    after = urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)))
    result = diff(urdf(), after, configurations={"zero": {}, "home": HOME}, frames=["tcp"],
                  relative_to="flange")
    assert result.status == "changed"
    [moved] = result.mechanical()
    assert (moved.code, moved.entity, moved.field) == ("JOINT_ORIGIN_MOVED", "palm_joint",
                                                       "origin.xyz")
    assert moved.delta == pytest.approx([0, 0, 0.015], abs=1e-12) and moved.unit == "m"
    # Only the tool moved: no link of the arm changed.
    assert not [c for c in result.changes if c.entity.startswith(("link_", "joint_"))]
    zero, home = result.poses
    # Worked out by hand: at zero the column is vertical; at home it lies along +x.
    assert zero.before_xyz_m == pytest.approx((0, 0, COLUMN + SPACER), abs=1e-12)
    assert zero.after_xyz_m == pytest.approx((0, 0, COLUMN + SPACER + 0.015), abs=1e-12)
    assert home.before_xyz_m == pytest.approx((COLUMN - 0.4 + SPACER, 0, 0.4), abs=1e-12)
    assert home.after_xyz_m == pytest.approx((COLUMN - 0.4 + SPACER + 0.015, 0, 0.4),
                                             abs=1e-12)
    assert zero.delta_xyz_m == pytest.approx((0, 0, 0.015), abs=1e-12)
    assert home.delta_xyz_m == pytest.approx((0.015, 0, 0), abs=1e-12)
    for pose in (zero, home):
        assert pose.status == "changed"
        assert pose.distance_m == pytest.approx(0.015, abs=1e-12)
        assert pose.angle_rad == pytest.approx(0, abs=1e-12)
        assert pose.relative_delta_xyz_m == pytest.approx((0, 0, 0.015), abs=1e-12)
        assert pose.attributed_to and pose.attributed_to.joint == "palm_joint"
        assert pose.attributed_to.code == "JOINT_ORIGIN_MOVED"


def test_a_spacer_inserted_as_a_new_link_is_attributed_to_the_new_joint():
    table = [row for row in TABLE if row[0] != "palm_joint"] + [
        ("spacer_joint", "adapter", "spacer", "fixed", (0, 0, 0.015), (0, 0, 0), None),
        ("palm_joint", "spacer", "palm", "fixed", (0, 0, SPACER), (0, 0, 0), None)]
    result = diff(urdf(), urdf(table), configurations={"home": HOME}, frames=["tcp"])
    assert {"LINK_ADDED", "JOINT_ADDED", "JOINT_RECONNECTED"} <= set(codes(result))
    [home] = result.poses
    assert home.delta_xyz_m == pytest.approx((0.015, 0, 0), abs=1e-12)
    assert home.attributed_to and home.attributed_to.joint == "spacer_joint"
    assert home.attributed_to.code == "JOINT_ADDED"


# A reversed axis ----------------------------------------------------------------------------


def test_a_reversed_axis_is_the_same_at_zero_and_differs_away_from_it():
    after = urdf(edited(joint_2=((0, 0, 0), (0, 0, 0), (0, -1, 0))))
    result = diff(urdf(), after, configurations={"zero": {}, "home": HOME}, frames=["tcp"])
    assert result.status == "changed"
    [reversed_] = result.mechanical()
    assert (reversed_.code, reversed_.entity) == ("JOINT_AXIS_REVERSED", "joint_2")
    zero, home = result.poses
    assert zero.status == "unchanged"
    assert home.status == "changed"
    reach = COLUMN - 0.4 + SPACER
    assert home.after_xyz_m == pytest.approx((-reach, 0, 0.4), abs=1e-12)
    assert home.distance_m == pytest.approx(2 * reach, abs=1e-12)
    assert home.angle_rad == pytest.approx(math.pi, abs=1e-9)
    assert home.attributed_to and home.attributed_to.code == "JOINT_AXIS_REVERSED"


def test_a_reversed_mimic_finger_is_caught_through_its_coupling():
    text = urdf()
    after = text.replace('multiplier="1.0"', 'multiplier="-1.0"')
    result = diff(text, after, configurations={"open": {"finger_left_joint": 0.03}},
                  frames=["finger_right"], relative_to="palm")
    assert codes(result) == ["JOINT_COUPLING_CHANGED"]
    [pose] = result.poses
    # The right finger slides along -y; reversed, it goes 0.03 m the other way: 0.06 m apart.
    assert pose.relative_delta_xyz_m == pytest.approx((0, 0.06, 0), abs=1e-12)
    assert pose.attributed_to and pose.attributed_to.joint == "finger_right_joint"


def test_a_changed_limit_and_its_unit():
    after = urdf().replace('upper="0.04"', 'upper="0.05"', 1)
    result = diff(urdf(), after)
    [change] = result.changes
    assert (change.code, change.field, change.unit) == ("JOINT_LIMIT_CHANGED", "limit.upper", "m")
    assert change.delta == pytest.approx(0.01)
    assert change.affects == ("limits",)


# Meshes -------------------------------------------------------------------------------------


def test_a_changed_collision_mesh_with_the_same_text_is_physical():
    text = urdf()
    result = diff(text, text, db=digests(text, {"meshes/collision/palm.stl": "f" * 64}))
    assert result.status == "changed"
    [change] = result.changes
    assert (change.code, change.category, change.entity) == ("MESH_CONTENT_CHANGED", "physical",
                                                             "palm")
    assert change.role == "collision 0 mesh" and "collision" in change.affects


def test_a_purely_visual_change_is_its_own_category():
    text = urdf()
    result = diff(text, text, db=digests(text, {"meshes/visual/palm.stl": "f" * 64}))
    [change] = result.changes
    assert change.category == "visual" and change.affects == ("visual", "assets")
    assert result.counts == {"visual": 1}
    assert "collision" not in {a for c in result.changes for a in c.affects}


def test_a_mesh_that_was_not_read_is_unknown_not_unchanged():
    text = urdf()
    unread = digests(text, {"meshes/collision/palm.stl": None})
    result = diff(text, text, db=unread)
    assert result.status == "unknown" and not result.complete
    assert codes(result) == ["MESH_UNREAD"]


def test_a_moved_mesh_file_with_the_same_bytes_is_representation():
    text = urdf()
    after = text.replace("meshes/visual/palm.stl", "assets/palm_visual.stl")
    result = diff(text, after)
    [change] = result.changes
    assert change.code == "MESH_ADDRESS_CHANGED" and change.category == "representation"


def test_a_removed_collision_mesh_names_its_role_and_address():
    text = urdf()
    after = text.replace('<collision><geometry><mesh filename="meshes/collision/palm.stl"/>'
                         '</geometry></collision>', "")
    result = diff(text, after)
    [change] = result.changes
    assert change.code == "GEOMETRY_REMOVED" and change.category == "physical"
    assert change.before == "meshes/collision/palm.stl" and change.role == "collision 0"


def test_mesh_bytes_changed_with_the_same_size_and_time_are_seen(tmp_path):
    for name in ("before", "after"):
        folder = tmp_path / name
        for role in ("visual", "collision"):
            (folder / "meshes" / role).mkdir(parents=True)
            for link in ("link_1", "link_2", "link_3", "link_4", "link_5", "link_6", "palm",
                         "finger_left", "finger_right"):
                (folder / "meshes" / role / f"{link}.stl").write_bytes(b"solid a\nendsolid\n")
        (folder / "arm.urdf").write_text(urdf())
    mesh = tmp_path / "after" / "meshes" / "collision" / "palm.stl"
    stamp = mesh.stat()
    mesh.write_bytes(b"solid b\nendsolid\n")  # same length
    os.utime(mesh, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert mesh.stat().st_mtime_ns == stamp.st_mtime_ns
    text = urdf()
    result = compare_urdf(text, text,
                          before_digests=mesh_digests(text, tmp_path / "before"),
                          after_digests=mesh_digests(text, tmp_path / "after"))
    assert codes(result) == ["MESH_CONTENT_CHANGED"]


# Inertia ------------------------------------------------------------------------------------


def test_a_small_positive_inertia_becoming_zero_is_a_change():
    small = dict(INERTIA)
    small["finger_left"] = (0.05, (0.0, 0.0, 0.02), (1e-12, 0.0, 0.0, 1e-5, 0.0, 2e-6))
    zero = dict(INERTIA)
    zero["finger_left"] = (0.05, (0.0, 0.0, 0.02), (0.0, 0.0, 0.0, 1e-5, 0.0, 2e-6))
    before, after = urdf(inertia=small), urdf(inertia=zero)
    # Rounded as display text, the two read the same.
    assert f"{1e-12:.9f}" == f"{0.0:.9f}"
    result = diff(before, after)
    [change] = result.changes
    assert change.code == "INERTIAL_TENSOR_CHANGED" and change.category == "physical"
    assert "principal moment" in change.message
    assert change.before["ixx"] == 1e-12 and change.after["ixx"] == 0.0


def test_a_mass_that_becomes_zero_counts_even_below_the_tolerance():
    light = dict(INERTIA)
    light["palm"] = (1e-9, *INERTIA["palm"][1:])
    none = dict(INERTIA)
    none["palm"] = (0.0, *INERTIA["palm"][1:])
    result = diff(urdf(inertia=light), urdf(inertia=none))
    assert codes(result) == ["INERTIAL_MASS_CHANGED"]


def test_a_moved_centre_of_mass_and_a_removed_inertial():
    moved = dict(INERTIA)
    moved["link_2"] = (4.0, (0.0, 0.0, 0.26), INERTIA["link_2"][2])
    del moved["palm"]
    result = diff(urdf(), urdf(inertia=moved))
    assert set(codes(result)) == {"INERTIAL_COM_MOVED", "INERTIAL_REMOVED"}
    com = result.by_code("INERTIAL_COM_MOVED")[0]
    assert com.delta == pytest.approx([0, 0, 0.01]) and com.affects == ("dynamics",)


# Names ----------------------------------------------------------------------------------------


def renamed_tool(prefix_before: str, prefix_after: str) -> tuple[str, str]:
    def table(prefix: str) -> list:
        rename = {"palm": f"{prefix}palm", "finger_left": f"{prefix}finger_left",
                  "finger_right": f"{prefix}finger_right", "tcp": f"{prefix}tcp"}
        rows = []
        for name, parent, child, *rest in TABLE:
            if child in rename:
                name = f"{prefix}{name}"
            rows.append((name, rename.get(parent, parent), rename.get(child, child), *rest))
        return rows

    inertia = {(f"{p}{k}" if k in ("palm", "finger_left") else k): v
               for p in (prefix_before,) for k, v in INERTIA.items()}
    inertia_after = {(f"{prefix_after}{k}" if k in ("palm", "finger_left") else k): v
                     for k, v in INERTIA.items()}
    before = urdf(table(prefix_before), inertia).replace('mimic joint="finger_left_joint"',
                                                         f'mimic joint="{prefix_before}'
                                                         'finger_left_joint"')
    after = urdf(table(prefix_after), inertia_after).replace(
        'mimic joint="finger_left_joint"', f'mimic joint="{prefix_after}finger_left_joint"')
    return before, after


def test_a_renamed_instance_is_suggested_but_never_paired_silently():
    before, after = renamed_tool("tool_a_", "tool_b_")
    a_meshes = {k: "0" * 63 + "1" for k in digests(before)}
    result = diff(before, after, da=a_meshes, db=a_meshes, frames=["tool_a_tcp"])
    assert result.status == "unknown" and not result.complete
    suggested = {(m.kind, m.before, m.after) for m in result.matches}
    assert ("link", "tool_a_palm", "tool_b_palm") in suggested
    assert ("link", "tool_a_tcp", "tool_b_tcp") in suggested
    assert all(not m.certain for m in result.matches)
    assert {c.category for c in result.changes} == {"unknown"}
    assert [p.status for p in result.poses] == ["unknown"]


def test_links_are_never_paired_by_the_end_of_their_names():
    """Two fingers called *_finger_left in each revision: only the full name matches."""
    before, after = renamed_tool("left_", "right_")
    result = diff(before, after)
    assert not any(m.certain for m in result.matches)
    assert result.status != "equivalent"
    assert not [c for c in result.changes if c.renamed_to]


def test_a_rename_map_compares_renamed_links_and_joints():
    before, after = renamed_tool("tool_a_", "tool_b_")
    rename = {f"tool_a_{n}": f"tool_b_{n}" for n in (
        "palm", "finger_left", "finger_right", "tcp", "palm_joint", "finger_left_joint",
        "finger_right_joint", "tcp_joint")}
    result = diff(before, after, rename=rename, configurations={"home": HOME},
                  frames=["tool_a_tcp"])
    assert result.status == "equivalent", [c.message for c in result.changes]
    assert {m.by for m in result.matches} == {"rename"}
    assert [p.status for p in result.poses] == ["unchanged"]


def test_a_renamed_named_frame_with_a_rename_map():
    model_a, model_b = read_urdf(urdf(mesh=False)), read_urdf(urdf(mesh=False))
    trace = Trace(provenance="derived")
    model_a = model_a.model_copy(update={"frames": place_frames(
        model_a, [("tool.tcp", "tool", "tcp", trace)])})
    model_b = model_b.model_copy(update={"frames": place_frames(
        model_b, [("gripper.tcp", "gripper", "tcp", trace)])})
    blind = compare_models(model_a, model_b)
    assert {c.code for c in blind.changes} == {"FRAME_REMOVED", "FRAME_ADDED"}
    assert [p.status for p in blind.poses] == ["unknown"]
    mapped = compare_models(model_a, model_b, rename={"tool.tcp": "gripper.tcp"},
                            configurations={"home": HOME})
    assert mapped.status == "equivalent" and mapped.changes == ()
    assert mapped.poses[0].frame == "tool.tcp" and mapped.poses[0].status == "unchanged"


def test_a_rename_that_names_nothing_is_reported():
    result = diff(urdf(), urdf(), rename={"no_such_link": "palm"})
    assert result.status == "unknown"
    assert [d.code for d in result.diagnostics] == ["ARGUMENT_RENAME_UNKNOWN"]


def test_an_unknown_joint_in_a_configuration_is_not_a_pass():
    result = diff(urdf(), urdf(), configurations={"bad": {"joint_9": 1.0}}, frames=["tcp"])
    assert result.status == "unknown"
    assert result.poses[0].diagnostics[0].code == "ARGUMENT_JOINT_UNKNOWN"


# Sources and extensions ---------------------------------------------------------------------


def test_a_changed_source_qualification_is_provenance_only():
    model = read_urdf(urdf(mesh=False))
    joint = model.joint("palm_joint")
    estimated = joint.model_copy(update={"trace": Trace(provenance="estimated",
                                                        formula="from a drawing")})
    after = model.model_copy(update={"joints": tuple(estimated if j.name == "palm_joint" else j
                                                     for j in model.joints)})
    result = compare_models(model, after)
    assert result.status == "equivalent"
    assert {c.category for c in result.changes} == {"provenance"}


def test_an_uninterpreted_extension_that_differs_is_unknown():
    gazebo = '<gazebo reference="palm"><mu1>0.8</mu1></gazebo>'
    result = diff(urdf(extra=gazebo), urdf(extra=gazebo.replace("0.8", "0.2")))
    assert codes(result) == ["EXTENSION_CHANGED"]
    assert result.status == "unknown"


# The contract and the command -----------------------------------------------------------------


def test_the_schema_file_is_current():
    path = ROOT / "schemas" / "model-diff-1.schema.json"
    text = json.dumps(ModelDiff.model_json_schema(by_alias=True), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


def test_a_diff_round_trips_through_json():
    after = urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)))
    result = diff(urdf(), after, configurations={"home": HOME}, relative_to="flange")
    assert ModelDiff.model_validate_json(result.model_dump_json(by_alias=True)) == result


def test_tolerances_decide_what_counts():
    after = urdf(edited(palm_joint=((0, 0, SPACER + 1e-4), (0, 0, 0), None)))
    assert diff(urdf(), after).status == "changed"
    loose = diff(urdf(), after, tolerances=Tolerances(position_m=1e-3))
    assert loose.status == "equivalent"


def test_the_command_prints_the_diff_and_exits_by_status(tmp_path, capsys):
    (tmp_path / "a.urdf").write_text(urdf(mesh=False))
    (tmp_path / "b.urdf").write_text(urdf(
        edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)), mesh=False))
    status = main([str(tmp_path / "a.urdf"), str(tmp_path / "b.urdf"), "--pose",
                   "home:joint_2=1.5707963267948966", "--frame", "tcp", "--relative-to",
                   "flange"])
    out = json.loads(capsys.readouterr().out)
    assert status == 1 and out["status"] == "changed"
    assert out["poses"][0]["relative_delta_xyz_m"] == pytest.approx([0, 0, 0.015], abs=1e-12)
    assert main([str(tmp_path / "a.urdf"), str(tmp_path / "a.urdf")]) == 0
    capsys.readouterr()
    (tmp_path / "bad.urdf").write_text("<robot")
    assert main([str(tmp_path / "a.urdf"), str(tmp_path / "bad.urdf")]) == 3


def test_a_named_frame_that_moved_and_a_changed_part_source():
    from rdsa.contracts.model import InstanceRecord, Quantity

    trace = Trace(provenance="sourced", source="a datasheet")
    model = read_urdf(urdf(mesh=False))
    moved = read_urdf(urdf(edited(palm_joint=((0, 0, SPACER + 0.015), (0, 0, 0), None)),
                           mesh=False))

    def dressed(m, commit, payload):
        return m.model_copy(update={
            "frames": place_frames(m, [("tool.tcp", "tool", "tcp", trace)]),
            "instances": (InstanceRecord(
                id="tool", part="two_finger", kind="end_effector", package="tools",
                repository=None, commit=commit, license="BSD-3-Clause",
                specifications={"payload": Quantity(value=payload, unit="kg", trace=trace)}),)})

    result = compare_models(dressed(model, "abc", 5.0), dressed(moved, "def", 4.0))
    found = {c.code: c for c in result.changes}
    assert found["FRAME_MOVED"].delta == pytest.approx([0, 0, 0.015])
    assert found["INSTANCE_SOURCE_CHANGED"].category == "provenance"
    assert found["SPECIFICATION_CHANGED"].unit == "kg"
    assert found["SPECIFICATION_CHANGED"].affects == ("specification",)
    gone = compare_models(dressed(model, "abc", 5.0), model)
    assert {"INSTANCE_REMOVED", "FRAME_REMOVED"} <= {c.code for c in gone.changes}


def test_a_changed_joint_type_parent_and_primitive_size():
    text = urdf(mesh=False).replace(
        '<link name="tcp"></link>',
        '<link name="tcp"><collision><geometry><box size="0.1 0.1 0.1"/></geometry>'
        '</collision></link>')
    after = text.replace('size="0.1 0.1 0.1"', 'size="0.1 0.1 0.2"').replace(
        '<joint name="joint_6" type="revolute">', '<joint name="joint_6" type="continuous">')
    result = diff(text, after, configurations={"zero": {}})
    assert {"GEOMETRY_SIZE_CHANGED", "JOINT_TYPE_CHANGED"} <= set(codes(result))


def test_a_closed_chain_or_floating_joint_leaves_its_pose_unknown():
    loop = urdf(mesh=False).replace(
        "</robot>", '<joint name="close" type="fixed"><parent link="link_1"/>'
        '<child link="link_3"/></joint></robot>')
    result = diff(urdf(mesh=False), loop, frames=["tcp"])
    assert result.poses[0].status == "unknown"
    assert result.poses[0].diagnostics[0].code == "KINEMATIC_LOOP_UNSUPPORTED"
    floating = urdf(mesh=False).replace('name="mount" type="fixed"', 'name="mount" type="floating"')
    result = diff(floating, floating, frames=["tcp"])
    assert result.poses[0].status == "unknown"
    assert result.status == "unknown"


def test_authoring_ids_match_renamed_links_and_joints():
    """#297 gives each instance record the authoring id of its links and joints."""
    from rdsa.contracts.model import InstanceRecord

    class Authored(InstanceRecord):  # the fields #297 adds, until it is on master
        component: str | None = None
        entities: dict[str, str] = {}

    ids = ("palm", "finger_left", "finger_right", "tcp")

    def model(text, prefix):
        m = read_urdf(text)
        entities = {f"{prefix}{n}": f"link:{n}" for n in ids}
        entities |= {f"{prefix}{n}_joint": f"joint:{n}" for n in ids}
        return m.model_copy(update={"instances": (Authored(
            id="tool", part=None, kind="end_effector", package=None, repository=None,
            commit=None, license=None, component="sha256:x", entities=entities),)})

    before_text, after_text = renamed_tool("tool_a_", "tool_b_")
    result = compare_models(model(before_text, "tool_a_"), model(after_text, "tool_b_"))
    assert {m.by for m in result.matches} == {"entity"}
    assert {(m.before, m.after) for m in result.matches if m.kind == "link"} == {
        (f"tool_a_{n}", f"tool_b_{n}") for n in ids}
    assert not [c for c in result.changes if c.category == "physical"]
    assert [c.code for c in result.changes if c.category == "unknown"] == \
        ["MESH_UNREAD"] * len([c for c in result.changes if c.category == "unknown"])


def test_the_example_of_the_comparison_view_is_current():
    """frontend/src/compareExample/diff.json is what the command writes for the two URDFs (#313)."""
    folder = ROOT / "frontend" / "src" / "compareExample"
    result = compare_urdf((folder / "before.urdf").read_text(encoding="utf-8"),
                          (folder / "after.urdf").read_text(encoding="utf-8"),
                          configurations={"zero": {}, "home": {"joint_2": 1.2, "joint_3": -0.6}},
                          frames=["tcp"], relative_to="flange")
    text = json.dumps(result.model_dump(mode="json", by_alias=True), indent=1) + "\n"
    path = folder / "diff.json"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
    assert [c.code for c in result.changes] == ["JOINT_ORIGIN_MOVED", "GEOMETRY_REMOVED"]
    assert all(p.distance_m == pytest.approx(0.015, abs=1e-12) for p in result.poses)
