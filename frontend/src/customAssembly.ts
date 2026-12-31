/**
 * An assembly with a custom part: the browser joins it, and writes its ROS 2 package. An assembly
 * of catalog parts only still comes from the app or the website, as before.
 */
import { fetchUrdf, type UrdfResponse } from "./api";
import {
  CUSTOM_PACKAGE,
  customUrdf,
  escapeXml,
  flangeOf,
  joinWithFrames,
  type CustomPart,
  type Piece,
} from "./custom";
import { customParts } from "./customStore";
import { assemblyName, FLOOR_UP, type AssemblyParts, type Offsets, type Turns } from "./parts";
import { BASE, HOSTED } from "./site";
import { poseYaml } from "./packagePose";
import type { Pose } from "./pose";
import { zipFiles } from "./zip";

type Parts = AssemblyParts;


export const hasCustom = (parts: Parts) => FLOOR_UP.some((type) => parts[type]?.custom);

export type { Turns };

/**
 * Joined in the browser: with a part of the user's own. The app and the website turn catalog
 * parts as Assembly.xacro does, so that the package has the xacro file and the pinned sources
 * (dependencies.repos) as without a turn.
 */
export const joinsHere = (parts: Parts) => hasCustom(parts);

export async function composeModel(
  parts: Parts,
  turns: Turns = {},
  fetchImpl: typeof fetch = fetch,
  custom: ReadonlyMap<string, CustomPart> | null = null,
  offsets: Offsets = {},
): Promise<UrdfResponse> {
  custom ??= await customParts();
  let meshBase = HOSTED ? `${BASE}meshes` : "/meshes";
  const pieces: Piece[] = [];
  for (const type of FLOOR_UP) {
    const robot = parts[type];
    if (!robot) continue;
    if (robot.custom) {
      const part = custom.get(robot.id);
      if (!part) throw new Error(`${robot.display_name} is no longer in this browser`);
      pieces.push({
        id: part.id,
        urdf: customUrdf(part),
        flange: flangeOf(part),
        yaw: (turns[part.id] ?? 0) * (Math.PI / 180),
        offset: offsets[part.id],
      });
      continue;
    }
    const alone = await fetchUrdf({ [type]: robot.id }, fetchImpl);
    if (!alone.urdf_xml) throw new Error(alone.error || `no model of ${robot.display_name}`);
    meshBase = alone.mesh_base.replace(/\/$/, "");
    pieces.push({
      id: robot.id,
      urdf: alone.urdf_xml,
      flange: robot.flange,
      flangeRpy: robot.flange_rpy,
      yaw: (turns[robot.id] ?? 0) * (Math.PI / 180),
      offset: offsets[robot.id],
    });
  }
  const name = assemblyName(Object.fromEntries(FLOOR_UP.map((t) => [t, parts[t]?.id])));
  const { urdf, frames } = joinWithFrames(pieces, name);
  return { urdf_xml: urdf, mesh_base: meshBase, frames };
}

// ---------------------------------------------------------------- the package

const LAUNCH = `"""Publish the robot, and open RViz and a window with one slider per joint."""
import os

import yaml
from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument
from launch.conditions import IfCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node


def zeros(pose):
    """The pose of config/pose.yaml, as the parameters of joint_state_publisher."""
    return {f"zeros.{joint}": float(value) for joint, value in (pose or {}).items()}


def generate_launch_description():
    share = get_package_share_directory("{name}")
    with open(os.path.join(share, "urdf", "{robot}.urdf"), encoding="utf-8") as file:
        robot_description = file.read()
    with open(os.path.join(share, "config", "pose.yaml"), encoding="utf-8") as file:
        pose = yaml.safe_load(file)
    return LaunchDescription([
        DeclareLaunchArgument(
            "rviz", default_value="true", description="Open RViz: true or false"
        ),
        Node(
            package="robot_state_publisher",
            executable="robot_state_publisher",
            output="screen",
            parameters=[{"robot_description": robot_description}],
        ),
        Node(
            package="joint_state_publisher_gui",
            executable="joint_state_publisher_gui",
            output="screen",
            parameters=[zeros(pose)],
        ),
        Node(
            package="rviz2",
            executable="rviz2",
            output="screen",
            arguments=["-d", os.path.join(share, "rviz", "view.rviz")],
            condition=IfCondition(LaunchConfiguration("rviz")),
        ),
    ])
`;

