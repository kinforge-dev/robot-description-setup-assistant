"""The Isaac Lab configuration target (#259) without Isaac Lab: groups, provenance, the module,
the CPU check against the stage, and the judgement of runner results with a fake runner."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob, Registry

pytest.importorskip("pxr")

import usd_fixture
from rdsa.targets import isaac_lab
from test_isaac import DRIVES, fake, good_result  # noqa: F401  (fake is a fixture)

ACTUATORS = {
    "arm": {"joints": ["shoulder", "elbow"], "policy": "actuated", "stiffness": 800.0,
            "damping": 40.0},
    "gripper": {"joints": ["finger_a_joint"], "policy": "passive"},
}


@pytest.fixture
def model():
    return read_urdf(usd_fixture.ARM, name="arm")


@pytest.fixture
def registry(monkeypatch):
    usd_fixture.install(monkeypatch)
    registry = Registry()
    registry.register(isaac_lab.isaac_lab_cfg())
    return registry


def export(registry, model, tmp_path, actuators=None, **given):
    options = registry.options("isaac_lab_cfg", {
        "isaac": {"drives": DRIVES}, "actuators": actuators or ACTUATORS, **given})
    out = tmp_path / "out"
    out.mkdir()
    output = registry.get("isaac_lab_cfg").export(ExportJob(
        model=model, options=options, destination=out, source=usd_fixture.source()))
    return output, out / "arm_isaac_lab", options


def test_groups_find_every_mistake(model):
    spec = {
        "a": isaac_lab.Actuators(joints=("shoulder", "elbow"), policy="actuated", stiffness=1,
                                 damping=1),
        "b": isaac_lab.Actuators(joints=("elbow", "nothing_.*"), policy="passive"),
        "c": isaac_lab.Actuators(joints=("finger_b_joint",), policy="passive"),
    }
    owner, problems = isaac_lab.groups(model, spec)
    codes = {(p.code, p.entity) for p in problems}
    assert ("TARGET_ACTUATOR_OVERLAP", "elbow") in codes
    assert ("TARGET_ACTUATOR_UNMATCHED", "b") in codes
    assert ("TARGET_ACTUATOR_NOT_ACTIVE", "finger_b_joint") in codes
    assert ("TARGET_ACTUATOR_MISSING", "finger_a_joint") in codes


def test_unknown_gains_are_refused(registry):
    for bad in ({"joints": ["shoulder"], "policy": "actuated"},
                {"joints": ["shoulder"], "policy": "actuated", "damping": 1},
                {"joints": ["shoulder"], "policy": "passive", "stiffness": 3}):
        with pytest.raises(DiagnosticError) as error:
            registry.options("isaac_lab_cfg", {"actuators": {"g": bad}})
        assert error.value.diagnostics[0].code == "TARGET_OPTIONS_INVALID"
    with pytest.raises(DiagnosticError):
        registry.options("isaac_lab_cfg", {"isaac_lab_version": "2.2"})


def test_an_initial_state_outside_the_limits_must_come_from_the_caller(registry, tmp_path):
    shifted = read_urdf(usd_fixture.ARM.replace('lower="-2" upper="2"', 'lower="0.5" upper="2"'),
                        name="arm")
    with pytest.raises(DiagnosticError) as error:
        export(registry, shifted, tmp_path)
    assert [(d.code, d.entity) for d in error.value.diagnostics] == [
        ("TARGET_INIT_OUTSIDE_LIMITS", "elbow")]
    other = tmp_path / "again"
    other.mkdir()
    _, folder, _ = export(registry, shifted, other, init_state={"joint_pos": {"elbow": 1.0}})
    record = json.loads((folder / "isaac_lab.json").read_text())
    assert record["init_state"]["joint_pos"]["elbow"] == {"value": 1.0, "source": "caller"}
    assert record["init_state"]["joint_pos"]["shoulder"]["source"] == "rdsa: zero"


def test_export_records_the_mapping_and_provenance(registry, model, tmp_path):
    output, folder, _ = export(registry, model, tmp_path)
    assert output.entry == "arm_isaac_lab/arm_cfg.py"
    record = json.loads((folder / "isaac_lab.json").read_text())
    assert record["runtime_pair"] == {"isaac_sim": "6.2.0", "isaac_lab": "3.0"}
    assert record["prim_path"] == "{ENV_REGEX_NS}/Robot"
    assert record["actuators"]["arm"]["dofs"] == ["elbow", "shoulder"]
    assert record["actuators"]["gripper"]["dofs"] == ["finger_a_joint"]
    assert record["actuators"]["arm"]["stiffness"] == {"value": 800.0, "source": "caller"}
    assert record["actuators"]["arm"]["effort_limit"] == {
        "value": {"elbow": 50.0, "shoulder": 100.0}, "source": "model"}
    assert record["actuators"]["gripper"]["stiffness"]["source"] == "rdsa: passive"
    assert record["joints"]["finger_b_joint"]["mimic"] == "finger_a_joint"
    from rdsa.contracts.evidence import identify
    assert record["usd"]["digest"] == identify(folder.parent / "arm").digest


def test_the_module_compiles_and_checks_its_digest(registry, model, tmp_path):
    _, folder, _ = export(registry, model, tmp_path)
    fake_lab = tmp_path / "fakelab"
    for name in ("isaaclab/__init__.py", "isaaclab/sim.py", "isaaclab/actuators.py",
                 "isaaclab/assets.py"):
        path = fake_lab / name
        path.parent.mkdir(parents=True, exist_ok=True)
    (fake_lab / "isaaclab/__init__.py").write_text("")
    (fake_lab / "isaaclab/sim.py").write_text(
        "class UsdFileCfg:\n    def __init__(self, **k): self.__dict__.update(k)\n")
    (fake_lab / "isaaclab/actuators.py").write_text(
        "class ImplicitActuatorCfg:\n    def __init__(self, **k): self.__dict__.update(k)\n")
    (fake_lab / "isaaclab/assets.py").write_text(
        "class ArticulationCfg:\n    def __init__(self, **k): self.__dict__.update(k)\n"
        "    class InitialStateCfg:\n        def __init__(self, **k): self.__dict__.update(k)\n")
    load = ("import importlib.util, sys; s = importlib.util.spec_from_file_location('c', "
            f"{str(folder / 'arm_cfg.py')!r}); m = importlib.util.module_from_spec(s); "
            "s.loader.exec_module(m); c = m.ROBOT_CFG; "
            "print(c.prim_path, sorted(c.actuators), c.actuators['arm'].stiffness, "
            "c.init_state.joint_pos['shoulder'])")
    env = {"PYTHONPATH": str(fake_lab)}
    ok = subprocess.run([sys.executable, "-c", load], capture_output=True, text=True, env=env,
                        check=False)
    assert ok.stdout.split() == ["{ENV_REGEX_NS}/Robot", "['arm',", "'gripper']", "800.0",
                                 "0.0"], ok.stderr
    (folder.parent / "arm" / "names.json").write_text("{}")
    changed = subprocess.run([sys.executable, "-c", load], capture_output=True, text=True,
                             env=env, check=False)
    assert changed.returncode != 0 and "is not the USD" in changed.stderr


def test_config_check_passes_and_finds_a_changed_usd(registry, model, tmp_path):
    _, folder, options = export(registry, model, tmp_path)
    checks = isaac_lab.lab_verify(folder.parent, "config", options)
    assert [(c.id, c.status) for c in checks] == [("isaac_lab_config", "pass")]
    with (folder.parent / "arm" / "arm.usda").open("a") as stream:
        stream.write("\n")
    check = isaac_lab.config_check(folder)
    assert check.status == "fail" and check.diagnostics[0].code == "ARTIFACT_CHANGED"


def test_config_check_finds_an_edited_record(registry, model, tmp_path):
    _, folder, _ = export(registry, model, tmp_path)
    record = json.loads((folder / "isaac_lab.json").read_text())
    record["actuators"]["arm"]["joints_expr"] = ["shoulder"]
    record["actuators"]["gripper"]["joints_expr"].append("shoulder")
    record["runtime_pair"]["isaac_lab"] = "2.2"
    (folder / "isaac_lab.json").write_text(json.dumps(record))
    codes = {d.code for d in isaac_lab.config_check(folder).diagnostics}
    assert {"TARGET_ACTUATOR_MISSING", "TARGET_ACTUATOR_OVERLAP",
            "RUNTIME_ISAAC_PAIR_MISMATCH"} <= codes


def test_runtime_is_not_run_without_isaac(registry, model, tmp_path, monkeypatch):
    monkeypatch.delenv("RDSA_ISAAC_SIM_PYTHON", raising=False)
    monkeypatch.delenv("ISAAC_PATH", raising=False)
    monkeypatch.delenv("RDSA_ISAAC_FAKE_GPU", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    _, folder, options = export(registry, model, tmp_path)
    checks = isaac_lab.lab_verify(folder, "runtime", options)
    assert [(c.id, c.status) for c in checks] == [
        ("isaac_lab_config", "pass"), ("isaac_stage", "pass"), ("isaac_runtime", "not_run"),
        ("isaac_lab_runtime", "not_run")]
    caps = registry.capabilities()[0]
    assert caps["verify"]["config"]["available"] and not caps["verify"]["runtime"]["available"]


def test_another_isaac_lab_is_not_run(monkeypatch, fake):  # noqa: F811
    from rdsa.verify import isaac_lab as host

    monkeypatch.setenv("RDSA_ISAAC_LAB_VERSION", "2.2.1")
    found = host.probe(deep=True)
    assert [d.code for d in found.missing] == ["RUNTIME_ISAAC_PAIR_MISMATCH"]
    monkeypatch.setenv("RDSA_ISAAC_LAB_VERSION", "3.0.2")
    assert host.probe(deep=True).available
    # Listing capabilities starts no program: the Isaac Sim version stays unread.
    assert "RUNTIME_ISAAC_SIM_UNPROBED" in {d.code for d in host.probe().missing}


def test_lab_release_is_the_checkout_version_not_the_package(tmp_path, monkeypatch):
    # Lab v3.0.0 installs its isaaclab package as 28.0.0; the release is the checkout's VERSION.
    from rdsa.verify import isaac_lab as host

    checkout = tmp_path / "IsaacLab"
    package = checkout / "source" / "isaaclab" / "isaaclab"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("raise SystemExit('not imported')\n")
    (checkout / "VERSION").write_text("3.0.0\n")
    (checkout / "isaaclab.sh").write_text("#!/bin/sh\n")
    meta = tmp_path / "site" / "isaaclab-28.0.0.dist-info"
    meta.mkdir(parents=True)
    (meta / "METADATA").write_text("Metadata-Version: 2.1\nName: isaaclab\nVersion: 28.0.0\n")
    monkeypatch.delenv("RDSA_ISAAC_LAB_VERSION", raising=False)
    monkeypatch.setenv("PYTHONPATH", f"{checkout / 'source' / 'isaaclab'}:{tmp_path / 'site'}")
    assert host.lab_version(Path(sys.executable)) == "3.0.0"
    (checkout / "VERSION").unlink()
    assert host.lab_version(Path(sys.executable)) == "28.0.0"
    assert host.lab_version(Path(sys.executable), deep=False) is None


def lab_result(record: dict, **change) -> dict:
    names = sorted(record["joints"])
    zero = [0.0] * len(names)
    moved = [0.3 if n == "shoulder" else 0.0 for n in names]
    return {"same_identity": True, "versions": {"isaac_lab": "3.0.0", "isaac_sim": "6.2.0"},
            "prim_paths": ["/World/envs/env_0/Robot", "/World/envs/env_1/Robot"],
            "joint_names": names, "reset_ok": True, "resets": [[zero, zero], [zero, zero]],
            "after": [zero, moved], "input": {"shoulder": 0.3}, "steps": 120} | change


def run_lab(registry, model, tmp_path, fake, monkeypatch, **change):  # noqa: F811
    monkeypatch.setenv("RDSA_ISAAC_LAB_VERSION", "3.0.0")
    _, folder, options = export(registry, model, tmp_path)
    fake(good_result(folder.parent / "arm"))
    record = json.loads((folder / "isaac_lab.json").read_text())
    fake(lab_result(record, **change), lab=True)
    return isaac_lab.lab_verify(folder, "runtime", options)


def test_a_good_lab_run_passes(registry, model, tmp_path, fake, monkeypatch):  # noqa: F811
    checks = run_lab(registry, model, tmp_path, fake, monkeypatch)
    assert [c.status for c in checks] == ["pass"] * 4, [c.diagnostics for c in checks]
    assert not Path((tmp_path / "seen").read_text()).exists()


def test_clones_that_share_state_fail(registry, model, tmp_path, fake, monkeypatch):  # noqa: F811
    names = ["elbow", "finger_a_joint", "finger_b_joint", "shoulder"]  # sorted
    moved = [0.3 if n == "shoulder" else 0.0 for n in names]
    checks = run_lab(registry, model, tmp_path, fake, monkeypatch, after=[moved, moved])
    assert [d.code for d in checks[-1].diagnostics] == ["JOB_CLONES_NOT_ISOLATED"]


def test_lab_failures_are_named(registry, model, tmp_path, fake, monkeypatch):  # noqa: F811
    nan = float("nan")
    checks = run_lab(registry, model, tmp_path, fake, monkeypatch,
                     prim_paths=["/World/Robot", "/World/Robot"],
                     resets=[[[0.0, 0, 0, 0], [0, 0, 0, 0]], [[0.1, 0, 0, 0], [0, 0, 0, 0]]],
                     after=[[nan, 0, 0, 0], [0, 0, 0, 0]])
    assert [d.code for d in checks[-1].diagnostics] == [
        "JOB_CLONES_NOT_DISTINCT", "JOB_INIT_NOT_DETERMINISTIC", "JOINT_STATE_NONFINITE"]


def test_a_failed_reset_and_a_foreign_result(registry, model, tmp_path, fake,  # noqa: F811
                                             monkeypatch):
    checks = run_lab(registry, model, tmp_path, fake, monkeypatch, reset_ok=False, resets=[],
                     reset_error="PhysX: articulation invalid")
    assert "JOB_RESET_FAILED" in {d.code for d in checks[-1].diagnostics}
    other = tmp_path / "other"
    other.mkdir()
    checks = run_lab(registry, model, other, fake, monkeypatch, same_identity=False,
                     job_id="old", digest="sha256:0")
    assert checks[-1].diagnostics[0].code == "JOB_RESULT_MISMATCH"


def test_no_lab_run_without_a_passed_isaac_run(registry, model, tmp_path, fake,  # noqa: F811
                                               monkeypatch):
    monkeypatch.setenv("RDSA_ISAAC_LAB_VERSION", "3.0.0")
    _, folder, options = export(registry, model, tmp_path)
    result = good_result(folder.parent / "arm", drift=0.5)
    fake(result)
    checks = isaac_lab.lab_verify(folder, "runtime", options)
    assert [c.status for c in checks] == ["pass", "pass", "fail", "not_run"]


def test_the_lab_runner_imports_nothing_of_rdsa():
    from rdsa.verify import isaac_lab as host

    source = Path(host.RUNNER).read_text()
    assert "from rdsa" not in source and "import rdsa" not in source
    compile(source, "isaac_lab_runner.py", "exec")
