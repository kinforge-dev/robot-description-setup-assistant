"""More geometry formats (#310): glTF and GLB, PLY, IGES, the capability matrix and the CAD
connector contract, on the owned fixtures in fixtures/formats (written by make_formats.py there).

The box is 0.1 x 0.2 x 0.3 m. The glTF scene turns 90 degrees about +Y, (x, y, z) -> (z, y, -x),
and places the box at x = +1 and, mirrored in x, at x = -1. By hand: the right copy ends at
x 0..0.3, y 0..0.2, z -1.1..-1.0; the mirrored one at x 0..0.3, y 0..0.2, z 1.0..1.1.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.geometry import connector, formats, mass, step
from rdsa.geometry.decode import decode
from rdsa.geometry.ingest import inventory, normalize
from rdsa.geometry.measure import measure, observations
from rdsa.workspace import Workspace
from rdsa.workspace.errors import WorkspaceError

FIXTURES = Path(__file__).parent / "fixtures" / "formats"
HAS_OCP = formats.reader_state().state == "ready"  # installed and able to run (#459)
needs_ocp = pytest.mark.skipif(not HAS_OCP, reason="the optional CAD reader is not installed")
RIGHT = {(round(z, 6), round(y, 6), round(-x - 1.0, 6))
         for x in (0, 0.1) for y in (0, 0.2) for z in (0, 0.3)}
LEFT = {(round(z, 6), round(y, 6), round(x + 1.0, 6))
        for x in (0, 0.1) for y in (0, 0.2) for z in (0, 0.3)}


def rounded(points) -> set[tuple[float, ...]]:
    return {tuple(round(v, 6) + 0.0 for v in p) for p in points}  # float32 in the files


def codes(found) -> list[str]:
    return sorted(d.code for d in found)


@pytest.fixture
def relocated(tmp_path):
    """The fixture folder copied to two places, as a user moves a project."""
    found = []
    for name in ("first", "second/deeper"):
        source = tmp_path / name / "in"
        shutil.copytree(FIXTURES, source)
        (source / "make_formats.py").unlink()
        output = tmp_path / name / "out"
        output.mkdir(parents=True)
        found.append(Workspace(source, output))
    return found


# glTF and GLB --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["scene.gltf", "scene.glb", "embedded.gltf"])
def test_gltf_instances_keep_their_poses_and_mirrored_normals(name):
    mesh = decode(FIXTURES / name, name)
    assert (mesh.metres_per_unit, mesh.up_axis, mesh.instances, mesh.mirrored) == (
        1.0, "Y_UP", 1, 1)
    assert len(mesh.triangles) == 24 and mesh.primitive == "triangles"
    assert rounded(mesh.points[:8]) == RIGHT and rounded(mesh.points[8:]) == LEFT
    m = measure(mesh)
    # Both copies are closed and their triangles still point out: the mirror was re-wound.
    assert (m.bodies, m.watertight, m.winding, m.mirrored) == (2, "pass", "consistent", 1)
    assert "MESH_MIRRORED_PLACEMENT" in codes(observations(m, name))
    estimate = mass.estimate(mesh, name, "0" * 64, 1.0, opt_in=True, mass_kg=[1.0, 1.0],
                             bodies="separate")
    assert estimate.volume_m3 == pytest.approx(2 * 0.1 * 0.2 * 0.3, rel=1e-6)
    assert estimate.winding == "outward"


def test_gltf_is_metres_and_y_up_turned_once_on_request():
    mesh = decode(FIXTURES / "scene.glb", "scene.glb")
    norm, questions, points = normalize(mesh, "scene.glb", None)
    assert codes(questions) == ["MESH_UP_AXIS_UNCONFIRMED"] and points == []
    assert "glTF" in questions[0].message
    kept, questions, _ = normalize(mesh, "scene.glb", None, "as_authored")
    assert questions == [] and kept.unit_source == "file" and kept.export_scale == 1.0
    assert kept.bounds_m.min == pytest.approx((0, 0, -1.1)) and kept.bounds_m.max == \
        pytest.approx((0.3, 0.2, 1.1))
    turned, questions, _ = normalize(mesh, "scene.glb", None, "z_up")  # (x, y, z) -> (x, -z, y)
    assert questions == [] and turned.bounds_m.min == pytest.approx((0, -1.1, 0), abs=1e-6)
    assert turned.bounds_m.max == pytest.approx((0.3, 1.1, 0.2), abs=1e-6)
    _, questions, _ = normalize(mesh, "scene.glb", "mm", "as_authored")
    assert codes(questions) == ["MESH_UNIT_CONFLICT"]


def test_unresolved_remote_and_compressed_gltf_are_refused(relocated):
    work = relocated[0]
    for name, code in (("unresolved.gltf", "MESH_REFERENCE_MISSING"),
                       ("remote.gltf", "MESH_EXTERNAL_REFERENCE"),
                       ("draco.gltf", "MESH_FEATURE_UNSUPPORTED")):
        with pytest.raises(WorkspaceError) as error:
            decode(work.input_root / name, name, root=work.input_root)
        assert error.value.code == code, name
    (work.input_root / "sub").mkdir()
    climb = json.loads((work.input_root / "scene.gltf").read_text())
    climb["buffers"][0]["uri"] = "../../../etc/passwd"
    (work.input_root / "sub" / "climb.gltf").write_text(json.dumps(climb))
    with pytest.raises(WorkspaceError) as error:
        decode(work.input_root / "sub" / "climb.gltf", "sub/climb.gltf", root=work.input_root)
    assert error.value.code == "WORKSPACE_LINK_ESCAPES"
    # Beside the file, but higher in the input folder: allowed when that folder is the root.
    climb["buffers"][0]["uri"] = "../scene.bin"
    (work.input_root / "sub" / "up.gltf").write_text(json.dumps(climb))
    assert len(decode(work.input_root / "sub" / "up.gltf", "sub/up.gltf",
                      root=work.input_root).triangles) == 24


# PLY -----------------------------------------------------------------------------------------


def test_ply_faces_and_points_stay_apart():
    box = decode(FIXTURES / "box_mm.ply", "box_mm.ply")
    norm, questions, _ = normalize(box, "box_mm.ply", None)
    assert codes(questions) == ["MESH_UNIT_MISSING"]
    norm, _, _ = normalize(box, "box_mm.ply", "mm")
    assert norm.bounds_m.max == pytest.approx((0.1, 0.2, 0.3))
    assert measure(box).watertight == "pass"
    cloud = decode(FIXTURES / "cloud_mm.ply", "cloud_mm.ply")
    assert cloud.primitive == "points" and cloud.triangles == [] and len(cloud.points) == 8
    assert {"red", "green", "blue"} <= set(cloud.dropped)
    m = measure(cloud)
    assert (m.primitive, m.watertight, m.bodies) == ("points", "not_run", None)
    found = codes(observations(m, "cloud_mm.ply"))
    assert "MESH_POINTS_ONLY" in found and "MESH_NOT_WATERTIGHT" not in found
    # Previewable as points, never a volume.
    norm, _, points = normalize(cloud, "cloud_mm.ply", "mm")
    assert len(points) == 8 and norm.bounds_m.max == pytest.approx((0.1, 0.2, 0.3))
    with pytest.raises(DiagnosticError) as error:
        mass.estimate(cloud, "cloud_mm.ply", "0" * 64, 0.001, opt_in=True, mass_kg=1.0)
    assert error.value.diagnostics[0].code == "MASS_POINTS_ONLY"


def test_broken_ply_is_malformed(tmp_path):
    for name, data in (("short.ply", (FIXTURES / "box_mm.ply").read_bytes()[:-20]),
                       ("text.ply", b"ply\nformat ascii 1.0\nelement vertex 2\nproperty float x"
                                    b"\nproperty float y\nproperty float z\nend_header\n0 0 0\n"),
                       ("bad.ply", b"ply\nformat utf8 1.0\nend_header\n")):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(WorkspaceError) as error:
            decode(tmp_path / name, name)
        assert error.value.code == "MESH_MALFORMED", name


# The inventory, relocation and probing -------------------------------------------------------


def test_every_fixture_reopens_the_same_after_relocation(relocated):
    first, second = (inventory(w) for w in relocated)
    assert first.digest == second.digest
    for asset in first.assets:
        again = second.asset(asset.path)
        assert again is not None and again.measurement == asset.measurement, asset.path
    found = {(d.code, d.entity) for d in first.diagnostics}
    assert ("MESH_REFERENCE_MISSING", "unresolved.gltf") in found
    assert ("MESH_EXTERNAL_REFERENCE", "remote.gltf") in found
    assert ("MESH_FEATURE_UNSUPPORTED", "draco.gltf") in found
    assert ("MESH_POINTS_ONLY", "cloud_mm.ply") in found
    for name in ("scene.gltf", "scene.glb", "embedded.gltf", "box_mm.ply"):
        assert first.asset(name).measurement.watertight == "pass", name


def test_a_renamed_file_is_caught_by_its_content(relocated):
    work = relocated[0]
    shutil.copy(work.input_root / "scene.glb", work.input_root / "looks_like.stl")
    shutil.copy(work.input_root / "box_mm.ply", work.input_root / "really_ply.obj")
    found = [d for d in inventory(work).diagnostics if d.code == "MESH_FORMAT_MISMATCH"]
    assert sorted((d.entity, d.observed) for d in found) == [
        ("looks_like.stl", "gltf"), ("really_ply.obj", "ply")]
    for name, expected in (("scene.glb", "gltf"), ("scene.gltf", "gltf"), ("box_mm.ply", "ply"),
                           ("solid_mm.igs", "iges")):
        assert formats.probe((FIXTURES / name).read_bytes()) == expected


def test_the_matrix_lists_every_format_and_operation():
    readers = {r.format: r for r in formats.readers()}
    assert set(readers) == {"stl", "obj", "dae", "gltf", "ply", "step", "iges", "native CAD"}
    for reader in readers.values():
        assert set(reader.operations) == set(formats.OPERATIONS)
    assert readers["ply"].operations["volume"].level == "partial"
    assert readers["iges"].operations["hierarchy"].level == "unsupported"
    assert readers["native CAD"].status == "not_supported"
    assert formats.format_of("part.SLDPRT") == "native CAD"
    assert formats.format_of("x.glb") == "gltf"


def test_without_cad_libraries_mesh_formats_still_read(relocated, monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "OCP" else real(name, *a))
    readers = {r.format: r.status for r in formats.readers()}
    assert readers["iges"] == readers["step"] == "unavailable"
    assert {readers[f] for f in ("stl", "obj", "dae", "gltf", "ply")} == {"available"}
    with pytest.raises(DiagnosticError) as error:
        step.import_iges(relocated[0], "solid_mm.igs")
    assert error.value.diagnostics[0].code == "IGES_READER_UNAVAILABLE"
    assert inventory(relocated[0]).asset("scene.glb").measurement.triangles == 24
    code = ("import sys, rdsa.geometry, rdsa.geometry.formats, rdsa.geometry.connector;"
            "sys.exit('OCP' in sys.modules)")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_capabilities_show_the_same_readers():
    from rdsa.mcp.tools import Capabilities

    assert "geometry" in Capabilities.model_fields


# IGES through the optional worker ------------------------------------------------------------


@needs_ocp
def test_iges_solid_and_open_surface(relocated):
    work = relocated[0]
    solid, meshes = step.import_iges(work, "solid_mm.igs")
    assert solid.format == "iges" and solid.file_units == ("MM",)
    [part] = solid.definitions
    assert part.cad_box_m[0] == pytest.approx((0.005, 0, 0), abs=1e-9)
    assert part.cad_box_m[1] == pytest.approx((0.015, 0.02, 0.03), abs=1e-9)
    assert (part.topology.solids, part.topology.open_shells, part.topology.faces) == (1, 0, 6)
    assert len(step.candidates(solid)) == 1
    sheet, _ = step.import_iges(work, "sheet_mm.igs")
    [face] = sheet.definitions
    assert face.topology.solids == 0 and face.cad_box_m[1] == pytest.approx((0.04, 0.01, 0))
    again, _ = step.import_iges(relocated[1], "solid_mm.igs")  # after relocation
    assert again.definitions == solid.definitions and again.source_sha256 == solid.source_sha256
    assert step.load(step.save(solid)) == solid


def test_iges_refusals_before_the_kernel(relocated, monkeypatch):
    monkeypatch.setattr(formats, "reader_state", lambda: formats.ReaderState("ready"))
    work = relocated[0]
    (work.input_root / "notes.igs").write_text("hello\n")
    lines = (work.input_root / "sheet_mm.igs").read_text().splitlines()
    first_d = next(i for i, line in enumerate(lines) if line[72:73] == "D")
    lines[first_d] = "     416" + lines[first_d][8:]
    (work.input_root / "external.igs").write_text("\n".join(lines) + "\n")
    for name, code in (("notes.igs", "IGES_NOT_IGES"), ("external.igs",
                                                        "IGES_EXTERNAL_REFERENCE")):
        with pytest.raises(DiagnosticError) as error:
            step.import_iges(work, name)
        assert error.value.diagnostics[0].code == code


def test_iges_units_are_read_from_the_global_section():
    assert step.iges_units((FIXTURES / "solid_mm.igs").read_bytes()) == ("MM",)


# The CAD connector contract ------------------------------------------------------------------


def exchange(**changes) -> connector.CadExchange:
    turn = ((0.0, -1.0, 0.0, 0.1), (1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.05),
            (0.0, 0.0, 0.0, 1.0))
    move = ((1.0, 0.0, 0.0, 0.02), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
            (0.0, 0.0, 0.0, 1.0))
    data = {"tool": {"name": "Some CAD exporter", "version": "1"},
            "definitions": [{"id": "d-finger", "name": "finger", "mesh": "box_mm.ply",
                             "unit": "mm"}],
            "occurrences": [{"id": "o-gripper", "name": "gripper", "matrix": turn},
                            {"id": "o-left", "name": "left", "definition": "d-finger",
                             "parent": "o-gripper", "matrix": move}],
            "mates": [{"id": "m-1", "kind": "prismatic", "a": "o-gripper", "b": "o-left",
                       "axis": (1.0, 0.0, 0.0)}]}
    data.update(changes)
    return connector.CadExchange.model_validate(data)


def test_the_connector_contract_places_occurrences_and_keeps_mates_as_evidence():
    found = exchange()
    assert connector.check(found) == []
    result = connector.to_import(found, "gripper.cad-exchange.json", b"{}")
    left = result.occurrence("o-gripper/o-left")
    assert left.world[0][3] == pytest.approx(0.1) and left.world[1][3] == pytest.approx(0.02)
    assert step.candidates(result)[0].id == "o-gripper/o-left"  # a candidate, no joint
    assert result.format == "exchange"
    mirror = ((-1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
              (0.0, 0.0, 0.0, 1.0))
    stretch = ((2.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
               (0.0, 0.0, 0.0, 1.0))
    bad = exchange(
        definitions=[{"id": "d", "mesh": "../x.stl", "unit": "furlong"},
                     {"id": "d", "mesh": "y.stl", "unit": "m"}],
        occurrences=[{"id": "a", "definition": "d", "parent": "b", "matrix": mirror},
                     {"id": "b", "definition": "nope", "parent": "a", "matrix": stretch}],
        mates=[{"id": "m", "kind": "revolute", "a": "a", "b": "zz", "axis": (0, 0, 0)}])
    assert codes(connector.check(bad)) == sorted([
        "CAD_DUPLICATE_ID", "CAD_UNIT_UNKNOWN", "CAD_MESH_OUTSIDE", "CAD_PLACEMENT_MIRRORED",
        "CAD_CYCLE", "CAD_UNKNOWN_DEFINITION", "CAD_PLACEMENT_NOT_RIGID", "CAD_CYCLE",
        "CAD_UNKNOWN_OCCURRENCE", "CAD_AXIS_INVALID"])


# An installed reader that cannot run (#459) -------------------------------------------------


def fake_python(tmp_path: Path, exit_status: int, stderr: str = "") -> Path:
    """An interpreter stand-in for the worker: prints ``stderr`` and exits; counts its runs."""
    script = tmp_path / "python"
    (tmp_path / "stderr.txt").write_text(stderr + "\n")
    script.write_text(f"#!/bin/sh\necho run >> {tmp_path / 'runs'}\n"
                      f"cat {tmp_path / 'stderr.txt'} >&2\nexit {exit_status}\n")
    script.chmod(0o755)
    return script


@pytest.fixture
def with_ocp(monkeypatch):
    """OCP looks installed; the worker's interpreter is the test's to choose."""
    formats._STATES.clear()
    monkeypatch.setattr(formats, "_ocp_spec", lambda: importlib.util.spec_from_loader(
        "OCP", loader=None, origin=__file__))
    yield
    formats._STATES.clear()


BROKEN = ("ModuleNotFoundError: No module named 'OCP.OCP.collections'; "
          "'OCP.OCP' is not a package")


def test_an_incompatible_reader_is_not_advertised_and_says_how_to_fix_it(
        relocated, tmp_path, monkeypatch, with_ocp):
    python = fake_python(tmp_path, 1, "Traceback (most recent call last):\n" + BROKEN)
    monkeypatch.setattr(formats, "PYTHON", str(python))
    readers = {r.format: r for r in formats.readers()}
    for name in ("step", "iges"):
        assert readers[name].status == "unavailable"
        assert BROKEN in readers[name].detail
        assert formats.PINNED in readers[name].detail
    assert {readers[f].status for f in ("stl", "obj", "dae", "gltf", "ply")} == {"available"}
    # Before the file is read: a malformed file would otherwise blame the file.
    (relocated[0].input_root / "not.igs").write_text("not an IGES file\n")
    for importer, path, code in ((step.import_iges, "not.igs", "IGES_READER_INCOMPATIBLE"),
                                 (step.import_step, "not.igs", "STEP_READER_INCOMPATIBLE")):
        with pytest.raises(DiagnosticError) as error:
            importer(relocated[0], path)
        found = error.value.diagnostics[0]
        assert found.code == code and found.category == "environment"
        assert found.observed == BROKEN and found.expected == formats.PINNED
        assert "requirements-step.txt" in found.next_action
    # The import check ran once for all of it.
    assert (tmp_path / "runs").read_text().count("run") == 1


def test_absent_incompatible_and_ready_readers_have_distinct_details(tmp_path, monkeypatch,
                                                                    with_ocp):
    monkeypatch.setattr(formats, "PYTHON", str(fake_python(tmp_path, 0)))
    ready = {r.format: r for r in formats.readers()}["step"]
    assert ready.status == "available"
    formats._STATES.clear()
    monkeypatch.setattr(formats, "PYTHON", str(fake_python(tmp_path, 1, BROKEN)))
    incompatible = {r.format: r for r in formats.readers()}["step"]
    monkeypatch.setattr(formats, "_ocp_spec", lambda: None)
    absent = {r.format: r for r in formats.readers()}["step"]
    assert absent.status == incompatible.status == "unavailable"
    assert len({ready.detail, incompatible.detail, absent.detail}) == 3
    assert f"pip install {formats.PACKAGE}" in absent.detail


def test_the_probe_runs_the_workers_own_imports(tmp_path, monkeypatch, with_ocp):
    """The real worker with --probe: here it fails the way a missing or broken OCP does."""
    state = formats._probe()
    if HAS_OCP:
        assert state.state == "ready"
    else:
        assert state.state == "incompatible" and "OCP" in state.error


def test_capabilities_report_an_incompatible_reader(tmp_path, monkeypatch, with_ocp):
    from rdsa.api import Client

    monkeypatch.setattr(formats, "PYTHON", str(fake_python(tmp_path, 1, BROKEN)))
    geometry = {g["format"]: g for g in Client().get_capabilities().result.geometry}
    assert geometry["step"]["status"] == geometry["iges"]["status"] == "unavailable"
    assert BROKEN in geometry["step"]["detail"]
