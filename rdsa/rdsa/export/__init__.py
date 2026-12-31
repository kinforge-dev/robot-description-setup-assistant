"""Write the ROS 2 package that a user downloads for an assembly."""
from __future__ import annotations

import io
import json
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, replace
from xml.sax.saxutils import escape

from rdsa.assembly import Assembly, revision
from rdsa.assembly.meshes import unchecked_meshes
from rdsa.export.srdf import starter_srdf
from rdsa.sources import Source, source_of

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
  <exec_depend>python3-yaml</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>rviz2</exec_depend>
  <exec_depend>xacro</exec_depend>
{depends}

  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
"""

CMAKE = """cmake_minimum_required(VERSION 3.8)
project({name})

find_package(ament_cmake REQUIRED)

install(DIRECTORY config launch rviz urdf DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

LAUNCH = '''"""Publish the robot, and open RViz and a window with one slider per joint."""
import os

import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, OpaqueFunction
from launch.conditions import IfCondition
from launch.substitutions import Command, LaunchConfiguration, PathJoinSubstitution
from launch_ros.actions import Node
from launch_ros.parameter_descriptions import ParameterValue
from launch_ros.substitutions import FindPackageShare


def zeros(pose, prefix):
    """The pose of config/pose.yaml, as the parameters of joint_state_publisher."""
    return {{f"zeros.{{prefix}}{{joint}}": float(value) for joint, value in (pose or {{}}).items()}}


def sliders(context):
    """The window of sliders, which starts in the pose of config/pose.yaml."""
    path = os.path.join(get_package_share_directory("{name}"), "config", "pose.yaml")
    with open(path, encoding="utf-8") as file:
        pose = yaml.safe_load(file)
    prefix = LaunchConfiguration("prefix").perform(context)
    return [Node(
        package="joint_state_publisher_gui",
        executable="joint_state_publisher_gui",
        output="screen",
        parameters=[zeros(pose, prefix)],
    )]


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
        OpaqueFunction(function=sliders),
        Node(
            package="rviz2",
            executable="rviz2",
            output="screen",
            arguments=["-d", rviz_file],
            condition=IfCondition(LaunchConfiguration("rviz")),
        ),
    ])
'''

# The browser writes the pose that it showed here, when the joints are not at home.
POSE = """\
# The pose that the window of sliders starts in: joint name: position, in rad or m.
# Joints that are not here start at zero, or at their limit nearest to zero.
{}
"""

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

| File | What it is |
|---|---|
| `urdf/{robot}.urdf.xacro` | The whole robot, from the link `world` up. Edit this one |
| `urdf/{robot}.urdf` | The same after `xacro`, as the assistant showed it |
| `dependencies.repos` | The repositories of the packages below, at the commits that were used |
| `assembly.json` | The parts, the commits and the checks, for programs |

It uses the models of these packages:

{packages}

## Build it

You need ROS 2 with `vcstool`, `rosdep` and `colcon`. Unpack this package into the folder `src` of a
workspace, so that there is `~/ros2_ws/src/{name}`. If the packages above are there
already, leave out `vcs import`. Then, in the folder `~/ros2_ws`:

```bash
{clone}
rosdep update
rosdep install -r -y --ignore-src --from-paths $(colcon list --packages-up-to {name} --paths-only)
colcon build --packages-up-to {name} --parallel-workers 1
source install/setup.bash
```

```bash
ros2 launch {name} view.launch.py
```

This opens the robot in RViz, and a window with one slider per joint. In the app on your computer,
the robot moves too if **Live (ROS)** is switched on there (the website has no Live). With
`rviz:=false`, RViz stays closed. With `prefix:=left_`, every link and joint gets this prefix, apart
from `world`.

For MoveIt 2, start the MoveIt Setup Assistant on `urdf/{robot}.urdf.xacro`. See
[what comes next][next].

Before you share or release this package, put your name and address in place of
`user@example.com` in `package.xml`, and a version of your own in `<version>`.

[rdsa]: https://github.com/kinforge-dev/robot-description-setup-assistant
[next]: https://github.com/kinforge-dev/robot-description-setup-assistant/blob/master/docs/next-steps.md
"""

# Without it, git leaves the meshes compressed. Only for this command, not in the settings of git.
UNPACK = """\
GIT_CONFIG_COUNT=2 \\
GIT_CONFIG_KEY_0=filter.daegz.smudge GIT_CONFIG_VALUE_0="gzip -d" \\
GIT_CONFIG_KEY_1=filter.daegz.clean GIT_CONFIG_VALUE_1="gzip -n -9" \\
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


def used_packages(assembly: Assembly, urdf: str) -> list[str]:
    """The packages with the macros, and those with only meshes."""
    # From the XML: xacro keeps comments, and those can name other packages.
    files = (element.get("filename", "") for element in ET.fromstring(urdf).iter())
    meshes = {name.removeprefix("package://").split("/", 1)[0]
              for name in files if name.startswith("package://")}
    return list(dict.fromkeys([*assembly.packages, *sorted(meshes)]))


def problem(source: Source) -> str:
    """Why others may get another package from this source, or "" if they cannot."""
    if source.changed:
        return "it had local changes, which are not in that commit"
    return "" if source.published else "its commit is only on the computer of the author"


def repos_file(sources: dict[str, Source | None]) -> str:
    """For vcs import. A repository with many packages is in it once."""
    lines = ["# vcs import src < src/<this package>/dependencies.repos", "repositories:"]
    for source in dict.fromkeys(replace(source, folder="", changed=False)
                                for source in sources.values() if source):
        lines += [f"  {source.name}:", "    type: git", f"    url: {source.repository}",
                  f"    version: {source.commit}"]
    if len(lines) == 2:
        lines[1] += " {}"
    for package, found in sources.items():
        if found is None:
            lines.append(f"# MISSING: nobody knows where {package} comes from. Get it yourself.")
        elif problem(found):
            lines.append(f"# WARNING: {package}: {problem(found)}.")
    return "\n".join([*lines, ""])


def package_line(name: str, repository: str | None, source: Source | None) -> str:
    """For the README."""
    address = repository or (source.repository if source else None)
    line = f"- [`{name}`]({address})" if address else f"- `{name}`"
    if source is None:
        return f"{line}. **Its source is not known, so `dependencies.repos` does not have it**"
    line += f", commit `{source.commit[:7]}`"
    return f"{line}. **But {problem(source)}**" if problem(source) else line


def recipe(assembly: Assembly, urdf: str, sources: dict[str, Source | None]) -> str:
    """The assembly for programs, as JSON."""
    robot = ET.fromstring(urdf)
    meshes = {mesh.get("filename") for mesh in robot.iter("mesh")}
    unchecked = unchecked_meshes(urdf)
    return json.dumps({
        "version": 1,
        "id": assembly.id,
        "title": assembly.title,
        "revision": revision(urdf),
        "parts": [{"type": part.type, "id": part.id, "name": part.name, "custom": False,
                   "package": part.package,
                   "xacro": part.xacro, "macro": part.macro, "args": part.args,
                   "turn_degrees": dict(assembly.turns).get(part.id, 0),
                   "offset": list(dict(assembly.offsets).get(part.id, (0, 0, 0, 0, 0)))}
                  for part in assembly.parts],
        "packages": {name: asdict(source) if source else None
                     for name, source in sources.items()},
        # A model that fails one of them has no package. Meshes at other addresses, such as
        # http://, are not looked for: then all_meshes_exist is null, and they are listed.
        "checks": {
            "one_tree_from_world": True,
            "all_meshes_exist": None if unchecked else True,
            "unchecked_meshes": unchecked,
            "links": len(robot.findall("link")),
            "joints": len(robot.findall("joint")),
            "meshes": len(meshes),
        },
    }, indent=2) + "\n"


def package_files(assembly: Assembly, urdf: str) -> dict[str, str]:
    """Path in the package -> content. "urdf" is what assembly.urdf() gave."""
    repositories = {part.package: part.repository for part in assembly.parts}
    sources = {name: source_of(name) for name in used_packages(assembly, urdf)}
    values = {
        "name": package_name(assembly),
        "robot": assembly.id,
        "title": assembly.title,
    }
    depends = "\n".join(f"  <exec_depend>{name}</exec_depend>" for name in sources)
    unpack = UNPACK if any(source and source.compressed for source in sources.values()) else ""
    arm = next((part for part in assembly.parts if part.type == "arm"), None)
    srdf = arm and starter_srdf(
        urdf, arm.flange, any(part.type == "end_effector" for part in assembly.parts))
    return {
        **({f"config/{assembly.id}.srdf": srdf} if srdf else {}),
        "package.xml": PACKAGE_XML.format(
            **{**values, "title": escape(assembly.title)}, depends=depends),
        "CMakeLists.txt": CMAKE.format(**values),
        "launch/view.launch.py": LAUNCH.format(**values),
        "config/pose.yaml": POSE,
        "rviz/view.rviz": RVIZ.format(**view(assembly)),
        f"urdf/{assembly.id}.urdf.xacro": assembly.xacro(),
        f"urdf/{assembly.id}.urdf": urdf,
        "assembly.json": recipe(assembly, urdf, sources),
        "dependencies.repos": repos_file(sources),
        "README.md": README.format(
            **values,
            packages="\n".join(package_line(name, repositories.get(name), source)
                               for name, source in sources.items()),
            clone=f"{unpack}vcs import src < src/{values['name']}/dependencies.repos"),
    }


def package_zip(assembly: Assembly, urdf: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in package_files(assembly, urdf).items():
            archive.writestr(f"{package_name(assembly)}/{path}", content)
    return data.getvalue()
