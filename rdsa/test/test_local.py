"""Parts of the user's own (#249): import, frames, refusals, mixed assemblies, the bundle after
relocation, disposal, and the cases the browser checks too. Without ROS: the catalog base is the
stand-in of local_fixtures; test_local_ros.py joins it with xacro."""
from __future__ import annotations

import json
import math
import os
import shutil
import zipfile
from pathlib import Path

import pytest
from local_fixtures import (
    ARM,
    DAE_MM,
    PEDESTAL_LARGE,
    arm_package,
    single_expand,
    stl,
    tool_mesh,
    write,
)
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.export.portable import check_bundle
from rdsa.local import Input, LocalStore, import_part
from rdsa.local.parts import PREFIX
from rdsa.mcp import server
from rdsa.mcp.tools import TOOLS, Context
from rdsa.service import Service
from rdsa.targets.builtin import default_registry
from rdsa.workspace import Workspace

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src" / "__tests__"
TURN = {"translation_m": [0.1, 0, 0], "rpy_rad": [0, 0, math.pi / 2]}
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    arm_package(inputs / "my_arm")
    tool_mesh(inputs / "tools" / "suction.stl")
    outputs.mkdir()
    return inputs, outputs


@pytest.fixture
def workspace(folders) -> Workspace:
    return Workspace(*folders)


@pytest.fixture
def store():
    found = LocalStore()
    yield found
    found.close()


def ok(workspace, store, **arguments):
    found = import_part(workspace, Input(**arguments), store)
    assert found.status == "ok", (found.diagnostics, found.needs)
    return found.part


def tool(workspace, store, **more):
    return ok(workspace, store, path="tools/suction.stl", kind="end_effector", unit="mm",
              frame_xyz_m=(0.03, 0.02, 0.12), mass_kg=0.4, **more)


# Import ---------------------------------------------------------------------------------------

def test_imports_an_arm_package_with_its_meshes_and_frames(workspace, store, folders):
    part = ok(workspace, store, path="my_arm", kind="arm")
    assert part.id == "custom_my_arm" and part.kind == "arm"
    assert part.frames() == {"mount": "my_base", "flange": "my_tool0"}
    assert part.frame_sources["flange"].startswith("derived")
    assert part.entry == "my_arm/urdf/my_arm.urdf" and part.expanded_only
    # Meshes by their whole path, copied for this session only; the input is untouched.
    addresses = sorted({line.split('"')[1] for line in part.urdf.split("filename=")[1:]})
    assert addresses[0] == f"{PREFIX}custom_my_arm/my_arm/meshes/collision/base.stl"
    assert all(part.file(a) and part.file(a).is_file() for a in addresses)
    assert folders[0] not in part.folder.parents
    # The arm stands on world; inertials, axes and limits are kept as authored.
    assert '<joint name="custom_my_arm_mount" type="fixed"><parent link="world" />' in part.urdf
    assert 'axis xyz="0 1 0"' in part.urdf and 'mass value="2.5"' in part.urdf
    assert part.mass_kg == pytest.approx(8.0)
    # The COLLADA unit is recorded, the scale stays the URDF's.
    dae = next(f for f in part.files if f.path.endswith(".dae"))
    assert dae.unit_m == 0.001
    # The <gazebo> element is kept and said so.
    assert '<gazebo reference="my_link_1">' in part.urdf
    assert [d.code for d in part.notes] == ["LOCAL_PART_EXTENSION_KEPT"]
    assert part.input_digest.startswith("sha256:")


def test_a_mesh_needs_its_unit_and_frame_and_gets_an_estimated_inertia(workspace, store):
    asked = import_part(workspace, Input(path="tools/suction.stl", kind="end_effector"), store)
    assert asked.status == "needs_input" and asked.needs[0] == "unit"
    asked = import_part(workspace, Input(path="tools/suction.stl", kind="end_effector",
                                         unit="mm"), store)
    assert asked.status == "needs_input" and asked.needs[0] == "frame_xyz_m"
    # The box of 60 x 40 x 120 mm suggests the middle of its top and bottom faces; none is taken.
    assert asked.needs[2] == ["0.03 0.02 0.12", "0.03 0.02 0"]
    part = tool(workspace, store)
    assert part.frames() == {"mount": "custom_suction_link", "flange": "custom_suction_flange",
                             "tcp": "custom_suction_flange"}
    assert 'scale="0.001 0.001 0.001"' in part.urdf
    assert '<inertia ixx="0.000533333" ixy="0" ixz="0" iyy="0.0006"' in part.urdf
    assert [d.code for d in part.notes] == ["INERTIAL_ESTIMATED"]


