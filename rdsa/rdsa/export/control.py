"""A ros2_control configuration with mock hardware, beside the description (#258).

The description package shows joints with sliders; it says nothing a controller manager needs.
This module writes <robot>_control: a xacro that includes the description and adds a
<ros2_control> system, the controllers in YAML and a launch file, all for mock hardware only:

- Joints: the actuated joints of the arm chain and of the tool, as rdsa.export.moveit resolves
  them. A fixed joint is never listed. A mimic follower gets state interfaces only, so it is
  never commanded on its own: ros2_control (4.x, Jazzy) reads the coupling from the URDF and the
  mock moves the follower with its leader.
- Interfaces: position commands; position and velocity states. Position commands need no gains,
  so no gain is written; a controller that would need them (velocity or effort commands) is not
  offered.
- Hardware: mock_components/GenericSystem, started at the home state. Any other hardware is
  refused with the inputs a real driver needs (CONTROL_DRIVER_UNSUPPORTED): no address, port,
  credential, calibration or gain is ever generated, and nothing connects to a robot.
- The update rate is the export's option (100 Hz unless given); it is a setting of the
  controller manager, not a property of the robot.
- joint_state_broadcaster publishes /joint_states. The slider window of view.launch.py does too,
  so the two must never run together: mock.launch.py does not start it, and the verifier checks
  that /joint_states has one publisher.

``check_static`` finds what a hand edit can break: a joint commanded by two controllers, a mimic
or fixed joint with a command interface, and a controller joint the hardware does not have.
"""
from __future__ import annotations

import hashlib
import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.export.moveit import PlanningSetup, _yaml

MANIFEST = "rdsa_control.json"
HARDWARE = "mock_components/GenericSystem"
TRAJECTORY = "joint_trajectory_controller/JointTrajectoryController"
BROADCASTER = "joint_state_broadcaster/JointStateBroadcaster"
# What a real driver needs and RDSA never makes up.
DRIVER_INPUTS = ("the driver package and its hardware plugin", "the robot's network address "
                 "and ports", "the calibration of the robot", "controller gains, where the "
                 "command interface needs them", "the safety configuration of the controller")


def _problem(code: str, message: str, category: str = "input", **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, category=category, **more)  # type: ignore


def refuse_driver(hardware: str) -> None:
    """Only the mock is supported: say what a real driver would need, and stop."""
    if hardware != "mock":
        raise DiagnosticError([_problem(
            "CONTROL_DRIVER_UNSUPPORTED", f"hardware {hardware} is not supported: RDSA writes "
            "mock hardware only and never connects to a robot", path="options.hardware",
            expected="mock", observed=hardware, evidence="; ".join(DRIVER_INPUTS),
            next_action="Export with hardware mock, and configure the vendor's driver yourself "
                        "with the inputs in evidence.")])


def plan(setup: PlanningSetup, update_rate_hz: int, controllers: tuple[str, ...]) -> dict:
    """The joints, interfaces and controllers, or why not."""
    wanted = set(controllers)
    unknown = sorted(wanted - {"arm", "gripper"})
    if unknown:
        raise DiagnosticError([_problem(
            "CONTROL_CONTROLLER_UNKNOWN", f"no controller {name}; arm and gripper exist",
            path="options.controllers", entity=name, expected=["arm", "gripper"])
            for name in unknown])
    if "gripper" in wanted and not setup.gripper_joints:
        raise DiagnosticError([_problem(
            "CONTROL_CONTROLLER_EMPTY", "the tool on the flange has no actuated joint, so there "
            "is no gripper controller", path="options.controllers", entity="gripper",
            next_action="Leave gripper out.")])
    groups = {"arm": setup.arm_joints, "gripper": setup.gripper_joints}
    commanded = [j for name in ("arm", "gripper") if name in wanted for j in groups[name]]
    listed = [*setup.arm_joints, *setup.gripper_joints]
    joints = []
    for name in listed:
        limit = setup.limits[name]
        joints.append({"name": name, "command": ["position"] if name in commanded else [],
                       "state": ["position", "velocity"],
                       "initial": {**setup.home, **setup.gripper_home}.get(name, _initial(limit)),
                       "lower": limit["lower"], "upper": limit["upper"]})
    for name in setup.mimic_joints:
        joints.append({"name": name, "command": [], "state": ["position", "velocity"],
                       "mimic": True})
    return {"update_rate_hz": update_rate_hz, "joints": joints,
            "controllers": {f"{name}_controller": groups[name]
                            for name in ("arm", "gripper") if name in wanted}}


