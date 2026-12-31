"""PyBullet profile of the portable URDF bundle (#260): the analytic fixture of the simulator
tests, with its mimic finger, bundled as rdsa.export.portable writes it and loaded from a moved
copy. The PyBullet half needs pybullet (RDSA_PYBULLET_PYTHON, or this Python); CI runs it in
the job gazebo-models, in a Python 3.11 of its own."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import overall
from rdsa.export.portable import License, portable_bundle
from rdsa.verify import pybullet_bundle
from sim_fixture import URDF, cube_stl

pybullet = pytest.mark.skipif(pybullet_bundle.python() is None,
                              reason="PyBullet is not installed (RDSA_PYBULLET_PYTHON)")


def bundle_of(tmp_path: Path, urdf: str = URDF) -> Path:
    source = tmp_path / "source"
    (source / "meshes").mkdir(parents=True)
    (source / "meshes" / "cube_mm.stl").write_bytes(cube_stl())
    (source / "LICENSE").write_text("BSD")
    text = urdf.replace('filename="meshes/', 'filename="package://fixture_parts/meshes/')
    bundle = portable_bundle(
        text, "fixture", resolve=lambda package, relative: source / relative,
        licenses=lambda package, file: License(True, "BSD", (("fixture_parts/LICENSE",
                                                              source / "LICENSE"),)))
    assert bundle.complete, bundle.diagnostics
    return bundle.write(tmp_path / "made")


def statuses(checks):
    return {check.id: check.status for check in checks}


def test_without_pybullet_the_runtime_checks_are_not_run(tmp_path, monkeypatch):
    folder = bundle_of(tmp_path)
    monkeypatch.setenv("RDSA_PYBULLET_PYTHON", str(tmp_path / "nothing"))
    checks = pybullet_bundle.verify(folder)
    assert statuses(checks) == {"portable_bundle": "pass", **dict.fromkeys(
        pybullet_bundle.CHECKS[1:], "not_run")}
    assert pybullet_bundle.runtime()[0].version is None
    with pytest.raises(ValueError):
        pybullet_bundle.verify(folder, "static")
    empty = pybullet_bundle.verify(tmp_path)  # no bundle.json here
    assert statuses(empty)["pybullet_load"] == "not_run"


def test_the_bundle_target_lists_the_level(tmp_path, monkeypatch):
    from rdsa.targets.builtin import default_registry

    target = default_registry().get("urdf_bundle")
    assert set(target.verifier.levels) == {"static", "pybullet"}
    monkeypatch.setenv("RDSA_PYBULLET_PYTHON", str(tmp_path / "nothing"))
    assert target.verifier.probe("pybullet").available is False
    assert target.verifier.probe("static").available is True


@pybullet
def test_the_moved_bundle_loads_and_matches_the_urdf(tmp_path):
    folder = bundle_of(tmp_path)
    moved = tmp_path / "elsewhere" / "fixture"
    shutil.copytree(folder, moved)
    shutil.rmtree(tmp_path / "source")
    shutil.rmtree(folder)
    report: dict = {}
    checks = pybullet_bundle.verify(moved, report=report)
    found = statuses(checks)
    assert {k: v for k, v in found.items() if k != "pybullet_dynamics"} == dict.fromkeys(
        pybullet_bundle.CHECKS[:-1], "pass"), checks
    # The spacer and the TCP have no inertial: PyBullet's 1 kg on the TCP moves with the arm.
    dynamics = next(c for c in checks if c.id == "pybullet_dynamics")
    assert dynamics.status == "fail" and dynamics.required is False
    assert {d.entity for d in dynamics.diagnostics} == {"tcp"}
    assert overall(checks) == "pass"
    features = {(loss["feature"], loss["source_entity"]) for loss in report["losses"]}
    assert ("joint.mimic", "finger_b_joint") in features
    assert ("inertial.default", "spacer") in features
    load = next(c for c in checks if c.id == "pybullet_load")
    assert "MIMIC_NOT_SUPPORTED" in {d.code for d in load.diagnostics}
    assert report["urdf_digest"] in load.summary.replace("...", "") or \
        load.summary.split(" loaded ")[1].startswith(report["urdf_digest"][:19])
    assert report["flags"]["names"] == list(pybullet_bundle.FLAGS)
    assert report["parity"]["worst"]["position_m"] < 1e-6
    table = report["inventory"]["joints"]
    assert table["shoulder"]["axis"] == pytest.approx([0, -1, 0], abs=1e-6)  # float32 inside
    assert table["slide"]["type"] == "prismatic" and table["slide"]["upper"] == 0.1


@pybullet
def test_a_reversed_axis_and_a_wrong_limit_are_named(tmp_path):
    folder = bundle_of(tmp_path)
    urdf = folder / "fixture.urdf"
    text = urdf.read_text()
    # PyBullet loads a wrong file; the verifier compares it with the right one.
    wrong = text.replace('<axis xyz="0 -1 0"/>', '<axis xyz="0 1 0"/>').replace(
        'lower="0" upper="0.1"', 'lower="0" upper="0.2"')
    urdf.write_text(wrong)
    report: dict = {}
    checks = pybullet_bundle.verify(folder, report=report)
    # Against the file it loaded, PyBullet agrees: the bundle is what is verified.
    assert statuses(checks)["pybullet_joints"] == "pass"
    assert statuses(checks)["pybullet_poses"] == "pass"
    # Against the right model, the same run names the reversed joint.
    from rdsa.verify.parity import compare_runtime

    parity = compare_runtime(text, "pybullet",
                             pybullet_bundle.pose_function(report["result"]))
    assert parity.status == "fail"
    assert ("JOINT_DIRECTION_REVERSED", "shoulder") in {(d.code, d.entity)
                                                       for d in parity.check.diagnostics}


@pybullet
def test_a_missing_mesh_is_named_before_and_by_pybullet(tmp_path):
    folder = bundle_of(tmp_path)
    next((folder / "meshes").rglob("*.stl")).unlink()
    checks = pybullet_bundle.verify(folder)
    found = statuses(checks)
    assert found["portable_bundle"] == "fail"
    assert overall(checks) == "fail"


@pybullet
def test_a_floating_base_falls_and_a_timeout_stops_the_run(tmp_path):
    folder = bundle_of(tmp_path)
    no_world = URDF.replace('<link name="world"/>', "").replace(
        '<joint name="pedestal_joint" type="fixed"><parent link="world"/><child '
        'link="pedestal"/>\n  </joint>', "")
    floating = bundle_of(tmp_path / "f", urdf=no_world)
    checks = pybullet_bundle.verify(floating, base="floating")
    assert statuses(checks)["pybullet_smoke"] == "pass", checks
    stopped = pybullet_bundle.verify(folder, timeout_s=0.01)
    load = next(c for c in stopped if c.id == "pybullet_load")
    assert load.status == "fail" and "did not finish" in load.diagnostics[0].message
    assert json.loads((folder / "bundle.json").read_text())["complete"] is True


@pybullet
def test_what_pybullet_loaded_differently_is_named(tmp_path):
    """The checks of the joint table, the base and the run, on a real result changed after."""
    import copy

    from rdsa.export.kinematics import joints_of

    folder = bundle_of(tmp_path)
    report: dict = {}
    pybullet_bundle.verify(folder, report=report)
    result = report["result"]
    facts = pybullet_bundle._urdf_facts(URDF)
    changed = copy.deepcopy(result)
    joints = changed["inventory"]["joints"]
    joints["shoulder"]["axis"] = [0, 0, 1]
    joints["slide"]["upper"] = 0.5
    joints["finger_a_joint"]["type"] = "prismatic"
    del joints["tcp_joint"]
    del changed["inventory"]["links"]["tcp"]
    changed["inventory"]["base"] = "pedestal"
    table = pybullet_bundle._joints(changed, joints_of(URDF), facts)
    assert {(d.code, d.entity) for d in table.diagnostics} == {
        ("JOINT_AXIS_MISMATCH", "shoulder"), ("JOINT_LIMIT_MISMATCH", "slide"),
        ("JOINT_TYPE_MISMATCH", "finger_a_joint")}
    load = pybullet_bundle._load(changed, "b3Warning: failed to load mesh x.stl", facts, True,
                                 "sha256:0", [], URDF)
    assert {"ROOT_MISMATCH", "JOINT_MISSING", "FRAME_MISSING", "MESH_NOT_LOADED"} <= {
        d.code for d in load.diagnostics}
    sim = copy.deepcopy(result)
    sim["simulation"]["end"]["links"]["world"] = [0, 0, -1, 0, 0, 0, 1]
    sim["simulation"]["end"]["positions"]["finger_a_joint"] = \
        sim["simulation"]["start"]["positions"]["finger_a_joint"]
    sim["simulation"]["finite"] = False
    smoke = pybullet_bundle._smoke(sim, fixed=True)
    assert {"MOUNT_MOVED", "JOINT_DID_NOT_MOVE", "SIMULATION_NOT_FINITE"} <= {
        d.code for d in smoke.diagnostics}
    still = pybullet_bundle._smoke(result, fixed=False)
    assert "FLOATING_ROOT_STILL" in {d.code for d in still.diagnostics}
    assert pybullet_bundle._smoke({"inventory": {}}, fixed=True).status == "fail"
    held = copy.deepcopy(result)
    row = next(r for r in held["kinematics"]["rows"] if not r["label"].startswith("mirror"))
    row["positions"]["slide"] = row["commanded"]["slide"] + 0.01
    from rdsa.contracts.diagnostics import Check

    assert pybullet_bundle._held(Check(id="x", status="pass"), held).status == "fail"
    with pytest.raises(LookupError):
        pybullet_bundle.pose_function(result)({"shoulder": 1.2345})
