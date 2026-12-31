"""Joint-axis and mounting suggestions (#309) on the deterministic shapes of axis_shapes.py.

Every expected axis comes from the numbers the shapes were built with. The tests print the
angular and positional error of each proposed axis, so the PR can record them.
"""
from __future__ import annotations

import importlib.util
import math

import pytest
from axis_shapes import (
    BOLT_CIRCLE,
    HINGE_AXIS,
    HINGE_POINT,
    blocks,
    bolted,
    fused,
    hinge,
    pinned,
    spheres,
)
from rdsa.contracts.definition import Joint
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.geometry import axes


def angle_between(a, b) -> float:
    dot = abs(sum(x * y for x, y in zip(a, b, strict=True)))
    return math.acos(min(1.0, dot))


def distance_to_line(point, origin, direction) -> float:
    w = [point[i] - origin[i] for i in range(3)]
    along = sum(w[i] * direction[i] for i in range(3))
    return math.sqrt(sum((w[i] - along * direction[i]) ** 2 for i in range(3)))


def errors(candidate) -> tuple[float, float]:
    return (angle_between(candidate.direction, HINGE_AXIS),
            distance_to_line(HINGE_POINT, candidate.origin, candidate.direction))


@pytest.mark.parametrize("noise_m", [0.0, 0.00002])
def test_a_two_bore_hinge_suggests_its_centreline(noise_m):
    found = axes.suggest(hinge(noise_m))
    [revolute] = [c for c in found.candidates if c.kind == "revolute"]
    angle, offset = errors(revolute)
    print(f"hinge noise {noise_m * 1e3:.3f} mm: angle error {math.degrees(angle):.4f} deg, "
          f"position error {offset * 1e3:.4f} mm, residual "
          f"{max(f.residual_m for f in found.features) * 1e3:.4f} mm")
    assert angle <= found.tolerances.angle_rad and offset <= found.tolerances.offset_m
    if noise_m == 0:
        assert angle < 1e-6 and offset < 1e-9
    assert revolute.status == "suggested" and revolute.bodies == ("arm", "bracket")
    assert set(revolute.parent_options) == {"arm", "bracket"}  # the engineer chooses
    assert len(revolute.features) == 3 and revolute.support_m == pytest.approx(0.11, abs=1e-3)
    bores = [f for f in found.features if f.body == "bracket"]
    assert all(f.bore for f in bores) and all(f.radius_m == pytest.approx(0.005, abs=1e-4)
                                              for f in bores)
    assert [f.bore for f in found.features if f.body == "arm"] == [False]
    assert found.abstentions == ()


def test_a_bolt_pattern_is_fixed_evidence_not_a_joint():
    found = axes.suggest(bolted())
    kinds = sorted((c.kind, c.status) for c in found.candidates)
    assert kinds == [("fixed", "fixed_evidence"), ("mount", "suggested")]
    fixed = next(c for c in found.candidates if c.kind == "fixed")
    assert len(fixed.features) == 8 and "lock rotation" in fixed.reason
    holes = sorted((round(f.origin[0], 6), round(f.origin[1], 6)) for f in found.features
                   if f.kind == "cylinder" and f.body == "lower_plate")
    assert holes == sorted((round(x, 6), round(y, 6)) for x, y, _ in BOLT_CIRCLE)
    mount = next(c for c in found.candidates if c.kind == "mount")
    assert mount.origin[2] == pytest.approx(0.01) and abs(mount.direction[2]) == pytest.approx(1)
    with pytest.raises(DiagnosticError) as error:
        axes.confirm(found, fixed.id, joint_id="j", joint_type="revolute", parent="lower_plate",
                     child="upper_plate", sign=1, zero_at_reference=True, lower=-1, upper=1)
    assert error.value.diagnostics[0].code == "AXIS_CONFIRMATION_INVALID"
    with pytest.raises(DiagnosticError):
        axes.preview(fixed, 0.5)
    joint = axes.confirm(found, fixed.id, joint_id="bolted", joint_type="fixed",
                         parent="lower_plate", child="upper_plate", sign=1,
                         zero_at_reference=True)
    assert joint.type == "fixed" and joint.axis is None and joint.limit is None