def test_a_mesh_without_mass_has_no_inertial_and_says_so(workspace, store):
    part = ok(workspace, store, path="tools/suction.stl", kind="base", unit="mm",
              frame_xyz_m=(0.03, 0.02, 0.12))
    assert "<inertial>" not in part.urdf and part.mass_kg is None
    assert [d.code for d in part.notes] == ["INERTIAL_UNKNOWN"]
    assert part.frames()["flange"] == "custom_suction_flange" and "tcp" not in part.frames()


def test_collada_keeps_its_own_unit_and_refuses_another(workspace, store, folders):
    write(folders[0] / "tools" / "plate.dae", DAE_MM)
    part = ok(workspace, store, path="tools/plate.dae", kind="base", frame_xyz_m=(0, 0, 0.01))
    assert 'scale="1 1 1"' in part.urdf and part.files[0].unit_m == 0.001
    refused = import_part(workspace, Input(path="tools/plate.dae", kind="base", unit="m",
                                           frame_xyz_m=(0, 0, 0.01)), store)
    assert refused.status == "refused"
    assert refused.diagnostics[0].code == "LOCAL_PART_UNIT_CONFLICT"
    # Its points are not read here, so a mass gives no inertia.
    refused = import_part(workspace, Input(path="tools/plate.dae", kind="base", mass_kg=1,
                                           frame_xyz_m=(0, 0, 0.01)), store)
    assert refused.diagnostics[0].code == "LOCAL_PART_SIZE_UNKNOWN"


def test_one_mesh_is_never_an_arm_and_an_arm_needs_a_moving_joint(workspace, store, folders):
    refused = import_part(workspace, Input(path="tools/suction.stl", kind="arm", unit="mm"),
                          store)
    assert [d.code for d in refused.diagnostics] == ["LOCAL_PART_NOT_JOINTED"]
    rigid = ARM.replace('type="revolute"', 'type="fixed"')
    arm_package(folders[0] / "rigid", rigid.replace("my_arm", "rigid"))
    write(folders[0] / "rigid" / "package.xml", (folders[0] / "my_arm" / "package.xml")
          .read_text().replace("my_arm", "rigid"))
    refused = import_part(workspace, Input(path="rigid", kind="arm"), store)
    assert [d.code for d in refused.diagnostics] == ["LOCAL_PART_NOT_JOINTED"]
    assert import_part(workspace, Input(path="rigid", kind="base"), store).status == "ok"


def test_an_ambiguous_flange_needs_a_choice(workspace, store, folders):
    forked = ARM.replace("</robot>", '<link name="camera"/><joint name="camera_joint" '
                         'type="fixed"><parent link="my_link_1"/><child link="camera"/></joint>'
                         "</robot>")
    write(folders[0] / "my_arm" / "urdf" / "my_arm.urdf", forked)
    asked = import_part(workspace, Input(path="my_arm", kind="arm"), store)
    assert asked.status == "needs_input" and asked.needs[0] == "flange"
    assert asked.needs[2] == ["camera", "my_tool0"]
    part = ok(workspace, store, path="my_arm", kind="arm", flange="my_tool0")
    assert part.flange == "my_tool0" and part.frame_sources["flange"] == "the user"
    refused = import_part(workspace, Input(path="my_arm", kind="arm", id="other",
                                           flange="no_link"), store)
    assert refused.diagnostics[0].code == "LOCAL_PART_FRAME_UNKNOWN"


def test_a_missing_collision_mesh_is_never_the_visual_one_158(workspace, store, folders):
    # Only the visual tip.dae is there: a file of the same name in another folder is no answer.
    os.remove(folders[0] / "my_arm" / "meshes" / "collision" / "link_1.stl")
    write(folders[0] / "my_arm" / "meshes" / "visual" / "link_1.stl", stl(0.1, 0.1, 0.4))
    refused = import_part(workspace, Input(path="my_arm", kind="arm"), store)
    assert refused.status == "refused"
    missing = [d for d in refused.diagnostics if d.code == "MESH_MISSING"]
    assert [d.observed for d in missing] == ["package://my_arm/meshes/collision/link_1.stl"]
    assert not list(store.root.rglob("*.stl"))  # nothing was kept


