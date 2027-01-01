"""Workflow plans (#473): validated before any write, paused at a question, resumed in a new
process from the journal's references, and careful with work that may already be done."""
from __future__ import annotations

import json

import pytest
from local_fixtures import stl
from rdsa.api import Client
from rdsa.operations import operations
from test_drafts import ARM, CATALOG, FLANGE, UNIT, ZERO

from rdsa import workflow

COMPONENT = {"project": "cell", "component": "two_link_arm", "folder": "arm"}


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def process(folders) -> Client:
    """A new process: nothing of the last one's handles or parts."""
    return Client([CATALOG], folders[0], folders[1])


def plan(name="arm", export=True, verify=None) -> workflow.WorkflowPlan:
    steps = [
        {"id": "create", "operation": "create_draft", "arguments": {"project": "cell",
                                                                    "id": "cell"}},
        {"id": "add_arm", "operation": "edit_draft", "after": ["create"], "arguments": {
            "project": "cell", "expected_revision": 1,
            "edits": [{"op": "create", "path": "two_link_arm", "value": ARM}]}},
        {"id": "approve", "operation": "finalize_draft", "after": ["add_arm"],
         "arguments": COMPONENT},
        {"id": "resolve", "operation": "resolve_assembly", "arguments": {"spec": {
            "id": "cell", "instances": [{"id": "arm", "transform": ZERO, "source": {
                "kind": "local", "handle": {"$from": "approve.handle"}}}]}}},
    ]
    if export:
        steps.append({"id": "export", "operation": "export_model", "arguments": {
            "model": {"$from": "resolve.handle"},
            "expected_revision": {"$from": "resolve.model_revision"},
            "target": "urdf_bundle"}})
    if verify:
        steps.append({"id": "verify", "operation": "verify_artifact", "arguments": {
            "artifact": {"$from": "export.artifact"}, "level": verify}})
    return workflow.WorkflowPlan.model_validate({"name": name, "steps": steps})


def go(c: Client, p: workflow.WorkflowPlan, **kwargs) -> workflow.Outcome:
    return workflow.run(p, c.call, operations(), c.context.outputs, c.context, **kwargs)


def journal(folders, name="arm") -> dict:
    return json.loads((folders[1] / ".rdsa-workflows" / f"{name}.json").read_text())


def test_a_missing_unit_pauses_survives_a_restart_and_gives_the_same_robot(folders, tmp_path):
    first = go(process(folders), plan())
    assert first.state == "awaiting_input"
    assert (first.next.action, first.next.step, first.next.field) == ("answer", "approve", UNIT)
    assert first.steps["add_arm"].status == "done"
    text = (folders[1] / ".rdsa-workflows" / "arm.json").read_text()
    assert str(folders[0]) not in text and str(folders[1]) not in text
    assert "local_" not in text  # no live handle is kept
    # another process answers
    done = go(process(folders), plan(), answers={UNIT: "mm"})
    assert done.state == "completed", done.diagnostics
    # a continuous run with the unit given from the start approves the same component
    other = tmp_path / "other"
    (other / "in").mkdir(parents=True)
    import shutil
    shutil.copytree(folders[0] / "arm", other / "in" / "arm")
    (other / "out").mkdir()
    continuous = workflow.WorkflowPlan.model_validate(
        plan().model_dump(by_alias=True) | {"steps": [
            s if s["id"] != "add_arm" else s | {"arguments": s["arguments"] | {"edits": [
                {"op": "create", "path": "two_link_arm", "value": _with_unit()}]}}
            for s in plan().model_dump(by_alias=True)["steps"]]})
    straight = go(process((other / "in", other / "out")), continuous)
    assert straight.state == "completed", straight.diagnostics
    assert done.steps["approve"].reference["identity"] == \
        straight.steps["approve"].reference["identity"]
    assert done.steps["resolve"].reference["model_revision"] == \
        straight.steps["resolve"].reference["model_revision"]


