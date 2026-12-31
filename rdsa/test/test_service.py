"""The service of #237 without ROS, a web server or files: the catalog of rdsa_parts, and a URDF
given in place of xacro. HTTP gives the same revision and the same cause."""
from __future__ import annotations

import subprocess
import sys

import pytest
from rdsa.assembly import Assembly, AssemblyError
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.service import Service
from test_resolve import DIGESTS, EXPANDED
from test_spec import REQUEST


def fake_expand(assembly: Assembly) -> str:
    """xacro, for the one assembly of these tests; any other is broken."""
    if assembly.id == "ur10e_robotiq_2f85_pedestal_large":
        return EXPANDED
    raise AssemblyError(f"the parts do not form one robot: {assembly.id} has no URDF here")


def revision(urdf: str) -> str:
    """rdsa.assembly.revision, with the meshes of these tests."""
    from rdsa.resolve import model_revision

    found = model_revision(urdf, DIGESTS)
    assert found is not None
    return found


@pytest.fixture
def service(parts_catalog) -> Service:
    return Service(parts_catalog, expand=fake_expand, revision=revision)


IDS = {"arm": "ur10e", "end_effector": "robotiq_2f85", "base": "pedestal_large"}


def test_parts_and_assemblies(service):
    assert service.part("ur10e").name == "UR10e"
    with pytest.raises(DiagnosticError) as error:
        service.part("ur10e", "base")
    assert error.value.diagnostics[0].code == "PART_NOT_FOUND"
    assembly = service.assembly(IDS, {"arm": 90}, {"arm": "100,0,0,0,0"})
    assert assembly.turns == (("ur10e", 90.0),)
    assert assembly.offsets == (("ur10e", (100.0, 0.0, 0.0, 0.0, 0.0)),)


@pytest.mark.parametrize("ids, offsets, code", [
    ({"base": "pedestal_large", "end_effector": "robotiq_2f85"}, {},
     "SPEC_UNSUPPORTED_COMBINATION"),
    ({"arm": "nope"}, {}, "PART_NOT_FOUND"),
    ({"arm": "ur10e"}, {"arm": "1,2,nan,0,0"}, "SPEC_INVALID_OFFSET"),
])
def test_refusals_have_codes(service, ids, offsets, code):
    with pytest.raises(DiagnosticError) as error:
        service.assembly(ids, None, offsets)
    assert error.value.diagnostics[0].code == code
    assert error.value.diagnostics[0].category == "input"


def test_a_package_only_of_the_revision_that_was_shown(service):
    assembly = service.assembly(IDS)
    model = service.model(assembly)
    assert model.revision == revision(EXPANDED)
    with pytest.raises(DiagnosticError) as error:
        service.package(assembly, "0" * 16)
    assert error.value.diagnostics[0].code == "REVISION_CONFLICT"
    with pytest.raises(DiagnosticError) as error:
        service.model(service.assembly({"arm": "ur10e"}))
    assert error.value.diagnostics[0].code == "MODEL_BROKEN"


def test_a_spec_resolves_through_the_service(parts_catalog):
    from rdsa import resolve as resolver

    service = Service(parts_catalog, expand=fake_expand, revision=revision)
    original = resolver.fresh_digests
    resolver.fresh_digests = lambda _urdf, _own=None: dict(DIGESTS)
    try:
        model, shown = service.resolve(REQUEST)
    finally:
        resolver.fresh_digests = original
    assert model.identity.model_revision is not None
    assert shown.revision == revision(EXPANDED)
    assert model.frame("gripper.tcp") is not None
    with pytest.raises(DiagnosticError) as error:
        service.resolve({**REQUEST, "version": "2.0"})
    assert error.value.diagnostics[0].code == "SPEC_UNSUPPORTED_VERSION"


def test_http_gives_the_same_answers(service, parts_catalog):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from rdsa.server.app import create_app

    client = TestClient(create_app(parts_catalog, service=service))
    query = "arm=ur10e&end_effector=robotiq_2f85&base=pedestal_large"
    shown = client.get(f"/api/assembly/urdf?{query}").json()
    assert shown["revision"] == service.model(service.assembly(IDS)).revision
    refused = client.get(f"/api/assembly/package?{query}&revision={'0' * 16}")
    assert refused.status_code == 409
    assert refused.json()["detail"] == "the model has changed since it was shown"
    assert client.get("/api/robots/nope").status_code == 404
    bad = client.get("/api/assembly/urdf?arm=ur10e&arm_offset=1,2")
    assert bad.status_code == 422 and "x,y,z,roll,pitch" in bad.json()["detail"]
    broken = client.get("/api/assembly/urdf?arm=ur10e").json()
    assert broken["revision"] == "" and "has no URDF here" in broken["error"]


def test_the_core_imports_no_adapter_or_runtime():
    code = ("import sys, rdsa.service, rdsa.resolve, rdsa.contracts.evidence, rdsa.geometry;"
            "import rdsa.geometry.step;"
            "bad = [m for m in sys.modules if m.split('.')[0] in "
            "('fastapi', 'starlette', 'mcp', 'rclpy', 'uvicorn', 'mujoco', 'pxr', 'OCP')];"
            "print(bad); sys.exit(1 if bad else 0)")
    subprocess.run([sys.executable, "-c", code], check=True)
