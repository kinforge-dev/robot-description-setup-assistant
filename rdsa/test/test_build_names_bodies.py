"""build_robot and the exports for a robot whose inputs fix its names, stand it on a pedestal
and give collision meshes of their own (#581, #582, #583), and the MoveIt groups and states
that follow from them (#584). Found in the MoveIt benchmark pilot (#550): the agent rewrote
RDSA's URDF and SRDF by hand for each of these."""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}


def _context(tmp_path):
    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    # A pedestal and a simpler collision mesh of link_2, as the pilot's inputs had.
    pieces = {"pedestal.stl": ((0.5, 0.5, 0.75), (0, 0, 0.375)),
              "link_2_collision.stl": ((0.42, 0.12, 0.12), (-0.2, 0, 0))}
    for name, (size, centre) in pieces.items():
        (source / "arm" / "meshes" / name).write_bytes(
            demo_robot.stl(demo_robot.corners(size, centre), 1000.0))
    work.mkdir()
    return source, work, server.context_of(server.arguments(
        ["--input", str(source), "--output", str(work)]))


def _call(source, **more):
    from test_drafts import _bodies_call

    args = _bodies_call(source)
    for body in args["bodies"]:
        if body["link"] == "demo_arm/link_2":
            body["collision_mesh"] = "meshes/link_2_collision.stl"
    args["bodies"].append({"link": "pedestal/pedestal", "mesh": "meshes/pedestal.stl",
                           "unit": "mm"})
    arm, jaws = args["components"]
    pedestal = {"id": "pedestal", "generator": "fixed_body", "folder": "arm",
                "top": {"translation_m": [0, 0, 0.75], "rpy_rad": [0, 0, 0]},
                "transform": ZERO}
    arm["parent"] = {"component": "pedestal"}
    args["components"] = [pedestal, arm, jaws]
    args["profile"] = "urdf"
    args.pop("masses_file")
    args.update(more)
    return args


def _names(urdf: str) -> tuple[set[str], set[str]]:
    robot = ET.fromstring(urdf)
    return ({e.get("name") for e in robot.iter("link")},
            {e.get("name") for e in robot.iter("joint")})


def test_build_robot_takes_names_a_pedestal_and_collision_meshes(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _context(tmp_path)
    args = _call(source)
    for component in args["components"]:
        if component["id"] != "pedestal":
            component["prefix"] = ""
    turn = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 1.5707963267948966]}
    args["components"][1]["flange"] = turn  # the pilot's flange: DH frame 6 turned about z
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    bundle = next(e for e in built.result.exports if e.target == "urdf_bundle")
    urdf = next((work / bundle.path).rglob("*.urdf")).read_text()
    links, joints = _names(urdf)
    assert {"base_link", "link_1", "link_6", "flange", "palm", "finger_left", "finger_right",
            "pad_left", "pad_right", "tcp", "pedestal_pedestal", "pedestal_top"} <= links
    assert {"j1", "j6", "finger_left_joint", "finger_right_joint"} <= joints
    assert {"demo_arm_mount", "demo_jaws_mount"} <= links  # RDSA's own, never shared
    assert not any(n.startswith("demo_arm_link") for n in links)
    robot = ET.fromstring(urdf)
    link_2 = robot.find("link[@name='link_2']")
    assert [m.get("filename").rsplit("/", 1)[-1] for m in link_2.iter("mesh")] == [
        "link_2.stl", "link_2_collision.stl"]  # visual, then its own collision
    assert link_2.find("collision/geometry/mesh").get("filename").endswith("_collision.stl")
    assert "demo_arm/link_2" not in built.result.collision_from_visual
    assert "demo_arm/link_1" in built.result.collision_from_visual
    # The arm stands on the pedestal's top: base_link 0.75 m up.
    placed = {b.link: b for b in built.result.bodies}
    assert placed["demo_arm/base_link"].mesh_xyz_m == pytest.approx((0, 0, 0.75))
    assert placed["pedestal/pedestal"].mesh_xyz_m == pytest.approx((0, 0, 0))
    assert built.result.tcp_xyz_m[2] == pytest.approx(0.75 + 0.75)
    package = next(e for e in built.result.exports if e.target == "ros2_description")
    xacro = next((work / package.path).rglob("*.urdf.xacro")).read_text()
    assert 'mount_prefix="demo_arm_"' in xacro
    joint = robot.find("joint[@name='flange_joint']/origin")
    assert [float(v) for v in joint.get("rpy").split()][2] == pytest.approx(1.5707963, abs=1e-6)
    checks = {c.id: c.status for c in built.result.checks}
    assert checks["kinematics.dh_table"] == "pass", built.result.checks