def test_a_pin_through_two_links_needs_a_selection():
    found = axes.suggest(pinned())
    revolute = [c for c in found.candidates if c.kind == "revolute"]
    assert len(revolute) == 3 and {c.status for c in revolute} == {"needs_selection"}
    for c in revolute:
        assert set(c.alternatives) == {x.id for x in revolute} - {c.id}
        assert errors(c)[0] < 1e-6


@pytest.mark.parametrize("shapes, why", [
    (fused, "one body"), (spheres, "no cylindrical surface"), (blocks, "no cylindrical")])
def test_without_evidence_it_abstains_and_says_what_to_do(shapes, why):
    found = axes.suggest(shapes())
    assert not [c for c in found.candidates if c.kind == "revolute"]
    [abstain] = found.abstentions
    assert abstain.code == "AXIS_NO_EVIDENCE" and why in abstain.message
    assert "Designer" in abstain.next_action
    if shapes is blocks:  # the shared face is still a mounting candidate
        assert [c.kind for c in found.candidates] == ["mount"]


def test_new_geometry_gives_new_ids_and_old_ones_are_stale():
    before = axes.suggest(hinge())
    again = axes.suggest(hinge())
    assert [c.id for c in before.candidates] == [c.id for c in again.candidates]
    moved = hinge(noise_m=0.00001)
    after = axes.suggest(moved)
    assert {c.id for c in before.candidates}.isdisjoint(c.id for c in after.candidates)
    stale = axes.stale(before, moved)
    assert {d.code for d in stale} == {"AXIS_CANDIDATE_STALE"} and len(stale) == 2
    old = before.candidates[0].id
    with pytest.raises(DiagnosticError) as error:
        axes.confirm(after, old, joint_id="j", joint_type="revolute", parent="bracket",
                     child="arm", sign=1, zero_at_reference=True, lower=-1, upper=1)
    assert error.value.diagnostics[0].code == "AXIS_CANDIDATE_STALE"
    assert axes.stale(before, hinge()) == []


def test_confirmation_needs_every_answer_and_invents_no_motor_data():
    found = axes.suggest(hinge())
    [c] = [c for c in found.candidates if c.kind == "revolute"]
    with pytest.raises(DiagnosticError) as error:
        axes.confirm(found, c.id, joint_id="elbow", joint_type="revolute", parent="bracket",
                     child="arm", sign=None, zero_at_reference=None)
    missing = error.value.diagnostics[0].expected
    assert error.value.diagnostics[0].code == "AXIS_CONFIRMATION_INCOMPLETE"
    assert set(missing) == {"sign", "zero_at_reference", "lower", "upper"}
    joint = axes.confirm(found, c.id, joint_id="elbow", joint_type="revolute",
                         parent="bracket", child="arm", sign=-1, zero_at_reference=True,
                         lower=-1.2, upper=1.2, parent_origin=(0.05, 0.0, 0.0))
    assert isinstance(joint, Joint) and joint.limit.effort is None and joint.limit.velocity is None
    assert joint.axis == pytest.approx(tuple(-v for v in axes._canonical(HINGE_AXIS)))
    assert distance_to_line(HINGE_POINT, tuple(joint.origin.translation_m[i]
                                               + (0.05, 0, 0)[i] for i in range(3)),
                            HINGE_AXIS) < 1e-9
    assert joint.extensions[axes.AXIS_EVIDENCE]["candidate"] == c.id


def test_preview_turns_about_the_axis_without_changing_anything():
    found = axes.suggest(hinge())
    [c] = [c for c in found.candidates if c.kind == "revolute"]
    before = found.model_dump()
    m = axes.preview(c, math.pi / 2)
    moved = tuple(sum(m[i][k] * HINGE_POINT[k] for k in range(3)) + m[i][3] for i in range(3))
    assert moved == pytest.approx(HINGE_POINT, abs=1e-12)  # points on the axis stay
    off = (HINGE_POINT[0] + 0.01, HINGE_POINT[1], HINGE_POINT[2])
    turned = tuple(sum(m[i][k] * off[k] for k in range(3)) + m[i][3] for i in range(3))
    assert distance_to_line(turned, c.origin, c.direction) == pytest.approx(
        distance_to_line(off, c.origin, c.direction), abs=1e-12)
    for row, expected in zip(axes.preview(c, 0.0), ((1, 0, 0, 0), (0, 1, 0, 0), (0, 0, 1, 0),
                                                     (0, 0, 0, 1)), strict=True):
        assert row == pytest.approx(expected, abs=1e-12)
    assert found.model_dump() == before