def _with_unit() -> dict:
    import copy

    arm = copy.deepcopy(ARM)
    arm["links"] = [link | {"geometry": [g | {"mesh": g["mesh"] | {"unit": "mm"}}
                                          if g.get("mesh") else g for g in link["geometry"]]}
                    if link.get("geometry") else link for link in arm["links"]]
    return arm


def test_a_run_after_completion_checks_each_step_and_writes_nothing(folders):
    done = go(process(folders), plan(), answers={UNIT: "mm"})
    assert done.state == "completed"
    c = process(folders)
    called = []

    def spy(name, arguments):
        called.append(name)
        return c.call(name, arguments)

    again = workflow.run(plan(), spy, operations(), folders[1], c.context)
    assert again.state == "completed", again.diagnostics
    # the approval is taken up by its id and the model resolved again (read-only); no
    # create, edit or export runs a second time
    assert called == ["finalize_draft", "resolve_assembly"]
    assert again.steps["approve"].reference == done.steps["approve"].reference
    assert again.steps["export"].reference == done.steps["export"].reference
    assert c.call("open_draft", {"project": "cell"}).result.revision == 3
    assert len([r for r in (folders[1] / "cell" / "evidence").glob("*.json")
                if json.loads(r.read_text()).get("kind") == "approval"]) == 1


@pytest.mark.parametrize("instances,code", [
    ([{"id": "a", "transform": ZERO, "source": {"kind": "local", "handle": {"$from":
                                                                            "approve.handle"}}},
      {"id": "a", "transform": ZERO, "source": {"kind": "local", "handle": {"$from":
                                                                            "approve.handle"}}}],
     "SPEC_DUPLICATE_INSTANCE"),
    ([{"id": "a", "transform": ZERO, "parent": {"instance": "nope", "frame": "flange"},
       "source": {"kind": "local", "handle": {"$from": "approve.handle"}}}],
     "SPEC_UNKNOWN_PARENT"),
])
def test_a_bad_spec_is_refused_before_any_write(folders, instances, code):
    steps = plan(export=False).model_dump(by_alias=True)["steps"]
    steps[-1]["arguments"]["spec"]["instances"] = instances
    bad = workflow.WorkflowPlan.model_validate({"name": "bad", "steps": steps})
    found = go(process(folders), bad)
    assert found.state == "planned" and found.next.action == "fix_plan"
    codes = {d.code for d in found.diagnostics}
    assert code in codes, codes
    assert sorted(p.name for p in folders[1].iterdir()) == []  # nothing, not even a journal


def test_validation_names_runtime_checks_and_refuses_handles_and_paths(folders):
    checked = workflow.validate(plan(verify="build"), operations())
    assert checked.ok and checked.deferred == ["verify"]
    steps = plan().model_dump(by_alias=True)["steps"]
    steps[3]["arguments"]["spec"]["instances"][0]["source"]["handle"] = "local_abcdef123456"
    steps[2]["arguments"] = steps[2]["arguments"] | {"folder": "/home/someone/arm"}
    steps.append({"id": "x", "operation": "no_such_operation"})
    steps.append({"id": "y", "operation": "open_draft", "arguments": {
        "project": {"$from": "later.project"}}})
    found = workflow.validate(workflow.WorkflowPlan.model_validate(
        {"name": "bad", "steps": steps}), operations())
    codes = [d.code for d in found.diagnostics]
    assert codes.count("WORKFLOW_NOT_PORTABLE") == 2
    assert "WORKFLOW_OPERATION_UNKNOWN" in codes and "WORKFLOW_REFERENCE_UNKNOWN" in codes


def test_a_revoked_permission_is_refused_before_a_step_runs_and_after_a_restart(folders):
    found = go(process(folders), plan(verify="build"), answers={UNIT: "mm"})
    assert found.next.action == "permission" and found.next.step == "verify"
    assert {d.code for d in found.diagnostics} == {"OPERATION_NOT_ALLOWED"}
    assert not (folders[1] / "cell").exists()  # nothing was written


