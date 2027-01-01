"""Several exports of one approved robot (#474): the same model on every artifact, every
target checked before anything is written, the policies all and subset, and a restart after
the first artifact was published. The robot is the demo arm and gripper (tests/acceptance),
authored by its recorded draft steps."""
from __future__ import annotations

import dataclasses
import json

import pytest
from rdsa.api import Client, workflow_outcome
from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.recipe import Recipe
from rdsa.operations import operations
from rdsa.targets import Probe
from rdsa.workflow.exports import exports_plan
from test_replay_draft import CATALOG, demo_robot, record

from rdsa import workflow


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    """The source folder and the authoring steps, before the resolve step, with its
    arguments: draft components stand for the handles their finalize steps give."""
    folder = tmp_path_factory.mktemp("demo")
    source, work = folder / "source", folder / "work"
    demo_robot.write(source)
    work.mkdir()
    recipe, _ = record(source, work)
    compiled = workflow.from_recipe(Recipe.model_validate(recipe), "demo")
    before = [s for s in compiled.steps if s.operation in
              ("create_draft", "draft_generate", "edit_draft", "finalize_draft")]
    resolve = next(s for s in compiled.steps if s.id == "resolve").arguments
    return source, before, resolve


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def plan(demo, targets, policy="all", name="cell"):
    _source, before, resolve = demo
    return exports_plan(name, resolve, targets, policy, before=before)


def client(demo, out) -> Client:
    """A new process with two more targets: a simulator whose runtime is not here, and one
    whose exporter breaks while it writes."""
    c = Client([CATALOG], demo[0], out)
    registry = c.context.registry
    base = registry.get("urdf_bundle")
    registry.register(dataclasses.replace(base, id="absent_sim", probe=lambda: Probe(
        available=False, missing=(Diagnostic(code="RUNTIME_MISSING", category="environment",
                                             message="absent_sim is not installed"),))))

    def breaks(job):
        raise OSError(28, "No space left on device")

    registry.register(dataclasses.replace(base, id="breaks", export=breaks))
    return c


def go(demo, out, p, **kwargs):
    c = client(demo, out)
    return workflow.run(p, c.call, operations(), out, c.context, **kwargs)


FOUR = [{"target": "urdf_bundle", "verify": ["static"]}, {"target": "ros2_description"},
        {"target": "gltf_scene"},
        {"target": "sdf", "allow_approximations": ["joint.mimic"]}]


def test_four_targets_carry_the_same_model(demo, out):
    done = go(demo, out, plan(demo, FOUR))
    assert done.state == "completed", done.diagnostics
    revision = done.steps["resolve"].reference["model_revision"]
    assert set(done.targets) == {"urdf_bundle", "ros2_description", "gltf_scene", "sdf"}
    for group, found in done.targets.items():
        artifact = found["artifact"]
        assert artifact["model_revision"] == revision, group
        assert artifact["producer"]["target"] == group and artifact["digest"].startswith("sha")
        assert (out / artifact["path"]).exists()
    assert done.targets["urdf_bundle"]["state"] == "verified", done.targets["urdf_bundle"]
    assert done.targets["urdf_bundle"]["checks"] == {"static": "pass"}
    assert done.targets["sdf"]["state"] == "exported"  # nothing was asked to verify it


def test_moveit_and_the_ros2_control_mock_are_more_registry_entries(demo, out):
    done = go(demo, out, plan(demo, [{"target": "moveit_config"},
                                     {"target": "ros2_control_mock"}]))
    assert done.state == "completed", done.diagnostics
    assert {g: t["state"] for g, t in done.targets.items()} == {
        "moveit_config": "exported", "ros2_control_mock": "exported"}


# An unavailable simulator, a loss the user did not agree to, and an output collision.
INJECTED = [{"target": "urdf_bundle"}, {"target": "absent_sim"}, {"target": "mjcf"},
            {"target": "gltf_scene", "output_name": "taken"}]


def test_policy_all_refuses_every_problem_before_writing_anything(demo, out):
    (out / "taken").mkdir()
    found = go(demo, out, plan(demo, INJECTED))
    assert found.state == "blocked"
    codes = [d.code for d in found.diagnostics]
    assert codes[0] == "WORKFLOW_PREFLIGHT_REFUSED"
    assert set(codes[1:]) == {"RUNTIME_MISSING", "TARGET_APPROXIMATION_NEEDS_CONSENT",
                              "OUTPUT_EXISTS"}
    assert {g: t["state"] for g, t in found.targets.items()} == {
        "urdf_bundle": "planned", "absent_sim": "refused", "mjcf": "refused",
        "gltf_scene": "refused"}
    exports = [p.name for p in out.iterdir() if p.name.startswith("cell-")]
    assert exports == []  # refused at preflight: nothing exported
    assert not any(step.status == "done" for name, step in found.steps.items()
                   if name.startswith("export_"))


