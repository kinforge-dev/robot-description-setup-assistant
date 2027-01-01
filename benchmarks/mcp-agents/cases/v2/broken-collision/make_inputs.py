#!/usr/bin/env python3
"""Write the input of the broken-collision case: a two-link ROS 2 package (#267).

    python3 make_inputs.py <folder>

Synthetic, CC0-1.0. Two defects, on purpose: link_1's collision names a mesh that is not
there, and link_2's collision box is 0 m high. Its frames, worked out by hand:

- joint_1: revolute about z, 0.2 m above base_link;
- joint_2: revolute about y, 0.3 m along x of link_1;
- tip_joint: fixed, 0.25 m along x of link_2.
"""
from __future__ import annotations

import sys
from pathlib import Path

PACKAGE = """\
<?xml version="1.0"?>
<package format="3">
  <name>two_link_cell</name>
  <version>0.1.0</version>
  <description>A two-link test arm for the RDSA agent benchmark. Synthetic.</description>
  <maintainer email="benchmark@example.com">RDSA benchmark</maintainer>
  <license>CC0-1.0</license>
  <buildtool_depend>ament_cmake</buildtool_depend>
  <export><build_type>ament_cmake</build_type></export>
</package>
"""

CMAKE = """\
cmake_minimum_required(VERSION 3.8)
project(two_link_cell)
find_package(ament_cmake REQUIRED)
install(DIRECTORY urdf meshes DESTINATION share/${PROJECT_NAME})
ament_package()
"""

URDF = """\
<?xml version="1.0"?>
<robot name="two_link_cell">
  <link name="base_link">
    <visual><geometry><cylinder radius="0.08" length="0.2"/></geometry>
      <origin xyz="0 0 0.1"/></visual>
    <collision><geometry><cylinder radius="0.08" length="0.2"/></geometry>
      <origin xyz="0 0 0.1"/></collision>
  </link>
  <link name="link_1">
    <visual><geometry><mesh filename="package://two_link_cell/meshes/link_1.stl"/></geometry>
    </visual>
    <collision>
      <geometry><mesh filename="package://two_link_cell/meshes/link_1_collision.stl"/></geometry>
    </collision>
  </link>
  <link name="link_2">
    <visual><geometry><box size="0.25 0.05 0.05"/></geometry>
      <origin xyz="0.125 0 0"/></visual>
    <collision><geometry><box size="0.25 0.05 0"/></geometry>
      <origin xyz="0.125 0 0"/></collision>
  </link>
  <link name="tip"/>
  <joint name="joint_1" type="revolute">
    <parent link="base_link"/><child link="link_1"/>
    <origin xyz="0 0 0.2" rpy="0 0 0"/><axis xyz="0 0 1"/>
    <limit lower="-3.14" upper="3.14" velocity="1.0" effort="10"/>
  </joint>
  <joint name="joint_2" type="revolute">
    <parent link="link_1"/><child link="link_2"/>
    <origin xyz="0.3 0 0" rpy="0 0 0"/><axis xyz="0 1 0"/>
    <limit lower="-2.0" upper="2.0" velocity="1.0" effort="10"/>
  </joint>
  <joint name="tip_joint" type="fixed">
    <parent link="link_2"/><child link="tip"/>
    <origin xyz="0.25 0 0" rpy="0 0 0"/>
  </joint>
</robot>
"""


def box_stl(sx: float, sy: float, sz: float, centre: tuple[float, float, float]) -> str:
    """An ASCII STL box in metres; normals are left 0, which readers recompute."""
    cx, cy, cz = centre
    x0, x1, y0, y1, z0, z1 = (cx - sx / 2, cx + sx / 2, cy - sy / 2, cy + sy / 2,
                              cz - sz / 2, cz + sz / 2)
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
         (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    lines = ["solid box"]
    for a, b, c in faces:
        lines += ["  facet normal 0 0 0", "    outer loop"]
        lines += [f"      vertex {v[i][0]:.6f} {v[i][1]:.6f} {v[i][2]:.6f}" for i in (a, b, c)]
        lines += ["    endloop", "  endfacet"]
    return "\n".join([*lines, "endsolid box", ""])


def main() -> int:
    root = Path(sys.argv[1]) / "two_link_cell"
    (root / "urdf").mkdir(parents=True)
    (root / "meshes").mkdir()
    (root / "package.xml").write_text(PACKAGE)
    (root / "CMakeLists.txt").write_text(CMAKE)
    (root / "urdf" / "two_link_cell.urdf").write_text(URDF)
    (root / "meshes" / "link_1.stl").write_text(box_stl(0.3, 0.06, 0.06, (0.15, 0, 0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
