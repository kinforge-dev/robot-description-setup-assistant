# ruff: noqa: F811  (the fixture setup comes from test_authored)
"""A ROS 2 package of xacro source from authored components (#299). xacro from PyPI or ROS;
the colcon build and TF check in Jazzy are described in docs/authoring.md."""
from __future__ import annotations

import sys
import types
import xml.etree.ElementTree as ET

import pytest
from rdsa.authoring import emit
from rdsa.authoring import package as P
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.resolve import link_poses
from test_authored import ROOT, add, added, arm_definition, jaws, local, setup, spec  # noqa: F401

NAME = "authored_cell_description"
TURNED = {"translation_m": [0.5, -0.25, 0.0], "rpy_rad": [0.0, 0.0, 0.75]}


def parts_of(setup, data):
    _workspace, context, service, _inputs = setup
    from rdsa.service.mixed import authored_parts
    return authored_parts(service, service.spec(data))


def write(tmp_path, files) -> types.SimpleNamespace:
    share = tmp_path / "share"
    for path, content in files.items():
        file = share / NAME / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content if isinstance(content, bytes) else content.encode())
    return types.SimpleNamespace(share=share, folder=share / NAME)


@pytest.fixture
def find(monkeypatch, tmp_path):
    """$(find <package>) as ament_index finds it in an install space: here, tmp/share."""
    module = types.ModuleType("ament_index_python.packages")
    module.get_package_share_directory = lambda name: str(tmp_path / "share" / name)
    monkeypatch.setitem(sys.modules, "ament_index_python", types.ModuleType("ament_index_python"))
    monkeypatch.setitem(sys.modules, "ament_index_python.packages", module)
    return pytest.importorskip("xacro")


def cell(setup):
    arm, tool = added(setup)
    return spec(local("arm", arm, transform=TURNED), local("tool", tool, "arm"))


def test_writes_one_macro_per_component_and_its_meshes(setup):
    data = cell(setup)
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME)
    assert {"urdf/two_link_arm.xacro", "urdf/jaws.xacro", "urdf/authored_cell.urdf.xacro",
            "urdf/authored_cell.urdf", "meshes/two_link_arm/meshes/base.stl",
            "meshes/two_link_arm/meshes/link1.stl", "package.xml", "CMakeLists.txt",
            "launch/view.launch.py", "rviz/view.rviz", "config/pose.yaml", "README.md",
            "provenance.json"} <= set(files)
    assert "package://authored_cell_description/meshes/two_link_arm/meshes/link1.stl" in \
        files["urdf/two_link_arm.xacro"]
    assert "meshes" in files["CMakeLists.txt"]


@pytest.mark.parametrize("prefix", ["", "left_"])
def test_xacro_expands_to_the_approved_graph(setup, tmp_path, find, prefix):
    data = cell(setup)
    parts = parts_of(setup, data)
    resolved = setup[2].spec(data)
    package = write(tmp_path, P.files(resolved, parts, name=NAME))
    expanded = find.process_file(str(package.folder / "urdf/authored_cell.urdf.xacro"),
                                 mappings={"prefix": prefix}).toxml()
    reference = P.expanded(resolved, parts, emit.default_mesh_uri(NAME), prefix=prefix)
    assert P.check_expansion(reference, expanded) == []
    names = {j.get("name") for j in ET.fromstring(expanded).iter("joint")}
    assert {f"{prefix}two_link_arm_j1", f"{prefix}jaws_finger_left_joint"} <= names
    assert "world" in {link.get("name") for link in ET.fromstring(expanded).iter("link")}
    # The numbers are those of the resolved model, at full precision.
    model, _ = setup[2].resolve(data)
    want, got = link_poses(model), P.poses(expanded)
    for link in ("two_link_arm_flange", "jaws_tcp", "jaws_finger_left", "two_link_arm_link1"):
        position = [got[prefix + link][i][3] for i in range(3)]
        assert position == pytest.approx(want[link][:3], abs=1e-12)


def test_the_reference_is_the_package_expanded(setup):
    data = cell(setup)
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME)
    assert P.check_expansion(files["urdf/authored_cell.urdf"], files["urdf/authored_cell.urdf"]) \
        == []