const RVIZ = `Panels:
  - Class: rviz_common/Displays
    Name: Displays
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
      Distance: 3.5
      Focal Point:
        X: 0
        Y: 0
        Z: 0.6
      Near Clip Distance: 0.01
      Pitch: 0.35
      Target Frame: <Fixed Frame>
      Yaw: 0.8
Window Geometry:
  Height: 800
  Width: 1200
`;

/** The packages whose meshes the URDF names. */
export function meshPackages(urdf: string): string[] {
  const found = [...urdf.matchAll(/filename="package:\/\/([^/"]+)\//g)].map((m) => m[1]);
  return [...new Set(found)].sort();
}

/** The name of the robot in the package: without "custom_", which every own part has. */
export function packageRobot(parts: Parts): string {
  const name = assemblyName(Object.fromEntries(FLOOR_UP.map((t) => [t, parts[t]?.id])))
    .replace(/(^|_)custom_/g, "$1");
  return /^[a-z]/.test(name) ? name : `robot_${name}`; // a package name starts with a letter
}

/**
 * assembly.json, as the app writes it (docs/assembly-spec.md), for an assembly joined here.
 * Its revision is null: no xacro expanded it. The meshes of catalog parts are in other packages,
 * which this page cannot look into, so they are unchecked.
 */
function recipeOf(
  parts: Parts,
  robot: string,
  title: string,
  urdf: string,
  name: string,
  { turns = {}, offsets = {} }: { turns?: Turns; offsets?: Offsets },
): string {
  const doc = new DOMParser().parseFromString(urdf, "application/xml").documentElement;
  const all = (tag: string) => [...doc.children].filter((c) => c.tagName === tag);
  const meshes = [
    ...new Set([...doc.getElementsByTagName("mesh")].map((m) => m.getAttribute("filename") ?? "")),
  ];
  const unchecked = meshes.filter((m) => !m.startsWith(`package://${name}/`)).sort();
  const recipe = {
    version: 1,
    id: robot,
    title,
    revision: null,
    parts: FLOOR_UP.flatMap((type) => {
      const part = parts[type];
      if (!part) return [];
      return [
        {
          type,
          id: part.id,
          name: part.display_name,
          custom: !!part.custom,
          turn_degrees: ((((turns[part.id] ?? 0) + 180) % 360) + 360) % 360 - 180,
          offset: [...(offsets[part.id] ?? [0, 0, 0, 0, 0])],
        },
      ];
    }),
    packages: Object.fromEntries(meshPackages(urdf).filter((p) => p !== name).map((p) => [p, null])),
    checks: {
      one_tree_from_world: true, // joinPieces refuses anything else
      all_meshes_exist: unchecked.length ? null : true,
      unchecked_meshes: unchecked,
      links: all("link").length,
      joints: all("joint").length,
      meshes: meshes.length,
    },
  };
  return JSON.stringify(recipe, null, 2) + "\n";
}

