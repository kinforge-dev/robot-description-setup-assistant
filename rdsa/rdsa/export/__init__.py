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

install(DIRECTORY launch urdf DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

LAUNCH = '''"""Publish the robot and open a window with one slider per joint."""
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.substitutions import Command, LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    xacro_file = PathJoinSubstitution(
        [FindPackageShare("{name}"), "urdf", "{robot}.urdf.xacro"]
    )
    robot_description = ParameterValue(
        Command(["xacro ", xacro_file, " prefix:=", LaunchConfiguration("prefix")]),
        value_type=str,
    )
    return LaunchDescription([
        DeclareLaunchArgument(
            "prefix", default_value="", description="Put before every link and joint name"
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
    ])
'''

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

This starts `robot_state_publisher` and `joint_state_publisher_gui`. To see the robot, switch on
**Live (ROS)** in the assistant, or start RViz and add a *RobotModel* with the topic
`/robot_description`.

[rdsa]: https://github.com/sshaizkhan/robot-description-setup-assistant
"""


def package_name(assembly: Assembly) -> str:
    return f"{assembly.id}_bringup"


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
        f"urdf/{assembly.id}.urdf.xacro": assembly.xacro(),
        "README.md": README.format(**values, packages=packages),
    }


def package_zip(assembly: Assembly) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in package_files(assembly).items():
            archive.writestr(f"{package_name(assembly)}/{path}", content)
    return data.getvalue()
