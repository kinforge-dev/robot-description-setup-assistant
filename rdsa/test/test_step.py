"""Optional STEP import (#308) on an owned synthetic assembly, fixtures/cad/gripper.step.

The expected corners are computed here from the placements that make_gripper_step.py wrote,
with plain rotations about z, not from OpenCascade. Tests that need the reader skip without it
(pip install cadquery-ocp-novtk); those for a computer without it always run.
"""
from __future__ import annotations

import hashlib
import importlib.util
import math
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest
from rdsa.cancel import run_with_stop
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.geometry import step
from rdsa.workspace import Workspace

FIXTURE = Path(__file__).parent / "fixtures" / "cad" / "gripper.step"
HAS_OCP = importlib.util.find_spec("OCP") is not None
needs_ocp = pytest.mark.skipif(not HAS_OCP, reason="the optional STEP reader is not installed")


def placement(x, y, z, turn_deg=0.0):
    c, s = math.cos(math.radians(turn_deg)), math.sin(math.radians(turn_deg))
    return lambda p: (c * p[0] - s * p[1] + x, s * p[0] + c * p[1] + y, p[2] + z)


MM = 0.001
GRIPPER = placement(100 * MM, 20 * MM, 50 * MM, 90)
FINGERS = {"finger_left": placement(10 * MM, 5 * MM, 20 * MM),
           "finger_right": placement(50 * MM, 35 * MM, 20 * MM, 180)}
FINGER_CORNERS = [(x * MM, y * MM, z * MM) for x in (2, 12) for y in (1, 9) for z in (0, 30)]


@pytest.fixture
def roots(tmp_path):
    source, output = tmp_path / "in", tmp_path / "out"
    source.mkdir()
    output.mkdir()
    shutil.copy(FIXTURE, source / "gripper.step")
    return Workspace(source, output)


def digests(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def by_name(result, name):
    return next(o for o in result.occurrences if o.name == name)


@needs_ocp
def test_two_fingers_share_one_definition_and_keep_their_poses(roots):
    before = digests(roots.input_root)
    result, meshes = step.import_step(roots, "gripper.step")
    assert result.file_units == ("millimetre",)
    names = [o.name for o in result.occurrences]
    assert names == ["tool", "gripper_1", "palm_1", "finger_left", "finger_right"]
    left, right = by_name(result, "finger_left"), by_name(result, "finger_right")
    assert left.definition == right.definition
    finger = result.definition(left.definition)
    assert finger.name == "finger" and finger.kind == "part"
    assert [d.name for d in result.definitions if d.kind == "part"] == ["palm", "finger"]
    assert finger.colour == pytest.approx((0.9, 0.5, 0.1), abs=1e-6)
    assert finger.cad_box_m[0] == pytest.approx((0.002, 0.001, 0), abs=1e-12)  # metres, once
    assert left.path != right.path and left.parent == right.parent == by_name(
        result, "gripper_1").path
    for name, local in FINGERS.items():
        got = {tuple(round(v, 9) for v in p)
               for p in step.placed_points(result, meshes, by_name(result, name).path)}
        expected = {tuple(round(v, 9) for v in GRIPPER(local(c))) for c in FINGER_CORNERS}
        assert got == expected, name  # no placement or scale applied twice
    palm = step.placed_points(result, meshes, by_name(result, "palm_1").path)
    xs, ys = [p[0] for p in palm], [p[1] for p in palm]
    assert (min(xs), max(xs), min(ys), max(ys)) == pytest.approx((0.06, 0.1, 0.02, 0.08))
    assert digests(roots.input_root) == before and not any(roots.output_root.iterdir())


@needs_ocp
def test_parts_are_rigid_candidates_until_an_engineer_joins_them(roots):
    result, _ = step.import_step(roots, "gripper.step")
    found = step.candidates(result)
    assert [c.id.count("/") for c in found] == [2, 2, 2]  # palm and two fingers, no joint
    assert all(not c.grouped and len(c.occurrences) == 1 for c in found)
    grouped = step.candidates(result, [by_name(result, "gripper_1").path])
    assert len(grouped) == 1 and grouped[0].grouped and len(grouped[0].occurrences) == 3
    assert len(grouped[0].definitions) == 2  # palm and the one finger
    with pytest.raises(DiagnosticError) as error:
        step.candidates(result, [by_name(result, "palm_1").path])
    assert error.value.diagnostics[0].code == "STEP_GROUP_INVALID"


def write_solid(path: Path, cylinder: bool) -> None:
    """A single solid STEP file (no assembly), written by OpenCascade in a child process."""
    code = f"""
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.STEPControl import STEPControl_Writer, STEPControl_AsIs
shape = BRepPrimAPI_MakeCylinder(20.0, 50.0).Shape() if {cylinder} else \\
    BRepPrimAPI_MakeBox(10.0, 20.0, 30.0).Shape()
w = STEPControl_Writer(); w.Transfer(shape, STEPControl_AsIs); w.Write({str(path)!r})
"""
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)


