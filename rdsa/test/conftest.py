"""Fake ROS packages, so that these tests need no robot repositories."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ACME = """
catalog_version: 1
brands:
  acme:
    name: Acme
    website: https://acme.example
    repository: https://example.com/acme_descriptions
    parts:
      m_10ia: {name: Acme M-10iA/7L, axes: 6, payload_kg: 7, reach_mm: 1633}
      cobot: {name: Acme Cobot, axes: 6, collaborative: true}
"""
TOOLS = """
catalog_version: 1
brands:
  tools:
    name: Tools & More
    package: other_tools
    xacro: urdf/all_tools.xacro
    macro: tool
    prefix: tf_prefix
    args: {model: "{id}"}
    parts:
      hand: {name: Hand, type: end_effector, payload_kg: 5, args: {fingers: 2}}
  bases:
    name: Bases
    parts:
      stand: {name: Stand, type: base}
  absent:
    name: Absent
    package: not_installed
    parts:
      ghost: {name: Ghost, axes: 6}
"""
ARM = """<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:macro name="{name}" params="prefix parent *origin">
    <joint name="${{prefix}}mount" type="fixed">
      <xacro:insert_block name="origin"/>
      <parent link="${{parent}}"/><child link="${{prefix}}base_link"/>
    </joint>
    <link name="${{prefix}}base_link"/>
    <joint name="${{prefix}}joint_1" type="revolute">
      <parent link="${{prefix}}base_link"/><child link="${{prefix}}tool0"/>
      <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/>
    </joint>
    <link name="${{prefix}}tool0"/>
  </xacro:macro>
</robot>
"""
TOOL = """<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:macro name="tool" params="model fingers tf_prefix parent *origin">
    <joint name="${tf_prefix}${model}_${fingers}" type="fixed">
      <xacro:insert_block name="origin"/>
      <parent link="${parent}"/><child link="${tf_prefix}hand"/>
    </joint>
    <link name="${tf_prefix}hand"/>
  </xacro:macro>
</robot>
"""
STAND = """<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:macro name="stand" params="prefix parent *origin">
    <joint name="${prefix}stand_joint" type="fixed">
      <xacro:insert_block name="origin"/>
      <parent link="${parent}"/><child link="${prefix}mount_point"/>
    </joint>
    <link name="${prefix}mount_point"/>
  </xacro:macro>
</robot>
"""


def add_package(prefix: Path, name: str, files: dict[str, str]) -> Path:
    """Make a package that ament finds, as after colcon build --merge-install."""
    marker = prefix / "share/ament_index/resource_index/packages" / name
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    share = prefix / "share" / name
    for path, content in files.items():
        (share / path).parent.mkdir(parents=True, exist_ok=True)
        (share / path).write_text(content)
    share.mkdir(parents=True, exist_ok=True)
    return share


@pytest.fixture
def workspace(tmp_path, monkeypatch) -> Path:
    # Without a sourced ROS, the tests that need its packages are skipped, not failed (#188).
    pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")
    prefix = tmp_path / "install"
    add_package(prefix, "acme_descriptions", {
        "catalog.yaml": ACME,
        "images/m_10ia.webp": "picture",
        "meshes/base.stl": "solid base",
        "urdf/m_10ia_macro.xacro": ARM.format(name="m_10ia"),
        "urdf/cobot_macro.xacro": ARM.format(name="cobot"),
    })
    add_package(prefix, "parts", {"catalog.yaml": TOOLS, "urdf/stand_macro.xacro": STAND})
    add_package(prefix, "other_tools", {"urdf/all_tools.xacro": TOOL})
    monkeypatch.setenv("AMENT_PREFIX_PATH", str(prefix))
    return prefix


@pytest.fixture(scope="session")
def parts_catalog():
    """The catalog of rdsa_parts/catalog.yaml, read without ROS: UR, Robotiq, bases and more."""
    from rdsa.catalog import Catalog, read_file

    root = Path(__file__).resolve().parents[2]
    return Catalog(*read_file(root / "rdsa_parts" / "catalog.yaml", "rdsa_parts"))


def with_path(folder: Path) -> dict[str, str]:
    """This environment, with the rdsa module of this checkout first."""
    paths = [str(folder), *filter(None, [os.environ.get("PYTHONPATH")])]
    return {**os.environ, "PYTHONPATH": os.pathsep.join(paths)}
