"""Forward kinematics and joint semantics across exported runtimes (#252).

The reference is checked against poses worked out by hand (fixtures/parity/reference.json), the
#266 analytic robot and the #233 semantics cases. Each runtime then has a negative control: a
deliberately wrong export must fail, and say where. MuJoCo runs where it is installed."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest
from rdsa.export.kinematics import Pose, angle_between, distance, link_pose
from rdsa.resolve import read_urdf
from rdsa.verify.parity import (
    Fused,
    Vector,
    compare_runtime,
    compose,
    inverse,
    joint_vectors,
    reference_poses,
)

FIXTURES = Path(__file__).parent / "fixtures"
URDF = (FIXTURES / "parity" / "reference.urdf").read_text()
CASES = json.loads((FIXTURES / "parity" / "reference.json").read_text())["cases"]
GP110 = (FIXTURES / "physical" / "gp110.urdf").read_text()
SEMANTICS = Path(__file__).parents[2] / "frontend" / "src" / "__tests__" / "semanticsCases.json"


def urdf_runtime(urdf: str):
    """The runtime 'an exported URDF, read again': its own frames, by its own joint names."""
    return lambda values: {link: link_pose(urdf, link, values)
                           for link in re.findall(r'<link name="([^"]+)"', urdf)}


def codes(parity) -> set[str]:
    return {d.code for d in parity.check.diagnostics}


# The reference itself ----------------------------------------------------------------------


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_reference_gives_the_poses_worked_out_by_hand(case):
    frames = CASES[case]["frames"]
    got = reference_poses(URDF, CASES[case]["joints"], list(frames))
    for name, want in frames.items():
        assert distance(got[name].xyz, tuple(want["xyz"])) < 1e-12, name
        assert angle_between(got[name].quat, tuple(want["quat"])) < 1e-12, name


def test_the_reference_agrees_with_the_266_analytic_robot():
    analytic = FIXTURES / "pose"
    urdf = (analytic / "analytic.urdf").read_text()
    for case in json.loads((analytic / "analytic.json").read_text())["cases"].values():
        got = reference_poses(urdf, case["joints"], list(case["frames"]))
        for name, want in case["frames"].items():
            assert distance(got[name].xyz, tuple(want["xyz"])) < 1e-12


def test_the_reference_agrees_with_the_233_semantics_cases():
    from rdsa.export.kinematics import quaternion

    cases = json.loads(SEMANTICS.read_text())
    checked = 0
    for case in (c for c in cases.values() if isinstance(c, dict) and "urdf" in c):
        for link, entry in case["semantics"]["links"].items():
            frame = entry["frame"]
            if frame is None or link == "world":
                continue
            got = reference_poses(case["urdf"], {}, [link])[link]
            rotation = (tuple(frame[3:6]), tuple(frame[6:9]), tuple(frame[9:12]))
            assert distance(got.xyz, tuple(frame[:3])) < 1e-8, link
            assert angle_between(got.quat, quaternion(rotation)) < 1e-6, link  # type: ignore
            checked += 1
    assert checked >= 3


def test_the_vectors_are_inside_the_limits_and_the_same_each_time():
    vectors = joint_vectors(URDF)
    assert [v.label for v in vectors] == ["neutral", "only finger_joint", "only joint_1",
                                         "only slide", "combined"]
    assert "finger_mimic" not in vectors[0].values  # a mimic joint follows its joint
    limits = {"joint_1": (-3.14159, 3.14159), "slide": (0, 0.3), "finger_joint": (0, 0.04)}
    for vector in vectors:
        for joint, value in vector.values.items():
            low, high = limits[joint]
            assert low <= value <= high
    alone = {v.label[5:]: v.values[v.label[5:]] for v in vectors if v.label.startswith("only")}
    assert all(value != 0 for value in alone.values())
    assert joint_vectors(URDF) == vectors
    assert joint_vectors(read_urdf(URDF)) == vectors  # from a ResolvedModel too
    continuous = joint_vectors("""<robot name="r"><link name="a"/><link name="b"/>
      <joint name="spin" type="continuous"><parent link="a"/><child link="b"/>
      <axis xyz="0 0 1"/></joint></robot>""")
    assert continuous[1].values == {"spin": 0.37}


# Negative controls on the URDF runtime -------------------------------------------------------


def test_the_same_urdf_passes_with_a_per_pose_table():
    parity = compare_runtime(URDF, "urdf", urdf_runtime(URDF),
                             pairs=(("base_link", "flange"), ("flange", "tcp")))
    assert parity.status == "pass", parity.check.diagnostics
    assert {r["status"] for r in parity.rows} == {"pass"}
    assert {r["frame"] for r in parity.rows} >= {"tcp", "finger_right", "base_link->flange",
                                                 "flange->tcp"}
    assert len({r["vector"] for r in parity.rows}) == 5
    assert parity.worst()["position_m"] < 1e-12  # type: ignore[index]


def test_an_inverted_axis_passes_at_zero_and_fails_when_moved():
    flipped = URDF.replace('<axis xyz="0 0 1"/>', '<axis xyz="0 0 -1"/>')
    at_zero = compare_runtime(URDF, "urdf", urdf_runtime(flipped),
                              vectors=[joint_vectors(URDF)[0]])
    assert at_zero.status == "pass"
    parity = compare_runtime(URDF, "urdf", urdf_runtime(flipped))
    assert parity.status == "fail"
    assert {r["vector"] for r in parity.rows if r["status"] == "fail"} == {"only joint_1",
                                                                          "combined"}
    reversed_ = [d for d in parity.check.diagnostics if d.code == "JOINT_DIRECTION_REVERSED"]
    assert [d.entity for d in reversed_] == ["joint_1"]
    divergence = {d.entity for d in parity.check.diagnostics if d.code == "KINEMATIC_DIVERGENCE"}
    assert divergence == {"joint_1"}  # link_1 is turned the other way: the first frame off


def test_a_600_mm_spacer_discrepancy_is_localized():
    short = URDF.replace('<origin xyz="0 0 0.6"/>', '<origin xyz="0 0 0"/>')
    parity = compare_runtime(URDF, "urdf", urdf_runtime(short))
    assert parity.status == "fail"
    found = [d for d in parity.check.diagnostics if d.code == "KINEMATIC_DIVERGENCE"]
    assert {d.entity for d in found} == {"spacer"}
    assert len(found) == len(parity.vectors)  # at every vector, the same joint
    assert all(d.observed["position_m"] == pytest.approx(0.6) for d in found)
    assert "JOINT_DIRECTION_REVERSED" not in codes(parity)
    assert parity.worst()["position_m"] == pytest.approx(0.6)  # type: ignore[index]


def test_equivalent_quaternion_signs_and_decompositions_pass():
    flipped = urdf_runtime(URDF)

    def minus(values):
        return {k: Pose(p.xyz, tuple(-q for q in p.quat)) for k, p in flipped(values).items()}

    assert compare_runtime(URDF, "urdf", minus).status == "pass"
    # the spacer as two fixed joints of 0.3 m, and the base turn as roll pi, pitch pi, yaw -pi/2
    split = URDF.replace(
        '<parent link="base_link"/><child link="spacer_top"/><origin xyz="0 0 0.6"/>',
        '<parent link="base_link"/><child link="spacer_mid"/><origin xyz="0 0 0.3"/>'
        '</joint><link name="spacer_mid"/><joint name="spacer_b" type="fixed">'
        '<parent link="spacer_mid"/><child link="spacer_top"/><origin xyz="0 0 0.3"/>').replace(
        'rpy="0 0 1.5707963267948966"',
        'rpy="3.141592653589793 3.141592653589793 -1.5707963267948966"')
    assert split != URDF
    parity = compare_runtime(URDF, "urdf", urdf_runtime(split))
    assert parity.status == "pass", parity.check.diagnostics


def test_a_missing_frame_fails_unless_a_valid_mapping_rebuilds_it():
    def fused(values):  # a runtime that merged flange and tcp into slider
        poses = urdf_runtime(URDF)(values)
        return {k: v for k, v in poses.items() if k not in ("flange", "tcp")}

    parity = compare_runtime(URDF, "fused", fused)
    assert parity.status == "fail"
    assert {d.entity for d in parity.check.diagnostics if d.code == "FRAME_MISSING"} == {
        "flange", "tcp"}
    mapped = compare_runtime(URDF, "fused", fused,
                             mapping={"flange": Fused("slider"), "tcp": Fused("slider")})
    assert mapped.status == "pass" and mapped.mapped == {"flange": "fused into slider",
                                                         "tcp": "fused into slider"}
    # a prismatic joint lies between tcp and link_1: that is not a fusion
    wrong = compare_runtime(URDF, "fused", fused, mapping={"tcp": Fused("link_1"),
                                                           "flange": Fused("slider")})
    assert wrong.status == "fail" and "FRAME_MAPPING_INVALID" in codes(wrong)


def test_renamed_frames_and_joints_are_mapped():
    prefixed = re.sub(r'((?:name|link|joint)=")(?!world")', r"\g<1>left_", URDF)
    links = re.findall(r'<link name="([^"]+)"', URDF)
    parity = compare_runtime(URDF, "urdf", urdf_runtime(prefixed),
                             mapping={k: f"left_{k}" for k in links if k != "world"},
                             joints={j: f"left_{j}" for j in ("joint_1", "slide",
                                                               "finger_joint")})
    assert parity.status == "pass", parity.check.diagnostics


def test_a_runner_that_did_not_run_or_broke_never_passes():
    assert compare_runtime(URDF, "mujoco", None).status == "not_run"
    assert compare_runtime(URDF, "mujoco", None).rows == []

    def broken(_values):
        raise RuntimeError("segfault in the simulator")

    parity = compare_runtime(URDF, "mujoco", broken)
    assert parity.status == "fail" and "RUNTIME_POSES_FAILED" in codes(parity)
    assert {r["status"] for r in parity.rows} == {"not_run"}

    def nan(values):
        poses = urdf_runtime(URDF)(values)
        return {**poses, "tcp": Pose((math.nan, 0, 0), (0, 0, 0, 1))}

    assert compare_runtime(URDF, "mujoco", nan).status == "fail"


def test_a_looser_tolerance_needs_a_measured_reason():
    off = URDF.replace('<origin xyz="0 0 0.15"/>', '<origin xyz="0 0 0.1502"/>')
    assert compare_runtime(URDF, "usd", urdf_runtime(off)).status == "fail"
    lax = compare_runtime(URDF, "usd", urdf_runtime(off), position_m=1e-3)
    assert lax.status == "fail" and "VERIFIER_TOLERANCE_UNJUSTIFIED" in codes(lax)
    ok = compare_runtime(URDF, "usd", urdf_runtime(off), position_m=1e-3,
                         justification="float32 points, measured 0.2 mm at 1.3 m")
    assert ok.status == "pass" and ok.as_dict()["tolerance"]["justification"]


def test_the_result_file_is_reproducible(tmp_path):
    one = compare_runtime(URDF, "urdf", urdf_runtime(URDF)).as_json()
    two = compare_runtime(URDF, "urdf", urdf_runtime(URDF)).as_json()
    assert one == two
    (tmp_path / "parity.json").write_text(one)
    loaded = json.loads((tmp_path / "parity.json").read_text())
    assert loaded["schema"] == "rdsa.parity" and loaded["status"] == "pass"
    assert loaded["scope"].startswith("geometry")


def test_pose_algebra():
    a = Pose((1.0, 2.0, 3.0), (0.0, 0.0, math.sin(0.4), math.cos(0.4)))
    back = compose(a, inverse(a))
    assert distance(back.xyz, (0, 0, 0)) < 1e-12 and angle_between(back.quat, (0, 0, 0, 1)) < 1e-12


# A second catalog arm, from a ResolvedModel -------------------------------------------------


def test_the_gp110_against_its_own_urdf_and_a_flipped_wrist():
    model = read_urdf(GP110)
    assert compare_runtime(model, "urdf", urdf_runtime(GP110),
                           pairs=(("base_link", "flange"), ("flange", "tool0"))).status == "pass"
    flipped = GP110.replace('<axis xyz="-1 0 0" />', '<axis xyz="1 0 0" />', 1)  # joint_4
    assert flipped != GP110
    parity = compare_runtime(model, "urdf", urdf_runtime(flipped))
    assert [d.entity for d in parity.check.diagnostics
            if d.code == "JOINT_DIRECTION_REVERSED"] == ["joint_4"]


# MuJoCo, where it is installed --------------------------------------------------------------


def mujoco_runtime(urdf: str):
    """MuJoCo's own URDF reader and forward kinematics. It fuses fixed links into their parent
    body and turns a mimic joint into a joint equality, which this sets as MuJoCo would hold it."""
    mujoco = pytest.importorskip("mujoco")
    model = mujoco.MjModel.from_xml_string(urdf)
    data = mujoco.MjData(model)
    joint_of = {model.joint(i).name: i for i in range(model.njnt)}
    couplings = [(int(model.eq_obj1id[i]), int(model.eq_obj2id[i]), model.eq_data[i][:2])
                 for i in range(model.neq) if model.eq_type[i] == mujoco.mjtEq.mjEQ_JOINT]

    def poses(values):
        data.qpos[:] = 0
        for name, value in values.items():
            data.qpos[model.jnt_qposadr[joint_of[name]]] = value
        for follower, leader, (offset, gain) in couplings:
            lead = data.qpos[model.jnt_qposadr[leader]]
            data.qpos[model.jnt_qposadr[follower]] = offset + gain * lead
        mujoco.mj_kinematics(model, data)
        found = {}
        for i in range(model.nbody):
            w, x, y, z = data.xquat[i]
            found[model.body(i).name] = Pose(tuple(data.xpos[i]), (x, y, z, w))
        return found

    return poses, mujoco.__version__


FUSED = {"base_link": Fused("world"), "spacer_top": Fused("world"), "flange": Fused("slider"),
         "tcp": Fused("slider")}


def test_mujoco_matches_the_reference_and_its_negative_control_fails(tmp_path):
    poses, version = mujoco_runtime(URDF)
    plain = compare_runtime(URDF, "mujoco", poses)
    assert plain.status == "fail"  # it fused four links: missing unless mapped
    assert {d.entity for d in plain.check.diagnostics if d.code == "FRAME_MISSING"} == set(FUSED)
    parity = compare_runtime(URDF, "mujoco", poses, mapping=FUSED,
                             pairs=(("base_link", "flange"), ("flange", "tcp")))
    (tmp_path / f"mujoco-{version}.json").write_text(parity.as_json())
    assert parity.status == "pass", parity.check.diagnostics
    assert parity.worst()["position_m"] < 1e-9  # type: ignore[index]
    # negative control: the same export with joint_1 reversed
    wrong, _ = mujoco_runtime(URDF.replace('<axis xyz="0 0 1"/>', '<axis xyz="0 0 -1"/>'))
    control = compare_runtime(URDF, "mujoco", wrong, mapping=FUSED)
    assert control.status == "fail"
    assert "JOINT_DIRECTION_REVERSED" in codes(control)


def test_mujoco_refuses_the_gp110_without_masses_and_matches_it_with_them():
    """As #251 says of mjcf: MuJoCo does not compile moving bodies without mass."""
    mujoco = pytest.importorskip("mujoco")
    bare = re.sub(r"\s*<(visual|collision)>.*?</\1>", "", GP110, flags=re.S)
    with pytest.raises(ValueError, match="mass and inertia"):
        mujoco.MjModel.from_xml_string(bare)
    weighed = re.sub(r'<link name="(link_\d)">', r'<link name="\1"><inertial><mass value="10"/>'
                     r'<inertia ixx="1" ixy="0" ixz="0" iyy="1" iyz="0" izz="1"/></inertial>',
                     bare)
    poses, _ = mujoco_runtime(weighed)
    parity = compare_runtime(read_urdf(GP110), "mujoco", poses,
                             mapping={"base_link": Fused("world"), "base": Fused("world"),
                                      "flange": Fused("link_6"), "tool0": Fused("link_6")})
    assert parity.status == "pass", parity.check.diagnostics
    assert len(parity.vectors) == 8  # neutral, six alone, combined
    assert Vector("neutral", {f"joint_{i}": 0.0 for i in range(1, 7)}) == parity.vectors[0]