def test_a_fixed_body_needs_top_and_no_file(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, _work, context = _context(tmp_path)
    args = _call(source)
    args["components"][0].pop("top")
    args["components"][0]["file"] = "arm/dh.csv"
    refused = server.call(context, TOOLS["build_robot"], args)
    assert [d.code for d in refused.diagnostics] == ["ARGUMENT_CONFLICT"]
    args["components"][0].pop("file")
    refused = server.call(context, TOOLS["build_robot"], args)
    assert [(d.code, d.path) for d in refused.diagnostics] == [
        ("ARGUMENT_MISSING", "components.pedestal.top")]


def test_moveit_export_ends_the_arm_at_the_tcp_with_gripper_states_and_home(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _context(tmp_path)
    args = _call(source)
    for component in args["components"]:
        if component["id"] != "pedestal":
            component["prefix"] = ""
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    exported = server.call(context, TOOLS["export_model"], {
        "model": built.result.model, "target": "moveit_config",
        "expected_revision": built.result.model_revision,
        "options": {"home": {"j2": 0.1, "finger_left_joint": 0.01}}})
    assert exported.status == "ok", exported.diagnostics
    package = next((work / exported.result.path).glob("*_moveit_config"))
    srdf = ET.fromstring(next((package / "config").glob("demo.srdf.xacro")).read_text()
                         .replace("$(arg prefix)", ""))
    chain = srdf.find("group[@name='arm']/chain")
    assert (chain.get("base_link"), chain.get("tip_link")) == ("base_link", "tcp")
    states = {(s.get("name"), s.get("group")): {j.get("name"): float(j.get("value"))
                                                for j in s.iter("joint")}
              for s in srdf.iter("group_state")}
    assert states[("open", "gripper")] == {"finger_left_joint": pytest.approx(0.04)}
    assert states[("closed", "gripper")] == {"finger_left_joint": 0.0}
    assert states[("home", "gripper")] == {"finger_left_joint": 0.01}
    assert states[("home", "arm")]["j2"] == 0.1
    assert srdf.find("end_effector").get("parent_link") == "flange"
    assert srdf.find("disable_collisions[@link1='pedestal_pedestal']") is not None or \
        srdf.find("disable_collisions[@link2='pedestal_pedestal']") is not None
    import yaml

    ompl = yaml.safe_load((package / "config" / "ompl_planning.yaml").read_text())
    assert ompl["arm"]["longest_valid_segment_fraction"] == 0.005  # a thin wall stays a wall
    from rdsa.export.moveit import check_static

    urdf = next((work / exported.result.path).rglob("demo.urdf")).read_text()
    assert check_static(package, urdf) == []
    flange = server.call(context, TOOLS["export_model"], {
        "model": built.result.model, "target": "moveit_config",
        "expected_revision": built.result.model_revision, "options": {"tip": "flange"},
        "output_name": "flange-tip"})
    assert flange.status == "ok", flange.diagnostics
    text = next((work / flange.result.path).rglob("demo.srdf.xacro")).read_text()
    assert 'tip_link="$(arg prefix)flange"' in text
