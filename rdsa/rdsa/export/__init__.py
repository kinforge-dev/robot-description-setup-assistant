"""Write the ROS 2 package that a user downloads for an assembly."""
from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

from rdsa.assembly import Assembly

PACKAGE_XML = """<?xml version="1.0"?>
<?xml-model href="http://download.ros.org/schema/package_format3.xsd" schematypens="http://www.w3.org/2001/XMLSchema"?>
<package format="3">
  <name>{name}</name>
  <version>0.1.0</version>
  <description>{title}, put together with the Robot Description Setup Assistant.</description>
  <maintainer email="user@example.com">user</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_cmake</buildtool_depend>

  <exec_depend>joint_state_publisher_gui</exec_depend>
  <exec_depend>launch_ros</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>rviz2</exec_depend>
  <exec_depend>xacro</exec_depend>
{depends}

  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""  # noqa: E501

CMAKE = """cmake_minimum_required(VERSION 3.8)
project({name})

find_package(ament_cmake REQUIRED)

install(DIRECTORY launch rviz urdf DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

LAUNCH = '''"""Publish the robot, and open RViz and a window with one slider per joint."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import Command, LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    xacro_file = PathJoinSubstitution(
        [FindPackageShare("{name}"), "urdf", "{robot}.urdf.xacro"]
    )
    rviz_file = PathJoinSubstitution([FindPackageShare("{name}"), "rviz", "view.rviz"])
    robot_description = ParameterValue(
        Command(["xacro ", xacro_file, " prefix:=", LaunchConfiguration("prefix")]),
        value_type=str,
    )
    return LaunchDescription([
        DeclareLaunchArgument(
            "prefix", default_value="", description="Put before every link and joint name"
        ),
        DeclareLaunchArgument(
            "rviz", default_value="true", description="Open RViz: true or false"
        ),
        Node(
            package="robot_state_publisher",
            executable="robot_state_publisher",
            output="screen",
            parameters=[{{"robot_description": robot_description}}],
        ),
        Node(
            package="joint_state_publisher_gui",
            executable="joint_state_publisher_gui",
            output="screen",
        ),
        Node(
            package="rviz2",
            executable="rviz2",
            output="screen",
            arguments=["-d", rviz_file],
            condition=IfCondition(LaunchConfiguration("rviz")),
        ),
    ])
'''

# "world" is the link that every assembly stands on, and never gets the prefix.
# Transient Local: robot_state_publisher sends the robot only once, often before RViz is ready.
RVIZ = """Panels:
  - Class: rviz_common/Displays
    Name: Displays
    Property Tree Widget:
      Expanded:
        - /RobotModel1
      Splitter Ratio: 0.5
  - Class: rviz_common/Views
    Name: Views
Visualization Manager:
  Class: ""
  Displays:
    - Class: rviz_default_plugins/Grid
      Name: Grid
      Alpha: 0.5
      Cell Size: 1
      Plane Cell Count: 10
      Reference Frame: <Fixed Frame>
      Value: true
    - Class: rviz_default_plugins/RobotModel
      Name: RobotModel
      Description Source: Topic
      Description Topic:
        Depth: 1
        Durability Policy: Transient Local
        Reliability Policy: Reliable
        Value: /robot_description
      Visual Enabled: true
      Collision Enabled: false
      Value: true
    - Class: rviz_default_plugins/TF
      Name: TF
      Enabled: false
      Marker Scale: 0.3
      Value: false
  Enabled: true
  Global Options:
    Background Color: 48; 48; 48
    Fixed Frame: world
    Frame Rate: 30
  Name: root
  Tools:
    - Class: rviz_default_plugins/MoveCamera
    - Class: rviz_default_plugins/Select
    - Class: rviz_default_plugins/FocusCamera
    - Class: rviz_default_plugins/Measure
  Value: true
  Views:
    Current:
      Class: rviz_default_plugins/Orbit
      Name: Current View
      Distance: {distance:.2f}
      Focal Point:
        X: 0
        Y: 0
        Z: {height:.2f}
      Near Clip Distance: 0.01
      Pitch: 0.35
      Target Frame: <Fixed Frame>
      Yaw: 0.8
Window Geometry:
  Height: 800
  Width: 1200
"""

README = """# {title}

Put together with the [Robot Description Setup Assistant][rdsa].

`urdf/{robot}.urdf.xacro` is the whole robot, from the link `world` up. It uses the models of
these packages, which must be in the same workspace:

{packages}

```bash
rosdep install --from-paths src --ignore-src -y
colcon build --packages-select {name}
source install/setup.bash
ros2 launch {name} view.launch.py
```

This opens the robot in RViz, and a window with one slider per joint. The robot in the assistant
moves too, if **Live (ROS)** is switched on there. With `rviz:=false`, RViz stays closed.

[rdsa]: https://github.com/sshaizkhan/robot-description-setup-assistant
"""


def package_name(assembly: Assembly) -> str:
    return f"{assembly.id}_bringup"


def view(assembly: Assembly) -> dict[str, float]:
    """Where the camera of RViz stands, in metres, so that the robot fills the window."""
    parts = {part.type: part for part in assembly.parts}
    if "arm" in parts:
        reach = parts["arm"].specifications.reach_mm / 1000 or 2.0  # zero: not known
        stand = 0.5 if "base" in parts else 0.0
        return {"distance": 2.5 * reach + 2 * stand, "height": 0.4 * reach + stand}
    size = 1.0 if "base" in parts else 0.2
    return {"distance": 3 * size, "height": 0.4 * size}


def package_files(assembly: Assembly) -> dict[str, str]:
    """Path in the package -> content."""
    repositories = {part.package: part.repository for part in assembly.parts}
    values = {
        "name": package_name(assembly),
        "robot": assembly.id,
        "title": assembly.title,
    }
    depends = "\n".join(f"  <exec_depend>{name}</exec_depend>" for name in assembly.packages)
    packages = "\n".join(
        f"- [`{name}`]({repositories[name]})" if repositories[name] else f"- `{name}`"
        for name in assembly.packages)
    return {
        "package.xml": PACKAGE_XML.format(
            **{**values, "title": escape(assembly.title)}, depends=depends),
        "CMakeLists.txt": CMAKE.format(**values),
        "launch/view.launch.py": LAUNCH.format(**values),
        "rviz/view.rviz": RVIZ.format(**view(assembly)),
        f"urdf/{assembly.id}.urdf.xacro": assembly.xacro(),
        "README.md": README.format(**values, packages=packages),
    }


def package_zip(assembly: Assembly) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in package_files(assembly).items():
            archive.writestr(f"{package_name(assembly)}/{path}", content)
    return data.getvalue()