def test_rejecting_leaves_the_definition_as_it_was():
    """Suggestions live beside the robot: nothing reaches a definition until confirm()."""
    from rdsa.contracts import definition as D

    draft = D.RobotDefinition.model_validate({
        "schema": "rdsa.robot-definition", "version": "1.0", "id": "hinge", "kind": "other",
        "links": [{"id": "bracket"}, {"id": "arm"}], "joints": []})
    text = draft.model_dump_json()
    axes.suggest(hinge())  # suggested, looked at, rejected: no call writes anything
    assert draft.model_dump_json() == text and not draft.joints


def _rounded(value):
    if isinstance(value, float):
        return round(value, 12) + 0.0
    if isinstance(value, (list, tuple)):
        return [_rounded(v) for v in value]
    if isinstance(value, dict):
        return {k: _rounded(v) for k, v in value.items()}
    return value


def test_browser_cases_match():
    """frontend/src/__tests__/axisCases.json: the suggestions the Designer opens, the previews and
    the confirmations of this module, which axisCandidates.ts must give the same way."""
    import json
    import os
    from pathlib import Path

    sets = {"hinge": axes.suggest(hinge()), "bolted": axes.suggest(bolted()),
            "pinned": axes.suggest(pinned()), "spheres": axes.suggest(spheres())}
    previews, confirms = [], []
    for name, found in sets.items():
        for c in found.candidates:
            for angle, sign in ((0.0, 1), (0.7, 1), (0.7, -1), (-2.0, 1)):
                try:
                    matrix = [list(row) for row in axes.preview(c, angle, sign)]
                    previews.append({"set": name, "candidate": c.id, "angle": angle, "sign": sign,
                                     "matrix": matrix})
                except DiagnosticError as e:
                    previews.append({"set": name, "candidate": c.id, "angle": angle, "sign": sign,
                                     "code": e.diagnostics[0].code})
            a, b = c.bodies
            for answers in (
                {"joint_type": "revolute", "parent": a, "child": b, "sign": 1,
                 "zero_at_reference": True, "lower": -1.0, "upper": 1.0},
                {"joint_type": "continuous", "parent": b, "child": a, "sign": -1,
                 "zero_at_reference": True},
                {"joint_type": "fixed", "parent": a, "child": b, "sign": 1,
                 "zero_at_reference": True},
                {"joint_type": "revolute", "parent": a, "child": b, "sign": None,
                 "zero_at_reference": None},
                {"joint_type": "revolute", "parent": a, "child": "other", "sign": 2,
                 "zero_at_reference": False, "lower": 0.0, "upper": 1.0},
            ):
                case = {"set": name, "candidate": c.id, "answers": answers,
                        "parent_origin": [0.01, 0.0, -0.02]}
                try:
                    joint = axes.confirm(found, c.id, joint_id="j", **answers,
                                         parent_origin=(0.01, 0.0, -0.02))
                    case["joint"] = joint.model_dump(mode="json", exclude_none=True)
                except DiagnosticError as e:
                    d = e.diagnostics[0]
                    case["code"] = d.code
                    case["expected"] = d.expected
                    case["message"] = d.message
                confirms.append(case)
    case = {"suggestions": {k: v.model_dump(mode="json", by_alias=True) for k, v in sets.items()},
            "previews": previews, "confirms": confirms}
    text = json.dumps(_rounded(case), indent=1, sort_keys=True) + "\n"
    path = Path(__file__).resolve().parents[2] / "frontend" / "src" / "__tests__" / "axisCases.json"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text)
    assert json.loads(path.read_text()) == json.loads(text), \
        "run RDSA_WRITE_CASES=1 pytest test_axes.py to write axisCases.json"


# Analytic faces from a STEP file (needs the optional reader) -----------------------------------

needs_ocp = pytest.mark.skipif(importlib.util.find_spec("OCP") is None,
                               reason="the optional CAD reader is not installed")