@needs_ocp
def test_a_plain_solid_is_one_rigid_part_and_tessellation_is_recorded(roots):
    write_solid(roots.input_root / "box.step", cylinder=False)
    result, meshes = step.import_step(roots, "box.step")
    assert [d.kind for d in result.definitions] == ["part"]
    assert len(step.candidates(result)) == 1
    write_solid(roots.input_root / "can.step", cylinder=True)
    coarse, _ = step.import_step(roots, "can.step", step.Tessellation(linear_m=0.002,
                                                                      angular_rad=0.8))
    fine, _ = step.import_step(roots, "can.step", step.Tessellation(linear_m=0.0001,
                                                                    angular_rad=0.1))
    again, _ = step.import_step(roots, "can.step", step.Tessellation(linear_m=0.0001,
                                                                     angular_rad=0.1))
    assert fine.definitions[0].triangles > coarse.definitions[0].triangles
    assert fine.definitions[0].mesh_sha256 == again.definitions[0].mesh_sha256  # deterministic
    assert fine.tessellation == step.Tessellation(linear_m=0.0001, angular_rad=0.1)


@needs_ocp
def test_settings_and_source_identity_survive_save_and_reopen(roots):
    result, meshes = step.import_step(roots, "gripper.step",
                                      step.Tessellation(linear_m=0.0003, angular_rad=0.3))
    text = step.save(result)
    again = step.load(text)
    assert again == result and step.save(again) == text
    assert again.tessellation.linear_m == 0.0003
    assert again.source_sha256 == hashlib.sha256(FIXTURE.read_bytes()).hexdigest()
    assert step.stale(again, roots) is None
    published = step.export_meshes(roots, "gripper_import", result, meshes)
    files = sorted(e.path for e in published.inventory)
    assert files == ["import.json", "meshes/0_1_1_3.stl", "meshes/0_1_1_4.stl"]
    assert step.load((published.path / "import.json").read_text()) == result
    shas = {e.path: e.sha256 for e in published.inventory}
    assert shas["meshes/0_1_1_4.stl"] == result.definition("0:1:1:4").mesh_sha256
    with open(roots.input_root / "gripper.step", "ab") as stream:
        stream.write(b"\n")
    assert step.stale(again, roots).code == "STEP_SOURCE_CHANGED"


def test_broken_and_external_inputs_are_refused_before_the_kernel(roots, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: object())  # as if present
    (roots.input_root / "notes.step").write_text("hello")
    text = FIXTURE.read_text().replace(
        "DATA;", "DATA;\n#99999 = DOCUMENT_FILE('part.stp','',$,#1,'','');", 1)
    (roots.input_root / "external.step").write_text(text)
    for name, code in (("notes.step", "STEP_NOT_STEP"),
                       ("external.step", "STEP_EXTERNAL_REFERENCE")):
        with pytest.raises(DiagnosticError) as error:
            step.import_step(roots, name)
        assert error.value.diagnostics[0].code == code
    small = Workspace(roots.input_root, roots.output_root,
                      type(roots.limits)(max_file_bytes=1000))
    with pytest.raises(DiagnosticError) as error:
        step.import_step(small, "gripper.step")
    assert error.value.diagnostics[0].code == "STEP_TOO_LARGE"


@needs_ocp
def test_an_unreadable_file_gives_a_structured_error(roots):
    (roots.input_root / "broken.step").write_text(
        "ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1 = NOT_AN_ENTITY(;\n"
        "ENDSEC;\nEND-ISO-10303-21;\n")
    with pytest.raises(DiagnosticError) as error:
        step.import_step(roots, "broken.step")
    assert error.value.diagnostics[0].code == "STEP_UNREADABLE"


def leftovers() -> set[str]:
    return {p.name for p in Path(tempfile.gettempdir()).glob("rdsa-step-*")}


@needs_ocp
def test_cancellation_and_time_out_release_the_worker(roots):
    before = leftovers()
    stop = threading.Event()
    stop.set()
    with pytest.raises(DiagnosticError) as error:
        run_with_stop(stop, lambda: step.import_step(roots, "gripper.step"))
    assert error.value.diagnostics[0].code == "JOB_CANCELLED"
    with pytest.raises(DiagnosticError) as error:
        step.import_step(roots, "gripper.step", timeout_s=0.01)
    assert error.value.diagnostics[0].code == "JOB_TIMEOUT"
    assert leftovers() == before  # the private folders are gone
    worker = subprocess.run(["pgrep", "-f", "step_worker.py"], check=False,
                            capture_output=True, text=True)
    assert worker.stdout.strip() == ""


def test_without_the_reader_everything_else_still_works(roots, monkeypatch):
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "OCP" else real(name, *a))
    readers = {r.format: r for r in step.support()}
    assert readers["step (.step, .stp)"].status == "unavailable"
    assert "cadquery-ocp-novtk" in readers["step (.step, .stp)"].detail
    assert readers["stl, obj, dae"].status == "available"
    assert {r.status for f, r in readers.items() if f.startswith(("iges", "gltf", "ply",
                                                                  "native"))} == {"not_supported"}
    with pytest.raises(DiagnosticError) as error:
        step.import_step(roots, "gripper.step")
    assert error.value.diagnostics[0].code == "STEP_READER_UNAVAILABLE"
    assert error.value.diagnostics[0].category == "environment"
    # Importing RDSA, its geometry and its MCP tools loads no CAD kernel.
    code = ("import sys, rdsa.geometry, rdsa.geometry.step;"
            "import importlib.util as u;"
            "m = u.find_spec('rdsa.mcp.tools') and __import__('rdsa.mcp.tools');"
            "sys.exit(1 if 'OCP' in sys.modules else 0)")
    subprocess.run([sys.executable, "-c", code], check=True)
