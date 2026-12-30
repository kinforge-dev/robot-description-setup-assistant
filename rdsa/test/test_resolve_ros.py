"""The request of #225 resolved from the real catalog parts, with xacro. Needs ROS 2 and the UR
and Robotiq descriptions, as CI's build-and-test has them."""
from __future__ import annotations

import math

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
