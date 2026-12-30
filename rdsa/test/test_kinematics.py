"""The pose oracle of #266: a URDF's frames against poses worked out by hand."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest
from rdsa.export.kinematics import (
    KinematicsError,
    Pose,
    angle_between,
    compare_poses,
    joints_of,
    link_pose,
)

FIXTURES = Path(__file__).parent / "fixtures" / "pose"
URDF = (FIXTURES / "analytic.urdf").read_text()
CASES = json.loads((FIXTURES / "analytic.json").read_text())["cases"]


def prefixed(urdf: str, prefix: str) -> str:
    """Every link and joint name but world with the prefix, as xacro prefix:= does."""
    return re.sub(r'((?:name|link|joint)=")(?!world")', rf"\g<1>{prefix}", urdf)


def expected(case: str, prefix: str = "") -> dict[str, Pose]:
    return {prefix + name: Pose(tuple(f["xyz"]), tuple(f["quat"]))
            for name, f in CASES[case]["frames"].items()}


def observed(urdf: str, case: str, prefix: str = "") -> dict[str, Pose | None]:
    joints = {prefix + name: value for name, value in CASES[case]["joints"].items()}
    return {prefix + name: link_pose(urdf, prefix + name, joints) for name in
            CASES[case]["frames"]}


@pytest.mark.parametrize("prefix", ["", "left_"])
@pytest.mark.parametrize("case", sorted(CASES))
def test_the_urdf_gives_the_poses_worked_out_by_hand(case, prefix):
    urdf = prefixed(URDF, prefix)
    check = compare_poses(expected(case, prefix), observed(urdf, case, prefix),
                          check_id="pose", evidence="analytic.urdf")
    assert check.status == "pass", check.diagnostics
    assert "largest error" in check.summary


def test_q_and_minus_q_are_the_same_turn():
    assert angle_between((0, 0, 1, 0), (0, 0, -1, -0.0)) == pytest.approx(0, abs=1e-9)
    assert angle_between((0, 0, 0, 1), (0, 0, 1, 0)) == pytest.approx(math.pi)


def test_a_reversed_fixed_yaw_fails_with_every_name_still_there(tmp_path):
    # A disposable copy, with an identity of its own: the original stays as it was.
    copy = tmp_path / "reversed.urdf"
    copy.write_text(URDF.replace('rpy="0 0 1.5707963267948966"', 'rpy="0 0 -1.5707963267948966"'))
    wrong = copy.read_text()
    assert wrong != URDF and (FIXTURES / "analytic.urdf").read_text() == URDF
    names = set(re.findall(r'<link name="([^"]+)"', wrong))
    assert names == set(re.findall(r'<link name="([^"]+)"', URDF))
    check = compare_poses(expected("zero"), observed(wrong, "zero"),
                          check_id="pose", evidence=copy.name)
    assert check.status == "fail"
    tool = next(d for d in check.diagnostics if d.code == "FRAME_POSITION_MISMATCH"
                and d.entity == "tool")
    assert tool.expected == [0.1, 0.2, 0.3] and tool.unit == "m"
    assert tool.observed == pytest.approx([0.1, -0.2, 0.3])
    # Turned, the tool points straight up: the same place, but turned the other way.
    turned = compare_poses(expected("turned"), observed(wrong, "turned"),
                           check_id="pose", evidence=copy.name)
    assert {(d.code, d.entity) for d in turned.diagnostics} == {
        ("FRAME_ORIENTATION_MISMATCH", "link_1"), ("FRAME_ORIENTATION_MISMATCH", "tool")}


def test_a_moved_tool_point_fails_by_its_distance():
    moved = URDF.replace('<origin xyz="0.2 0 0" rpy="0 0 0"/>', '<origin xyz="0.2 0 0.001"/>')
    check = compare_poses(expected("zero"), observed(moved, "zero"),
                          check_id="pose", evidence="moved")
    assert [d.code for d in check.diagnostics] == ["FRAME_POSITION_MISMATCH"]
    assert "0.001000 m" in check.diagnostics[0].message
    loose = compare_poses(expected("zero"), observed(moved, "zero"), check_id="pose",
                          evidence="moved", position_m=0.002)
    assert loose.status == "pass"


def test_a_missing_frame_is_named():
    check = compare_poses(expected("zero", "left_"), observed(URDF, "zero"),
                          check_id="pose", evidence="TF")
    assert {d.code for d in check.diagnostics} == {"FRAME_MISSING"}
    assert {d.entity for d in check.diagnostics} == {"left_mount", "left_tool"}


def test_a_pose_relative_to_another_link():
    pose = link_pose(URDF, "tool", {"joint_1": math.pi / 2, "joint_2": -math.pi / 2},
                     base="mount")
    # In mount: Rz(90) Ry(-90) takes x to +z, so 0.2 m above joint_1 at 0.3 m.
    assert pose.xyz == pytest.approx((0, 0, 0.5))
    with pytest.raises(KinematicsError, match="not below"):
        link_pose(URDF, "mount", base="tool")


def test_mimic_and_prismatic_joints():
    urdf = """<robot name="r"><link name="a"/><link name="b"/><link name="c"/>
      <joint name="slide" type="prismatic"><parent link="a"/><child link="b"/>
        <origin rpy="0 0 1.5707963267948966"/><axis xyz="2 0 0"/></joint>
      <joint name="follow" type="prismatic"><parent link="b"/><child link="c"/>
        <axis xyz="0 0 1"/><mimic joint="slide" multiplier="-2" offset="0.1"/></joint>
    </robot>"""
    # slide 0.3 m along x of b, which is y of a; follow (-2 * 0.3 + 0.1) along z.
    assert link_pose(urdf, "c", {"slide": 0.3}).xyz == pytest.approx((0, 0.3, -0.5))


def test_bad_trees_are_refused():
    with pytest.raises(KinematicsError, match="not a link"):
        link_pose(URDF, "nowhere")
    twice = URDF.replace('<child link="link_2"/>', '<child link="link_1"/>')
    with pytest.raises(KinematicsError, match="two parents"):
        joints_of(twice)
    loop = """<robot name="r"><link name="a"/><link name="b"/>
      <joint name="j1" type="fixed"><parent link="a"/><child link="b"/></joint>
      <joint name="j2" type="fixed"><parent link="b"/><child link="a"/></joint></robot>"""
    with pytest.raises(KinematicsError, match="circle"):
        link_pose(loop, "a")
    with pytest.raises(KinematicsError, match="finite"):
        joints_of(URDF.replace('xyz="0.1 0 0"', 'xyz="nan 0 0"'))
    with pytest.raises(KinematicsError, match="floating"):
        link_pose(URDF.replace('type="revolute"', 'type="floating"', 1), "tool")
    with pytest.raises(KinematicsError, match="length zero"):
        link_pose(URDF.replace('<axis xyz="0 0 1"/>', '<axis xyz="0 0 0"/>'), "tool")
