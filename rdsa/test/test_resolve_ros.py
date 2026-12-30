"""The request of #225 resolved from the real catalog parts, with xacro. Needs ROS 2 and the UR
and Robotiq descriptions, as CI's build-and-test has them."""
from __future__ import annotations

import math
import sys

import pytest

pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")

from rdsa.assembly import revision
from rdsa.assembly.semantics import differences, semantics
from rdsa.catalog import Catalog
from rdsa.contracts.spec import validate
from rdsa.resolve import resolve, to_semantics
from rdsa.sources import source_of
from test_spec import REQUEST


@pytest.fixture(scope="module")
def installed() -> Catalog:
    catalog = Catalog.installed()
    if not all(catalog.get(part) for part in ("ur10e", "robotiq_2f85", "pedestal_large")):
        pytest.skip("the UR, Robotiq and rdsa_parts packages are not installed")
    return catalog


def test_the_request_resolves(installed):
    spec, found = validate(REQUEST, installed)
    assert spec is not None, found
    model = resolve(spec, installed, sources=source_of)
    assert model.identity.model_revision is not None
    assert all(link.instance for link in model.links if link.name != "world")
    pedestal = model.link("pedestal_large")
    assert pedestal and pedestal.inertial and pedestal.inertial.mass_kg == 120
    assert pedestal.inertial.trace.confidence == "nominal"
    mount = model.frame("arm.mount")
    assert mount and mount.pose_at_zero[:3] == pytest.approx((0.1, 0, 0.6), abs=1e-12)
    tcp, flange = model.frame("gripper.tcp"), model.frame("arm.flange")
    assert tcp and flange
    # The tool point is 0.149 m along the flange's z axis.
    z_axis = (flange.pose_at_zero[5], flange.pose_at_zero[8], flange.pose_at_zero[11])
    for i in range(3):
        assert tcp.pose_at_zero[i] == pytest.approx(flange.pose_at_zero[i] + 0.149 * z_axis[i],
                                                    abs=1e-9)
    joint = model.joint("ur10e_turn_joint")
    assert joint and joint.origin.rpy[2] == math.pi / 2


def test_the_model_revision_is_that_of_the_app(installed):
    spec, _ = validate(REQUEST, installed)
    assert spec is not None
    from rdsa.assembly import Assembly
    from rdsa.contracts.manifest_v1 import catalog_chain

    parts, turns, offsets, _ = catalog_chain(spec, installed)
    urdf = Assembly.of(*parts, turns=turns, offsets=offsets).urdf()
    model = resolve(spec, installed, urdf=urdf)
    assert model.identity.model_revision == revision(urdf)
    # The xacro text has 1.5708 for pi / 2: 3.7e-6 rad, so about 5 um at the 1.3 m of the arm.
    assert differences(semantics(urdf), to_semantics(model), tolerance=1e-5) == []
    assert differences(semantics(urdf), to_semantics(model)) != []


def test_an_agent_corrects_a_blocked_request_over_mcp(installed):
    """Search, resolve a 10 kg workpiece (blocked, no handle), correct it, resolve again: the
    handle's TCP and revision are the service's."""
    pytest.importorskip("mcp")
    import json
    from pathlib import Path

    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters
    from rdsa.service import Service

    root = Path(__file__).resolve().parents[1]
    blocked_spec = {**json.loads(json.dumps(REQUEST)), "task": {"workpiece_mass_kg": 10}}
    fixed_spec = {**json.loads(json.dumps(REQUEST)), "task": {"workpiece_mass_kg": 4}}

    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-m", "rdsa.mcp"],
                                       cwd=str(root), env=with_path(root))
        async with Client(params) as client:
            found = await client.call_tool("search_parts", {
                "type": "arm", "min_rated_payload_kg": 10, "min_reach_mm": 1300,
                "text": "UR10e"})
            asked = await client.call_tool("resolve_assembly", {
                "spec": REQUEST, "payload_kg": 10})
            blocked = await client.call_tool("resolve_assembly", {"spec": blocked_spec})
            fixed = await client.call_tool("resolve_assembly", {"spec": fixed_spec})
            return found, asked, blocked, fixed

    found, asked, blocked, fixed = anyio.run(main)
    assert [i["id"] for i in found.structured_content["result"]["items"]] == ["ur10e"]
    assert asked.structured_content["status"] == "needs_input"
    assert blocked.structured_content["status"] == "blocked"
    assert blocked.structured_content["result"]["handle"] is None
    assert blocked.structured_content["diagnostics"][0]["code"] == "GRIPPER_PAYLOAD_EXCEEDED"
    result = fixed.structured_content["result"]
    assert fixed.structured_content["status"] == "ok", fixed.structured_content["diagnostics"]
    assert result["handle"].startswith("model_")

    model, shown = Service(installed, sources=source_of).resolve(fixed_spec)
    assert result["model_revision"] == model.identity.model_revision == revision(shown.urdf)
    tcp = next(f for f in result["frames"] if f["name"] == "gripper.tcp")
    assert tcp["xyz_m"] == pytest.approx(model.frame("gripper.tcp").pose_at_zero[:3], abs=1e-12)
    assert len(json.dumps(fixed.structured_content)) < 20_000