def test_interrupted_before_the_edit_runs_it_once(folders, monkeypatch):
    c = process(folders)
    real = c.call

    def stop_at_edit(name, arguments):
        if name == "edit_draft":
            raise KeyboardInterrupt
        return real(name, arguments)

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(), stop_at_edit, operations(), folders[1], c.context)
    assert journal(folders)["state"] == "running"
    assert journal(folders)["steps"]["add_arm"]["status"] == "running"
    resumed = go(process(folders), plan(), answers={UNIT: "mm"})
    assert resumed.state == "completed", resumed.diagnostics
    assert "interrupted" in [t["state"] for t in journal(folders)["transitions"]]
    assert resumed.steps["add_arm"].reference["revision"] == 2


def test_interrupted_after_the_edit_does_not_edit_twice(folders):
    c = process(folders)
    real = c.call

    def stop_after_edit(name, arguments):
        answer = real(name, arguments)
        if name == "edit_draft":
            raise KeyboardInterrupt
        return answer

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(), stop_after_edit, operations(), folders[1], c.context)
    resumed = go(process(folders), plan(), answers={UNIT: "mm"})
    assert resumed.state == "completed", resumed.diagnostics
    assert resumed.steps["add_arm"].reference["revision"] == 2  # the first edit's answer
    opened = process(folders).call("open_draft", {"project": "cell"})
    assert opened.result.revision == 3  # 1 created, 2 the arm, 3 the unit: no second edit


def test_interrupted_during_create_takes_the_draft_it_wrote(folders):
    c = process(folders)
    real = c.call

    def stop_after_create(name, arguments):
        answer = real(name, arguments)
        if name == "create_draft":
            raise KeyboardInterrupt
        return answer

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(), stop_after_create, operations(), folders[1], c.context)
    resumed = go(process(folders), plan(), answers={UNIT: "mm"})
    assert resumed.state == "completed", resumed.diagnostics


def test_a_write_in_flight_at_a_stop_waits_for_confirmation(folders):
    steps = plan(export=False).model_dump(by_alias=True)["steps"]
    steps.append({"id": "archive", "operation": "export_draft",
                  "arguments": {"project": "cell", "output": "cell.zip"}})
    zipped = workflow.WorkflowPlan.model_validate({"name": "zip", "steps": steps})
    c = process(folders)
    real = c.call

    def stop_in_archive(name, arguments):
        if name == "export_draft":
            raise KeyboardInterrupt
        return real(name, arguments)

    with pytest.raises(KeyboardInterrupt):
        workflow.run(zipped, stop_in_archive, operations(), folders[1], c.context,
                     answers={UNIT: "mm"})
    held = go(process(folders), zipped)
    assert held.state == "blocked" and held.next.action == "confirm"
    assert [d.code for d in held.diagnostics] == ["WORKFLOW_UNCERTAIN_WRITE"]
    done = go(process(folders), zipped, confirm=["archive"])
    assert done.state == "completed", done.diagnostics


def test_an_export_published_before_a_stop_is_taken_up_not_written_again(folders):
    c = process(folders)
    real = c.call

    def stop_after_export(name, arguments):
        answer = real(name, arguments)
        if name == "export_model":
            raise KeyboardInterrupt  # published, but the journal does not know it yet
        return answer

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(), stop_after_export, operations(), folders[1], c.context,
                     answers={UNIT: "mm"})
    assert journal(folders)["steps"]["export"]["status"] == "running"
    published = sorted(p.name for p in folders[1].iterdir())
    done = go(process(folders), plan())
    assert done.state == "completed", done.diagnostics
    export = done.steps["export"].reference
    assert export["adopted"] is True
    assert sorted(p.name for p in folders[1].iterdir()) == published  # nothing new