def _initial(limit: dict) -> float:
    lower, upper = limit["lower"], limit["upper"]
    if lower is None or upper is None:
        return 0.0
    return min(max(0.0, lower), upper)


P = "${prefix}"


def control_xacro(setup: PlanningSetup, layout: dict) -> str:
    lines = [
        '<?xml version="1.0"?>',
        "<!-- Written by RDSA (#258): the description with mock hardware. Never a real robot. -->",
        f'<robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="{setup.robot}">',
        '  <xacro:arg name="prefix" default=""/>',
        '  <xacro:property name="prefix" value="$(arg prefix)"/>',
        f'  <xacro:include filename="$(find {setup.description})/urdf/{setup.xacro}"/>',
        f'  <ros2_control name="{setup.robot}_mock" type="system">',
        "    <hardware>",
        f"      <plugin>{HARDWARE}</plugin>",
        '      <param name="calculate_dynamics">false</param>',
        "    </hardware>",
    ]
    for joint in layout["joints"]:
        lines.append(f'    <joint name="{P}{joint["name"]}">')
        lines += [f'      <command_interface name="{c}"/>' for c in joint["command"]]
        for state in joint["state"]:
            if state == "position" and "initial" in joint:
                lines += ['      <state_interface name="position">',
                          f'        <param name="initial_value">{joint["initial"]!r}</param>',
                          "      </state_interface>"]
            else:
                lines.append(f'      <state_interface name="{state}"/>')
        lines.append("    </joint>")
    lines += ["  </ros2_control>", "</robot>", ""]
    return "\n".join(lines)


def controllers_yaml(layout: dict) -> str:
    manager: dict[str, Any] = {"update_rate": layout["update_rate_hz"],
                               "joint_state_broadcaster": {"type": BROADCASTER}}
    for name in layout["controllers"]:
        manager[name] = {"type": TRAJECTORY}
    out: dict[str, Any] = {"controller_manager": {"ros__parameters": manager}}
    for name, joints in layout["controllers"].items():
        out[name] = {"ros__parameters": {
            "joints": joints, "command_interfaces": ["position"],
            "state_interfaces": ["position", "velocity"],
            "allow_partial_joints_goal": False}}
    return ("# Joint names have no prefix here: the launch file puts it before each one.\n"
            "# Position commands need no gains, so none are set.\n" + _yaml(out))


