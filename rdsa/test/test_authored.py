"""Authored components in assemblies (#297): one provider with the imports of #249. No ROS:
the catalog pedestal is the stand-in of local_fixtures; the ROS-only cases are at the end."""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from local_fixtures import single_expand, stl
from rdsa.authoring import gripper as G
from rdsa.authoring.frames import frame_pose, position
from rdsa.catalog import Catalog, read_file
from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.spec import Transform
from rdsa.local.authored import add_component
from rdsa.mcp.tools import Context
from rdsa.resolve import link_poses
from rdsa.service import Service
from rdsa.targets.builtin import default_registry
from rdsa.workspace import Workspace

ROOT = Path(__file__).resolve().parents[2]
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
TCP = Transform(translation_m=(0.0, 0.0, 0.15), rpy_rad=(0.0, 0.0, 0.0))


def arm_definition(**change) -> dict:
    definition, _ = D.load_file(ROOT / "schemas/examples/robot-definition/two_link_arm.yaml")
    assert definition is not None
    document = definition.dump()
    document["links"][1]["geometry"][0]["mesh"]["unit"] = "mm"
    document.update(change)
    return document


@pytest.fixture
def setup(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    (inputs / "arm" / "arm.json").write_text(D.to_json(D.validate(arm_definition())[0]))  # type: ignore
    outputs.mkdir()
    workspace = Workspace(inputs, outputs)
    catalog = Catalog(*read_file(ROOT / "rdsa_parts" / "catalog.yaml", "rdsa_parts"))
    context = Context(load_catalog=lambda: catalog, registry=default_registry(),
                      inputs=inputs, outputs=outputs)
    service = Service(catalog, expand=single_expand, expand_fresh=single_expand,
                      targets=default_registry(), installed=lambda _p: None)
    context._service = service
    service.local, service.local_file = context.local_part, context.local.by_address
    yield workspace, context, service, inputs
    context.local.close()


def handle(context: Context, name: str) -> str:
    """A local handle of this session, as import_part issues one."""
    return context.handles.issue("local", name, session=context.session,
                                 workspace=context.workspace)


def add(setup, document_or_component, folder, **more):
    workspace, context, _service, _inputs = setup
    found = document_or_component if isinstance(document_or_component, D.Component) \
        else component(document_or_component)
    token = handle(context, found.definition.id)
    add_component(workspace, found, folder, context.local, token, **more)
    return token


def component(document: dict, profile: str = "urdf") -> D.Component:
    definition, found = D.validate(document)
    assert definition is not None, found
    return D.approve(definition, profile)


def jaws(**change) -> D.Component:
    definition, _ = G.parallel_jaws("jaws", closed_gap_m=0.0, open_gap_m=0.085,
                                    pad_height_m=0.12, palm_to_tcp=TCP, effort_n=100,
                                    velocity_m_s=0.1)
    document = definition.dump()  # type: ignore[union-attr]
    document["links"][0]["id"] = "base_link"  # the same link id as the arm's
    for joint in document["joints"]:
        joint["parent"] = "base_link" if joint["parent"] == "palm" else joint["parent"]
    for frame in document["frames"]:
        frame["link"] = "base_link" if frame["link"] == "palm" else frame["link"]
    document["root"] = "base_link"
    document.update(change)
    return component(document)


def spec(*instances) -> dict:
    return {"schema": "rdsa.assembly-spec", "version": "1.0", "id": "authored_cell",
            "instances": list(instances)}


def local(id_: str, handle: str, parent=None, frame="flange", transform=None) -> dict:
    out = {"id": id_, "source": {"kind": "local", "handle": handle},
           "transform": transform or ZERO}
    if parent:
        out["parent"] = {"instance": parent, "frame": frame}
    return out


def added(setup) -> tuple[str, str]:
    return add(setup, arm_definition(), "arm", definition_file="arm/arm.json"), \
        add(setup, jaws(), ".")


def test_a_fully_local_arm_and_two_fingers_resolve(setup):
    _workspace, _store, service, _inputs = setup
    arm, tool = added(setup)
    model, _ = service.resolve(spec(local("arm", arm), local("tool", tool, "arm")))
    names = {link.name for link in model.links}
    # Both components call a link base_link: neither collides.
    assert {"two_link_arm_base_link", "jaws_base_link"} <= names
    poses = link_poses(model)
    arm_definition_ = component(arm_definition()).definition
    flange = position(frame_pose(arm_definition_, "flange"))
    assert poses["two_link_arm_flange"][:3] == pytest.approx(flange, abs=1e-15)
    # The jaws hang from the flange, which is turned 90 deg about y: z of the tool is +x.
    assert poses["jaws_tcp"][:3] == pytest.approx((0.2 + 0.15, 0.0, 0.1), abs=1e-12)
    records = {r.id: r for r in model.instances}
    assert records["tool"].component == jaws().identity
    assert records["arm"].entities["two_link_arm_j1"] == "joint:j1"
    assert records["tool"].entities["jaws_finger_right_joint"] == "joint:finger_right_joint"
    every = {e for r in model.instances for e in r.entities}
    assert {link.name for link in model.links} - {"world"} <= every
    assert {j.name for j in model.joints if model.joint(j.name).instance in records} - \
        {j.name for j in model.joints if j.name.endswith("_attach")} <= every | {
            j.name for j in model.joints if "turn" in j.name}
    j1 = model.joint("two_link_arm_j1")
    assert j1 is not None and j1.trace.provenance == "user"
    assert "RobotDefinition two_link_arm" in (j1.trace.source or "")
    right = model.joint("jaws_finger_right_joint")
    assert right is not None and right.mimic.joint == "jaws_finger_left_joint"  # type: ignore
    assert "LOCAL_PART_EXPANDED_ONLY" not in {d.code for d in model.unknowns}


def test_a_local_arm_on_the_catalog_pedestal_resolves(setup):
    _workspace, _store, service, _inputs = setup
    arm, tool = added(setup)
    model, _ = service.resolve(spec(
        {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
         "transform": ZERO},
        local("arm", arm, "pedestal"), local("tool", tool, "arm")))
    poses = link_poses(model)
    assert poses["two_link_arm_mount"][:3] == pytest.approx((0, 0, 0.6))
    assert poses["jaws_tcp"][:3] == pytest.approx((0.35, 0.0, 0.7), abs=1e-12)


def test_an_unknown_handle_says_how_to_add_one(setup):
    _workspace, _store, service, _inputs = setup
    with pytest.raises(DiagnosticError) as raised:
        service.resolve(spec(local("arm", "local_nothing")))
    found = raised.value.diagnostics[0]
    assert (found.code, found.path) == ("HANDLE_UNKNOWN", "instances[0].source.handle")
    assert found.next_action


def test_a_changed_mesh_with_the_same_size_makes_the_part_stale(setup):
    _workspace, _store, service, inputs = setup
    arm, _tool = added(setup)
    service.resolve(spec(local("arm", arm)))
    mesh = inputs / "arm" / "meshes" / "link1.stl"
    stat = mesh.stat()
    data = bytearray(mesh.read_bytes())
    data[-3] ^= 0xFF  # same size
    mesh.write_bytes(bytes(data))
    import os
    os.utime(mesh, ns=(stat.st_atime_ns, stat.st_mtime_ns))  # and the same time
    with pytest.raises(DiagnosticError) as raised:
        service.resolve(spec(local("arm", arm)))
    assert [(d.code, d.entity) for d in raised.value.diagnostics] == [
        ("HANDLE_STALE", "arm/meshes/link1.stl")]


def test_an_edited_definition_file_makes_the_part_stale(setup):
    _workspace, _store, service, inputs = setup
    arm, _tool = added(setup)
    path = inputs / "arm" / "arm.json"
    path.write_text(path.read_text().replace("Upper arm", "Forearm"))
    with pytest.raises(DiagnosticError) as raised:
        service.resolve(spec(local("arm", arm)))
    assert raised.value.diagnostics[0].entity == "arm/arm.json"


def test_a_missing_or_foreign_asset_is_refused(setup, tmp_path):
    workspace, context, _service, inputs = setup
    store = context.local
    with pytest.raises(DiagnosticError) as raised:
        add(setup, arm_definition(), "elsewhere")
    assert raised.value.diagnostics[0].code == "WORKSPACE_PATH_MISSING"
    outside = tmp_path / "secret.stl"
    outside.write_bytes(stl(1, 1, 1))
    (inputs / "arm" / "meshes" / "link1.stl").unlink()
    (inputs / "arm" / "meshes" / "link1.stl").symlink_to(outside)
    with pytest.raises(DiagnosticError) as raised:
        add(setup, arm_definition(), "arm")
    assert raised.value.diagnostics[0].code == "WORKSPACE_LINK_ESCAPES"
    assert store.items() == []  # nothing half-added
    from rdsa.local.authored import recheck
    stranger = type("W", (), {"id": "ws_other"})()
    (inputs / "arm" / "meshes" / "link1.stl").unlink()
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    token = add(setup, arm_definition(), "arm")
    part = store.get(token)
    assert recheck(part) == []
    assert recheck(part, stranger)[0].code == "HANDLE_FOREIGN"
    assert recheck(part, workspace) == []


def test_an_unmapped_mount_or_unapproved_draft_gives_no_part(setup):
    _workspace, _context, service, _inputs = setup
    no_flange = arm_definition(frames=[f for f in arm_definition()["frames"]
                                       if f["role"] != "flange"], kind="base")
    definition = D.validate(no_flange)[0]
    assert definition is not None
    with pytest.raises(DiagnosticError) as raised:
        D.approve(definition, "urdf")  # a base needs a flange to carry anything
    assert "DEFINITION_MISSING_FRAME" in [d.code for d in raised.value.diagnostics]
    tool = add(setup, jaws(), ".")
    arm = add(setup, arm_definition(frames=[
        f for f in arm_definition()["frames"] if f["role"] != "tcp"]), "arm")
    with pytest.raises(DiagnosticError) as raised:
        service.resolve(spec(local("arm", arm), local("tool", tool, "arm", "tcp")))
    assert raised.value.diagnostics[0].code == "SPEC_MISSING_FRAME"
    with pytest.raises(DiagnosticError) as raised:
        add(setup, component(arm_definition(), "kinematic"), "arm")
    assert raised.value.diagnostics[0].code == "TARGET_PROFILE_NOT_MET"


def test_catalog_only_specs_keep_their_path(setup):
    _workspace, _store, service, _inputs = setup
    from rdsa.service import mixed
    data = spec({"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
                 "transform": ZERO})
    assert not mixed.is_mixed(service.spec(data))


def test_the_turned_flange_is_applied_once():
    arm = component(arm_definition()).definition
    tcp = frame_pose(arm, "tool")
    # By hand: link1 at 0.1 m up; the tool 0.2 m out, 30 mm aside, 50 mm up, turned about y.
    assert position(tcp) == pytest.approx((0.2, 0.03, 0.15), abs=1e-15)
    assert tcp[0][2] == pytest.approx(math.sin(math.pi / 2))