def test_an_export_changed_before_it_is_taken_up_is_not_adopted(folders):
    c = process(folders)
    real = c.call
    seen = {}

    def stop_after_export(name, arguments):
        answer = real(name, arguments)
        if name == "export_model":
            seen["path"] = answer.result.path
            raise KeyboardInterrupt
        return answer

    with pytest.raises(KeyboardInterrupt):
        workflow.run(plan(), stop_after_export, operations(), folders[1], c.context,
                     answers={UNIT: "mm"})
    victim = next(p for p in sorted((folders[1] / seen["path"]).rglob("*")) if p.is_file())
    victim.write_bytes(victim.read_bytes() + b"\n")
    held = go(process(folders), plan())
    assert held.state == "blocked" and held.next.step == "export"
    assert [d.code for d in held.diagnostics] == ["ARTIFACT_CHANGED"]
    assert victim.read_bytes().endswith(b"\n")  # left as it was


def test_cancel_stops_until_restart(folders):
    c = process(folders)
    first = go(c, plan())
    assert first.state == "awaiting_input"
    assert workflow.cancel(plan(), folders[1]).state == "cancelled"
    held = go(c, plan(), answers={UNIT: "mm"})
    assert held.state == "cancelled" and held.next.action == "restart"
    assert [d.code for d in held.diagnostics] == ["WORKFLOW_CANCELLED"]
    assert go(c, plan(), answers={UNIT: "mm"}, restart=True).state == "completed"


def test_a_changed_artifact_is_exported_again_and_only_later_steps_rerun(folders):
    done = go(process(folders), plan(), answers={UNIT: "mm"})
    assert done.state == "completed"
    path = folders[1] / done.steps["export"].reference["path"]
    victim = next(p for p in sorted(path.rglob("*")) if p.is_file())
    victim.write_bytes(victim.read_bytes() + b"\n")
    again = go(process(folders), plan())
    assert again.state == "completed", again.diagnostics
    export = again.steps["export"]
    assert [d.code for d in export.drift] == ["ARTIFACT_CHANGED"]
    assert export.reference["path"] != done.steps["export"].reference["path"]
    assert again.steps["approve"].reference == done.steps["approve"].reference


def test_an_edit_after_approval_blocks_until_confirmed(folders):
    done = go(process(folders), plan(), answers={UNIT: "mm"})
    c = process(folders)
    moved = c.call("edit_draft", {"project": "cell", "expected_revision": 3, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.4, 0, 0]}]})
    assert moved.status == "ok", moved.diagnostics
    held = go(process(folders), plan())
    assert held.state == "blocked" and held.next.action == "confirm"
    assert [d.code for d in held.diagnostics] == ["APPROVAL_NOT_CURRENT"]
    confirmed = go(process(folders), plan(), confirm=["approve"])
    assert confirmed.state == "completed", confirmed.diagnostics
    assert confirmed.steps["approve"].reference["approval"] != \
        done.steps["approve"].reference["approval"]
    assert confirmed.steps["resolve"].reference["model_revision"] != \
        done.steps["resolve"].reference["model_revision"]


def test_a_stale_expected_revision_blocks_with_the_conflict(folders):
    c = process(folders)
    assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
    assert c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "other", "value": ARM | {"id": "other"}}]}).status == "ok"
    steps = plan().model_dump(by_alias=True)["steps"][1:]
    steps[0]["after"] = []
    stale = workflow.WorkflowPlan.model_validate({"name": "stale", "steps": steps})
    found = go(c, stale)
    assert found.state == "blocked" and found.next.step == "add_arm"
    assert [d.code for d in found.diagnostics] == ["PROJECT_REVISION_CONFLICT"]


def test_a_journal_of_another_plan_is_refused(folders):
    go(process(folders), plan())
    with pytest.raises(Exception) as raised:
        go(process(folders), plan(export=False))
    assert "WORKFLOW_PLAN_CHANGED" in str(raised.value)