HINGE_STEP = """
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.XCAFDoc import XCAFDoc_DocumentTool

axis = gp_Ax2(gp_Pnt(0, 20, 15), gp_Dir(1, 0, 0))  # mm: along x, through y 20, z 15
block = BRepPrimAPI_MakeBox(gp_Pnt(-10, 0, 0), 20, 40, 30).Shape()
bore = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-11, 20, 15), gp_Dir(1, 0, 0)), 5, 22).Shape()
bracket = BRepAlgoAPI_Cut(block, bore).Shape()
pin = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(-15, 20, 15), gp_Dir(1, 0, 0)), 4.9, 30).Shape()
doc = TDocStd_Document(TCollection_ExtendedString("XmlXCAF"))
shapes = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
for shape, name in ((bracket, "bracket"), (pin, "pin")):
    label = shapes.AddShape(shape, False)
    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))
writer = STEPCAFControl_Writer()
writer.Transfer(doc, STEPControl_AsIs)
writer.Write(PATH)
"""


@needs_ocp
def test_analytic_cylinders_of_a_step_file_give_the_exact_axis(tmp_path):
    import subprocess
    import sys

    from rdsa.geometry import step
    from rdsa.workspace import Workspace

    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    path = tmp_path / "in" / "hinge.step"
    subprocess.run([sys.executable, "-c", f"PATH = {str(path)!r}\n" + HINGE_STEP], check=True,
                   capture_output=True)
    result, meshes = step.import_step(Workspace(tmp_path / "in", tmp_path / "out"), "hinge.step")
    bodies, features = axes.from_import(result, meshes)
    assert {f.source for f in features} == {"analytic"} and len(bodies) == 2
    found = axes.suggest(bodies, features)
    [revolute] = [c for c in found.candidates if c.kind == "revolute"]
    assert revolute.direction == pytest.approx((1, 0, 0), abs=1e-12)
    assert distance_to_line((0, 0.02, 0.015), revolute.origin, revolute.direction) < 1e-12
    bores = {f.bore for f in features if f.kind == "cylinder"}
    assert bores == {True, False}  # the bracket's bore looks at the axis, the pin's side away


# Through MCP -----------------------------------------------------------------------------------


def write_stl(path, body, scale=1000.0) -> None:
    import struct

    out = bytearray(b"rdsa axis test".ljust(80, b"\0")) + struct.pack("<I", len(body.triangles))
    for tri in body.triangles:
        corners = [tuple(v * scale for v in body.points[i]) for i in tri]
        out += struct.pack("<12fH", 0, 0, 0, *corners[0], *corners[1], *corners[2], 0)
    path.write_bytes(bytes(out))


def test_mcp_returns_the_same_evidence_and_a_scoped_preview(tmp_path):
    from pathlib import Path

    from rdsa.api import Client

    catalog = Path(__file__).resolve().parents[2] / "rdsa_parts" / "catalog.yaml"
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    for body in hinge():
        write_stl(tmp_path / "in" / f"{body.id}.stl", body)
    client = Client([catalog], tmp_path / "in", None)
    meshes = [{"body": b, "path": f"{b}.stl", "unit": "mm"} for b in ("bracket", "arm")]
    answer = client.call("suggest_joint_axes", {"meshes": meshes})
    assert answer.status == "ok", answer.diagnostics
    found = axes.Suggestions.model_validate(answer.result.suggestions)
    [revolute] = [c for c in found.candidates if c.kind == "revolute"]
    assert errors(revolute)[0] < math.radians(0.01) and errors(revolute)[1] < 1e-5  # float32
    turned = client.call("suggest_joint_axes", {"meshes": meshes, "preview": {
        "candidate": revolute.id, "angle_rad": 0.5}})
    assert turned.result.suggestions == answer.result.suggestions  # same ids, same evidence
    m = turned.result.preview_matrix
    on_axis = [sum(m[i][k] * revolute.origin[k] for k in range(3)) + m[i][3] for i in range(3)]
    assert on_axis == pytest.approx(revolute.origin, abs=1e-12)
    asked = client.call("suggest_joint_axes", {"meshes": [{"body": "a", "path": "arm.stl"},
                                                          {"body": "b", "path": "bracket.stl"}]})
    assert asked.status == "blocked" and {d.code for d in asked.diagnostics} == {
        "MESH_UNIT_MISSING"}
    assert list((tmp_path / "out").iterdir()) == []
