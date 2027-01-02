"""The MoveIt 2 configuration target (#257), without ROS: groups, TCP, prefix, home against
limits, joint limits, collision policy, staged updates and the generated level of the verifier.
The Jazzy half (build, move_group, plans) is tests/planning/run_moveit.py, in CI."""
from __future__ import annotations

import json
import math
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests" / "runtime_gate")]

TURN = math.pi / 2


@pytest.fixture(scope="module")
def cell(tmp_path_factory):
    """The #300 demo cell, authored in process, with the jaws turned by 90° on the flange."""
    import demo_robot
    import run_gate
    from rdsa.api import Client

    root = tmp_path_factory.mktemp("cell")
    source, work = root / "source", root / "work"
    source.mkdir()
    work.mkdir()
    demo_robot.write(source)
    client = Client([ROOT / "rdsa_parts" / "catalog.yaml"], source, work)

    def call(name, arguments, status="ok"):
        return run_gate.must(client.call(name, arguments).model_dump(mode="json"), status)

    zero = run_gate.ZERO
    call("create_draft", {"project": "p", "id": "demo_cell", "title": "demo_cell"})
    revision = call("draft_generate", {"project": "p", "expected_revision": 1, "id": "demo_arm",
                                       "generator": "dh_table", "file": "arm/dh.csv",
                                       "base": zero})["result"]["revision"]
    revision = call("draft_generate", {"project": "p", "expected_revision": revision,
                                       "id": "demo_jaws", "generator": "parallel_jaws",
                                       "file": "gripper/jaws.yaml"})["result"]["revision"]
    edits = []
    for component, link, path, unit, inertial in run_gate.pieces("demo_cell", source):
        edits += [{"op": "set", "path": f"{component}/links/{link}/geometry", "value": [{
            "id": "body", "role": "both", "shape": "mesh", "mesh": {"path": path, "unit": unit},
            "origin": zero}]},
            {"op": "set", "path": f"{component}/links/{link}/inertial", "value": inertial}]
    call("edit_draft", {"project": "p", "expected_revision": revision, "edits": edits})
    handles = {c: call("finalize_draft", {"project": "p", "component": c, "folder": f})[
        "result"]["handle"] for c, f in (("demo_arm", "arm"), ("demo_jaws", "gripper"))}
    model = call("resolve_assembly", {"spec": {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": handles["demo_arm"]},
         "transform": zero},
        {"id": "gripper", "source": {"kind": "local", "handle": handles["demo_jaws"]},
         "parent": {"instance": "arm", "frame": "flange"},
         "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, TURN]}}]}})
    counter = iter(range(1000))

    def export(options=None, status="ok", target="moveit_config"):
        answer = client.call("export_model", {
            "model": model["result"]["handle"], "target": target,
            "options": options or {}, "output_name": f"m{next(counter)}"}).model_dump(
                mode="json")
        if status != "ok":
            assert answer["status"] != "ok", answer
            return answer
        run_gate.must(answer)
        return work / answer["result"]["path"], answer["result"]

    return {"export": export, "call": call, "client": client}


def package(path: Path) -> Path:
    return next(path.glob("*_moveit_config"))


def manifest(path: Path) -> dict:
    return json.loads((package(path) / "rdsa_moveit.json").read_text())


def srdf(path: Path, prefix: str = "") -> ET.Element:
    text = (package(path) / "config" / "demo_cell.srdf.xacro").read_text()
    return ET.fromstring(text.replace("$(arg prefix)", prefix))


def test_both_packages_are_written_and_the_target_is_registered(cell):
    from rdsa.targets.builtin import default_registry

    assert "moveit_config" in default_registry().ids()
    path, result = cell["export"]()
    assert result["entry"] == "demo_cell_moveit_config"
    assert (path / "demo_cell_description" / "package.xml").is_file()
    files = {p.relative_to(package(path)).as_posix() for p in package(path).rglob("*")
             if p.is_file()}
    assert {"package.xml", "CMakeLists.txt", "config/demo_cell.srdf.xacro",
            "config/kinematics.yaml", "config/joint_limits.yaml", "config/ompl_planning.yaml",
            "config/moveit_controllers.yaml", "config/collisions_proposed.yaml",
            "config/user.srdf.xacro", "launch/move_group.launch.py", "launch/demo.launch.py",
            "rdsa_moveit.json", "README.md"} <= files
    depends = {e.text for e in ET.parse(package(path) / "package.xml").iter("exec_depend")}
    assert {"demo_cell_description", "moveit_ros_move_group", "moveit_kinematics",
            "moveit_planners_ompl", "moveit_configs_utils"} <= depends


def test_the_chain_ends_at_the_tcp_of_the_tool_on_the_flange(cell):
    """#584: the chain ended at the flange, so a pose goal of the TCP needed a tip change; the
    option tip keeps the flange."""
    path, _ = cell["export"]()
    found = manifest(path)
    assert found["groups"]["arm"]["chain"] == {"base_link": "demo_arm_base_link",
                                               "tip_link": "demo_jaws_tcp"}
    assert found["groups"]["gripper"]["states"] == {
        "closed": {"demo_jaws_finger_left_joint": 0.0},
        "open": {"demo_jaws_finger_left_joint": pytest.approx(0.04)}}
    flange, _ = cell["export"]({"tip": "flange"})
    assert manifest(flange)["groups"]["arm"]["chain"]["tip_link"] == "demo_arm_flange"
    assert found["groups"]["arm"]["joints"] == [f"demo_arm_j{i}" for i in range(1, 7)]
    assert found["tcp"] == {"frame": "gripper.tcp", "link": "demo_jaws_tcp",
                            "rigid_to": "demo_arm_flange"}
    gripper = found["groups"]["gripper"]
    assert gripper["joints"] == ["demo_jaws_finger_left_joint"]  # the follower is no input
    assert gripper["mimic"] == ["demo_jaws_finger_right_joint"]
    semantic = srdf(path)
    effector = semantic.find("end_effector")
    assert effector is not None and effector.get("parent_link") == "demo_arm_flange"
    links = {e.get("name") for e in semantic.findall("group[@name='gripper']/link")}
    assert "demo_jaws_tcp" in links and "demo_jaws_turn" not in links  # the turn is no link


def test_every_name_takes_the_prefix(cell):
    path, _ = cell["export"]()
    text = (package(path) / "config" / "demo_cell.srdf.xacro").read_text()
    semantic = srdf(path, "left_")
    for element in semantic.iter():
        for key in ("base_link", "tip_link", "link1", "link2", "parent_link"):
            if element.get(key):
                assert element.get(key).startswith("left_"), (element.tag, key)
    assert all(j.get("name").startswith("left_") for j in semantic.iter("joint"))
    assert '<xacro:arg name="prefix" default=""/>' in text
    common = (package(path) / "launch" / "moveit_common.py").read_text()
    assert "prefix + name" in common and '"prefix": prefix' in common


def test_home_is_checked_against_the_limits(cell):
    path, _ = cell["export"]({"home": {"demo_arm_j2": 1.0}})
    home = manifest(path)["home"]
    assert home["demo_arm_j2"] == {"value": 1.0, "source": "user"}
    assert home["demo_arm_j1"]["source"].startswith("derived")
    refused = cell["export"]({"home": {"demo_arm_j2": 2.5}}, status="error")
    problem = refused["diagnostics"][0]
    assert problem["code"] == "PLANNING_HOME_OUT_OF_LIMITS"
    assert problem["expected"] == pytest.approx([-2.0943951023931953, 2.0943951023931953])
    refused = cell["export"]({"home": {"demo_jaws_finger_right_joint": 0.0}}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_HOME_JOINT_UNKNOWN"  # it follows
    refused = cell["export"]({"home": {"demo_jaws_finger_left_joint": 0.5}}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_HOME_OUT_OF_LIMITS"
    # #584: the gripper's home, beside its open and closed states, is its group's.
    path, _ = cell["export"]({"home": {"demo_jaws_finger_left_joint": 0.01}})
    assert manifest(path)["groups"]["gripper"]["states"]["home"] == {
        "demo_jaws_finger_left_joint": 0.01}


def test_limits_come_from_the_urdf_and_no_acceleration_is_made_up(cell):
    import yaml

    path, _ = cell["export"]()
    limits = yaml.safe_load((package(path) / "config" / "joint_limits.yaml").read_text())
    urdf = ET.parse(path / "demo_cell_description" / "urdf" / "demo_cell.urdf")
    for joint in urdf.iter("joint"):
        name = joint.get("name")
        if name in limits["joint_limits"]:
            entry = limits["joint_limits"][name]
            assert entry["max_velocity"] == float(joint.find("limit").get("velocity"))
            assert entry["has_acceleration_limits"] is False
            assert "max_acceleration" not in entry
    assert "demo_jaws_finger_right_joint" not in limits["joint_limits"]
    kinematics = yaml.safe_load((package(path) / "config" / "kinematics.yaml").read_text())
    assert kinematics["arm"]["kinematics_solver"] == "kdl_kinematics_plugin/KDLKinematicsPlugin"
    found = manifest(path)
    assert found["kinematics"]["kind"] == "numeric"
    assert found["readiness"]["execution"].startswith("NOT_RUN")
    assert found["readiness"]["hardware"].startswith("NOT_RUN")
    assert "allow_trajectory_execution" in (package(path) / "launch" /
                                            "moveit_common.py").read_text()


def test_proposed_exclusions_wait_for_review(cell):
    path, _ = cell["export"]()
    key = "demo_jaws_finger_left|demo_jaws_finger_right"
    found = manifest(path)
    assert [p["key"] for p in found["collisions"]["proposed"]] == [key]
    applied = {(p["link1"], p["link2"]): p["reason"] for p in found["collisions"]["applied"]}
    assert applied[("demo_arm_base_link", "demo_arm_link_1")] == "Adjacent"
    assert all(reason == "Adjacent" for reason in applied.values())
    assert key in (package(path) / "config" / "collisions_proposed.yaml").read_text()
    pairs = {(e.get("link1"), e.get("link2")) for e in srdf(path).iter("disable_collisions")}
    assert ("demo_jaws_finger_left", "demo_jaws_finger_right") not in pairs
    for accept in ([key], ["Coupled"]):
        path, _ = cell["export"]({"accept_collision_exclusions": accept})
        pairs = {(e.get("link1"), e.get("link2"), e.get("reason"))
                 for e in srdf(path).iter("disable_collisions")}
        assert ("demo_jaws_finger_left", "demo_jaws_finger_right", "Coupled") in pairs
        assert manifest(path)["collisions"]["proposed"] == []
    refused = cell["export"]({"accept_collision_exclusions": ["a|b"]}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_EXCLUSION_UNKNOWN"


def test_a_pair_the_user_disables_needs_two_links_and_a_reason(cell):
    pair = {"link1": "demo_arm_base_link", "link2": "demo_arm_link_2", "why": "overlap"}
    path, _ = cell["export"]({"disable_collisions": [pair]})
    applied = manifest(path)["collisions"]["applied"]
    assert {"link1": "demo_arm_base_link", "link2": "demo_arm_link_2", "reason": "User",
            "why": "overlap"} in applied
    for bad, code in (({**pair, "why": " "}, "PLANNING_EXCLUSION_UNEXPLAINED"),
                      ({**pair, "link2": "nowhere"}, "PLANNING_EXCLUSION_UNKNOWN")):
        refused = cell["export"]({"disable_collisions": [bad]}, status="error")
        assert refused["diagnostics"][0]["code"] == code


def test_a_tcp_off_the_flange_is_refused(cell):
    refused = cell["export"]({"tcp": "arm.mount"}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_TCP_NOT_ON_FLANGE"
    refused = cell["export"]({"tcp": "nothing.tcp"}, status="error")
    assert refused["diagnostics"][0]["code"] == "FRAME_UNKNOWN"
    path, _ = cell["export"]({"tcp": "arm.flange"})
    assert manifest(path)["tcp"]["link"] == "demo_arm_flange"


def test_a_tcp_that_moves_with_a_finger_is_refused():
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.contracts.model import (
        Frame,
        InstanceRecord,
        Joint,
        Limit,
        Link,
        Origin,
        ResolvedModel,
        Trace,
    )
    from rdsa.export.moveit import plan_setup

    trace = Trace(provenance="user")
    zero = Origin()

    def joint(name, kind, parent, child):
        return Joint(name=name, type=kind, parent=parent, child=child, origin=zero,
                     axis=None if kind == "fixed" else (0.0, 0.0, 1.0),
                     limit=None if kind == "fixed" else Limit(lower=-1, upper=1, velocity=1),
                     trace=trace)

    links = ["world", "base", "l1", "flange", "finger", "tip"]
    model = ResolvedModel(
        name="r", root="world", identity={"resolver": "test", "model_revision": None,
                                           "recipe_sha256": "x", "urdf_sha256": "x",
                                           "assets_sha256": "x"},
        instances=(InstanceRecord(id="arm", part=None, kind="arm", package=None,
                                  repository=None, commit=None, license=None),),
        links=tuple(Link(name=n) for n in links),
        joints=(joint("j0", "fixed", "world", "base"), joint("j1", "revolute", "base", "l1"),
                joint("jf", "fixed", "l1", "flange"),
                joint("jg", "prismatic", "flange", "finger"),
                joint("jt", "fixed", "finger", "tip")),
        frames=(Frame(name="arm.flange", instance="arm", link="flange",
                      pose_at_zero=(0.0,) * 12, trace=trace),
                Frame(name="arm.tcp", instance="arm", link="tip", pose_at_zero=(0.0,) * 12,
                      trace=trace)))
    with pytest.raises(DiagnosticError) as error:
        plan_setup(model, description="d", xacro="r.urdf.xacro", urdf_links=set(links))
    assert error.value.diagnostics[0].code == "PLANNING_TCP_NOT_RIGID"


def test_the_generated_level_passes_and_planning_is_not_run_without_moveit(cell, tmp_path,
                                                                          monkeypatch):
    from rdsa.targets.planning import MoveItOptions, verify

    path, _ = cell["export"]()
    monkeypatch.setenv("RDSA_ROS_ROOT", str(tmp_path / "no-ros"))
    checks = {c.id: c for c in verify(path, "generated", MoveItOptions())}
    assert checks["files"].status == checks["static"].status == "pass"
    assert checks["execution"].status == "not_run" and not checks["execution"].required
    checks = {c.id: c for c in verify(path, "planning", MoveItOptions())}
    for id_ in ("build", "load", "groups", "fk", "plan", "unreachable", "collision"):
        assert checks[id_].status == "not_run", id_
        assert checks[id_].diagnostics[0].code == "RUNTIME_MISSING"
    _path, result = cell["export"]()
    answer = cell["call"]("verify_artifact", {"artifact": result["artifact"],
                                              "level": "generated"})
    assert answer["result"]["status"] == "pass"


def test_the_static_check_names_a_link_the_urdf_does_not_have(cell, tmp_path):
    from rdsa.export.moveit import check_static

    path, _ = cell["export"]()
    copy = tmp_path / "copy"
    shutil.copytree(path, copy)
    file = package(copy) / "config" / "demo_cell.srdf.xacro"
    file.write_text(file.read_text().replace('tip_link="$(arg prefix)demo_jaws_tcp"',
                                             'tip_link="$(arg prefix)demo_jaws_tc"'))
    urdf = (copy / "demo_cell_description" / "urdf" / "demo_cell.urdf").read_text()
    codes = {p.code for p in check_static(package(copy), urdf)}
    assert {"PLANNING_LINK_UNKNOWN", "PACKAGE_FILE_CHANGED"} <= codes


def test_a_new_export_never_overwrites_what_the_user_changed(cell, tmp_path):
    from rdsa.export.moveit import STAGED, stage_update

    old, _ = cell["export"]()
    mine = tmp_path / "mine"
    shutil.copytree(package(old), mine)
    (mine / "config" / "user.srdf.xacro").write_text("<robot><!-- mine --></robot>\n")
    edited = mine / "config" / "kinematics.yaml"
    edited.write_text(edited.read_text().replace("0.05", "0.1"))
    new, _ = cell["export"]({"home": {"demo_arm_j2": 0.5}})
    done = stage_update(mine, package(new))
    assert "config/demo_cell.srdf.xacro" in done["replaced"]
    assert "0.5" in (mine / "config" / "demo_cell.srdf.xacro").read_text()
    assert "config/kinematics.yaml" in done["kept"]  # the new export writes it the same
    assert "0.1" in edited.read_text()  # theirs stays
    assert "mine" in (mine / "config" / "user.srdf.xacro").read_text()
    # A change the new export also makes is staged beside it, not written over theirs.
    srdf_file = mine / "config" / "demo_cell.srdf.xacro"
    srdf_file.write_text(srdf_file.read_text() + "<!-- edited -->\n")
    newer, _ = cell["export"]({"home": {"demo_arm_j2": 0.25}})
    done = stage_update(mine, package(newer))
    assert "config/demo_cell.srdf.xacro" in done["staged"]
    assert "edited" in srdf_file.read_text()
    assert "0.25" in (mine / STAGED / "config" / "demo_cell.srdf.xacro").read_text()


def test_plans_are_timed_only_with_an_acceleration_for_every_joint(cell):
    import yaml

    path, _ = cell["export"]()
    pipeline = yaml.safe_load((package(path) / "config" / "ompl_planning.yaml").read_text())
    adapters = pipeline["response_adapters"]
    assert not any("TimeOptimal" in a for a in adapters)
    assert manifest(path)["time_parameterization"].startswith("NOT_RUN")
    names = list(manifest(path)["limits"])
    path, _ = cell["export"]({"acceleration_limits": {n: 2.0 for n in names}})
    pipeline = yaml.safe_load((package(path) / "config" / "ompl_planning.yaml").read_text())
    assert "default_planning_response_adapters/AddTimeOptimalParameterization" in \
        pipeline["response_adapters"]
    limits = yaml.safe_load((package(path) / "config" / "joint_limits.yaml").read_text())
    assert limits["joint_limits"][names[0]]["max_acceleration"] == 2.0
    assert manifest(path)["limits"][names[0]]["acceleration_source"] == "user"
    refused = cell["export"]({"acceleration_limits": {names[0]: 2.0}}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_ACCELERATION_PARTIAL"
    refused = cell["export"]({"acceleration_limits": {n: -1.0 for n in names}}, status="error")
    assert refused["diagnostics"][0]["code"] == "PLANNING_ACCELERATION_INVALID"


def test_a_catalog_arm_with_a_coupled_gripper(parts_catalog):
    """The UR10e, Robotiq 2F-85 and pedestal of test_resolve, as the catalog resolves them."""
    from rdsa.export.moveit import files, plan_setup
    from rdsa.service import Service
    from test_resolve import EXPANDED
    from test_service import fake_expand, revision
    from test_spec import REQUEST

    service = Service(parts_catalog, expand=fake_expand, revision=revision)
    model = service.resolution(REQUEST).model
    links = {e.get("name") for e in ET.fromstring(EXPANDED).iter("link")}
    setup = plan_setup(model, description="ur10e_cell_bringup", xacro="ur10e_cell.urdf.xacro",
                       urdf_links=links)
    assert (setup.base_link, setup.flange_link) == ("base_link_inertia", "tool0")
    assert setup.arm_joints == ["shoulder_pan_joint"]
    assert setup.tcp_link == "robotiq_2f85_tcp" and setup.tcp_frame == "gripper.tcp"
    assert setup.gripper_joints == ["robotiq_85_left_knuckle_joint"]
    assert setup.mimic_joints == ["robotiq_85_right_knuckle_joint"]
    assert setup.home == {"shoulder_pan_joint": 0.0}
    written = files(setup)
    semantic = ET.fromstring(written[f"config/{model.name}.srdf.xacro"].replace(
        "$(arg prefix)", "r_"))
    assert semantic.find("group[@name='arm']/chain").get("tip_link") == "r_robotiq_2f85_tcp"


def test_the_linkage_of_a_2f85_is_proposed_as_coupled():
    """#461: the 2F-85 tree of ros2_robotiq_gripper (robotiq_2f_85_macro.urdf.xacro). Its inner
    knuckle and finger tip close a four-bar linkage that the URDF cannot express, so they touch
    in every pose; every link of it moves with robotiq_85_left_knuckle_joint."""
    from rdsa.contracts.model import (
        Geometry,
        InstanceRecord,
        Joint,
        Limit,
        Link,
        Mimic,
        Origin,
        ResolvedModel,
        Trace,
    )
    from rdsa.export.moveit import collision_policy

    trace = Trace(provenance="user")
    box = Geometry(role="collision", shape="box", origin=Origin(), size={"size": (0.01,) * 3})
    lead = "robotiq_85_left_knuckle_joint"

    def joint(name, parent, child, mimic=None, multiplier=1.0):
        moving = name != "base" and not name.endswith("_finger_joint")
        return Joint(name=name, type="revolute" if moving else "fixed", parent=parent,
                     child=child, origin=Origin(), axis=(1.0, 0.0, 0.0) if moving else None,
                     limit=Limit(lower=0, upper=0.8, velocity=0.5) if moving else None,
                     mimic=Mimic(joint=mimic, multiplier=multiplier) if mimic else None,
                     trace=trace)

    p = "robotiq_85_"
    tree = [joint("base", "flange", p + "base_link"),
            joint(lead, p + "base_link", p + "left_knuckle_link"),
            joint(p + "right_knuckle_joint", p + "base_link", p + "right_knuckle_link", lead, -1),
            joint(p + "left_finger_joint", p + "left_knuckle_link", p + "left_finger_link"),
            joint(p + "right_finger_joint", p + "right_knuckle_link", p + "right_finger_link"),
            joint(p + "left_inner_knuckle_joint", p + "base_link", p + "left_inner_knuckle_link",
                  lead),
            joint(p + "right_inner_knuckle_joint", p + "base_link",
                  p + "right_inner_knuckle_link", lead, -1),
            joint(p + "left_finger_tip_joint", p + "left_finger_link",
                  p + "left_finger_tip_link", lead, -1),
            joint(p + "right_finger_tip_joint", p + "right_finger_link",
                  p + "right_finger_tip_link", lead)]
    names = ["flange", *(j.child for j in tree)]
    model = ResolvedModel(
        name="g", root="flange", identity={"resolver": "test", "model_revision": None,
                                           "recipe_sha256": "x", "urdf_sha256": "x",
                                           "assets_sha256": "x"},
        instances=(InstanceRecord(id="gripper", part=None, kind="end_effector", package=None,
                                  repository=None, commit=None, license=None),),
        links=tuple(Link(name=n, geometry=() if n == "flange" else (box,)) for n in names),
        joints=tuple(tree))
    applied, proposed = collision_policy(model)
    coupled = {p.key(): p for p in proposed if p.reason == "Coupled"}
    for side in ("left", "right"):
        key = "|".join(sorted([f"{p}{side}_finger_tip_link", f"{p}{side}_inner_knuckle_link"]))
        assert key in coupled, sorted(coupled)
        assert lead in coupled[key].why
    assert "|".join(sorted([p + "left_knuckle_link", p + "right_knuckle_link"])) in coupled
    # A pair that one joint alone moves is a neighbour, applied, never proposed again.
    adjacent = "|".join(sorted([p + "base_link", p + "left_knuckle_link"]))
    assert adjacent in {e.key() for e in applied} and adjacent not in coupled


def test_rviz_has_motion_planning_as_a_display_only(cell):
    """#462: MotionPlanning is a display; as a panel RViz cannot load it."""
    import yaml

    path, _ = cell["export"]()
    rviz = yaml.safe_load((package(path) / "config" / "moveit.rviz").read_text())
    assert "moveit_rviz_plugin/MotionPlanning" not in [p["Class"] for p in rviz["Panels"]]
    assert "moveit_rviz_plugin/MotionPlanning" in [
        d["Class"] for d in rviz["Visualization Manager"]["Displays"]]


def test_execution_needs_timed_plans(cell):
    """#463: no acceleration limits, no execution; the refusal says what is missing."""
    refused = cell["export"]({"execution": "mock"}, status="error")
    found = refused["diagnostics"][0]
    assert found["code"] == "PLANNING_EXECUTION_UNTIMED"
    assert "acceleration_limits" in found["next_action"]
    path, _ = cell["export"]()
    assert manifest(path)["execution"] == {"mode": "off"}
    assert not (package(path) / "launch" / "execute.launch.py").exists()
    assert not list(path.glob("*_control"))


def test_execution_on_mock_controllers_is_written(cell, tmp_path, monkeypatch):
    """#463: the control package beside the MoveIt package, its controllers in
    moveit_controllers.yaml, MoveIt loading the control xacro, and execute.launch.py."""
    import yaml
    from rdsa.targets.planning import MoveItOptions, verify

    names = list(manifest(cell["export"]()[0])["limits"])
    path, result = cell["export"]({"execution": "mock",
                                   "acceleration_limits": {n: 2.0 for n in names}})
    control = path / "demo_cell_control"
    assert (control / "urdf" / "demo_cell_control.urdf.xacro").is_file()
    data = manifest(path)
    assert data["execution"]["mode"] == "mock"
    assert data["execution"]["control_package"] == "demo_cell_control"
    controllers = yaml.safe_load((control / "config" / "controllers.yaml").read_text())
    moveit = yaml.safe_load((package(path) / "config" / "moveit_controllers.yaml").read_text())
    manager = moveit["moveit_simple_controller_manager"]
    assert manager["controller_names"] == ["arm_controller", "gripper_controller"]
    for name in manager["controller_names"]:
        assert manager[name]["type"] == "FollowJointTrajectory"
        assert manager[name]["action_ns"] == "follow_joint_trajectory"
        assert manager[name]["joints"] == controllers[name]["ros__parameters"]["joints"]
    common = (package(path) / "launch" / "moveit_common.py").read_text()
    assert 'DESCRIPTION = "demo_cell_control"' in common
    assert 'XACRO = "demo_cell_control.urdf.xacro"' in common
    launch = (package(path) / "launch" / "execute.launch.py").read_text()
    assert '"allow_trajectory_execution": True' in launch
    assert '"publish_robot_description": False' in launch
    assert "mock.launch.py" in launch and "OnProcessExit" in launch
    compile(launch, "execute.launch.py", "exec")
    # The planning-only launch files stay planning only.
    assert "PLANNING_ONLY" in (package(path) / "launch" / "move_group.launch.py").read_text()
    depends = [e.text for e in ET.parse(package(path) / "package.xml").iter("exec_depend")]
    assert "demo_cell_control" in depends
    assert "launch/execute.launch.py" in data["generated"]
    # Without ROS the level execution runs nothing and claims nothing.
    monkeypatch.setenv("RDSA_ROS_ROOT", str(tmp_path / "no-ros"))
    checks = {c.id: c for c in verify(path, "execution", MoveItOptions())}
    assert checks["files"].status == checks["static"].status == "pass"
    for id_ in ("build", "controllers", "execute", "gripper", "publishers", "inactive"):
        assert checks[id_].status == "not_run", id_
    assert checks["execution"].status == "not_run"
    assert checks["hardware"].status == "not_run" and not checks["hardware"].required
    # A planning-only package has nothing to execute.
    plain, _ = cell["export"]()
    checks = {c.id: c for c in verify(plain, "execution", MoveItOptions())}
    assert checks["execute"].diagnostics[0].code == "PLANNING_EXECUTION_OFF"