@pytest.mark.parametrize("broken, code", [
    (ARM.replace('<child link="my_link_2"/>', '<child link="my_link_1"/>'),
     "LINK_MULTIPLE_PARENTS"),
    (ARM.replace('<parent link="my_link_1"/><child link="my_link_2"/>',
                 '<parent link="nowhere"/><child link="my_link_2"/>'), "JOINT_LINK_MISSING"),
    (ARM.replace('<mass value="2.5"/>', '<mass value="-1"/>'), "MASS_NOT_POSITIVE"),
    (ARM.replace("<robot", "<!DOCTYPE r [<!ENTITY a 'b'>]><robot"), "XML_DOCTYPE_FORBIDDEN"),
])
def test_an_invalid_tree_never_becomes_a_part_160(workspace, store, folders, broken, code):
    write(folders[0] / "my_arm" / "urdf" / "my_arm.urdf", broken)
    refused = import_part(workspace, Input(path="my_arm", kind="arm", flange="my_tool0"), store)
    assert refused.status == "refused"
    assert code in {d.code for d in refused.diagnostics}, refused.diagnostics
    assert store.items() == []


def test_xacro_and_meshes_outside_the_input_are_refused(workspace, store, folders):
    write(folders[0] / "x" / "robot.urdf.xacro", '<robot xmlns:xacro="http://www.ros.org/wiki/'
          'xacro" name="r"><xacro:include filename="a.xacro"/><link name="a"/></robot>')
    refused = import_part(workspace, Input(path="x/robot.urdf.xacro", kind="arm"), store)
    assert [d.code for d in refused.diagnostics] == ["LOCAL_PART_XACRO"]
    write(folders[0] / "elsewhere.urdf", ARM.replace("package://my_arm", "package://ur_x"))
    refused = import_part(workspace, Input(path="elsewhere.urdf", kind="arm"), store)
    assert {d.code for d in refused.diagnostics} == {"LOCAL_PART_MESH_OUTSIDE"}
    with pytest.raises(DiagnosticError) as error:
        import_part(workspace, Input(path="../out", kind="arm"), store)
    assert error.value.diagnostics[0].code == "WORKSPACE_OUTSIDE_ROOT"


def test_imports_a_zip_and_an_exported_bundle(workspace, store, folders, tmp_path):
    archive = folders[0] / "arm.zip"
    with zipfile.ZipFile(archive, "w") as out:
        for file in sorted((folders[0] / "my_arm").rglob("*")):
            if file.is_file():
                out.write(file, file.relative_to(folders[0]).as_posix())
    part = ok(workspace, store, path="arm.zip", kind="arm", id="zipped")
    assert part.input == "arm.zip" and part.files[0].role == "zip"
    assert part.entry == "arm.zip!/my_arm/urdf/my_arm.urdf"
    assert part.flange == "my_tool0"


def test_ids_are_never_reused(workspace, store):
    first = ok(workspace, store, path="my_arm", kind="arm")
    store.add("local_a", first)
    second = ok(workspace, store, path="my_arm", kind="arm")
    assert second.id == "custom_my_arm_2"
    taken = import_part(workspace, Input(path="my_arm", kind="arm", id="ur10e"), store,
                        taken={"ur10e"})
    assert taken.diagnostics[0].code == "LOCAL_PART_NAME_CONFLICT"


# Mixed assemblies ---------------------------------------------------------------------------

@pytest.fixture
def context(parts_catalog, folders) -> Context:
    found = Context(load_catalog=lambda: parts_catalog, registry=default_registry(),
                    inputs=folders[0], outputs=folders[1])
    service = Service(parts_catalog, expand=single_expand, expand_fresh=single_expand,
                      targets=default_registry(), installed=lambda _p: None)
    found._service = service
    service.local, service.local_file = found.local_part, found.local.by_address
    yield found
    found.local.close()


def call(context, name, **arguments):
    return server.call(context, TOOLS[name], arguments)