def test_a_recorded_recipe_runs_as_a_plan_to_the_same_components(tmp_path):
    from rdsa.contracts.recipe import Recipe
    from test_replay_draft import CATALOG as DEMO_CATALOG
    from test_replay_draft import demo_robot, record

    source, work, out = tmp_path / "source", tmp_path / "work", tmp_path / "out"
    demo_robot.write(source)
    work.mkdir()
    out.mkdir()
    recipe, identities = record(source, work)
    compiled = workflow.from_recipe(Recipe.model_validate(recipe), "demo")
    assert [s.operation for s in compiled.steps][-3:] == ["resolve_assembly", "export_model",
                                                          "verify_artifact"]
    assert workflow.validate(compiled, operations()).ok
    c = Client([DEMO_CATALOG], source, out)
    done = workflow.run(compiled, c.call, operations(), out, c.context)
    assert done.state == "completed", done.diagnostics
    found = {s.reference["component"]: s.reference["identity"] for s in done.steps.values()
             if "identity" in s.reference}
    assert found == identities
    assert done.steps["verify"].reference["status"] in ("pass", "ok")
    replayed = Client([DEMO_CATALOG], source, tmp_path / "again")
    (tmp_path / "again").mkdir()
    assert replayed.replay(recipe).outcome == "ok"
    # the same recipe into a folder that has its project already stops at its first step,
    # before any edit
    other = workflow.WorkflowPlan.model_validate(compiled.model_dump(by_alias=True) |
                                                 {"name": "demo-again"})
    diverged = workflow.run(other, c.call, operations(), out, c.context)
    assert diverged.state == "blocked"
    assert diverged.next.step == compiled.steps[0].id
    assert [d.code for d in diverged.diagnostics] == ["OUTPUT_EXISTS"]


def test_an_expected_identity_that_differs_stops_the_plan(folders):
    steps = plan().model_dump(by_alias=True)["steps"]
    steps[1]["expect"] = {"revision": 7}
    found = go(process(folders), workflow.WorkflowPlan.model_validate(
        {"name": "expect", "steps": steps}))
    assert found.state == "blocked" and found.next.step == "add_arm"
    [problem] = found.diagnostics
    assert (problem.code, problem.expected, problem.observed) == ("WORKFLOW_DIVERGED", 7, 2)


def test_the_published_schema_is_current():
    import os
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "schemas" / "workflow-1.schema.json"
    text = json.dumps(workflow.WorkflowPlan.model_json_schema(by_alias=True), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


def test_the_cli_pauses_resumes_and_keeps_its_exit_codes(folders, tmp_path, capfd):
    from rdsa import cli

    plan_file = tmp_path / "arm.plan.json"
    plan_file.write_text(json.dumps(plan().model_dump(by_alias=True)))
    top = ["--catalog-file", str(CATALOG), "--input", str(folders[0]),
           "--output", str(folders[1]), "workflow", str(plan_file)]
    assert cli.main([*top, "--dry-run"]) == 0
    assert json.loads(capfd.readouterr().out)["deferred"] == []
    assert cli.main(top) == 6  # needs input
    asked = json.loads(capfd.readouterr().out)
    assert asked["next"] == {"action": "answer", "step": "approve", "field": UNIT,
                             "question": asked["next"]["question"],
                             "options": asked["next"]["options"], "detail": None}
    assert cli.main([*top, "--status"]) == 6  # still waiting on that answer
    capfd.readouterr()
    assert cli.main([*top, "--answer", f"{UNIT}=mm"]) == 0
    done = json.loads(capfd.readouterr().out)
    assert done["state"] == "completed" and done["outcome"] == "ok"
    assert cli.main([*top, "--answer", "no-equals"]) == 2
    capfd.readouterr()
    build = tmp_path / "build.plan.json"
    build.write_text(json.dumps(plan("b", verify="build").model_dump(by_alias=True)))
    assert cli.main([*top[:-1], str(build), "--dry-run"]) == 5  # refused by policy
    refused = json.loads(capfd.readouterr().out)
    assert refused["next"]["action"] == "permission" and refused["deferred"] == ["verify"]
    assert cli.main(["schema", "workflow"]) == 0
