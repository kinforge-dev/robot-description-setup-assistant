"""Geometry ingestion (#293): units once, exact paths, link frames, and nothing written.

The fixtures in fixtures/geometry are hand-made cubes with known corners: a 100 mm STL, a 0.1 m
OBJ with its material library and texture, and a COLLADA file with meter=0.001 whose points run
from -50 to 50 and whose node moves them by 50. Each must measure 0 to 0.1 m.

The cases are also written to frontend/src/__tests__/geometryCases.json (RDSA_WRITE_CASES=1),
which frontend/src/__tests__/geometryIngest.test.ts reads, so the browser applies the same units.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import struct
import threading
from pathlib import Path

import pytest
from rdsa.cancel import run_with_stop
from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.spec import Transform
from rdsa.geometry import decode, inventory, link_points, measure, normalize, world_origin
from rdsa.geometry.transform import apply, from_transform
from rdsa.workspace import Limits, Workspace, WorkspaceError

FIXTURES = Path(__file__).parent / "fixtures" / "geometry"
CASES = Path(__file__).parents[2] / "frontend" / "src" / "__tests__" / "geometryCases.json"
CORNERS = sorted((x, y, z) for x in (0.0, 0.1) for y in (0.0, 0.1) for z in (0.0, 0.1))
EQUIVALENT = [("cube_100mm.stl", "mm"), ("cube_0.1m.obj", "m"), ("cube_meter_0.001.dae", None)]


def digests(*roots: Path) -> dict[str, str]:
    """Every file and link under the roots, by content: proof that nothing was written."""
    found = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            key = f"{root.name}/{path.relative_to(root).as_posix()}"
            if path.is_symlink():
                found[key] = "link:" + os.readlink(path)
            elif path.is_file():
                found[key] = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                found[key] = "dir"
    return found


@pytest.fixture
def roots(tmp_path):
    source, output = tmp_path / "in", tmp_path / "out"
    shutil.copytree(FIXTURES, source)
    output.mkdir()
    return source, output


def cube(size: float, offset=(0.0, 0.0, 0.0)) -> list[tuple[tuple[float, ...], ...]]:
    """Twelve outward triangles of a cube from offset to offset + size."""
    v = [tuple(offset[i] + size * c for i, c in enumerate((x, y, z)))
         for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    quads = [(0, 2, 6, 4), (1, 5, 7, 3), (0, 4, 5, 1), (2, 3, 7, 6), (0, 1, 3, 2), (4, 6, 7, 5)]
    return [(v[a], v[b], v[c]) for a, b, c, d in quads for a, b, c in ((a, b, c), (a, c, d))]


def stl(triangles, name="t") -> str:
    lines = [f"solid {name}"]
    for t in triangles:
        lines += ["facet normal 0 0 0", "outer loop",
                  *(f"vertex {p[0]!r} {p[1]!r} {p[2]!r}" for p in t), "endloop", "endfacet"]
    return "\n".join([*lines, f"endsolid {name}", ""])


def definition(links: dict[str, list[dict]], joints=()) -> D.RobotDefinition:
    data = {"schema": "rdsa.robot-definition", "version": "1.0", "id": "test_arm", "kind": "arm",
            "root": next(iter(links)),
            "links": [{"id": k, "geometry": v} for k, v in links.items()],
            "joints": list(joints)}
    made, problems = D.validate(data)
    assert made is not None, problems
    return made


def mesh_geometry(id_, role, path, unit="m", origin=None):
    mesh = {"path": path} | ({"unit": unit} if unit else {})
    return {"id": id_, "role": role, "shape": "mesh", "mesh": mesh,
            "origin": origin or {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}


def codes(found) -> list[str]:
    return sorted(d.code for d in found)


# 1. Equivalent files give the same metres, after one conversion ----------------------------


@pytest.mark.parametrize("name, unit", EQUIVALENT)
def test_equivalent_files_measure_one_tenth_of_a_metre(name, unit):
    mesh = decode(FIXTURES / name, name)
    norm, questions, points = normalize(mesh, name, unit)
    assert questions == []
    assert norm.bounds_m.min == pytest.approx((0, 0, 0), abs=1e-12)
    assert norm.bounds_m.max == pytest.approx((0.1, 0.1, 0.1), abs=1e-12)
    distinct = sorted({tuple(round(v, 12) for v in p) for p in points})
    assert distinct == CORNERS  # the vertices, not only the box
    m = measure(mesh)
    assert (m.triangles, m.points, m.bodies, m.watertight, m.degenerate) == (12, 8, 1, "pass", 0)


def test_a_collada_unit_is_applied_once():
    mesh = decode(FIXTURES / "cube_meter_0.001.dae", "cube.dae")
    assert mesh.metres_per_unit == 0.001 and mesh.up_axis == "Z_UP" and mesh.authored
    alone, _, _ = normalize(mesh, "cube.dae", None)
    agreed, _, _ = normalize(mesh, "cube.dae", "mm")
    assert alone.unit_source == "file" and agreed.unit_source == "caller_and_file"
    # Viewers apply <unit> themselves, so the URDF scale stays 1: never 0.001 x 0.001.
    assert alone.export_scale == agreed.export_scale == 1.0
    assert alone.bounds_m == agreed.bounds_m
    _, questions, points = normalize(mesh, "cube.dae", "m")
    assert codes(questions) == ["MESH_UNIT_CONFLICT"] and points == []
    assert questions[0].expected == 0.001 and questions[0].observed == 1.0


def test_stl_and_obj_units_are_asked_never_assumed():
    for name in ("cube_100mm.stl", "cube_0.1m.obj"):
        norm, questions, points = normalize(decode(FIXTURES / name, name), name, None)
        assert codes(questions) == ["MESH_UNIT_MISSING"] and points == []
        assert norm.metres_per_unit is None and norm.export_scale is None
        assert questions[0].category == "input" and questions[0].expected == ["cm", "in", "m", "mm"]
    stl_mesh = decode(FIXTURES / "cube_100mm.stl", "c.stl")
    assert codes(normalize(stl_mesh, "c.stl", "furlong")[1]) == ["MESH_UNIT_UNKNOWN"]
    norm, _, _ = normalize(stl_mesh, "c.stl", "mm")
    assert norm.export_scale == 0.001 and norm.unit_source == "caller"


def test_a_collada_file_without_unit_or_up_axis_asks(tmp_path):
    text = (FIXTURES / "cube_meter_0.001.dae").read_text()
    bare = text.replace('<unit name="millimeter" meter="0.001"/>', "").replace(
        "<up_axis>Z_UP</up_axis>", "")
    (tmp_path / "bare.dae").write_text(bare)
    mesh = decode(tmp_path / "bare.dae", "bare.dae")
    assert mesh.metres_per_unit is None and mesh.up_axis is None
    assert codes(normalize(mesh, "bare.dae", None)[1]) == ["MESH_UNIT_MISSING",
                                                           "MESH_UP_AXIS_UNCONFIRMED"]
    norm, questions, _ = normalize(mesh, "bare.dae", "mm", "as_authored")
    assert questions == [] and norm.export_scale == 0.001  # no <unit>: the URDF says it
    assert norm.bounds_m.max == pytest.approx((0.1, 0.1, 0.1))
    # Y_UP turned to +z: the file's y becomes z.
    (tmp_path / "y.dae").write_text(text.replace("Z_UP", "Y_UP").replace(
        "<translate>50 50 50</translate>", "<translate>50 150 50</translate>"))
    y = decode(tmp_path / "y.dae", "y.dae")
    kept, _, _ = normalize(y, "y.dae", None, "as_authored")
    turned, _, _ = normalize(y, "y.dae", None, "z_up")
    assert kept.bounds_m.max == pytest.approx((0.1, 0.2, 0.1))
    assert turned.bounds_m.min == pytest.approx((0, -0.1, 0.1), abs=1e-12)
    assert turned.bounds_m.max == pytest.approx((0.1, 0, 0.2), abs=1e-12)
    assert turned.up_axis_turn_rpy == pytest.approx((math.pi / 2, 0, 0))


def test_binary_and_ascii_stl_read_the_same(tmp_path):
    triangles = cube(100.0)
    data = bytearray(80) + struct.pack("<I", len(triangles))
    for t in triangles:
        data += struct.pack("<12fH", 0, 0, 0, *[c for p in t for c in p], 0)
    (tmp_path / "b.stl").write_bytes(bytes(data))
    binary = normalize(decode(tmp_path / "b.stl", "b.stl"), "b.stl", "mm")[0]
    ascii_ = normalize(decode(FIXTURES / "cube_100mm.stl", "a.stl"), "a.stl", "mm")[0]
    assert binary.bounds_m == ascii_.bounds_m


# 2. Exact paths: same names never substitute; sidecars are scoped ------------------------


def test_visual_and_collision_files_of_the_same_name_stay_apart(roots):
    source, output = roots
    (source / "visual").mkdir()
    (source / "collision").mkdir()
    (source / "visual" / "tip.stl").write_text(stl(cube(100.0)))
    (source / "collision" / "tip.stl").write_text(stl(cube(120.0, (-10, -10, -10))))
    defn = definition({"tip": [mesh_geometry("look", "visual", "visual/tip.stl", "mm"),
                               mesh_geometry("hit", "collision", "collision/tip.stl", "mm")]})
    found = inventory(Workspace(source, output), definition=defn)
    look, hit = found.binding("tip", "look"), found.binding("tip", "hit")
    assert (look.resolved, hit.resolved) == ("visual/tip.stl", "collision/tip.stl")
    assert look.link_bounds_m.max == pytest.approx((0.1, 0.1, 0.1))
    assert hit.link_bounds_m.min == pytest.approx((-0.01, -0.01, -0.01))
    assert found.asset("visual/tip.stl").roles == ("visual",)
    assert found.asset("collision/tip.stl").uses == ("tip.hit",)
    assert found.asset("visual/tip.stl").sha256 != found.asset("collision/tip.stl").sha256

    (source / "collision" / "tip.stl").unlink()
    again = inventory(Workspace(source, output), definition=defn)
    missing = [d for d in again.diagnostics if d.code == "MESH_FILE_MISSING"]
    assert len(missing) == 1 and missing[0].entity == "tip.hit"
    assert missing[0].path == "links[0].geometry[1].mesh.path"
    assert missing[0].expected == ["visual/tip.stl"]  # offered, never used
    assert again.binding("tip", "hit").resolved is None
    assert again.binding("tip", "look").resolved == "visual/tip.stl"

    bare = definition({"tip": [mesh_geometry("look", "visual", "tip.stl", "mm")]})
    (source / "collision" / "tip.stl").write_text(stl(cube(1.0)))
    ambiguous = inventory(Workspace(source, output), definition=bare)
    problem = next(d for d in ambiguous.diagnostics if d.code == "MESH_FILE_MISSING")
    assert problem.expected == ["collision/tip.stl", "visual/tip.stl"]
    assert ambiguous.binding("tip", "look").resolved is None


def test_a_file_in_the_wrong_role_folder_is_warned(roots):
    source, output = roots
    (source / "collision").mkdir()
    (source / "collision" / "tip.stl").write_text(stl(cube(1.0)))
    defn = definition({"tip": [mesh_geometry("look", "visual", "collision/tip.stl")]})
    found = inventory(Workspace(source, output), definition=defn)
    assert "MESH_ROLE_FOLDER_MISMATCH" in codes(found.diagnostics)


def test_material_and_texture_closure(roots):
    source, output = roots
    ws = Workspace(source, output)
    complete = inventory(ws)
    obj = complete.asset("cube_0.1m.obj")
    assert [(r.kind, r.path, r.status) for r in obj.references] == [
        ("material", "cube.mtl", "present")]
    assert [(r.kind, r.path, r.status) for r in complete.asset("cube.mtl").references] == [
        ("texture", "textures/grey.png", "present")]
    assert complete.asset("textures/grey.png").kind == "texture"
    assert not [d for d in complete.diagnostics if d.code.startswith("MESH_REFERENCE")]

    (source / "textures" / "grey.png").unlink()
    no_texture = inventory(ws)
    [problem] = [d for d in no_texture.diagnostics if d.code == "MESH_REFERENCE_MISSING"]
    assert (problem.entity, problem.path, problem.role) == ("cube.mtl", "textures/grey.png",
                                                            "texture")
    (source / "cube.mtl").unlink()
    no_material = inventory(ws)
    [problem] = [d for d in no_material.diagnostics if d.code == "MESH_REFERENCE_MISSING"]
    assert (problem.entity, problem.path, problem.role) == ("cube_0.1m.obj", "cube.mtl",
                                                            "material")
    assert problem.severity == "warning" and problem.evidence == "line 2"


def test_the_inventory_digest_follows_content(roots):
    source, output = roots
    first = inventory(Workspace(source, output)).digest
    assert inventory(Workspace(source, output)).digest == first
    (source / "cube.mtl").write_text("newmtl other\n")
    assert inventory(Workspace(source, output)).digest != first


# 3. World-space CAD and link-local meshes give the same robot --------------------------------


JOINT_ORIGIN = Transform(translation_m=(0.3, -0.1, 0.5), rpy_rad=(0.2, -0.4, 1.1))
JOINTS = [{"id": "j1", "type": "revolute", "parent": "base", "child": "arm",
           "origin": {"translation_m": [0, 0, 0.2], "rpy_rad": [0, 0, 0.5]}, "axis": [0, 0, 1]},
          {"id": "j2", "type": "fixed", "parent": "arm", "child": "tool",
           "origin": JOINT_ORIGIN.model_dump(exclude_none=True)}]


def test_world_space_and_link_local_meshes_match_at_the_reference_pose(roots):
    source, output = roots
    local = cube(0.05, (0.01, 0.02, 0.03))
    (source / "local.stl").write_text(stl(local))
    skeleton = definition({"base": [], "arm": [], "tool": []}, JOINTS)
    # The CAD export of the whole robot: the tool's mesh drawn where it is at the reference pose.
    tool_in_world = from_transform(Transform(translation_m=(0, 0, 0.2), rpy_rad=(0, 0, 0.5)))
    from rdsa.geometry.transform import multiply
    tool_in_world = multiply(tool_in_world, from_transform(JOINT_ORIGIN))
    world = [tuple(apply(tool_in_world, p) for p in t) for t in local]
    (source / "world.stl").write_text(stl(world))

    origin = world_origin(skeleton, "tool")
    a = definition({"base": [], "arm": [], "tool": [mesh_geometry("body", "visual", "local.stl")]},
                   JOINTS)
    b = definition({"base": [], "arm": [], "tool": [mesh_geometry(
        "body", "visual", "world.stl", origin=origin.model_dump(exclude_none=True))]}, JOINTS)
    ws = Workspace(source, output)
    for frame in ("root", "link"):
        pa = link_points(ws, a, "tool", "body", frame=frame)
        pb = link_points(ws, b, "tool", "body", frame=frame)
        assert len(pa) == len(pb) == 36
        assert max(abs(x - y) for p, q in zip(pa, pb, strict=True)
                   for x, y in zip(p, q, strict=True)) < 1e-12
    root = link_points(ws, b, "tool", "body", frame="root")
    expected = [p for t in world for p in t]
    assert max(abs(x - y) for p, q in zip(root, expected, strict=True)
               for x, y in zip(p, q, strict=True)) < 1e-12
    box_a = inventory(ws, definition=a).binding("tool", "body").link_bounds_m
    box_b = inventory(ws, definition=b).binding("tool", "body").link_bounds_m
    assert box_a.min == pytest.approx(box_b.min, abs=1e-12)
    assert box_a.max == pytest.approx(box_b.max, abs=1e-12)


def test_world_origin_needs_every_origin_on_the_chain():
    joints = [dict(JOINTS[0]), {k: v for k, v in JOINTS[1].items() if k != "origin"}]
    skeleton = definition({"base": [], "arm": [], "tool": []}, joints)
    with pytest.raises(DiagnosticError) as error:
        world_origin(skeleton, "tool")
    assert error.value.diagnostics[0].code == "DEFINITION_MISSING_ORIGIN"


# 4. Malformed, oversized and external inputs leave the workspace unchanged -----------------


BAD = {
    "notmesh.stl": "hello, this is no mesh",
    "half.stl": "solid x\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\n"
                "endloop\nendfacet\nendsolid x\n",
    "word.obj": "v 0 0 zero\nf 1 1 1\n",
    "face.obj": "v 0 0 0\nv 1 0 0\nf 1 2 9\n",
    "broken.dae": "<COLLADA><asset>",
    "entity.dae": '<?xml version="1.0"?><!DOCTYPE c [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                  "<COLLADA>&x;</COLLADA>",
    "notcollada.dae": "<svg/>",
}


def test_malformed_files_are_reported_and_nothing_is_written(roots):
    source, output = roots
    for name, text in BAD.items():
        (source / name).write_text(text)
    before = digests(source, output)
    found = inventory(Workspace(source, output))
    by_file = {d.entity: d.code for d in found.diagnostics if d.entity in BAD}
    assert by_file == {"notmesh.stl": "MESH_MALFORMED", "half.stl": "MESH_MALFORMED",
                       "word.obj": "MESH_MALFORMED", "face.obj": "MESH_MALFORMED",
                       "broken.dae": "XML_MALFORMED", "entity.dae": "XML_DOCTYPE_FORBIDDEN",
                       "notcollada.dae": "MESH_MALFORMED"}
    assert all(found.asset(name).measurement is None for name in BAD)
    assert found.asset("cube_100mm.stl").measurement.watertight == "pass"  # the rest is read
    assert digests(source, output) == before


def test_oversized_files_are_refused_unread(roots):
    source, output = roots
    before = digests(source, output)
    small = Workspace(source, output, Limits(max_file_bytes=1000))
    found = inventory(small)
    big = [d for d in found.diagnostics if d.code == "MESH_TOO_LARGE"]
    assert {d.entity for d in big} == {"cube_100mm.stl", "cube_meter_0.001.dae"}
    assert big[0].unit == "byte"
    few = inventory(Workspace(source, output), max_triangles=11)
    assert {d.entity for d in few.diagnostics if d.code == "MESH_TOO_LARGE"} == {
        "cube_100mm.stl", "cube_0.1m.obj", "cube_meter_0.001.dae"}
    with pytest.raises(WorkspaceError) as error:
        inventory(Workspace(source, output, Limits(max_total_bytes=2000)))
    assert error.value.code == "INPUT_TOO_LARGE"
    with pytest.raises(WorkspaceError) as error:
        inventory(Workspace(source, output, Limits(max_files=2)))
    assert error.value.code == "INPUT_TOO_LARGE"
    assert digests(source, output) == before


def test_external_references_are_never_fetched_or_followed(roots, tmp_path):
    source, output = roots
    outside = tmp_path / "secret.mtl"
    outside.write_text("newmtl s\n")
    dae = (FIXTURES / "cube_meter_0.001.dae").read_text().replace(
        "<library_geometries>",
        "<library_images><image id='a'><init_from>http://example.com/skin.png</init_from>"
        "</image><image id='b'><init_from>file:///etc/skin.png</init_from></image>"
        "<image id='c'><init_from>../../skin.png</init_from></image></library_images>"
        "<library_geometries>").replace(
        '<instance_geometry url="#cube"/>',
        '<instance_geometry url="#cube"/><instance_node url="other.dae#n"/>')
    (source / "remote.dae").write_text(dae)
    (source / "climb.obj").write_text("mtllib ../secret.mtl /etc/x.mtl\nv 0 0 0\nv 1 0 0\n"
                                      "v 0 1 0\nf 1 2 3\n")
    (source / "linked.mtl").symlink_to(outside)
    (source / "skin.mtl").write_text("newmtl s\nmap_Kd https://example.com/t.png\n")
    before = digests(source, output)
    found = inventory(Workspace(source, output))
    external = sorted((d.entity, d.path) for d in found.diagnostics
                      if d.code == "MESH_EXTERNAL_REFERENCE")
    assert external == [("climb.obj", "../secret.mtl"), ("climb.obj", "/etc/x.mtl"),
                        ("remote.dae", "../../skin.png"), ("remote.dae", "file:///etc/skin.png"),
                        ("remote.dae", "http://example.com/skin.png"),
                        ("skin.mtl", "https://example.com/t.png")]
    # Another file of the workspace: named and checked, never opened by the decoder.
    [other] = [d for d in found.diagnostics if d.code == "MESH_REFERENCE_MISSING"]
    assert (other.entity, other.path, other.role) == ("remote.dae", "other.dae#n", "geometry")
    assert all(d.category == "policy" for d in found.diagnostics
               if d.code == "MESH_EXTERNAL_REFERENCE")
    assert [d.entity for d in found.diagnostics if d.code == "WORKSPACE_LINK_ESCAPES"] == [
        "linked.mtl"]
    assert found.asset("linked.mtl") is None
    assert found.asset("remote.dae").measurement.triangles == 12  # its own geometry still counts
    assert digests(source, output) == before


def test_a_definition_path_out_of_the_workspace_is_refused(roots):
    source, output = roots
    defn = definition({"a": [mesh_geometry("g", "visual", "../../outside.stl")]})
    found = inventory(Workspace(source, output), definition=defn)
    assert "MESH_EXTERNAL_REFERENCE" in codes(found.diagnostics)
    assert found.binding("a", "g").resolved is None


def test_reading_can_be_cancelled(tmp_path):
    (tmp_path / "big.stl").write_text(stl(cube(1.0) * 800))
    stop = threading.Event()
    stop.set()
    with pytest.raises(WorkspaceError) as error:
        run_with_stop(stop, lambda: decode(tmp_path / "big.stl", "big.stl"))
    assert error.value.code == "JOB_CANCELLED"


# Observations, not repairs ---------------------------------------------------------------


def test_observations_of_open_split_and_broken_meshes(tmp_path):
    two = cube(1.0) + cube(1.0, (3, 0, 0))
    open_ = cube(1.0)[:-1]
    flat = cube(1.0) + [((0, 0, 0), (1, 1, 1), (2, 2, 2))]
    cases = {"two.stl": stl(two), "open.stl": stl(open_), "flat.stl": stl(flat),
             "nan.stl": stl(cube(1.0)).replace("vertex 0.0 0.0 0.0", "vertex nan 0.0 0.0", 1)}
    for name, text in cases.items():
        (tmp_path / name).write_text(text)
    m = {name: measure(decode(tmp_path / name, name)) for name in cases}
    assert (m["two.stl"].bodies, m["two.stl"].watertight) == (2, "pass")
    assert (m["open.stl"].watertight, m["open.stl"].open_edges) == ("fail", 3)
    assert m["flat.stl"].degenerate == 1 and m["flat.stl"].watertight == "fail"
    assert m["nan.stl"].non_finite == 1 and m["nan.stl"].bounds is None
    assert codes(normalize(decode(tmp_path / "nan.stl", "n"), "n", "m")[1]) == []
    assert normalize(decode(tmp_path / "nan.stl", "n"), "n", "m")[0].bounds_m is None


# The browser reads the same files the same way ------------------------------------------


def cases() -> dict:
    found = []
    variants = [(name, unit) for name, unit in EQUIVALENT] + [
        ("cube_100mm.stl", None), ("cube_0.1m.obj", "cm"), ("cube_meter_0.001.dae", "mm"),
        ("cube_meter_0.001.dae", "in")]
    for name, unit in variants:
        mesh = decode(FIXTURES / name, name)
        norm, questions, _ = normalize(mesh, name, unit)
        found.append({
            "file": name, "unit": unit, "codes": codes(questions),
            "metres_per_unit": norm.metres_per_unit, "export_scale": norm.export_scale,
            "bounds_m": None if norm.bounds_m is None else [list(norm.bounds_m.min),
                                                            list(norm.bounds_m.max)],
            "references": [r.target for r in mesh.references]})
    files = {p.name: p.read_text() for p in sorted(FIXTURES.iterdir()) if p.is_file()}
    return {"note": "Written by rdsa/test/test_geometry.py (RDSA_WRITE_CASES=1). Do not edit.",
            "files": files, "cases": found}


def test_the_shared_cases_are_current():
    text = json.dumps(cases(), indent=2, sort_keys=True) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        CASES.write_text(text, encoding="utf-8")
    assert CASES.read_text(encoding="utf-8") == text, \
        f"run RDSA_WRITE_CASES=1 pytest {Path(__file__).name} to write {CASES.name}"


# COLLADA node transforms and primitives ------------------------------------------------------


def test_collada_transforms_primitives_and_library_nodes(tmp_path):
    square = "0 0 0 1 0 0 1 1 0 0 1 0"
    text = f"""<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema" version="1.4.1">