def cell(arm: str, tool_handle: str, arm_transform=TURN) -> dict:
    return {"schema": "rdsa.assembly-spec", "version": "1.0", "id": "my_cell", "instances": [
        {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
         "transform": ZERO},
        {"id": "arm", "source": {"kind": "local", "handle": arm},
         "parent": {"instance": "pedestal", "frame": "flange"}, "transform": arm_transform},
        {"id": "tool", "source": {"kind": "local", "handle": tool_handle},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": ZERO}]}


def imported(context) -> tuple[str, str]:
    arm = call(context, "import_part", path="my_arm", kind="arm")
    assert arm.status == "ok", arm.diagnostics
    tool_answer = call(context, "import_part", path="tools/suction.stl", kind="end_effector",
                       unit="mm", frame_xyz_m=[0.03, 0.02, 0.12], mass_kg=0.4)
    assert tool_answer.status == "ok", tool_answer.diagnostics
    return arm.result.part.handle, tool_answer.result.part.handle


def test_a_mixed_assembly_resolves_exports_and_opens_after_relocation(context, tmp_path):
    arm, tool_handle = imported(context)
    answer = call(context, "resolve_assembly", spec=cell(arm, tool_handle))
    assert answer.status == "ok", answer.diagnostics
    frames = {f.name: f for f in answer.result.frames}
    assert frames["pedestal.flange"].xyz_m == pytest.approx((0, 0, 0.6))
    assert frames["arm.mount"].xyz_m == pytest.approx((0.1, 0, 0.6))
    assert frames["arm.flange"].xyz_m == pytest.approx((0.1, 0, 1.5))
    # The tool point turns with the arm's yaw of pi/2, at full precision.
    assert frames["tool.tcp"].xyz_m == pytest.approx((0.08, 0.03, 1.62), abs=1e-12)
    assert [p.part for p in answer.result.parts] == ["pedestal_large", "custom_my_arm",
                                                      "custom_suction"]
    codes = {d.code for d in answer.result.unknowns}
    assert "LOCAL_PART_EXPANDED_ONLY" in codes
    resolution = context.resolution(answer.result.handle)
    instances = {link.name: link.instance for link in resolution.model.links}
    assert instances["my_link_1"] == "arm" and instances["pedestal_large"] == "pedestal"
    assert instances["custom_suction_link"] == "tool"
    trace = resolution.model.link("custom_suction_link").inertial.trace
    assert trace.provenance == "estimated"
    # A URDF or ROS package would point at files of this session only.
    refused = call(context, "export_model", model=answer.result.handle,
                   target="ros2_description")
    assert refused.status == "blocked"
    assert refused.diagnostics[0].code == "TARGET_LOCAL_PARTS"
    exported = call(context, "export_model", model=answer.result.handle, target="urdf_bundle")
    assert exported.status == "ok", exported.diagnostics
    written = context.outputs / exported.result.path
    moved = tmp_path / "elsewhere" / "cell"
    shutil.copytree(written, moved)
    shutil.rmtree(context.local.root)  # the session's copies are gone; the bundle has its own
    assert check_bundle(moved / "my_cell").status == "pass"
    urdf = (moved / "my_cell" / "my_cell.urdf").read_text()
    assert "package://" not in urdf and "meshes/rdsa_custom/custom_my_arm/my_arm/" in urdf
    verified = call(context, "verify_artifact", artifact=exported.result.artifact,
                    level="static")
    assert verified.result.status == "pass"


def test_two_parts_with_one_link_name_are_refused(context):
    arm, tool_handle = imported(context)
    again = call(context, "import_part", path="my_arm", kind="arm", id="second_arm")
    spec = cell(arm, tool_handle)
    spec["instances"][2] = {"id": "arm2", "source": {"kind": "local",
                                                     "handle": again.result.part.handle},
                            "parent": {"instance": "arm", "frame": "flange"},
                            "transform": ZERO}
    answer = call(context, "resolve_assembly", spec=spec)
    assert answer.status == "blocked"
    conflicts = {d.entity for d in answer.diagnostics if d.code == "PART_NAME_CONFLICT"}
    assert {"my_base", "my_joint_1", "my_tool0"} <= conflicts


def test_a_frame_the_part_does_not_have_is_refused(context):
    arm, tool_handle = imported(context)
    spec = cell(arm, tool_handle)
    spec["instances"][2]["parent"]["frame"] = "tcp"  # the arm has no tool point
    answer = call(context, "resolve_assembly", spec=spec)
    assert answer.status == "blocked"
    assert answer.diagnostics[0].code == "SPEC_MISSING_FRAME"
    assert answer.diagnostics[0].expected == ["flange", "mount"]


def test_disposal_removes_the_files_and_makes_models_stale(context):
    arm, tool_handle = imported(context)
    answer = call(context, "resolve_assembly", spec=cell(arm, tool_handle))
    held = context.local.get(tool_handle)
    listed = call(context, "list_local_parts")
    assert [p.id for p in listed.result.parts] == ["custom_my_arm", "custom_suction"]
    gone = call(context, "dispose_local_part", handle=tool_handle)
    assert gone.status == "ok" and gone.result.removed_files == 1
    assert not held.folder.exists()
    stale = call(context, "export_model", model=answer.result.handle, target="urdf_bundle")
    assert stale.status == "blocked"
    assert {d.code for d in stale.diagnostics} == {"HANDLE_STALE"}
    again = call(context, "resolve_assembly", spec=cell(arm, tool_handle))
    assert again.diagnostics[0].code == "HANDLE_UNKNOWN"
    assert again.diagnostics[0].path == "instances[2].source.handle"
    assert call(context, "dispose_local_part", handle=tool_handle).status == "blocked"


def test_a_changed_copy_makes_the_model_stale(context):
    arm, tool_handle = imported(context)
    answer = call(context, "resolve_assembly", spec=cell(arm, tool_handle))
    part = context.local.get(arm)
    file = part.folder / part.copied[0][0]
    file.write_bytes(file.read_bytes() + b"\0")
    stale = call(context, "export_model", model=answer.result.handle, target="urdf_bundle")
    assert {d.code for d in stale.diagnostics} == {"HANDLE_STALE"}


def test_a_handle_of_another_session_is_refused(context, parts_catalog):
    arm, tool_handle = imported(context)
    other = Context(load_catalog=lambda: parts_catalog, handles=context.handles,
                    local=context.local, inputs=context.inputs, outputs=context.outputs)
    with pytest.raises(DiagnosticError) as error:
        other.local_part(arm)
    assert error.value.diagnostics[0].code == "HANDLE_FOREIGN"


def test_payload_of_a_local_arm_is_unknown_not_assumed(context):
    arm, tool_handle = imported(context)
    spec = cell(arm, tool_handle)
    spec["task"] = {"workpiece_mass_kg": 1.0}
    answer = call(context, "resolve_assembly", spec=spec)
    checks = {c.id: c.status for c in answer.result.checks}
    assert checks["arm_payload"] == "unknown"
    terms = context.service().payload_terms(context.service().spec(spec))
    assert terms.arm == "custom_my_arm" and terms.arm_rated_payload_kg is None
    assert terms.tool_mass_kg == pytest.approx(0.4)


# The same robot in the browser ----------------------------------------------------------------

def test_writes_the_cases_the_browser_joins_alike(context, workspace):
    """frontend/src/__tests__/local.test.ts joins the same parts with readArm, meshPartUrdf and
    joinWithFrames and must find the same robot."""
    from rdsa.assembly.semantics import differences, semantics

    arm, tool_handle = imported(context)
    resolution = context.service().resolution(cell(arm, tool_handle))
    arm_part, tool_part = context.local.get(arm), context.local.get(tool_handle)
    paths = sorted(f.path for f in arm_part.files if f.role == "mesh")
    case = {
        "arm": {"id": arm_part.id, "urdf": ARM, "paths": paths, "flange": arm_part.flange,
                "semantics": semantics(arm_part.urdf)},
        "tool": {"id": tool_part.id, "mesh": "suction.stl", "scale": 0.001,
                 "meshXyz": [0, 0, 0], "meshRpy": [0, 0, 0], "mountXyz": [0.03, 0.02, 0.12],
                 "mountRpy": [0, 0, 0], "mass": 0.4, "size": [0.06, 0.04, 0.12],
                 "center": [0.03, 0.02, 0.06], "semantics": semantics(tool_part.urdf)},
        "base": {"id": "pedestal_large", "urdf": PEDESTAL_LARGE, "flange": "mount_point"},
        "placement": {"arm": {"yaw": math.pi / 2, "offset": [100, 0, 0, 0, 0]}},
        "name": "my_cell",
        "semantics": semantics(resolution.urdf),
    }
    # What is compared is what the service resolved: its model and the URDF agree.
    from rdsa.resolve import to_semantics

    assert differences(to_semantics(resolution.model), semantics(resolution.urdf)) == []
    path = FRONTEND / "localCases.json"
    text = json.dumps(case, indent=1, sort_keys=True) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == json.loads(text), \
        "run RDSA_WRITE_CASES=1 pytest test_local.py to write localCases.json"


def test_imports_and_exports_over_a_real_stdio_client(folders, tmp_path):
    """The tools of #249 as an agent calls them: import, ask, resolve, export, dispose."""
    pytest.importorskip("mcp")
    import sys

    import anyio
    from conftest import with_path
    from mcp import Client
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    catalog = root.parent / "rdsa_parts" / "catalog.yaml"
    inputs, outputs = folders

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(catalog),
                                          "--input", str(inputs), "--output", str(outputs)],
            cwd=str(root), env=with_path(root))
        async with Client(params) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            arm = await client.call_tool("import_part", {"path": "my_arm", "kind": "arm"})
            asked = await client.call_tool("import_part", {"path": "tools/suction.stl",
                                                           "kind": "end_effector"})
            tool_answer = await client.call_tool("import_part", {
                "path": "tools/suction.stl", "kind": "end_effector", "unit": "mm",
                "frame_xyz_m": [0.03, 0.02, 0.12]})
            arm_handle = arm.structured_content["result"]["part"]["handle"]
            tool_handle = tool_answer.structured_content["result"]["part"]["handle"]
            spec = {"id": "own_cell", "instances": [
                {"id": "arm", "source": {"kind": "local", "handle": arm_handle},
                 "transform": ZERO},
                {"id": "tool", "source": {"kind": "local", "handle": tool_handle},
                 "parent": {"instance": "arm", "frame": "flange"}, "transform": ZERO}]}
            resolved = await client.call_tool("resolve_assembly", {"spec": spec})
            handle = resolved.structured_content["result"]["handle"]
            exported = await client.call_tool("export_model", {"model": handle,
                                                               "target": "urdf_bundle"})
            gone = await client.call_tool("dispose_local_part", {"handle": tool_handle})
            return names, arm, asked, resolved, exported, gone

    names, arm, asked, resolved, exported, gone = anyio.run(main)
    assert {"import_part", "list_local_parts", "dispose_local_part"} <= names
    assert arm.structured_content["status"] == "ok"
    assert asked.structured_content["status"] == "needs_input"
    assert asked.structured_content["needs"]["field"] == "unit"
    assert resolved.structured_content["status"] == "ok", resolved.structured_content
    tcp = next(f for f in resolved.structured_content["result"]["frames"]
               if f["name"] == "tool.tcp")
    assert tcp["xyz_m"] == pytest.approx([0.03, 0.02, 0.9 + 0.12])
    assert exported.structured_content["status"] == "ok", exported.structured_content
    path = outputs / exported.structured_content["result"]["path"]
    moved = tmp_path / "moved"
    shutil.copytree(path, moved)
    assert check_bundle(moved / "own_cell").status == "pass"
    assert gone.structured_content["status"] == "ok"


def test_an_obj_tool_and_declared_frames_and_two_colours(context, folders):
    write(folders[0] / "tools" / "hook.obj", "v 0 0 0\nv 0.05 0 0\nv 0 0.02 0.1\nf 1 2 3\n")
    hook = call(context, "import_part", path="tools/hook.obj", kind="end_effector", unit="m",
                frame_xyz_m=[0, 0, 0.1], mass_kg=0.2)
    assert hook.status == "ok", hook.diagnostics
    plate = call(context, "import_part", path="tools/suction.stl", kind="base", unit="mm",
                 frame_xyz_m=[0.03, 0.02, 0.12], id="plate")
    spec = {"id": "rig", "instances": [
        {"id": "plate", "source": {"kind": "local", "handle": plate.result.part.handle},
         "transform": ZERO, "frames": {"side": {"transform": {
             "translation_m": [0.06, 0, 0.06], "rpy_rad": [0, math.pi / 2, 0]}}}},
        {"id": "hook", "source": {"kind": "local", "handle": hook.result.part.handle},
         "parent": {"instance": "plate", "frame": "side"}, "transform": ZERO}]}
    answer = call(context, "resolve_assembly", spec=spec)
    assert answer.status == "ok", answer.diagnostics
    frames = {f.name: f.xyz_m for f in answer.result.frames}
    assert frames["plate.side"] == pytest.approx((0.06, 0, 0.06))
    # The hook's tool point, 0.1 m along its z, which the side frame turns onto world x.
    assert frames["hook.tcp"] == pytest.approx((0.16, 0, 0.06), abs=1e-12)
    urdf = context.resolution(answer.result.handle).urdf
    # Both parts call their colour "<id>_grey": each keeps its own name.
    assert urdf.count('<material name="plate_grey">') == 1
    assert urdf.count('<material name="custom_hook_grey">') == 1
