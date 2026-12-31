"""Units, fixed bases, inertia tensors and actuator assumptions per target (#251).

Every expected number here is worked out by hand from the formula of a solid box or cylinder, not
by the code under test."""
from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.model import ResolvedModel, Trace
from rdsa.export.kinematics import rpy_matrix
from rdsa.resolve import read_urdf
from rdsa.rules.physical import (
    PROFILES,
    audit,
    box_inertia,
    check_model,
    effective,
    estimate_inertial,
    merge,
    principal,
    record,
    rotate,
    tensor,
)

FIXTURES = Path(__file__).parent / "fixtures" / "physical"
PHYSICS = ("sdf", "mjcf", "isaac")
CUBE = 0.01 * (0.01 ** 2 + 0.01 ** 2) / 12  # 10 g, 10 mm: 1.6667e-7 kg m^2


def inertial(mass: float, inertia: tuple[float, ...], xyz: str = "0 0 0",
             rpy: str = "0 0 0") -> str:
    keys = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    values = " ".join(f'{k}="{v!r}"' for k, v in zip(keys, inertia, strict=True))
    return (f'<inertial><origin xyz="{xyz}" rpy="{rpy}"/><mass value="{mass!r}"/>'
            f'<inertia {values}/></inertial>')


BOX = '<visual><geometry><box size="0.01 0.01 0.01"/></geometry></visual>'


def robot(base: str = "", moving: str = "", *, world: bool = True,
          extra: str = "") -> ResolvedModel:
    """world -fixed-> base -revolute about z-> part, each link's inside given."""
    held = ('<link name="world"/><joint name="fix" type="fixed"><parent link="world"/>'
            '<child link="base"/></joint>') if world else ""
    return read_urdf(f"""<robot name="r">{held}
      <link name="base">{base}</link>
      <link name="part">{moving}</link>
      <joint name="turn" type="revolute"><parent link="base"/><child link="part"/>
        <origin xyz="0 0 0.6"/><axis xyz="0 0 1"/>
        <limit lower="-1" upper="1" effort="10" velocity="1"/></joint>{extra}</robot>""")


def codes(checks, check_id=None) -> set[str]:
    return {d.code for c in checks if check_id in (None, c.id) for d in c.diagnostics}


def status(checks, check_id: str) -> str:
    return next(c.status for c in checks if c.id == check_id)


# 1. Small values stay, a zero tensor on a moving massive link fails ------------------------


def test_a_10_g_10_mm_cube_keeps_its_inertia_and_passes_every_profile():
    assert CUBE == pytest.approx(1.6667e-7, rel=1e-4)
    model = robot(BOX, inertial(0.01, (CUBE, 0, 0, CUBE, 0, CUBE)) + BOX)
    kept = effective(model.link("part"))
    assert kept is not None and kept.inertia == (CUBE, 0.0, 0.0, CUBE, 0.0, CUBE)
    for profile in PROFILES:
        assert audit(model, profile).status == "pass", profile
    # and through JSON, as a model is handed on
    again = ResolvedModel.model_validate_json(model.model_dump_json(by_alias=True))
    assert effective(again.link("part")).inertia[0] == CUBE  # type: ignore[union-attr]
    estimate = estimate_inertial(robot(BOX, BOX), "part", shape="box", unit="mm",
                                 dimensions={"x": 10, "y": 10, "z": 10}, mass_kg=0.01,
                                 assumptions="solid cube", opt_in=True)
    assert effective(estimate.link("part")).inertia[0] == pytest.approx(  # type: ignore
        1.6667e-7, rel=1e-4)


@pytest.mark.parametrize("profile", PHYSICS)
def test_a_zero_tensor_on_a_moving_massive_link_fails(profile):
    checks = check_model(robot(BOX, inertial(2.0, (0,) * 6) + BOX), profile)
    assert status(checks, "inertia") == "fail"
    assert "INERTIAL_TENSOR_ZERO" in codes(checks, "inertia")
    assert "INERTIAL_REQUIRED" in codes(checks, "bodies")