LAUNCH = '''"""{robot} with mock hardware: controller manager, broadcaster and controllers.

Arguments: prefix. Never connects to a robot. Do not run view.launch.py of the description at
the same time: its slider window publishes /joint_states too.
"""
import os

import xacro
import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node

PACKAGE = "{package}"
CONTROLLERS = {controllers}


def prefixed(path, prefix):
    """controllers.yaml with prefix before every joint name, as a parameter file."""
    with open(path, encoding="utf-8") as file:
        data = yaml.safe_load(file)
    for name in CONTROLLERS:
        parameters = data[name]["ros__parameters"]
        parameters["joints"] = [prefix + joint for joint in parameters["joints"]]
    out = os.path.join(os.environ.get("TMPDIR", "/tmp"), f"{{PACKAGE}}-{{os.getpid()}}.yaml")
    with open(out, "w", encoding="utf-8") as file:
        yaml.safe_dump(data, file)
    return out


def nodes(context):
    prefix = LaunchConfiguration("prefix").perform(context)
    share = get_package_share_directory(PACKAGE)
    robot = xacro.process_file(os.path.join(share, "urdf", "{robot}_control.urdf.xacro"),
                               mappings={{"prefix": prefix}}).toxml()
    parameters = prefixed(os.path.join(share, "config", "controllers.yaml"), prefix)
    spawn = ["joint_state_broadcaster", *CONTROLLERS]
    return [
        Node(package="robot_state_publisher", executable="robot_state_publisher",
             output="screen", parameters=[{{"robot_description": robot}}]),
        Node(package="controller_manager", executable="ros2_control_node", output="screen",
             parameters=[parameters]),
        Node(package="controller_manager", executable="spawner", output="screen",
             arguments=[*spawn, "--controller-manager", "/controller_manager"]),
    ]


def generate_launch_description():
    return LaunchDescription([
        DeclareLaunchArgument("prefix", default_value="",
                              description="Put before every link and joint name"),
        OpaqueFunction(function=nodes),
    ])
'''

PACKAGE_XML = """<?xml version="1.0"?>
<package format="3">
  <name>{package}</name>
  <version>0.1.0</version>
  <description>ros2_control of {robot} with mock hardware, written by the Robot Description
    Setup Assistant. Never connects to a robot.</description>
  <maintainer email="user@example.com">user</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_cmake</buildtool_depend>

  <exec_depend>{description}</exec_depend>
  <exec_depend>controller_manager</exec_depend>
  <exec_depend>hardware_interface</exec_depend>
  <exec_depend>joint_state_broadcaster</exec_depend>
  <exec_depend>joint_trajectory_controller</exec_depend>
  <exec_depend>launch_ros</exec_depend>
  <exec_depend>python3-yaml</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>xacro</exec_depend>

  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""

CMAKE = """cmake_minimum_required(VERSION 3.8)
project({package})

find_package(ament_cmake REQUIRED)