def test_two_uses_of_one_macro_do_not_collide_and_one_origin_moves_one(setup, tmp_path, find):
    data = cell(setup)
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME)

    def entry(right_x: float) -> str:
        return (f'<robot name="two" xmlns:xacro="{emit.XACRO_NS}">'
                f'<xacro:include filename="$(find {NAME})/urdf/jaws.xacro"/>'
                '<link name="world"/>'
                '<xacro:jaws parent="world" prefix="left_"><origin xyz="0 0.5 0" rpy="0 0 0"/>'
                '</xacro:jaws>'
                f'<xacro:jaws parent="world" prefix="right_"><origin xyz="{right_x} -0.5 0" '
                'rpy="0 0 0"/></xacro:jaws></robot>')

    package = write(tmp_path, files)
    poses = []
    for x in (0.0, 0.25):
        (package.folder / "urdf/two.urdf.xacro").write_text(entry(x))
        urdf = find.process_file(str(package.folder / "urdf/two.urdf.xacro")).toxml()
        robot = ET.fromstring(urdf)
        for kind in ("link", "joint"):
            every = [e.get("name") for e in robot.iter(kind)]
            assert len(every) == len(set(every))
        mimic = {m.get("joint") for m in robot.iter("mimic")}
        assert mimic == {"left_finger_left_joint", "right_finger_left_joint"}
        poses.append(P.poses(urdf))
    moved = [link for link in poses[0] if poses[0][link] != poses[1][link]]
    assert moved and all(link.startswith("right_") for link in moved)


def test_labels_cannot_become_xacro_expressions(setup, tmp_path, find):
    evil = '${__import__("os").system("touch /tmp/rdsa_pwned")} "quoted" \'single\''
    document = arm_definition(name=evil)
    arm = add(setup, document, "arm")
    data = spec(local("arm", arm))
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME, title=evil)
    package = write(tmp_path, files)
    expanded = find.process_file(str(package.folder / "urdf/authored_cell.urdf.xacro")).toxml()
    assert "${" not in expanded and "__import__" not in files["urdf/two_link_arm.xacro"]
    assert "&quot;quoted&quot;" in files["package.xml"] or '"quoted"' in files["package.xml"]
    ET.fromstring(files["package.xml"])  # still XML
    from pathlib import Path
    assert not Path("/tmp/rdsa_pwned").exists()


def test_a_missing_geometry_blocks_the_package(setup):
    data = cell(setup)
    parts = parts_of(setup, data)
    (parts["arm"].folder / "meshes" / "link1.stl").unlink()
    with pytest.raises(DiagnosticError) as raised:
        P.files(setup[2].spec(data), parts, name=NAME)
    found = raised.value.diagnostics
    assert {d.code for d in found} == {"MESH_MISSING"}
    assert all(d.entity.startswith("link1.") for d in found)


def test_a_catalog_part_is_refused_before_anything_is_written(setup):
    arm, _tool = added(setup)
    data = spec({"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
                 "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}},
                local("arm", arm, "pedestal"))
    _w, _c, service, _i = setup
    from rdsa.service.mixed import authored_parts, local_parts
    resolved = service.spec(data)
    assert authored_parts(service, resolved) is None
    with pytest.raises(DiagnosticError) as raised:
        P.files(resolved, local_parts(service, resolved), name=NAME)
    assert raised.value.diagnostics[0].code == "TARGET_SOURCE_UNSUPPORTED"
    assert raised.value.diagnostics[0].entity == "pedestal"


def test_a_package_name_must_be_safe(setup):
    data = cell(setup)
    with pytest.raises(DiagnosticError) as raised:
        P.files(setup[2].spec(data), parts_of(setup, data), name="Bad-Name")
    assert raised.value.diagnostics[0].code == "ARGUMENT_INVALID_PACKAGE"


def test_a_reversed_joint_is_seen(setup):
    data = cell(setup)
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME)
    reference = files["urdf/authored_cell.urdf"]
    assert isinstance(reference, str)
    broken = reference.replace('xyz="0.2 0.0 0.0" rpy="0.0 1.5707963267948966 0.0"',
                               'xyz="-0.2 0.0 0.0" rpy="0.0 -1.5707963267948966 0.0"', 1)
    assert broken != reference
    found = P.check_expansion(reference, broken)
    assert "KINEMATIC_POSE_MISMATCH" in {d.code for d in found}