/** Path -> content of the package, under the folder of its name. */
export async function packageFiles(
  parts: Parts,
  custom: ReadonlyMap<string, CustomPart>,
  urdf: string,
  pose: Pose = {}, // that the sliders start in
  mounting: { turns?: Turns; offsets?: Offsets } = {},
): Promise<Record<string, Uint8Array | string>> {
  const robot = packageRobot(parts);
  const name = `${robot}_bringup`;
  const own = urdf.split(`package://${CUSTOM_PACKAGE}/`).join(`package://${name}/meshes/`);
  const depends = meshPackages(own).filter((p) => p !== name);
  const title = FLOOR_UP.map((t) => parts[t]?.display_name).filter(Boolean).join(", ");
  const files: Record<string, Uint8Array | string> = {
    "package.xml": `<?xml version="1.0"?>
<package format="3">
  <name>${name}</name>
  <version>0.1.0</version>
  <description>${escapeXml(title)}, put together with the Robot Description Setup Assistant.</description>
  <maintainer email="user@example.com">user</maintainer>
  <license>BSD-3-Clause</license>

  <buildtool_depend>ament_cmake</buildtool_depend>

  <exec_depend>joint_state_publisher_gui</exec_depend>
  <exec_depend>launch_ros</exec_depend>
  <exec_depend>python3-yaml</exec_depend>
  <exec_depend>robot_state_publisher</exec_depend>
  <exec_depend>rviz2</exec_depend>
${depends.map((p) => `  <exec_depend>${p}</exec_depend>\n`).join("")}
  <export>
    <build_type>ament_cmake</build_type>
  </export>
</package>
`,
    "CMakeLists.txt": `cmake_minimum_required(VERSION 3.8)
project(${name})

find_package(ament_cmake REQUIRED)

install(DIRECTORY config launch meshes rviz urdf DESTINATION share/\${PROJECT_NAME})

ament_package()
`,
    "launch/view.launch.py": LAUNCH.replace(/\{name\}/g, name).replace(/\{robot\}/g, robot),
    "rviz/view.rviz": RVIZ,
    "config/pose.yaml": poseYaml(pose),
    "assembly.json": recipeOf(parts, robot, title, own, name, mounting),
    [`urdf/${robot}.urdf`]: own,
    "README.md": `# ${title}

Put together with the [Robot Description Setup Assistant](https://github.com/kinforge-dev/robot-description-setup-assistant),
with parts of your own. Their meshes are in \`meshes/\`.

| File | What it is |
|---|---|
| \`urdf/${robot}.urdf\` | The whole robot, from the link \`world\` up |
| \`meshes/<part>/\` | The files of your parts |

${depends.length ? `It also needs these packages, for the parts of the catalog:\n\n${depends.map((p) => `- \`${p}\``).join("\n")}\n` : ""}
## Build it

Unpack this package into the folder \`src\` of a ROS 2 workspace${depends.length ? ", next to the packages above" : ""}. Then, in the workspace:

\`\`\`bash
rosdep install -r -y --ignore-src --from-paths src
colcon build --packages-up-to ${name} --parallel-workers 1
source install/setup.bash
ros2 launch ${name} view.launch.py
\`\`\`

This opens the robot in RViz, and a window with one slider per joint. With \`rviz:=false\`, RViz stays closed.

For MoveIt 2, start the MoveIt Setup Assistant on \`urdf/${robot}.urdf\`. See
[what comes next](https://github.com/kinforge-dev/robot-description-setup-assistant/blob/master/docs/next-steps.md).
`,
  };
  for (const type of FLOOR_UP) {
    const part = parts[type]?.custom ? custom.get(parts[type]!.id) : undefined;
    for (const file of part?.files ?? []) {
      files[`meshes/${part!.id}/${file.path}`] = new Uint8Array(await file.data.arrayBuffer());
    }
  }
  // install(DIRECTORY meshes) needs the folder.
  if (!Object.keys(files).some((p) => p.startsWith("meshes/"))) {
    files["meshes/.keep"] = "";
  }
  return Object.fromEntries(Object.entries(files).map(([p, c]) => [`${name}/${p}`, c]));
}

/** Gives the user the package as a zip file. */
export async function downloadCustomPackage(
  parts: Parts,
  urdf: string,
  pose: Pose = {},
  mounting: { turns?: Turns; offsets?: Offsets } = {},
): Promise<void> {
  const files = await packageFiles(parts, await customParts(), urdf, pose, mounting);
  const folder = Object.keys(files)[0].split("/")[0];
  const link = document.createElement("a");
  link.href = URL.createObjectURL(zipFiles(files));
  link.download = `${folder}.zip`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60_000);
}