<asset><unit meter="1"/><up_axis>Z_UP</up_axis></asset>
<library_geometries><geometry id="q"><mesh>
  <source id="s"><float_array id="a" count="12">{square}</float_array><technique_common>
    <accessor source="#a" count="4" stride="3"/></technique_common></source>
  <vertices id="v"><input semantic="POSITION" source="#s"/></vertices>
  <polylist count="1"><input semantic="VERTEX" source="#v" offset="0"/>
    <input semantic="NORMAL" source="#n" offset="1"/><vcount>4</vcount>
    <p>0 0 1 0 2 0 3 0</p></polylist>
  <polygons count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1 2</p></polygons>
  <lines count="1"><input semantic="VERTEX" source="#v" offset="0"/><p>0 1</p></lines>
</mesh></geometry></library_geometries>
<library_nodes><node id="lib"><scale>2 2 2</scale><instance_geometry url="#q"/></node>
</library_nodes>
<library_visual_scenes><visual_scene id="s1">
  <node><matrix>1 0 0 10 0 1 0 0 0 0 1 0 0 0 0 1</matrix><instance_node url="#lib"/></node>
  <node><rotate>0 0 1 90</rotate><instance_geometry url="#q"/></node>
</visual_scene></library_visual_scenes>
<scene><instance_visual_scene url="#s1"/></scene></COLLADA>"""
    (tmp_path / "t.dae").write_text(text)
    mesh = decode(tmp_path / "t.dae", "t.dae")
    assert len(mesh.triangles) == 6 and mesh.authored
    xs = sorted({round(p[0], 9) for p in mesh.points})
    assert xs == [-1.0, 0.0, 10.0, 12.0]  # moved by 10 and doubled; turned by 90 degrees
    # No scene: each geometry as it is.
    (tmp_path / "n.dae").write_text(text.split("<library_nodes>")[0] + "</COLLADA>")
    assert decode(tmp_path / "n.dae", "n.dae").authored is False
    bad = {"<matrix>1 0 0</matrix>": "16 numbers", "<rotate>0 0 0 9</rotate>": "length zero",
           '<instance_geometry url="#nope"/>': "does not have"}
    for snippet, words in bad.items():
        (tmp_path / "b.dae").write_text(text.replace(
            "<rotate>0 0 1 90</rotate><instance_geometry url=\"#q\"/>", snippet))
        with pytest.raises(WorkspaceError, match=words):
            decode(tmp_path / "b.dae", "b.dae")
    (tmp_path / "u.dae").write_text(text.replace('meter="1"', 'meter="-2"'))
    with pytest.raises(WorkspaceError, match="positive"):
        decode(tmp_path / "u.dae", "u.dae")
    (tmp_path / "x.3mf").write_text("ply")
    with pytest.raises(WorkspaceError) as error:
        decode(tmp_path / "x.3mf", "x.3mf")
    assert error.value.code == "MESH_FORMAT_UNSUPPORTED"


def test_rigid_transforms_round_trip():
    from rdsa.geometry.transform import invert, multiply, to_transform
    for rpy in [(0, 0, 0), (math.pi, 0, 0), (0, math.pi, 0), (0, 0, math.pi), (0.3, -1.2, 2.9),
                (math.pi, 0.1, 0)]:
        m = from_transform(Transform(translation_m=(1, -2, 3), rpy_rad=rpy))
        back = from_transform(to_transform(m))
        assert all(abs(a - b) < 1e-12 for r, s in zip(m, back, strict=True)
                   for a, b in zip(r, s, strict=True))
        one = multiply(m, invert(m))
        assert all(abs(one[i][j] - (i == j)) < 1e-12 for i in range(4) for j in range(4))


# #333: memory ------------------------------------------------------------------------------


def test_low_memory_and_shared_bytes_give_the_same_inventory(roots, monkeypatch):
    """Same bytes are decoded once; low_memory decodes a bound mesh again when it binds it.
    The answer is identical either way."""
    import rdsa.geometry.ingest as ingest

    source, output = roots
    (source / "visual").mkdir()
    (source / "visual" / "tip.stl").write_text(stl(cube(100.0)))
    (source / "copy.stl").write_text(stl(cube(100.0)))  # the same bytes
    defn = definition({"tip": [mesh_geometry("look", "visual", "visual/tip.stl", "mm")]})
    real, calls = ingest.decode, []

    def counting(path, *args, **kwargs):
        calls.append(Path(path).name)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(ingest, "decode", counting)
    normal = inventory(Workspace(source, output), definition=defn)
    decoded_normal = list(calls)
    calls.clear()
    seen: list[str] = []
    low = inventory(Workspace(source, output), definition=defn, low_memory=True,
                    progress=seen.append)
    assert low == normal
    assert decoded_normal.count("tip.stl") + decoded_normal.count("copy.stl") == 1
    assert calls.count("tip.stl") + calls.count("copy.stl") == 2  # once, and again to bind it
    assert seen and set(seen) <= {a.path for a in normal.assets}
    assert normal.asset("copy.stl").measurement == normal.asset("visual/tip.stl").measurement


def test_a_skipped_mesh_and_its_copies_are_listed_unread(roots):
    source, output = roots
    (source / "big.stl").write_text(stl(cube(100.0)))
    (source / "big_copy.stl").write_text(stl(cube(100.0)))
    found = inventory(Workspace(source, output), skip=["big.stl"])
    assert found.asset("big.stl").measurement is None and found.asset("big.stl").sha256
    assert found.asset("big_copy.stl").measurement is None
    twin = [d for d in found.diagnostics if d.code == "MESH_NOT_READ"]
    assert [(d.entity, d.observed) for d in twin] == [("big_copy.stl", "big.stl")]
    assert found.asset("cube_100mm.stl").measurement.triangles == 12