def test_visualization_shows_a_scoped_warning_and_certifies_no_dynamics():
    found = audit(robot(BOX, inertial(2.0, (0,) * 6) + BOX), "ros_visual")
    assert found.status == "pass"  # it can be drawn
    dynamics = next(c for c in found.checks if c.id == "dynamics")
    assert dynamics.status == "not_run" and "dynamics" not in found.required
    assert {d.code: d.severity for d in dynamics.diagnostics} == {
        "INERTIAL_NOT_CERTIFIED": "info", "INERTIAL_TENSOR_ZERO": "warning"}


def test_a_zero_tensor_on_a_fixed_pedestal_is_only_a_warning():
    checks = check_model(robot(inertial(120.0, (0,) * 6) + BOX,
                               inertial(0.01, (CUBE, 0, 0, CUBE, 0, CUBE)) + BOX), "mjcf")
    assert status(checks, "inertia") == "pass"
    assert {d.severity for c in checks if c.id == "inertia" for d in c.diagnostics} == {"warning"}


# 2. Fixed and free bases, principal moments, rotated frames --------------------------------


def test_a_fixed_pedestal_and_a_free_base_need_different_things():
    arm = inertial(1.0, box_inertia(1.0, 0.1, 0.1, 0.1)) + BOX
    held = audit(robot(BOX, arm), "mjcf")
    assert held.base == "fixed" and held.status == "pass"
    assert held.body("base").role == "fixed" and held.body("base").need == "not_needed"

    loose = robot(BOX, arm, world=False)
    assert "KINEMATIC_ROOT_UNSTATED" in codes(audit(loose, "mjcf").checks, "root")
    assert audit(loose, "mjcf").status == "fail"
    assert audit(loose, "mjcf", base="fixed").status == "pass"
    floating = audit(loose, "mjcf", base="floating")
    assert floating.body("base").role == "dynamic" and floating.body("base").need == "required"
    assert "INERTIAL_REQUIRED" in codes(floating.checks, "bodies")
    # visualization does not care where the root is held
    assert audit(loose, "ros_visual").status == "pass"
    assert "KINEMATIC_ROOT_CONFLICT" in codes(audit(robot(BOX, arm), "mjcf",
                                                    base="floating").checks, "root")


def test_an_impossible_principal_moment_is_found():
    bad = robot(BOX, inertial(1.0, (1.0, 0, 0, 1.0, 0, 3.0)) + BOX)
    assert "INERTIAL_TRIANGLE_INEQUALITY" in codes(check_model(bad, "mjcf"), "inertia")
    negative = robot(BOX, inertial(1.0, (1.0, 2.0, 0, 1.0, 0, 1.0)) + BOX)  # moments -1, 1, 3
    assert "INERTIAL_NOT_POSITIVE" in codes(check_model(negative, "isaac"), "inertia")


def test_a_rotated_inertia_is_checked_by_its_principal_moments():
    box = box_inertia(2.0, 0.1, 0.2, 0.3)  # 0.021667, 0.016667, 0.008333 by hand
    turn = rpy_matrix(0.3, -0.7, 1.1)
    m = rotate(tensor(box), turn)
    full = (m[0][0], m[0][1], m[0][2], m[1][1], m[1][2], m[2][2])
    assert any(abs(v) > 1e-3 for v in (full[1], full[2], full[4]))  # really off-diagonal
    assert principal(m) == pytest.approx((2 * 0.05 / 12, 2 * 0.1 / 12, 2 * 0.13 / 12))
    as_products = robot(BOX, inertial(2.0, full) + BOX)
    as_frame = robot(BOX, inertial(2.0, box, rpy="0.3 -0.7 1.1") + BOX)
    for model in (as_products, as_frame):
        assert audit(model, "mjcf").status == "pass"
    one, two = (merge(m, ["part"], "part") for m in (as_products, as_frame))
    assert one.principal_kg_m2 == pytest.approx(two.principal_kg_m2, abs=1e-12)
    # an impossible tensor stays impossible when it is turned
    wrong = rotate(tensor((1.0, 0, 0, 1.0, 0, 3.0)), turn)
    turned = (wrong[0][0], wrong[0][1], wrong[0][2], wrong[1][1], wrong[1][2], wrong[2][2])
    assert "INERTIAL_TRIANGLE_INEQUALITY" in codes(
        check_model(robot(BOX, inertial(1.0, turned) + BOX), "sdf"), "inertia")


