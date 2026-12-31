"""Kinematic chains from explicit joints and DH tables (#295). Needs no ROS.

Every expected pose here is written out by hand from trigonometry, not computed with
rdsa.authoring, so that a wrong transform order in the implementation cannot also be in the test.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from rdsa.authoring import dh
from rdsa.authoring.explicit import retain_closed_chain
from rdsa.authoring.frames import (
    Reference,
    check_references,
    frame_pose,
    from_quaternion,
    from_transform,
    geometry_origin_from_assembly,
    link_poses,
    position,
    times,
    to_quaternion,
)
from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.spec import Transform

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "schemas" / "examples" / "dh"
IDENT = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
BASE = Transform(translation_m=(0, 0, 0), rpy_rad=(0, 0, 0))
HALF = math.pi / 2


def codes(found) -> list[list[str | None]]:
    return [[d.code, d.path] for d in found]


def built(text: str, **kwargs) -> D.RobotDefinition:
    table, found = dh.read_csv(text, **kwargs)
    assert table is not None, codes(found)
    definition, found = dh.build(table, id="arm")
    assert definition is not None, codes(found)
    assert [d for d in found if d.severity == "error"] == []
    return definition


def tip(definition: D.RobotDefinition, q1: float, q2: float, frame: str = "flange"):
    return position(frame_pose(definition, frame, {"j1": q1, "j2": q2}))


# A planar arm of 0.3 m and 0.2 m ------------------------------------------------------------

PLANAR_STANDARD = """# convention: standard
# length_unit: m
# angle_unit: rad
joint,type,a,alpha,d,theta,lower,upper
j1,revolute,0.3,0,0,0,-3,3
j2,revolute,0.2,0,0,0,-3,3
"""
# The same arm in Craig's table: a and alpha of row i are a_{i-1} and alpha_{i-1}, and the
# last link length is the tool.
PLANAR_MODIFIED = """# convention: modified
# length_unit: m
# angle_unit: rad
joint,type,a,alpha,d,theta,lower,upper
j1,revolute,0,0,0,0,-3,3
j2,revolute,0.3,0,0,0,-3,3
"""


def planar(q1: float, q2: float) -> tuple[float, float, float]:
    return (0.3 * math.cos(q1) + 0.2 * math.cos(q1 + q2),
            0.3 * math.sin(q1) + 0.2 * math.sin(q1 + q2), 0.0)


@pytest.mark.parametrize("q", [(0, 0), (HALF, 0), (0, HALF), (HALF, -HALF), (0.4, -1.1)])
def test_both_conventions_give_the_planar_arm(q):
    standard = built(PLANAR_STANDARD, base=BASE)
    modified_table, _ = dh.read_csv(PLANAR_MODIFIED, base=BASE,
                                    tool=Transform(translation_m=(0.2, 0, 0), rpy_rad=(0, 0, 0)))
    modified, found = dh.build(modified_table, id="arm")  # type: ignore[arg-type]
    assert modified is not None, codes(found)
    assert tip(standard, *q) == pytest.approx(planar(*q), abs=1e-12)
    assert tip(modified, *q, frame="tcp") == pytest.approx(planar(*q), abs=1e-12)


def test_the_issue_configuration_puts_the_tip_at_0_2_0_3():
    assert tip(built(PLANAR_STANDARD, base=BASE), HALF, -HALF) == \
        pytest.approx((0.2, 0.3, 0.0), abs=1e-15)


# A twist that tells the conventions apart ---------------------------------------------------

TWIST_STANDARD = """joint,type,a,alpha,d,theta
j1,revolute,0.1,90,0.2,0
j2,revolute,0.3,0,0,0
"""
TWIST_MODIFIED = """joint,type,a,alpha,d,theta
j1,revolute,0,0,0.2,0
j2,revolute,0.1,90,0,0
"""


def twisted(q1: float, q2: float) -> tuple[float, float, float]:
    """By hand: Rz(q1) Tz(0.2) Tx(0.1) Rx(90 deg) then Rz(q2) Tx(0.3)."""
    reach = 0.1 + 0.3 * math.cos(q2)
    return (math.cos(q1) * reach, math.sin(q1) * reach, 0.2 + 0.3 * math.sin(q2))


@pytest.mark.parametrize("q", [(0, 0), (HALF, 0), (0, HALF), (0.7, -0.5)])
def test_a_nonzero_twist_agrees_for_both_declared_tables(q):
    declared = {"length_unit": "m", "angle_unit": "deg", "base": BASE}
    standard = built(TWIST_STANDARD, convention="standard", **declared)
    table, _ = dh.read_csv(TWIST_MODIFIED, convention="modified",
                           tool=Transform(translation_m=(0.3, 0, 0), rpy_rad=(0, 0, 0)),
                           **declared)
    modified = dh.build(table, id="arm")[0]  # type: ignore[arg-type]
    assert modified is not None
    assert tip(standard, *q) == pytest.approx(twisted(*q), abs=1e-12)
    assert tip(modified, *q, frame="tcp") == pytest.approx(twisted(*q), abs=1e-12)
    # The same numbers read with the other convention are another robot.
    wrong = built(TWIST_STANDARD, convention="modified", **declared)
    assert tip(wrong, *q) != pytest.approx(twisted(*q), abs=1e-6)


def test_orientation_of_the_flange_follows_the_twist():
    standard = built(TWIST_STANDARD, convention="standard", length_unit="m", angle_unit="deg",
                     base=BASE)
    pose = frame_pose(standard, "flange", {"j1": HALF, "j2": 0})
    # By hand: Rz(90) Rx(90) Rz(0): x -> (0, 1, 0), y -> (0, 0, 1), z -> (1, 0, 0).
    columns = [[pose[r][c] for r in range(3)] for c in range(3)]
    assert columns == [pytest.approx(v, abs=1e-12) for v in ([0, 1, 0], [0, 0, 1], [1, 0, 0])]


# Units once, signs, and the reference check ---------------------------------------------------

MIXED = """# convention: standard
# length_unit: mm
# angle_unit: deg
joint,type,a,alpha,d,theta,lower,upper,velocity,effort,sign
j1,revolute,0,-90,200,0,-170,170,180,50,1
j2,prismatic,0,0,100,0,0,400,250,300,1
"""


def mixed(q1: float, q2: float) -> tuple[float, float, float]:
    """By hand: Rz(q1) Tz(0.2) Rx(-90 deg), then Tz(0.1 + q2). Rx(-90 deg) turns z to +y, so
    the slide is along Rz(q1) (0, 1, 0) = (-sin q1, cos q1, 0), 0.2 m up."""
    out = 0.1 + q2
    return (-math.sin(q1) * out, math.cos(q1) * out, 0.2)


def test_mm_and_degrees_are_converted_exactly_once():
    definition = built(MIXED, base=BASE)
    j1, j2 = definition.joint("j1"), definition.joint("j2")
    assert j1 is not None and j2 is not None
    assert j1.limit.upper == math.radians(170)  # type: ignore[union-attr]
    assert j1.limit.velocity == math.radians(180)  # type: ignore[union-attr]
    assert (j2.limit.lower, j2.limit.upper, j2.limit.velocity) == (0.0, 0.4, 0.25)  # type: ignore
    assert j2.limit.effort == 300  # type: ignore[union-attr]
    # 100 mm along z_1, which Rx(-90 deg) of row 1 turns to +y of link_1's frame.
    assert j2.origin.translation_m == pytest.approx((0.0, 0.1, 0.0), abs=1e-16)  # type: ignore
    for q in [(0, 0), (0.6, 0.05), (-1.2, 0.3)]:
        assert tip(definition, *q) == pytest.approx(mixed(*q), abs=1e-12)
    assert definition.extensions["rdsa.dh_table"]["length_unit"] == "mm"  # the original kept
    assert definition.joint("j2").extensions["rdsa.dh"]["row"] == 2  # type: ignore[union-attr]
    assert definition.provenance["joints.j2.origin"].formula.startswith("standard DH row 2")


def references(definition_check=None):
    return [Reference(q={"j1": a, "j2": b}, frame="flange", position=mixed(a, b),
                      label=f"q=({a}, {b})") for a, b in [(0, 0), (0.6, 0.05)]]


def test_a_reversed_joint_agrees_at_zero_and_fails_at_a_nonzero_pose():
    right = built(MIXED, base=BASE)
    reversed_ = built(MIXED.replace("180,50,1", "180,50,-1"), base=BASE)
    assert check_references(right, references()).status == "pass"
    zero_only = check_references(reversed_, references()[:1])
    assert zero_only.status == "pass"  # why a zero pose alone proves nothing
    failed = check_references(reversed_, references())
    assert failed.status == "fail"
    assert codes(failed.diagnostics) == [["KINEMATIC_POSE_MISMATCH", "q=(0.6, 0.05)"]]
    assert failed.diagnostics[0].unit == "m"
    assert check_references(right, []).status == "not_run"


def test_orientation_references_are_checked_too():
    right = built(MIXED, base=BASE)
    actual = frame_pose(right, "flange", {"j1": 0.6})
    ok = Reference(q={"j1": 0.6}, frame="flange", position=position(actual),
                   rotation=to_quaternion(actual))
    turned = Reference(q={"j1": 0.6}, frame="flange", position=position(actual),
                       rotation=to_quaternion(frame_pose(right, "flange", {"j1": 0.5})))
    assert check_references(right, [ok]).status == "pass"
    result = check_references(right, [turned])
    assert result.status == "fail" and result.diagnostics[0].role == "orientation"


# What cannot give a finished arm -------------------------------------------------------------


@pytest.mark.parametrize("text, kwargs, expected", [
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,0,0,0\n",
     {"length_unit": "m", "angle_unit": "rad", "base": BASE},
     [["DH_MISSING_CONVENTION", "convention"]]),
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,0,0,0\n",
     {"convention": "standard", "angle_unit": "rad", "base": BASE},
     [["DH_MISSING_UNIT", "length_unit"]]),
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,0,0,0\n",
     {"convention": "standard", "length_unit": "m", "angle_unit": "rad"},
     [["DH_MISSING_BASE", "base"]]),
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,0,0,0\nj1,revolute,0,0,0,0\n",
     {"convention": "standard", "length_unit": "m", "angle_unit": "rad", "base": BASE},
     [["DH_DUPLICATE_JOINT", "rows[1].joint"]]),
])
def test_an_undeclared_table_builds_nothing(text, kwargs, expected):
    table, found = dh.read_csv(text, **kwargs)
    assert table is not None and found == []
    definition, found = dh.build(table, id="arm")
    assert definition is None and codes(found) == expected


@pytest.mark.parametrize("text, kwargs, expected", [
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,,0,0\n", {},
     [["DH_MISSING_VALUE", "rows[0].alpha"]]),
    ("joint,type,a,alpha,d\nj1,revolute,0,0,0\n", {}, [["DH_COLUMNS", "header"]]),
    ("joint,type,a,alpha,d,theta\nj1,revolute,0,x,0,0\n", {},
     [["DH_INVALID_VALUE", "rows[0].alpha"]]),
    ("# convention: modified\njoint,type,a,alpha,d,theta\nj1,revolute,0,0,0,0\n",
     {"convention": "standard"}, [["DH_CONFLICTING_DECLARATION", "convention"]]),
    ("joint,type,a,alpha,d,theta\nj1,ball,0,0,0,0\n", {}, [["DH_INVALID_FIELD", "rows[0].type"]]),
])
def test_a_table_with_gaps_is_refused(text, kwargs, expected):
    table, found = dh.read_csv(text, **kwargs)
    assert table is None and codes(found) == expected


def explicit(**change) -> dict:
    document = {
        "id": "arm", "kind": "arm", "root": "base",
        "links": [{"id": "base"}, {"id": "upper"}, {"id": "fore"}],
        "joints": [
            {"id": "j1", "type": "revolute", "parent": "base", "child": "upper",
             "origin": {"translation_m": [0, 0, 0.1], "rpy_rad": [0, 0, 0]}, "axis": [0, 0, 1],
             "limit": {"lower": -1, "upper": 1}},
            {"id": "j2", "type": "revolute", "parent": "upper", "child": "fore",
             "origin": {"translation_m": [0.3, 0, 0], "rpy_rad": [0, 0, 0]}, "axis": [0, 1, 0],
             "limit": {"lower": -1, "upper": 1}}],
        "frames": [{"id": "mount", "role": "mount", "link": "base", "transform": IDENT},
                   {"id": "flange", "role": "flange", "link": "fore",
                    "transform": {"translation_m": [0.2, 0, 0], "rpy_rad": [0, 0, 0]}}]}
    document.update(change)
    return document


def test_explicit_joints_without_axis_or_origin_never_finish():
    for change, code in ((lambda j: j.pop("axis"), "DEFINITION_MISSING_AXIS"),
                         (lambda j: j.pop("origin"), "DEFINITION_MISSING_ORIGIN")):
        document = explicit()
        change(document["joints"][1])
        definition, found = D.validate(document)
        assert definition is not None
        with pytest.raises(DiagnosticError) as raised:
            D.approve(definition, "kinematic")
        assert [d.code for d in raised.value.diagnostics] == [code]
        with pytest.raises(DiagnosticError):
            link_poses(definition)
    invalid = explicit()
    invalid["joints"][1]["axis"] = [0, 0, 0]
    assert codes(D.validate(invalid)[1]) == [["DEFINITION_AXIS_NOT_UNIT", "joints[1].axis"]]
    ambiguous = explicit()
    ambiguous["joints"][1]["origin"] = {"translation_m": [0.3, 0, 0], "rpy_rad": [0, 0, 1],
                                        "quaternion_xyzw": [0, 0, 0, 1]}
    assert codes(D.validate(ambiguous)[1]) == [
        ["DEFINITION_CONFLICTING_ROTATION", "joints[1].origin"]]


def test_a_closed_chain_is_kept_and_reported_but_never_ready():
    document = explicit()
    document["joints"].append({"id": "j3", "type": "revolute", "parent": "base",
                               "child": "fore", "origin": IDENT, "axis": [0, 0, 1]})
    assert codes(D.validate(document)[1]) == [["DEFINITION_MULTIPLE_PARENTS", "joints[2].child"]]
    kept, found = retain_closed_chain(document)
    assert codes(found) == [["DEFINITION_CLOSED_CHAIN", "joints[2].child"]]
    definition, problems = D.validate(kept)
    assert definition is not None and problems == []
    assert definition.extensions["rdsa.closed_chain"][0]["id"] == "j3"
    for profile in D.PROFILES:
        if profile != "geometry":
            assert "DEFINITION_CLOSED_CHAIN" in [
                d.code for d in D.readiness(definition, profile).questions]


def test_explicit_chain_follows_the_hand_computation():
    definition = D.validate(explicit())[0]
    assert definition is not None
    q1, q2 = 0.5, -0.8
    # By hand: Tz(0.1) Rz(q1) Tx(0.3) Ry(q2) Tx(0.2).
    expected = (math.cos(q1) * (0.3 + 0.2 * math.cos(q2)),
                math.sin(q1) * (0.3 + 0.2 * math.cos(q2)), 0.1 - 0.2 * math.sin(q2))
    assert position(frame_pose(definition, "flange", {"j1": q1, "j2": q2})) == \
        pytest.approx(expected, abs=1e-12)
    with pytest.raises(DiagnosticError):
        frame_pose(definition, "flange", {"j9": 1})


def test_a_coupled_joint_follows_its_leader():
    document = explicit()
    document["joints"][1]["coupling"] = {"joint": "j1", "multiplier": -2, "offset": 0.1}
    definition = D.validate(document)[0]
    assert definition is not None
    led = frame_pose(definition, "flange", {"j1": 0.3})
    free = frame_pose(D.validate(explicit())[0], "flange", {"j1": 0.3, "j2": -0.5})
    assert position(led) == pytest.approx(position(free), abs=1e-12)
    with pytest.raises(DiagnosticError):
        frame_pose(definition, "flange", {"j2": 0.1})


# Meshes in assembly coordinates --------------------------------------------------------------


def test_a_mesh_in_assembly_coordinates_does_not_jump_and_turns_about_its_joint():
    definition = D.validate(explicit())[0]
    assert definition is not None
    origin = geometry_origin_from_assembly(definition, "fore")
    poses = link_poses(definition)
    # A vertex at (0.45, 0, 0.1) of the CAD export: on the forearm, 0.15 m past joint j2.
    vertex = (0.45, 0.0, 0.1)

    def world(q: dict) -> tuple[float, float, float]:
        mesh = times(link_poses(definition, q)["fore"], from_transform(origin))
        return tuple(sum(mesh[r][c] * (vertex + (1.0,))[c] for c in range(4))
                     for r in range(3))  # type: ignore[return-value]
    assert world({}) == pytest.approx(vertex, abs=1e-15)  # where the CAD put it
    assert position(poses["fore"]) == pytest.approx((0.3, 0, 0.1))
    # About y through (0.3, 0, 0.1): 0.15 m out, turned by q2 = 0.4 rad, by hand.
    q2 = 0.4
    assert world({"j2": q2}) == pytest.approx(
        (0.3 + 0.15 * math.cos(q2), 0.0, 0.1 - 0.15 * math.sin(q2)), abs=1e-12)
    placed = from_quaternion((0, 0, 0, 1), (0.01, 0.0, 0.0))  # a CAD frame offset 10 mm
    assert geometry_origin_from_assembly(definition, "fore", placed).translation_m == \
        pytest.approx((-0.29, 0.0, -0.1))


def test_the_fixture_tables_build(tmp_path):
    for name in ("planar_standard.csv", "planar_modified.csv"):
        text = (FIXTURES / name).read_text(encoding="utf-8")
        tool = Transform(translation_m=(0.2, 0, 0), rpy_rad=(0, 0, 0)) \
            if "modified" in name else None
        table, found = dh.read_csv(text, base=BASE, tool=tool)
        assert table is not None, codes(found)
        definition, found = dh.build(table, id="planar")
        assert definition is not None, codes(found)
        frame = "tcp" if tool else "flange"
        assert tip(definition, HALF, -HALF, frame) == pytest.approx((0.2, 0.3, 0), abs=1e-12)
        assert D.readiness(definition, "kinematic").status == "ready"
        path = tmp_path / f"{name}.json"
        path.write_text(D.to_json(definition), encoding="utf-8")
        assert D.load_file(path)[0] == definition
