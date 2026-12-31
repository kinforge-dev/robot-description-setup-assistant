"""Mass properties from closed meshes (#307), against solids computed by hand.

Expected values come from the textbook formulas of a solid box, I = m (b^2 + c^2) / 12 about
its centre, turned with R I R^T and moved with the parallel-axis theorem: none of them come from
the mesh code under test.
"""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.model import Identity, Inertial, Link, Origin, ResolvedModel, Trace
from rdsa.contracts.spec import Transform
from rdsa.geometry import decode
from rdsa.geometry.decode import Decoded
from rdsa.geometry.mass import apply_to_model, estimate, in_link, inertial, stale
from rdsa.geometry.transform import apply, from_transform

FIXTURES = Path(__file__).parent / "fixtures" / "geometry"
QUADS = [(0, 2, 6, 4), (1, 5, 7, 3), (0, 4, 5, 1), (2, 3, 7, 6), (0, 1, 3, 2), (4, 6, 7, 5)]


def box(size=(1.0, 1.0, 1.0), at=(0.0, 0.0, 0.0), turn=(0.0, 0.0, 0.0), inward=False,
        drop=0) -> Decoded:
    """A closed box of size, centred on at and turned by turn (rpy), outward faces."""
    m = from_transform(Transform(translation_m=at, rpy_rad=turn))
    corners = [apply(m, ((x - 0.5) * size[0], (y - 0.5) * size[1], (z - 0.5) * size[2]))
               for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    triangles = [t for a, b, c, d in QUADS for t in ((a, b, c), (a, c, d))]
    if inward:
        triangles = [(a, c, b) for a, b, c in triangles]
    return Decoded("stl", points=corners, triangles=triangles[:len(triangles) - drop])


def joined(*meshes: Decoded) -> Decoded:
    out = Decoded("stl")
    for mesh in meshes:
        base = len(out.points)
        out.points += mesh.points
        out.triangles += [(a + base, b + base, c + base) for a, b, c in mesh.triangles]
    return out


def tensor6(inertia):
    return [[inertia[0], inertia[1], inertia[2]], [inertia[1], inertia[3], inertia[4]],
            [inertia[2], inertia[4], inertia[5]]]


def run(mesh, unit=1.0, **kw):
    return estimate(mesh, "part.stl", "sha", unit, opt_in=True, **kw)


def test_a_10_g_10_mm_cube():
    est = run(box((10, 10, 10), at=(5, 5, 5)), 0.001, mass_kg=0.010)
    expected = 0.010 * (0.01 ** 2 + 0.01 ** 2) / 12  # 1.6667e-7
    assert est.inertia[0] == pytest.approx(expected, rel=1e-12)
    assert est.inertia[3] == pytest.approx(expected, rel=1e-12)
    assert est.inertia[5] == pytest.approx(expected, rel=1e-12)
    assert expected == pytest.approx(1.6667e-7, rel=1e-4)
    assert max(abs(v) for v in (est.inertia[1], est.inertia[2], est.inertia[4])) < 1e-20
    assert est.volume_m3 == pytest.approx(1e-6, rel=1e-12)
    assert est.com_m == pytest.approx((0.005, 0.005, 0.005), abs=1e-15)
    assert est.density_kg_m3 == pytest.approx(10_000)
    assert est.mass_basis == "given_mass" and est.winding == "outward"


def test_the_fixture_cubes_agree_whatever_their_unit():
    results = []
    for name, unit in (("cube_100mm.stl", 0.001), ("cube_0.1m.obj", 1.0),
                       ("cube_meter_0.001.dae", 0.001)):
        results.append(run(decode(FIXTURES / name, name), unit, density_kg_m3=2700,
                           density_source="aluminium 6061, solid"))
    for est in results:
        assert est.mass_kg == pytest.approx(2.7, rel=1e-9)
        assert est.com_m == pytest.approx((0.05, 0.05, 0.05), abs=1e-12)
        assert est.inertia[0] == pytest.approx(2.7 * 0.02 / 12, rel=1e-9)


def test_an_off_centre_turned_prism_has_the_right_products_and_shift():
    size, at, turn, mass = (0.3, 0.1, 0.05), (0.2, -0.4, 0.7), (0.3, -0.5, 1.1), 4.0
    est = run(box(size, at, turn), mass_kg=mass)
    a, b, c = size
    own = [[mass * (b * b + c * c) / 12, 0, 0], [0, mass * (a * a + c * c) / 12, 0],
           [0, 0, mass * (a * a + b * b) / 12]]
    m = from_transform(Transform(translation_m=(0, 0, 0), rpy_rad=turn))
    r = [[m[i][k] for k in range(3)] for i in range(3)]
    expected = [[sum(r[i][p] * own[p][q] * r[j][q] for p in range(3) for q in range(3))
                 for j in range(3)] for i in range(3)]
    got = tensor6(est.inertia)
    assert est.com_m == pytest.approx(at, abs=1e-12)
    for i in range(3):
        for j in range(3):
            assert got[i][j] == pytest.approx(expected[i][j], abs=1e-12)
    assert any(abs(expected[i][j]) > 1e-4 for i, j in ((0, 1), (0, 2), (1, 2)))  # signs matter
    # In a link whose geometry origin moves it: R I R^T again, and COM' = R COM + t.
    origin = Transform(translation_m=(1, 2, 3), rpy_rad=(0, 0, math.pi / 2))
    com, link_tensor = in_link(est, origin)
    assert com == pytest.approx((1 + 0.4, 2 + 0.2, 3 + 0.7), abs=1e-12)
    lt = tensor6(link_tensor)
    assert lt[0][0] == pytest.approx(got[1][1], abs=1e-12)  # z turn by 90: x' = -y, y' = x
    assert lt[1][1] == pytest.approx(got[0][0], abs=1e-12)
    assert lt[0][1] == pytest.approx(-got[0][1], abs=1e-12)
    # Parallel axis: the inertia about the link origin is I + m(|d|^2 E - d d^T).
    value = inertial(est, origin)
    assert value.origin.xyz == pytest.approx(com) and value.trace.provenance == "estimated"


def test_metres_and_millimetres_agree_and_scale_goes_with_the_fifth_power():
    metres = run(box((0.2, 0.1, 0.05), (0.1, 0, 0)), 1.0, density_kg_m3=7850,
                 density_source="steel, solid")
    millimetres = run(box((200, 100, 50), (100, 0, 0)), 0.001, density_kg_m3=7850,
                      density_source="steel, solid")
    assert millimetres.mass_kg == pytest.approx(metres.mass_kg, rel=1e-12)
    assert millimetres.inertia == pytest.approx(metres.inertia, rel=1e-9)
    double = run(box((0.4, 0.2, 0.1), (0.2, 0, 0)), 1.0, density_kg_m3=7850,
                 density_source="steel, solid")
    assert double.mass_kg == pytest.approx(8 * metres.mass_kg, rel=1e-12)
    for big, small in zip(double.inertia, metres.inertia, strict=True):
        assert big == pytest.approx(32 * small, rel=1e-9, abs=1e-18)


def test_open_flat_and_unrequested_meshes_give_no_inertia():
    with pytest.raises(DiagnosticError) as error:
        run(box(drop=1), mass_kg=1)
    assert error.value.diagnostics[0].code == "MASS_MESH_NOT_CLOSED"
    with pytest.raises(DiagnosticError) as error:
        estimate(box(), "p", "sha", 1.0, mass_kg=1)
    assert error.value.diagnostics[0].code == "MASS_ESTIMATE_NOT_ALLOWED"
    with pytest.raises(DiagnosticError) as error:
        run(box((1, 1, 0)), mass_kg=1)  # closed in topology, but flat
    assert error.value.diagnostics[0].code in ("MASS_VOLUME_ZERO", "MASS_MESH_NOT_CLOSED")
    for kw, code in (({}, "MASS_INPUT_MISSING"), ({"density_kg_m3": 1000}, "MASS_DENSITY_SOURCE"),
                     ({"mass_kg": -1}, "MASS_INPUT_INVALID"),
                     ({"density_kg_m3": -5, "density_source": "x"}, "MASS_DENSITY_INVALID")):
        with pytest.raises(DiagnosticError) as error:
            run(box(), **kw)
        assert error.value.diagnostics[0].code == code
    with pytest.raises(DiagnosticError) as error:
        estimate(box(), "p", "sha", math.nan, opt_in=True, mass_kg=1)
    assert error.value.diagnostics[0].code == "MASS_UNIT_MISSING"


def test_reversed_winding_is_the_same_solid_and_says_so():
    outward = run(box((0.3, 0.2, 0.1), (1, 2, 3), (0.1, 0.2, 0.3)), mass_kg=2)
    inward = run(box((0.3, 0.2, 0.1), (1, 2, 3), (0.1, 0.2, 0.3), inward=True), mass_kg=2)
    assert inward.inertia == pytest.approx(outward.inertia, abs=1e-15)
    assert inward.com_m == pytest.approx(outward.com_m)
    assert inward.winding == "inward_corrected"
    assert [d.code for d in inward.diagnostics] == ["MASS_WINDING_INWARD"]


def test_several_bodies_are_one_solid_or_separate_parts_never_guessed():
    two = joined(box((1, 1, 1), (0, 0, 0)), box((1, 1, 1), (3, 0, 0)))
    with pytest.raises(DiagnosticError) as error:
        run(two, mass_kg=2)
    assert error.value.diagnostics[0].code == "MASS_BODIES_AMBIGUOUS"
    union = run(two, mass_kg=2, bodies="union")
    assert union.com_m == pytest.approx((1.5, 0, 0))
    # Two unit cubes of 1 kg, 1.5 m either side: I_yy = 2 (1/6 + 1 * 1.5^2).
    assert union.inertia[3] == pytest.approx(2 * (1 / 6 + 1.5 ** 2), rel=1e-12)
    assert union.inertia[0] == pytest.approx(2 / 6, rel=1e-12)
    separate = run(two, mass_kg=[1.0, 3.0], bodies="separate")
    assert separate.com_m == pytest.approx((2.25, 0, 0))
    assert separate.inertia[3] == pytest.approx(4 / 6 + 1 * 2.25 ** 2 + 3 * 0.75 ** 2, rel=1e-12)
    with pytest.raises(DiagnosticError) as error:
        run(two, mass_kg=[1.0], bodies="separate")
    assert error.value.diagnostics[0].code == "MASS_INPUT_INVALID"
    overlapping = joined(box((1, 1, 1)), box((1, 1, 1), (0.5, 0, 0)))
    with pytest.raises(DiagnosticError) as error:
        run(overlapping, mass_kg=1, bodies="union")
    assert error.value.diagnostics[0].code == "MASS_BODIES_OVERLAP"
    cavity = joined(box((2, 2, 2)), box((1, 1, 1), inward=True))
    with pytest.raises(DiagnosticError) as error:
        run(cavity, mass_kg=1, bodies="union")
    assert error.value.diagnostics[0].code == "MASS_BODIES_NESTED"


def model(inertial_value=None) -> ResolvedModel:
    identity = Identity(model_revision=None, recipe_sha256=None, urdf_sha256="u",
                        assets_sha256=None, resolver="test")
    return ResolvedModel(name="m", identity=identity,
                         links=(Link(name="world"), Link(name="tool", inertial=inertial_value)),
                         joints=())


MEASURED = Inertial(mass_kg=1.2, origin=Origin(xyz=(0, 0, 0.05)),
                    inertia=(0.002, 0, 0, 0.002, 0, 0.001),
                    trace=Trace(provenance="sourced", confidence="datasheet", source="sheet"))


def test_an_estimate_sits_beside_measured_values_and_never_replaces_them_silently():
    est = run(box((0.1, 0.1, 0.1)), mass_kg=1.0)
    out = apply_to_model(model(MEASURED), "tool", est)
    tool = out.link("tool").inertial
    assert tool.mass_kg == 1.2 and tool.trace.provenance == "sourced"  # the source's value stays
    assert tool.override.trace.provenance == "estimated" and tool.override.mass_kg == 1.0
    assert "sha256:sha" in tool.override.trace.source and "Recompute" in tool.override.trace.note
    user = MEASURED.model_copy(update={"override": MEASURED.model_copy(update={
        "trace": Trace(provenance="user", confidence="measured", source="scale")})})
    with pytest.raises(DiagnosticError) as error:
        apply_to_model(model(user), "tool", est)
    assert error.value.diagnostics[0].code == "MASS_OVERRIDE_EXISTS"
    replaced = apply_to_model(model(user), "tool", est, replace=True)
    assert replaced.link("tool").inertial.override.trace.provenance == "estimated"
    empty = apply_to_model(model(), "tool", est).link("tool").inertial
    assert empty.trace.provenance == "unknown" and empty.override.mass_kg == 1.0


def test_a_rejected_estimate_leaves_the_model_as_it_was():
    est = run(box((0.1, 0.1, 0.1)), mass_kg=1.0)
    broken = est.model_copy(update={"inertia": (1.0, 0, 0, 1.0, 0, 5.0)})  # no rigid body
    before = model(MEASURED)
    with pytest.raises(DiagnosticError) as error:
        apply_to_model(before, "tool", broken)
    assert error.value.diagnostics[0].code == "INERTIAL_TRIANGLE_INEQUALITY"
    assert before.link("tool").inertial == MEASURED


def test_a_changed_mesh_makes_the_estimate_stale(tmp_path):
    est = run(box(), mass_kg=1.0)
    assert stale(est, "sha", 1.0) is None
    assert stale(est, "other", 1.0).code == "MASS_ESTIMATE_STALE"
    assert stale(est, "sha", 0.001).code == "MASS_ESTIMATE_STALE"


def test_an_up_axis_turn_is_applied_before_the_tensor():
    flat = box((0.3, 0.1, 0.05))
    plain = run(flat, mass_kg=1)
    turned = run(flat, mass_kg=1, up_axis_turn_rpy=(math.pi / 2, 0, 0))  # y becomes z
    assert turned.inertia[5] == pytest.approx(plain.inertia[3], rel=1e-9)
    assert turned.inertia[3] == pytest.approx(plain.inertia[5], rel=1e-9)


def test_the_estimate_goes_into_a_robot_definition_draft():
    from rdsa.contracts import definition as D
    from rdsa.geometry.mass import for_definition
    est = run(box((0.1, 0.2, 0.3), (0, 0, 0.15)), mass_kg=2.0)
    value, traces = for_definition(est, "tool", Transform(translation_m=(0, 0, 0.1),
                                                          rpy_rad=(0, 0, 0)))
    made, problems = D.validate({"schema": "rdsa.robot-definition", "version": "1.0",
                                 "id": "g", "kind": "end_effector", "root": "tool",
                                 "links": [{"id": "tool", "inertial": value}],
                                 "provenance": {k: v.model_dump(exclude_none=True)
                                                for k, v in traces.items()}})
    assert problems == [] and made is not None
    assert made.links[0].inertial.center_of_mass.translation_m == pytest.approx((0, 0, 0.25))
    assert made.provenance["links.tool.inertial.inertia"].provenance == "estimated"
    asked = [q.path for q in D.readiness(made, "dynamic").questions]
    assert not [p for p in asked if p and "inertial" in p], asked
