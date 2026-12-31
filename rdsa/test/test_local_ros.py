"""Parts of the user's own joined with real catalog parts through xacro (#249). Needs ROS 2 and
the UR, Robotiq and rdsa_parts packages, as CI's build-and-test has them."""
from __future__ import annotations

import math
import shutil

import pytest

pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")

from local_fixtures import PEDESTAL_LARGE, arm_package, tool_mesh
from rdsa.assembly import Assembly
from rdsa.assembly.semantics import differences, semantics
from rdsa.catalog import Catalog
from rdsa.export.portable import check_bundle
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.targets.builtin import default_registry

ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
TURN = {"translation_m": [0.1, 0, 0], "rpy_rad": [0, 0, math.pi / 2]}


@pytest.fixture(scope="module")
def installed() -> Catalog:
    catalog = Catalog.installed()
    if not all(catalog.get(part) for part in ("ur10e", "pedestal_large")):
        pytest.skip("the UR and rdsa_parts packages are not installed")
    return catalog


@pytest.fixture
def context(installed, tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    arm_package(inputs / "my_arm")
    tool_mesh(inputs / "tools" / "suction.stl")
    outputs.mkdir()
    found = Context(load_catalog=lambda: installed, registry=default_registry(),
                    inputs=inputs, outputs=outputs)
    yield found
    found.local.close()


def call(context, name, **arguments):
    answer = server.call(context, TOOLS[name], arguments)
    assert answer.status == "ok", answer.diagnostics
    return answer.result


def instance(id_: str, source: dict, parent: str | None, transform: dict) -> dict:
    found = {"id": id_, "source": source, "transform": transform}
    if parent:
        found["parent"] = {"instance": parent, "frame": "flange"}
    return found


def test_the_stand_in_pedestal_is_what_xacro_gives(installed):
    urdf = Assembly.of(installed.get("pedestal_large")).urdf()
    assert differences(semantics(urdf), semantics(PEDESTAL_LARGE)) == []


def tool(context) -> str:
    return call(context, "import_part", path="tools/suction.stl", kind="end_effector",
                unit="mm", frame_xyz_m=[0.03, 0.02, 0.12], mass_kg=0.4).part.handle


def test_an_arm_of_your_own_on_a_catalog_pedestal_with_your_tool(context, tmp_path):
    arm = call(context, "import_part", path="my_arm", kind="arm").part.handle
    spec = {"id": "my_cell", "instances": [
        instance("pedestal", {"kind": "catalog", "part": "pedestal_large"}, None, ZERO),
        instance("arm", {"kind": "local", "handle": arm}, "pedestal", TURN),
        instance("tool", {"kind": "local", "handle": tool(context)}, "arm", ZERO)]}
    resolved = call(context, "resolve_assembly", spec=spec)
    frames = {f.name: f.xyz_m for f in resolved.frames}
    assert frames["tool.tcp"] == pytest.approx((0.08, 0.03, 1.62), abs=1e-12)
    exported = call(context, "export_model", model=resolved.handle, target="urdf_bundle")
    moved = tmp_path / "moved"
    shutil.copytree(context.outputs / exported.path, moved)
    assert check_bundle(moved / "my_cell").status == "pass"


def test_a_tool_of_your_own_on_a_catalog_arm_sits_where_the_catalog_path_puts_the_flange(
        context, tmp_path):
    base = instance("pedestal", {"kind": "catalog", "part": "pedestal_large"}, None, ZERO)
    arm = instance("arm", {"kind": "catalog", "part": "ur10e"}, "pedestal", TURN)
    catalog_only = call(context, "resolve_assembly", spec={"id": "ur10e_cell",
                                                           "instances": [base, arm]})
    mixed = call(context, "resolve_assembly", spec={"id": "ur10e_tool", "instances": [
        base, arm, instance("tool", {"kind": "local", "handle": tool(context)}, "arm", ZERO)]})
    flange = {f.name: f for f in catalog_only.frames}["arm.flange"]
    same = {f.name: f for f in mixed.frames}["arm.flange"]
    assert same.xyz_m == pytest.approx(flange.xyz_m, abs=1e-9)
    assert same.rpy_rad == pytest.approx(flange.rpy_rad, abs=1e-9)
    assert mixed.counts.movable_joints == catalog_only.counts.movable_joints == 6
    exported = call(context, "export_model", model=mixed.handle, target="urdf_bundle")
    moved = tmp_path / "moved"
    shutil.copytree(context.outputs / exported.path, moved)
    assert check_bundle(moved / "ur10e_tool").status == "pass"
    urdf = (moved / "ur10e_tool" / "ur10e_tool.urdf").read_text()
    assert "meshes/ur_description/" in urdf and "meshes/rdsa_custom/custom_suction/" in urdf