def test_policy_subset_exports_what_passes_and_names_each_refusal(demo, out):
    (out / "taken").mkdir()
    found = go(demo, out, plan(demo, INJECTED, "subset"))
    assert found.state == "completed"
    states = {g: t["state"] for g, t in found.targets.items()}
    assert states == {"urdf_bundle": "exported", "absent_sim": "refused", "mjcf": "refused",
                      "gltf_scene": "refused"}
    assert found.targets["absent_sim"]["reasons"][0].startswith("RUNTIME_MISSING")
    assert found.targets["mjcf"]["reasons"][0].startswith("TARGET_APPROXIMATION_NEEDS_CONSENT")
    assert found.targets["gltf_scene"]["reasons"][0].startswith("OUTPUT_EXISTS")
    assert found.diagnostics  # a partial result is not a clean success
    assert workflow_outcome(found) != "ok"
    assert found.steps["export_gltf_scene"].status == "skipped"
    assert list((out / "taken").iterdir()) == []  # left as it was


def test_a_failure_during_the_run_is_not_a_preflight_refusal(demo, out, tmp_path):
    two = [{"target": "urdf_bundle"}, {"target": "breaks"}]
    found = go(demo, out, plan(demo, two, "subset"))
    assert {g: t["state"] for g, t in found.targets.items()} == {
        "urdf_bundle": "exported", "breaks": "failed"}
    assert found.targets["breaks"]["reasons"][0].startswith("STAGING_FAILED")
    other = tmp_path / "other"
    other.mkdir()
    strict = go(demo, other, plan(demo, two[::-1]))
    assert strict.state == "blocked" and strict.next.step == "export_breaks"
    assert strict.targets["breaks"]["state"] == "failed"
    assert strict.targets["urdf_bundle"]["state"] == "planned"


def test_an_unavailable_level_is_not_run_and_never_passes(demo, out):
    c = client(demo, out)
    base = c.context.registry.get("urdf_bundle")
    c.context.registry.register(dataclasses.replace(base, id="no_checker", verifier=dataclasses
                                                    .replace(base.verifier, probe=lambda _l:
                                                             Probe(available=False))))
    found = workflow.run(plan(demo, [{"target": "no_checker", "verify": ["generated"]}]),
                         c.call, operations(), out, c.context)
    assert found.state == "completed", found.diagnostics
    target = found.targets["no_checker"]
    assert target["checks"] == {"generated": "not_run"} and target["state"] == "exported"
    assert target["reasons"][0].startswith("VERIFY_LEVEL_UNAVAILABLE")
    assert workflow_outcome(found) == "toolchain_unavailable"


def test_a_restart_after_the_first_artifact_adopts_it_and_resumes_the_rest(demo, out):
    c = client(demo, out)
    real = c.call

    def stop_after_first(name, arguments):
        answer = real(name, arguments)
        if name == "export_model":
            raise KeyboardInterrupt
        return answer

    two = [{"target": "urdf_bundle"}, {"target": "ros2_description"}]
    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(demo, two), stop_after_first, operations(), out, c.context)
    first = out / "cell-urdf_bundle"
    assert first.exists() and not (out / "cell-ros2_description").exists()
    before = {p.relative_to(first): p.stat().st_mtime_ns for p in first.rglob("*")}
    done = go(demo, out, plan(demo, two))
    assert done.state == "completed", done.diagnostics
    assert done.targets["urdf_bundle"]["artifact"]["adopted"] is True
    assert done.targets["ros2_description"]["artifact"]["adopted"] is False
    assert {p.relative_to(first): p.stat().st_mtime_ns for p in first.rglob("*")} == before
    record_ = json.loads((out / ".rdsa-workflows" / "cell.json").read_text())
    assert [t["state"] for t in record_["transitions"]].count("interrupted") == 1


def test_a_restart_after_the_first_artifact_detects_altered_bytes(demo, out):
    c = client(demo, out)
    real = c.call

    def stop_after_first(name, arguments):
        answer = real(name, arguments)
        if name == "export_model":
            raise KeyboardInterrupt
        return answer

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(demo, [{"target": "urdf_bundle"}]), stop_after_first, operations(),
                     out, c.context)
    victim = next(p for p in sorted((out / "cell-urdf_bundle").rglob("*.urdf")))
    victim.write_text(victim.read_text() + "<!-- edited -->")
    held = go(demo, out, plan(demo, [{"target": "urdf_bundle"}]))
    assert held.state == "blocked" and held.next.step == "export_urdf_bundle"
    assert [d.code for d in held.diagnostics] == ["ARTIFACT_CHANGED"]
    assert victim.read_text().endswith("<!-- edited -->")


def test_a_second_run_of_a_finished_plan_exports_nothing_again(demo, out):
    p = plan(demo, FOUR[:2])
    done = go(demo, out, p)
    assert done.state == "completed", done.diagnostics
    c = client(demo, out)
    called = []

    def spy(name, arguments):
        called.append(name)
        return c.call(name, arguments)

    again = workflow.run(p, spy, operations(), out, c.context)
    assert again.state == "completed", again.diagnostics
    assert "export_model" not in called and "edit_draft" not in called
    assert again.targets == done.targets