install(DIRECTORY config launch urdf DESTINATION share/${{PROJECT_NAME}})
install(FILES {manifest} DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

README = """# {robot}: ros2_control with mock hardware

Written by the [Robot Description Setup Assistant][rdsa] for ROS 2 Jazzy, on top of `{description}`.
**Mock hardware only** (`{hardware}`): the commanded position becomes the state. Nothing here
connects to a robot, and nothing here is evidence that a real robot or its driver works.

| Controller | Joints |
|---|---|
{rows}

Commands: position. States: position and velocity. Mimic joints have no command interface; the
mock moves them with their leader. Update rate: {rate} Hz (a setting of the controller manager).

```bash
colcon build --packages-up-to {package} --parallel-workers 1
source install/setup.bash
ros2 launch {package} mock.launch.py
```

Do not run `view.launch.py` of the description at the same time: its slider window publishes
`/joint_states` too. For a real robot, use the vendor's driver: it needs the driver package, the
robot's address, its calibration and, for velocity or effort commands, gains. RDSA writes none.

[rdsa]: https://github.com/tinfoilmoon/robot-description-setup-assistant
"""


def digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def files(setup: PlanningSetup, layout: dict) -> tuple[str, dict[str, str]]:
    """(package name, path in the package -> content)."""
    package = f"{setup.robot}_control"
    values = {"robot": setup.robot, "package": package, "description": setup.description}
    generated = {
        "package.xml": PACKAGE_XML.format(**values),
        "CMakeLists.txt": CMAKE.format(**values, manifest=MANIFEST),
        f"urdf/{setup.robot}_control.urdf.xacro": control_xacro(setup, layout),
        "config/controllers.yaml": controllers_yaml(layout),
        "launch/mock.launch.py": LAUNCH.format(**values,
                                               controllers=repr(list(layout["controllers"]))),
        "README.md": README.format(
            **values, hardware=HARDWARE, rate=layout["update_rate_hz"],
            rows="\n".join(f"| `{name}` | {', '.join(f'`{j}`' for j in joints)} |"
                           for name, joints in layout["controllers"].items())),
    }
    manifest = {
        "schema": "rdsa.control-config", "version": 1, "ros_distro": "jazzy",
        "robot": setup.robot, "package": package, "description": setup.description,
        "hardware": {"plugin": HARDWARE, "kind": "mock"},
        "update_rate_hz": {"value": layout["update_rate_hz"], "source": "export option"},
        "joints": layout["joints"], "controllers": layout["controllers"],
        "gains": "none: position commands need none",
        "not_generated": list(DRIVER_INPUTS),
        "readiness": {"mock": "NOT_RUN until a verification at the level mock passes",
                      "hardware": "NOT_RUN: mock hardware only"},
        "generated": {path: digest(text) for path, text in sorted(generated.items())},
    }
    return package, {**generated, MANIFEST: json.dumps(manifest, indent=2) + "\n"}


def check_static(package: Path, urdf: str) -> list[Diagnostic]:
    """A joint commanded twice, a mimic or fixed joint with commands, a controller joint the
    hardware lacks, and joints the URDF does not have."""
    import yaml

    data = json.loads((package / MANIFEST).read_text(encoding="utf-8"))
    problems: list[Diagnostic] = []
    joints = {j.get("name"): j for j in ET.fromstring(urdf).iter("joint")}
    text = (package / "urdf" / f"{data['robot']}_control.urdf.xacro").read_text(encoding="utf-8")
    system = ET.fromstring(text.replace(P, "")).find("ros2_control")
    hardware: dict[str, list[str]] = {}
    for joint in system.iter("joint") if system is not None else ():
        name = joint.get("name", "")
        commands = [c.get("name", "") for c in joint.findall("command_interface")]
        if name in hardware:
            problems.append(_problem("CONTROL_JOINT_DUPLICATE", f"{name} is in the hardware "
                                     "twice", category="artifact", entity=name))
        hardware[name] = commands
        found = joints.get(name)
        if found is None:
            problems.append(_problem("CONTROL_JOINT_UNKNOWN", f"{name} is not a joint of the "
                                     "URDF", category="artifact", entity=name))
            continue
        if found.get("type") == "fixed":
            problems.append(_problem("CONTROL_FIXED_JOINT", f"{name} is fixed and cannot be in "
                                     "the hardware", category="artifact", entity=name))
        if found.find("mimic") is not None and commands:
            problems.append(_problem("CONTROL_MIMIC_COMMANDED", f"{name} follows "
                                     f"{found.find('mimic').get('joint')} but has command "  # type: ignore[union-attr]
                                     "interfaces", category="artifact", entity=name,
                                     observed=commands))
    config = yaml.safe_load((package / "config" / "controllers.yaml").read_text(
        encoding="utf-8"))
    claimed: dict[str, str] = {}
    for name, entry in config.items():
        if name == "controller_manager":
            continue
        parameters = entry.get("ros__parameters", {})
        for joint in parameters.get("joints", []):
            for interface in parameters.get("command_interfaces", []):
                key = f"{joint}/{interface}"
                if key in claimed:
                    problems.append(_problem(
                        "CONTROL_INTERFACE_DUPLICATE", f"{key} is claimed by {claimed[key]} "
                        f"and {name}", category="artifact", entity=key,
                        observed=[claimed[key], name],
                        next_action="Give each joint to one controller."))
                claimed[key] = name
                if interface not in hardware.get(joint, []):
                    problems.append(_problem(
                        "CONTROL_INTERFACE_MISSING", f"{name} commands {key}, which the "
                        "hardware does not offer", category="artifact", entity=key,
                        expected=hardware.get(joint, [])))
    return problems
