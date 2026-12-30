"""The target registry and loss reports (#238). Needs no ROS."""
from __future__ import annotations

import pytest
from rdsa.contracts.diagnostics import Check, DiagnosticError
from rdsa.contracts.evidence import Runtime
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob, ExportOutput, Options, Probe, Registry, Target, Verifier
from rdsa.targets.builtin import default_registry
from test_resolve import LOOP

MIMIC = """<robot name="hand">
  <link name="base"/><link name="a"/><link name="b"/>
  <joint name="ja" type="prismatic"><parent link="base"/><child link="a"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.02" effort="1" velocity="1"/></joint>
  <joint name="jb" type="prismatic"><parent link="base"/><child link="b"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.02" effort="1" velocity="1"/><mimic joint="ja"/></joint>
</robot>"""


class SketchOptions(Options):
    scale: float = 1.0


def sketch(support=None, probe=None, verifier=None) -> Target:
    """A test target that lives only here: registering it touches no MCP or HTTP code."""
    def export(job: ExportJob) -> ExportOutput:
        (job.destination / "model.txt").write_text(job.model.name)
        return ExportOutput(files=("model.txt",))

    return Target(id="sketch", format="text", title="Sketch", version="sketch/1",
                  target_version="1", options=SketchOptions,
                  support=support or {"joint.mimic": "approximated", "joint.*": "preserved"},
                  export=export, probe=probe or (lambda: Probe(available=True)),
                  verifier=verifier,
                  notes={"joint.mimic": "the mimic joint becomes an independent joint"})


def test_a_target_registers_without_other_code():
    registry = Registry()
    registry.register(sketch())
    assert registry.ids() == ["sketch"]
    with pytest.raises(DiagnosticError) as error:
        registry.register(sketch())
    assert error.value.diagnostics[0].code == "TARGET_DUPLICATE"
    with pytest.raises(DiagnosticError) as error:
        registry.get("mujoco")
    assert error.value.diagnostics[0].code == "TARGET_UNKNOWN"
    assert error.value.diagnostics[0].category == "input"


def test_options_are_checked():
    registry = Registry()
    registry.register(sketch())
    assert registry.options("sketch", {"scale": 2}).scale == 2  # type: ignore[attr-defined]
    for bad in ({"scale": float("nan")}, {"scael": 1}, {"scale": "big"}):
        with pytest.raises(DiagnosticError) as error:
            registry.options("sketch", bad)
        assert error.value.diagnostics[0].code == "TARGET_OPTIONS_INVALID"
        assert error.value.diagnostics[0].path and error.value.diagnostics[0].path.startswith(
            "options.")


def test_an_approximated_mimic_blocks_until_allowed():
    registry = Registry()
    registry.register(sketch())
    model = read_urdf(MIMIC)
    strict = registry.preflight(model, "sketch")
    assert not strict.ok
    assert [d.code for d in strict.blocked] == ["TARGET_APPROXIMATION_NEEDS_CONSENT"]
    assert strict.blocked[0].entity == "jb"
    allowed = registry.preflight(model, "sketch", allow=("joint.mimic",))
    assert allowed.ok and allowed.allowed == ("joint.mimic",)
    loss = next(x for x in allowed.losses if x.feature == "joint.mimic")
    assert (loss.kind, loss.source_entities, loss.count) == ("approximated", ("jb",), 1)
    assert "independent" in (loss.detail or "")
    # A feature the target says nothing about is unchecked, never preserved.
    assert next(x for x in allowed.losses if x.feature == "joint.prismatic").kind == "preserved"


def test_an_unsupported_mimic_blocks_strict_export_and_is_a_loss_otherwise():
    registry = Registry()
    registry.register(sketch(support={"joint.mimic": "unsupported", "joint.*": "preserved"}))
    model = read_urdf(MIMIC)
    assert [d.code for d in registry.preflight(model, "sketch").blocked] == [
        "TARGET_FEATURE_UNSUPPORTED"]
    loose = registry.preflight(model, "sketch", strict=False)
    assert loose.ok
    assert [x.kind for x in loose.losses if x.feature == "joint.mimic"] == ["unsupported"]


def test_unchecked_features_are_said():
    registry = Registry()
    registry.register(sketch(support={"joint.*": "preserved"}))
    losses = registry.preflight(read_urdf(LOOP), "sketch", strict=True).losses
    assert {x.feature: x.kind for x in losses}["kinematic.closed_loop"] == "unchecked"
    assert {x.feature: x.kind for x in losses}["extension.transmission"] == "unchecked"


def test_a_missing_gpu_runtime_leaves_the_others_usable():
    def no_gpu() -> Probe:
        raise OSError("libcuda.so.1: cannot open shared object file")

    registry = default_registry()
    gpu = sketch(probe=no_gpu)
    registry.register(Target(**{**gpu.__dict__, "id": "isaac_like"}))
    capabilities = {c["id"]: c for c in registry.capabilities()}
    assert capabilities["isaac_like"]["export"]["available"] is False
    assert capabilities["isaac_like"]["export"]["missing"][0]["category"] == "environment"
    assert capabilities["ros2_description"]["export"]["available"] is True


def test_export_and_verification_are_known_apart():
    verifier = Verifier(levels={"generated": ("file",), "runtime": ("file", "opens")},
                        verify=lambda path, level, options: [Check(id="file", status="pass")],
                        probe=lambda level: Probe(available=level == "generated", runtimes=(
                            Runtime(name="viewer", version=None),) if level == "runtime" else ()))
    registry = Registry()
    registry.register(sketch(verifier=verifier))
    registry.register(Target(**{**sketch().__dict__, "id": "unverified"}))
    capabilities = {c["id"]: c for c in registry.capabilities()}
    assert capabilities["sketch"]["export"]["available"] is True
    assert capabilities["sketch"]["verify"]["generated"]["available"] is True
    assert capabilities["sketch"]["verify"]["runtime"]["available"] is False
    assert capabilities["unverified"]["verifier_missing"] is True
    assert capabilities["unverified"]["export"]["available"] is True


def test_the_ros2_target_preserves_urdf_features():
    registry = default_registry()
    model = read_urdf(MIMIC)
    found = registry.preflight(model, "ros2_description")
    assert found.ok and {x.kind for x in found.losses} == {"preserved"}
    looped = registry.preflight(read_urdf(LOOP), "ros2_description")
    assert [d.code for d in looped.blocked] == ["TARGET_FEATURE_UNSUPPORTED"]
    assert registry.options("ros2_description", {}).ros_distro == "jazzy"  # type: ignore
