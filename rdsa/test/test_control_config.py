"""ros2_control with mock hardware (#258), without ROS: joints, interfaces, mimic followers,
refused drivers, the static checks of hand edits, and the levels of the verifier. The Jazzy
half (controller manager, trajectories, a duplicate claim) is tests/planning/run_control.py."""
from __future__ import annotations

import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml
from test_moveit_config import cell  # noqa: F401  (the authored #300 cell, a fixture)


def control(path: Path) -> Path:
    return next(path.glob("*_control"))


def manifest(path: Path) -> dict:
    return json.loads((control(path) / "rdsa_control.json").read_text())


def hardware(path: Path, prefix: str = "") -> ET.Element:
    text = (control(path) / "urdf" / "demo_cell_control.urdf.xacro").read_text()
    system = ET.fromstring(text.replace("${prefix}", prefix)).find("ros2_control")
    assert system is not None
    return system


def export(cell, options=None, status="ok"):  # noqa: F811
    return cell["export"](options, status=status, target="ros2_control_mock")


def test_actuated_joints_get_position_commands_and_followers_states_only(cell):  # noqa: F811
    path, result = export(cell)
    assert result["entry"] == "demo_cell_control"
    assert (path / "demo_cell_description" / "package.xml").is_file()
    system = hardware(path)
    assert system.findtext("hardware/plugin") == "mock_components/GenericSystem"
    commands = {j.get("name"): [c.get("name") for c in j.findall("command_interface")]
                for j in system.iter("joint")}
    assert commands == {**{f"demo_arm_j{i}": ["position"] for i in range(1, 7)},
                        "demo_jaws_finger_left_joint": ["position"],
                        "demo_jaws_finger_right_joint": []}  # the mimic follower
    urdf = ET.parse(path / "demo_cell_description" / "urdf" / "demo_cell.urdf")
    fixed = {j.get("name") for j in urdf.iter("joint") if j.get("type") == "fixed"}
    assert not fixed & set(commands)
    config = yaml.safe_load((control(path) / "config" / "controllers.yaml").read_text())
    assert config["controller_manager"]["ros__parameters"]["update_rate"] == 100
    assert config["arm_controller"]["ros__parameters"]["joints"] == [
        f"demo_arm_j{i}" for i in range(1, 7)]
    assert config["gripper_controller"]["ros__parameters"]["joints"] == [
        "demo_jaws_finger_left_joint"]
    text = (control(path) / "config" / "controllers.yaml").read_text()
    assert "gains" not in text.replace("# Position commands need no gains", "")
    found = manifest(path)
    assert found["readiness"]["hardware"].startswith("NOT_RUN")
    assert found["update_rate_hz"] == {"value": 100, "source": "export option"}


def test_every_hardware_joint_takes_the_prefix(cell):  # noqa: F811
    path, _ = export(cell)
    assert all(j.get("name").startswith("left_") for j in hardware(path, "left_").iter("joint"))
    launch = (control(path) / "launch" / "mock.launch.py").read_text()
    assert "prefix + joint" in launch and "joint_state_publisher" not in launch


def test_a_real_driver_is_refused_before_anything_is_written(cell):  # noqa: F811
    refused = export(cell, {"hardware": "ur_robot_driver"}, status="error")
    problem = refused["diagnostics"][0]
    assert problem["code"] == "CONTROL_DRIVER_UNSUPPORTED"
    assert "network address" in problem["evidence"] and "gains" in problem["evidence"]
    path, _ = export(cell)
    text = json.dumps(manifest(path)).lower()
    for word in ("password", "ip_address", "192.168", "token"):
        assert word not in text


def test_the_controllers_and_rate_are_options(cell):  # noqa: F811
    path, _ = export(cell, {"controllers": ["arm"], "update_rate_hz": 250})
    config = yaml.safe_load((control(path) / "config" / "controllers.yaml").read_text())
    assert "gripper_controller" not in config
    assert config["controller_manager"]["ros__parameters"]["update_rate"] == 250
    commands = {j.get("name"): [c.get("name") for c in j.findall("command_interface")]
                for j in hardware(path).iter("joint")}
    assert commands["demo_jaws_finger_left_joint"] == []  # listed, not commanded
    refused = export(cell, {"update_rate_hz": 0}, status="error")
    assert refused["diagnostics"][0]["code"] == "TARGET_OPTIONS_INVALID"


@pytest.mark.parametrize(("edit", "code"), [
    ("duplicate", "CONTROL_INTERFACE_DUPLICATE"),
    ("mimic", "CONTROL_MIMIC_COMMANDED"),
    ("fixed", "CONTROL_FIXED_JOINT"),
    ("missing", "CONTROL_INTERFACE_MISSING"),
])
def test_the_static_check_finds_hand_edits(cell, tmp_path, edit, code):  # noqa: F811
    from rdsa.export.control import check_static

    path, _ = export(cell)
    copy = tmp_path / "copy"
    shutil.copytree(path, copy)
    package = control(copy)
    urdf = (copy / "demo_cell_description" / "urdf" / "demo_cell.urdf").read_text()
    assert check_static(package, urdf) == []
    xacro = package / "urdf" / "demo_cell_control.urdf.xacro"
    config = package / "config" / "controllers.yaml"
    if edit == "duplicate":
        data = yaml.safe_load(config.read_text())
        data["gripper_controller"]["ros__parameters"]["joints"].append("demo_arm_j1")
        config.write_text(yaml.safe_dump(data))
    elif edit == "mimic":
        xacro.write_text(xacro.read_text().replace(
            '<joint name="${prefix}demo_jaws_finger_right_joint">',
            '<joint name="${prefix}demo_jaws_finger_right_joint">\n'
            '      <command_interface name="position"/>'))
    elif edit == "fixed":
        xacro.write_text(xacro.read_text().replace(
            "  </ros2_control>", '    <joint name="${prefix}demo_arm_dh_1_joint">\n'
            '      <state_interface name="position"/>\n    </joint>\n  </ros2_control>'))
    else:
        xacro.write_text(xacro.read_text().replace(
            '<joint name="${prefix}demo_arm_j3">\n      <command_interface name="position"/>',
            '<joint name="${prefix}demo_arm_j3">'))
    assert code in {p.code for p in check_static(package, urdf)}


def test_the_generated_level_passes_and_mock_is_not_run_without_ros(cell, tmp_path,  # noqa: F811
                                                                     monkeypatch):
    from rdsa.targets.planning import ControlOptions, control_verify

    path, result = export(cell)
    monkeypatch.setenv("RDSA_ROS_ROOT", str(tmp_path / "no-ros"))
    checks = {c.id: c for c in control_verify(path, "generated", ControlOptions())}
    assert checks["files"].status == checks["static"].status == "pass"
    assert checks["hardware"].status == "not_run" and not checks["hardware"].required
    checks = {c.id: c for c in control_verify(path, "mock", ControlOptions())}
    for id_ in ("build", "controllers", "interfaces", "trajectory", "mimic", "publishers",
                "duplicate"):
        assert checks[id_].status == "not_run", id_
    answer = cell["call"]("verify_artifact", {"artifact": result["artifact"],
                                              "level": "generated"})
    assert answer["result"]["status"] == "pass"
