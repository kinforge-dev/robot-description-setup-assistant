"""The caches of xacro output and mesh digests keep a result while size and time stay (#199). An
export must not (#245): a mesh and an included macro are changed to other bytes of the same
length, with their old times put back, after the caches were warmed. Needs ROS 2 and xacro."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")
if shutil.which("xacro") is None:
    pytest.skip("xacro is not installed", allow_module_level=True)

from conftest import add_package
from rdsa.assembly import Assembly, expand, revision
from rdsa.catalog import Catalog
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.service import Service
from rdsa.targets.builtin import default_registry

CATALOG = """
catalog_version: 1
brands:
  cache:
    name: Cache Test
    parts:
      arm_one: {name: Arm One, axes: 1, payload_kg: 5, reach_mm: 500}
"""
MACRO = """<robot xmlns:xacro="http://www.ros.org/wiki/xacro">
  <xacro:macro name="arm_one" params="prefix parent *origin">
    <joint name="${prefix}mount" type="fixed"><xacro:insert_block name="origin"/>
      <parent link="${parent}"/><child link="${prefix}base_link"/></joint>
    <link name="${prefix}base_link"><visual><geometry>
      <mesh filename="package://cache_descriptions/meshes/base.stl"/></geometry></visual>
    </link>
    <joint name="${prefix}joint_1" type="revolute">
      <parent link="${prefix}base_link"/><child link="${prefix}tool0"/>
      <axis xyz="0 0 1"/><limit lower="-1.5" upper="1.5" effort="1" velocity="1"/></joint>
    <link name="${prefix}tool0"/>
  </xacro:macro>
</robot>
"""
SPEC = {"schema": "rdsa.assembly-spec", "version": "1.0", "instances": [
    {"id": "arm", "source": {"kind": "catalog", "part": "arm_one"},
     "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}]}
OLD = 1_600_000_000_000_000_000  # an old time, so that the digest cache keeps the mesh


def same_length(path: Path, old: bytes, new: bytes) -> None:
    """Other bytes of the same length, and the time it had."""
    assert len(old) == len(new)
    status = path.stat()
    path.write_bytes(path.read_bytes().replace(old, new))
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))


@pytest.fixture
def package(tmp_path, monkeypatch) -> Path:
    prefix = tmp_path / "install"
    share = add_package(prefix, "cache_descriptions", {
        "catalog.yaml": CATALOG, "urdf/arm_one_macro.xacro": MACRO,
        "meshes/base.stl": "solid base\nendsolid base\n"})
    (share / "package.xml").write_text("<package><name>cache_descriptions</name>"
                                       "<license>BSD-3-Clause</license></package>")
    for file in (share / "urdf/arm_one_macro.xacro", share / "meshes/base.stl"):
        os.utime(file, ns=(OLD, OLD))
    monkeypatch.setenv("AMENT_PREFIX_PATH", str(prefix))
    return share


@pytest.fixture
def context(package, tmp_path) -> Context:
    catalog = Catalog.installed()
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    found = Context(load_catalog=lambda: catalog, registry=default_registry(),
                    inputs=tmp_path / "in", outputs=tmp_path / "out")
    found._service = Service(catalog, targets=found.registry)
    return found


def resolved(context: Context) -> str:
    answer = server.call(context, TOOLS["resolve_assembly"], {"spec": SPEC})
    assert answer.status == "ok", answer.diagnostics
    return answer.result.handle


def test_the_caches_miss_these_changes(package, context):
    """So that the tests below test something: both caches keep the old answers."""
    assembly = Assembly.of(context.service().catalog.get("arm_one"))
    urdf = expand(assembly.xacro())
    before = revision(urdf)
    same_length(package / "urdf/arm_one_macro.xacro", b'lower="-1.5"', b'lower="-1.4"')
    same_length(package / "meshes/base.stl", b"solid base", b"solid BASE")
    assert expand(assembly.xacro()) == urdf  # the xacro cache
    assert revision(urdf) == before  # the digest cache
    assert 'lower="-1.4"' in assembly.urdf(fresh=True)


def test_a_changed_mesh_of_the_same_size_and_time_is_refused(package, context):
    handle = resolved(context)
    same_length(package / "meshes/base.stl", b"solid base", b"solid BASE")
    refused = server.call(context, TOOLS["export_model"], {"model": handle, "target": "urdf"})
    assert refused.diagnostics[0].code == "HANDLE_STALE"
    assert refused.diagnostics[0].entity == "package://cache_descriptions/meshes/base.stl"
    assert [p.name for p in context.outputs.iterdir() if not p.name.startswith(".")] == []


def test_a_changed_macro_of_the_same_size_and_time_is_refused(package, context):
    handle = resolved(context)
    same_length(package / "urdf/arm_one_macro.xacro", b'lower="-1.5"', b'lower="-1.4"')
    refused = server.call(context, TOOLS["export_model"], {"model": handle, "target": "urdf"})
    assert refused.diagnostics[0].code == "REVISION_CONFLICT"
    assert [p.name for p in context.outputs.iterdir() if not p.name.startswith(".")] == []
    again = resolved(context)  # resolving again takes the new bytes
    written = server.call(context, TOOLS["export_model"], {"model": again, "target": "urdf"})
    assert written.status == "ok", written.diagnostics
    urdf = next((context.outputs / written.result.path).glob("*.urdf")).read_text()
    assert 'lower="-1.4"' in urdf


def test_ros2_package_export_and_generated_verification(context):
    handle = resolved(context)
    written = server.call(context, TOOLS["export_model"],
                          {"model": handle, "target": "ros2_description"})
    assert written.status == "ok", written.diagnostics
    assert written.result.entry
    report = server.call(context, TOOLS["verify_artifact"],
                         {"artifact": written.result.artifact, "level": "generated"})
    assert report.result is not None, report.diagnostics
    assert report.result.subject.artifact.digest == written.result.digest
    checks = {c.id: c for c in report.result.checks}
    assert checks["unpack"].status == checks["readme"].status == "pass"
    # A package of no repository cannot be pinned: the report fails, and says why.
    assert checks["pins"].diagnostics[0].code == "DEPENDENCY_SOURCE_UNKNOWN"
    assert report.result.status == "fail"
    assert report.result.required