def test_fixed_links_merge_by_the_parallel_axis_theorem():
    """Two 1 kg cubes of 0.1 m, 0.2 m apart along x, joined by a fixed joint below the moving
    joint: about the middle, ixx = 2 * m a^2 / 6, iyy = izz = that + 2 * 1 kg * (0.1 m)^2."""
    cube = inertial(1.0, box_inertia(1.0, 0.1, 0.1, 0.1))
    model = robot(BOX, cube + BOX, extra=f"""
      <link name="tip">{cube}{BOX}</link><link name="tool"/>
      <joint name="weld" type="fixed"><parent link="part"/><child link="tip"/>
        <origin xyz="0.2 0 0" rpy="0 0 1.5707963267948966"/></joint>
      <joint name="tcp" type="fixed"><parent link="tip"/><child link="tool"/></joint>""")
    found = audit(model, "mjcf")
    group = next(g for g in found.groups if g.anchor == "part")
    own = 2 * 1.0 * (0.01 + 0.01) / 12
    assert group.mass_kg == 2.0 and group.centre_m == pytest.approx((0.1, 0, 0))
    assert group.principal_kg_m2 == pytest.approx((own, own + 0.02, own + 0.02))
    assert found.body("tool").role == "frame" and found.body("tool").need == "merged"
    assert found.body("tip").group == "part"


def test_a_massless_shape_in_a_heavy_group_is_named_but_does_not_block():
    cube = inertial(1.0, box_inertia(1.0, 0.1, 0.1, 0.1))
    model = robot(BOX, cube + BOX, extra=f"""<link name="cover">{BOX}</link>
      <joint name="weld" type="fixed"><parent link="part"/><child link="cover"/></joint>""")
    checks = check_model(model, "mjcf")
    assert status(checks, "bodies") == "pass"
    assert "INERTIAL_MISSING" in codes(checks, "bodies")


# Units, joints, mimic ----------------------------------------------------------------------


def test_values_in_grams_or_millimetres_are_warned_about_not_changed():
    grams = robot(BOX, inertial(4000.0, box_inertia(4.0, 0.1, 0.1, 0.1)) + BOX)
    found = [d for c in check_model(grams, "mjcf") if c.id == "units" for d in c.diagnostics]
    assert [d.code for d in found] == ["INERTIAL_UNIT_SUSPECT"]
    assert found[0].severity == "warning" and found[0].observed > 1e10  # kg/m^3
    assert effective(grams.link("part")).mass_kg == 4000.0  # type: ignore[union-attr]
    heavy = robot(BOX, inertial(120000.0, box_inertia(120000.0, 1, 1, 1)) + BOX)
    assert "INERTIAL_UNIT_SUSPECT" in codes(check_model(heavy, "sdf"), "units")


def test_joint_ranges_and_mimic_coupling_are_checked():
    cube = inertial(0.01, (CUBE, 0, 0, CUBE, 0, CUBE)) + BOX
    model = robot(BOX, cube, extra=f"""
      <link name="a">{cube}</link><link name="b">{cube}</link><link name="c">{cube}</link>
      <joint name="inverted" type="prismatic"><parent link="part"/><child link="a"/>
        <axis xyz="1 0 0"/><limit lower="0.1" upper="0" effort="1" velocity="1"/></joint>
      <joint name="follow" type="revolute"><parent link="part"/><child link="b"/>
        <axis xyz="0 0 1"/><limit lower="-0.5" upper="0.5" effort="1" velocity="1"/>
        <mimic joint="turn" multiplier="1"/></joint>
      <joint name="ghost" type="revolute"><parent link="part"/><child link="c"/>
        <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/>
        <mimic joint="nowhere"/></joint>""")
    checks = check_model(model, "mjcf")
    assert codes(checks, "joints") == {"JOINT_LIMIT_INVERTED"}
    assert codes(checks, "mimic") == {"JOINT_MIMIC_RANGE", "JOINT_MIMIC_UNKNOWN"}
    assert status(checks, "mimic") == "fail"


