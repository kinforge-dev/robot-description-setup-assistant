"""The pure-Python parts of the simulator exports (#253, #255): no MuJoCo or USD needed."""
from __future__ import annotations

import itertools
import math

import pytest
from rdsa.export.kinematics import axis_matrix, link_pose
from rdsa.export.simtree import align, inverse, mul, rotate_inertia, tree
from rdsa.resolve import read_urdf
from rdsa.targets.builtin import default_registry
from rdsa.verify.poses import compare, joint_vectors

ARM = """<robot name="a"><link name="base"/><link name="l1"/><link name="l2"/><link name="f"/>
<joint name="j1" type="revolute"><parent link="base"/><child link="l1"/><axis xyz="0 0 1"/>
  <limit lower="-3" upper="3"/></joint>
<joint name="j2" type="prismatic"><parent link="l1"/><child link="l2"/><axis xyz="1 0 0"/>
  <origin xyz="0 0 0.5" rpy="0 0.3 0"/><limit lower="0.1" upper="0.2"/></joint>
<joint name="j3" type="continuous"><parent link="l2"/><child link="f"/><axis xyz="0 1 0"/>
  <mimic joint="j1" multiplier="2"/></joint></robot>"""


@pytest.mark.parametrize("axis", [(1, 0, 0), (0, -1, 0), (0, 0, -1), (0.6, 0.8, 0),
                                  (-0.3, 0.1, 0.95)])
def test_align_turns_the_usd_token_onto_the_urdf_axis(axis):
    token, rotation = align(axis)
    unit = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}[token]
    norm = math.sqrt(sum(v * v for v in axis))
    turned = [sum(rotation[i][k] * unit[k] for k in range(3)) for i in range(3)]
    assert turned == pytest.approx([v / norm for v in axis], abs=1e-12)
    # and a turn about the token in the aligned frame is the URDF turn about the axis
    q = 0.7
    a = rotation
    at = tuple(tuple(a[j][i] for j in range(3)) for i in range(3))
    composed = mul(mul((a, (0, 0, 0)), (axis_matrix(unit, q), (0, 0, 0))), (at, (0, 0, 0)))[0]
    assert [v for row in composed for v in row] == pytest.approx(
        [v for row in axis_matrix(axis, q) for v in row], abs=1e-12)


def test_the_joint_vectors_stay_in_their_limits_and_skip_mimic_joints():
    vectors = joint_vectors(ARM)
    assert list(vectors) == ["zero", "only_j1", "only_j2", "combined"]
    for values in vectors.values():
        assert "j3" not in values
        assert -3 <= values.get("j1", 0) <= 3
        assert 0.1 <= values.get("j2", 0.15) <= 0.2
    assert vectors["only_j1"] == {"j1": 0.4} and vectors["combined"]["j1"] == 0.4
    assert vectors == joint_vectors(ARM)  # deterministic


def test_compare_names_a_runtime_that_did_not_run_or_broke():
    check, rows = compare(ARM, None, runtime="nothing")
    assert check.status == "not_run" and rows == []

    def broken(values):
        raise RuntimeError("no model")

    check, _ = compare(ARM, broken, runtime="broken")
    assert check.status == "fail" and check.diagnostics[0].code == "RUNTIME_POSE_FAILED"
    check, _ = compare(ARM, lambda values: {}, runtime="empty", vectors={"zero": {}})
    assert {d.code for d in check.diagnostics} == {"FRAME_MISSING"}


def test_compare_passes_the_reference_itself_with_quaternion_signs_flipped():
    def same(values):
        out = {}
        for link in ("base", "l1", "l2", "f"):
            pose = link_pose(ARM, link, values)
            out[link] = type(pose)(pose.xyz, tuple(-v for v in pose.quat))
        return out

    check, rows = compare(ARM, same, runtime="itself")
    assert check.status == "pass" and len(rows) == 4


def test_the_tree_gives_world_poses_with_mimic_joints():
    shape = tree(read_urdf(ARM))
    poses = shape.world_at({"j1": 0.4, "j2": 0.15})
    want = link_pose(ARM, "f", {"j1": 0.4, "j2": 0.15})
    assert list(poses["f"][1]) == pytest.approx(list(want.xyz), abs=1e-12)
    assert mul(poses["l2"], inverse(poses["l2"]))[1] == pytest.approx((0, 0, 0), abs=1e-12)


def test_an_inertia_tensor_turns_with_its_frame():
    rotation = axis_matrix((0, 0, 1), math.pi / 2)
    turned = rotate_inertia(rotation, ((1, 0, 0), (0, 2, 0), (0, 0, 3)))
    assert [turned[i][i] for i in range(3)] == pytest.approx([2, 1, 3])
    for i, j in itertools.combinations(range(3), 2):
        assert turned[i][j] == pytest.approx(turned[j][i])


def test_the_simulator_targets_are_registered_with_their_levels():
    registry = default_registry()
    assert {"mjcf", "usd_stage"} <= set(registry.ids())
    assert set(registry.get("mjcf").verifier.levels) == {"compile", "kinematics", "simulation"}
    assert set(registry.get("usd_stage").verifier.levels) == {"stage", "articulation"}
    options = registry.options("usd_stage", {"profile": "visual"})
    assert options.profile == "visual" and options.root == "fixed"
    found = {entry["id"]: entry for entry in registry.capabilities()}
    assert isinstance(found["mjcf"]["export"]["available"], bool)
    assert "simulation" in found["mjcf"]["verify"]
    preflight = registry.preflight(read_urdf(ARM), "mjcf")
    assert preflight.ok and {loss.feature for loss in preflight.losses} >= {"joint.mimic"}
    meshed = read_urdf(ARM.replace('<link name="l1"/>', '<link name="l1"><collision><geometry>'
                                   '<mesh filename="m.stl"/></geometry></collision></link>'))
    for target in ("mjcf", "usd_stage"):
        blocked = registry.preflight(meshed, target)
        assert [d.code for d in blocked.blocked] == ["TARGET_APPROXIMATION_NEEDS_CONSENT"]
        assert registry.preflight(meshed, target, allow=("geometry.mesh.collision",)).ok