def test_export_model_writes_the_source_package_for_authored_parts_only(setup):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    _workspace, context, _service, _inputs = setup
    data = cell(setup)
    answer = server.call(context, TOOLS["resolve_assembly"], {"spec": data})
    assert answer.status == "ok", answer.diagnostics
    exported = server.call(context, TOOLS["export_model"], {
        "model": answer.result.handle, "target": "ros2_description"})
    assert exported.status == "ok", exported.diagnostics
    folder = context.outputs / exported.result.path / "authored_cell_description"
    assert (folder / "urdf/jaws.xacro").is_file()
    assert (folder / "meshes/two_link_arm/meshes/link1.stl").is_file()
    assert P.check_expansion((folder / "urdf/authored_cell.urdf").read_text(),
                             P.expanded(context.service().spec(data), parts_of(setup, data),
                                        emit.default_mesh_uri(NAME))) == []
    # A catalog part in the assembly still gets urdf_bundle only.
    arm = data["instances"][0]["source"]["handle"]
    mixed = spec({"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
                  "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}},
                 local("arm", arm, "pedestal"))
    answer = server.call(context, TOOLS["resolve_assembly"], {"spec": mixed})
    refused = server.call(context, TOOLS["export_model"], {
        "model": answer.result.handle, "target": "ros2_description"})
    assert refused.status == "blocked"
    assert refused.diagnostics[0].code == "TARGET_LOCAL_PARTS"


def _dae(unit_m: float | None) -> bytes:
    """A one-triangle COLLADA file, with or without its own <unit>."""
    unit = f'<unit meter="{unit_m}" name="u"/>' if unit_m is not None else ""
    return f"""<?xml version="1.0"?>
<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
 <asset>{unit}<up_axis>Z_UP</up_axis></asset>
 <library_geometries><geometry id="g"><mesh>
  <source id="p"><float_array id="pa" count="9">0 0 0 200 0 0 0 40 0</float_array>
   <technique_common><accessor source="#pa" count="3" stride="3">
    <param name="X" type="float"/><param name="Y" type="float"/><param name="Z" type="float"/>
   </accessor></technique_common></source>
  <vertices id="v"><input semantic="POSITION" source="#p"/></vertices>
  <triangles count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></triangles>
 </mesh></geometry></library_geometries>
 <library_visual_scenes><visual_scene id="s"><node id="n">
  <instance_geometry url="#g"/></node></visual_scene></library_visual_scenes>
 <scene><instance_visual_scene url="#s"/></scene>
</COLLADA>""".encode()


def _dae_arm(setup, unit_m: float | None, unit: str):
    document = arm_definition()
    document["links"][1]["geometry"][0]["mesh"].update(path="meshes/link1.dae", unit=unit)
    (setup[3] / "arm" / "meshes" / "link1.dae").write_bytes(_dae(unit_m))
    return add(setup, document, "arm")


def _scale_of(urdf: str, mesh: str) -> str | None:
    [found] = {m.get("scale") for m in ET.fromstring(urdf).iter("mesh")
               if m.get("filename").endswith(mesh)}  # visual and collision agree
    return found


@pytest.mark.parametrize(("unit_m", "unit", "scale"), [
    (0.001, "mm", None),  # the file says mm: RViz and the browser apply it, so no URDF scale
    (None, "mm", "0.001 0.001 0.001"),  # the file says nothing: the definition's unit is the scale
    (1.0, "m", None),
])
def test_a_dae_that_states_its_unit_is_scaled_once(setup, unit_m, unit, scale):
    """#422: a COLLADA <unit> is applied by the viewer, so <mesh scale> must not repeat it."""
    arm = _dae_arm(setup, unit_m, unit)
    data = spec(local("arm", arm))
    files = P.files(setup[2].spec(data), parts_of(setup, data), name=NAME)
    for urdf in (files["urdf/two_link_arm.xacro"], files["urdf/authored_cell.urdf"]):
        assert _scale_of(urdf, "link1.dae") == scale
    # The decoded file at the written scale is 200 mm long, whichever way the unit was given.
    from rdsa.geometry.decode import decode
    folder = parts_of(setup, data)["arm"].folder
    shape = decode(folder / "meshes/link1.dae", "link1")
    length = max(p[0] for p in shape.points) * (shape.metres_per_unit or 1.0) \
        * float((scale or "1").split()[0])
    assert length == pytest.approx(200 * (unit_m or 0.001))


def test_a_dae_unit_that_disagrees_with_the_definition_is_refused(setup):
    with pytest.raises(DiagnosticError) as error:
        _dae_arm(setup, 0.001, "m")
    assert error.value.diagnostics[0].code == "MESH_UNIT_CONFLICT"