# 3. Estimates only when asked, and kept apart from unknowns --------------------------------


def test_an_estimate_needs_consent_a_basis_and_assumptions():
    model = robot(BOX, BOX)
    base = dict(shape="box", dimensions={"x": 0.1, "y": 0.1, "z": 0.1}, assumptions="solid")
    with pytest.raises(DiagnosticError, match="ESTIMATE_NOT_ALLOWED"):
        estimate_inertial(model, "part", mass_kg=1.0, **base)  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError, match="ESTIMATE_DENSITY"):
        estimate_inertial(model, "part", density_kg_m3=2700, opt_in=True,
                          **base)  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError, match="ESTIMATE_MASS"):
        estimate_inertial(model, "part", opt_in=True, **base)  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError, match="ESTIMATE_ASSUMPTIONS"):
        estimate_inertial(model, "part", mass_kg=1.0, opt_in=True,
                          **{**base, "assumptions": " "})  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError, match="ESTIMATE_DIMENSIONS"):
        estimate_inertial(model, "part", mass_kg=1.0, opt_in=True,
                          **{**base, "dimensions": {"x": 1}})  # type: ignore[arg-type]
    with pytest.raises(DiagnosticError, match="ESTIMATE_UNIT"):
        estimate_inertial(model, "part", mass_kg=1.0, opt_in=True, unit="in",
                          **base)  # type: ignore[arg-type]


def test_a_cylinder_estimate_from_a_justified_density_in_millimetres():
    """Aluminium, 2700 kg/m^3, r = 50 mm, l = 200 mm: m = 2700 pi 0.05^2 0.2 = 4.2412 kg,
    izz = m r^2 / 2 = 0.0053014, ixx = m (3 r^2 + l^2) / 12 = 0.016789."""
    model = estimate_inertial(robot(BOX, BOX), "part", shape="cylinder", unit="mm",
                              dimensions={"radius": 50, "length": 200}, density_kg_m3=2700,
                              justification="solid aluminium bar", opt_in=True,
                              assumptions="full, uniform, axis along z of the link")
    value = effective(model.link("part"))
    assert value is not None and value.trace.provenance == "estimated"
    assert value.mass_kg == pytest.approx(4.2412, rel=1e-4)
    assert value.inertia[5] == pytest.approx(0.0053014, rel=1e-4)
    assert value.inertia[0] == pytest.approx(0.016789, rel=1e-4)
    assert "2700" in (value.trace.source or "") and "mm" in (value.trace.source or "")
    in_metres = estimate_inertial(robot(BOX, BOX), "part", shape="cylinder",
                                  dimensions={"radius": 0.05, "length": 0.2},
                                  density_kg_m3=2700, justification="solid aluminium bar",
                                  assumptions="full", opt_in=True)
    assert effective(in_metres.link("part")).inertia == pytest.approx(  # type: ignore
        value.inertia)


def test_unknown_and_estimated_stay_apart_after_export(tmp_path):
    model = read_urdf((FIXTURES / "gp110.urdf").read_text())
    model = estimate_inertial(model, "link_6", shape="cylinder", mass_kg=5.0,
                              dimensions={"radius": 0.08, "length": 0.2},
                              assumptions="flange disc, rough", opt_in=True)
    written = tmp_path / "physical.json"
    written.write_text(json.dumps(record(model)))
    links = json.loads(written.read_text())["links"]
    assert links["link_6"]["provenance"] == "estimated"
    assert links["link_6"]["source"] is None  # the vendor had none; the estimate is not it
    assert links["link_6"]["effective"]["trace"]["note"] == "flange disc, rough"
    assert links["link_5"] == {"source": None, "effective": None, "provenance": "unknown"}
    found = audit(model, "mjcf")
    assert found.body("link_6").provenance == "estimated" and found.body("link_6").overridden
    assert found.body("link_5").state == "missing"
    assert "INERTIAL_ESTIMATED" in codes(found.checks, "provenance")


def test_a_user_value_and_a_source_value_are_kept_side_by_side():
    model = robot(BOX, inertial(1.0, box_inertia(1.0, 0.1, 0.1, 0.1)) + BOX)
    model = estimate_inertial(model, "part", shape="box", mass_kg=2.0,
                              dimensions={"x": 0.1, "y": 0.1, "z": 0.1}, assumptions="heavier",
                              opt_in=True)
    links = record(model)["links"]
    assert links["part"]["source"]["mass_kg"] == 1.0
    assert links["part"]["effective"]["mass_kg"] == 2.0


def test_drives_are_never_made_up():
    model = robot(BOX, inertial(0.01, (CUBE, 0, 0, CUBE, 0, CUBE)) + BOX)
    assert status(check_model(model, "mjcf"), "actuators") == "not_run"
    driven = audit(model, "mjcf", actuated=True)
    assert "actuators" in driven.required and driven.status == "unknown"
    assert "JOINT_DRIVE_GAINS_UNKNOWN" in codes(driven.checks, "actuators")
    slack = read_urdf("""<robot name="r"><link name="world"/>
      <link name="p"/><joint name="j" type="continuous"><parent link="world"/>
      <child link="p"/><axis xyz="0 0 1"/></joint></robot>""")
    assert "JOINT_DRIVE_LIMIT_MISSING" in codes(audit(slack, "isaac", actuated=True).checks)


# The vendor model with missing fields, per profile -------------------------------------------


EXPECTED = {  # link: (role, need under a physics profile)
    "world": ("world", "not_needed"), "base_link": ("fixed", "not_needed"),
    "base": ("frame", "not_needed"), "flange": ("frame", "merged"),
    "tool0": ("frame", "merged"),
    **{f"link_{i}": ("dynamic", "required") for i in range(1, 7)},
}


@pytest.mark.parametrize("profile", sorted(PROFILES))
def test_the_gp110_is_classified_per_profile(profile):
    model = read_urdf((FIXTURES / "gp110.urdf").read_text())
    found = audit(model, profile)
    physics = PROFILES[profile].dynamics
    got = {b.link: (b.role, b.need) for b in found.bodies}
    assert got == {link: (role, need if physics else "not_needed")
                   for link, (role, need) in EXPECTED.items()}
    assert all(b.state == "missing" for b in found.bodies)
    if physics:
        assert found.status == "fail"
        required = [d for c in found.checks if c.id == "bodies" for d in c.diagnostics
                    if d.code == "INERTIAL_REQUIRED"]
        assert sorted(d.entity for d in required) == [f"link_{i}" for i in range(1, 7)]
        assert all(PROFILES[profile].missing in d.message for d in required)
    else:
        assert found.status == "pass"
        assert status(found.checks, "dynamics") == "not_run"


def test_the_gp110_passes_once_each_moving_link_has_an_estimate():
    model = read_urdf((FIXTURES / "gp110.urdf").read_text())
    for i in range(1, 7):
        model = estimate_inertial(model, f"link_{i}", shape="box", mass_kg=50.0,
                                  dimensions={"x": 0.3, "y": 0.3, "z": 0.3},
                                  assumptions="rough block per link", opt_in=True)
    found = audit(model, "mjcf")
    assert found.status == "pass"
    assert len([d for c in found.checks for d in c.diagnostics
                if d.code == "INERTIAL_ESTIMATED"]) == 6


def test_a_placeholder_on_a_moving_link_is_named():
    model = robot(BOX, inertial(1.0, box_inertia(1.0, 0.1, 0.1, 0.1)) + BOX)
    link = model.link("part")
    nominal = link.inertial.model_copy(update={"trace": Trace(  # type: ignore[union-attr]
        provenance="sourced", confidence="nominal", note="a stand-in")})
    model = model.model_copy(update={"links": tuple(
        x.model_copy(update={"inertial": nominal}) if x.name == "part" else x
        for x in model.links)})
    assert "INERTIAL_NOMINAL" in codes(check_model(model, "isaac"), "provenance")


def test_an_unknown_profile_is_refused():
    with pytest.raises(DiagnosticError, match="TARGET_PROFILE_UNKNOWN"):
        audit(robot(), "gazebo_classic")
    assert math.isfinite(CUBE)
