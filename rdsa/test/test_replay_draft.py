"""Draft steps in a recipe (#421): the #300 demo robot's authoring, recorded as it ran, replays
in a fresh output folder to the same components and the same model; a step that leaves another
revision, a draft source nothing finalizes and a dry run are handled without writing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import anyio
import pytest
from rdsa.api import Client, dump
from rdsa.contracts.recipe import DRAFT_TOOLS
from rdsa.project.store import ProjectStore
from rdsa.workspace.roots import Workspace

from rdsa import cli

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "acceptance"), str(ROOT / "tools")]
import authored_robot as A  # noqa: E402
import demo_robot  # noqa: E402

CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
FOLDERS = {"demo_arm": "arm", "demo_jaws": "gripper"}


def record(source: Path, work: Path) -> tuple[dict, dict[str, str]]:
    """Author the demo robot as authored_robot.py does and write down its draft steps; the
    recipe, and each component's identity as the authoring finalized it."""
    client = Client([CATALOG], source, work)
    steps: list[dict] = []

    async def call(name, arguments):
        answer = client.call(name, arguments).model_dump(mode="json")
        if name in DRAFT_TOOLS and answer["status"] == "ok":
            steps.append({"tool": name, "arguments": arguments,
                          "revision": answer["result"]["revision"]})
        return answer

    anyio.run(A.authoring, call, source)
    identities = {}
    for component, folder in FOLDERS.items():
        answer = anyio.run(call, "finalize_draft",
                           {"project": "demo", "component": component, "folder": folder})
        identities[component] = answer["result"]["identity"]
    spec = {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "draft", "component": "demo_arm"},
         "transform": A.ZERO},
        {"id": "gripper", "source": {"kind": "draft", "component": "demo_jaws"},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": A.ZERO}]}
    recipe = {"schema": "rdsa.recipe", "version": "1.1", "name": "demo", "draft": steps,
              "spec": spec, "export": {"target": "urdf_bundle", "output_name": "bundle"},
              "verify": {"level": "static"}}
    return recipe, identities


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    folder = tmp_path_factory.mktemp("recorded")
    source, work = folder / "source", folder / "work"
    demo_robot.write(source)
    work.mkdir()
    recipe, identities = record(source, work)
    return source, recipe, identities


def replay(source: Path, out: Path, recipe: dict, **options):
    out.mkdir()
    return Client([CATALOG], source, out).replay(recipe, **options)


def test_the_recorded_steps_are_the_draft_tools_only(recorded):
    _source, recipe, _ = recorded
    tools = [s["tool"] for s in recipe["draft"]]
    assert tools == ["create_draft", "draft_generate", "draft_generate", "edit_draft",
                     "edit_draft", "finalize_draft", "finalize_draft"]
    assert all(s["revision"] for s in recipe["draft"])
    assert "handle" not in json.dumps(recipe)


def test_a_fresh_folder_replays_to_the_same_components_and_model(recorded, tmp_path):
    source, recipe, identities = recorded
    first = replay(source, tmp_path / "a", recipe)
    assert first.outcome == "ok", first.summary
    tools = [s.tool for s in first.steps]
    assert tools == [*(s["tool"] for s in recipe["draft"]), "resolve_assembly", "export_model",
                     "verify_artifact"]
    finalized = {s.arguments["component"]: s.result["identity"] for s in first.steps
                 if s.tool == "finalize_draft"}
    assert finalized == identities
    resolve = next(s for s in first.steps if s.tool == "resolve_assembly")
    assert {i["source"]["kind"] for i in resolve.arguments["spec"]["instances"]} == {"local"}
    # The saved recipe keeps the draft sources, not the handles of this run.
    saved = json.loads(dump(first.saved))
    assert saved["spec"] == recipe["spec"] and "handle" not in json.dumps(saved["draft"])

    second = replay(source, tmp_path / "b", saved)
    assert second.outcome == "ok", second.summary
    assert second.changes == []
    assert second.sources.urdf_sha256 == first.sources.urdf_sha256
    for name in ("a", "b"):
        head = ProjectStore(Workspace(source, tmp_path / name)).open("demo").head
        assert sorted(head.components) == ["demo_arm", "demo_jaws"]


def test_a_step_that_leaves_another_revision_stops_the_replay(recorded, tmp_path):
    source, recipe, _ = recorded
    changed = json.loads(json.dumps(recipe))
    changed["draft"][3]["revision"] += 1
    found = replay(source, tmp_path / "out", changed)
    assert found.outcome == "bad_input"  # exit 2
    assert found.steps[-1].diagnostics[0].code == "REPLAY_DRAFT_DIVERGED"
    assert found.steps[-1].diagnostics[0].path == "draft[3].revision"
    assert "resolve_assembly" not in [s.tool for s in found.steps]


def test_an_existing_project_is_not_replayed_over(recorded, tmp_path):
    source, recipe, _ = recorded
    assert replay(source, tmp_path / "out", recipe, dry_run=False).outcome == "ok"
    again = Client([CATALOG], source, tmp_path / "out").replay(
        {**recipe, "export": {**recipe["export"], "output_name": "bundle2"}})
    assert again.outcome == "policy_refused"  # exit 5
    assert [s.tool for s in again.steps] == ["create_draft"]


def test_a_draft_source_that_no_step_finalizes_is_refused(recorded, tmp_path):
    source, recipe, _ = recorded
    changed = {**recipe, "draft": [s for s in recipe["draft"]
                                   if s["arguments"].get("component") != "demo_jaws"]}
    found = replay(source, tmp_path / "out", changed)
    assert found.outcome == "bad_input"
    (gap,) = found.steps[0].diagnostics
    assert gap.code == "RECIPE_DRAFT_COMPONENT" and gap.entity == "demo_jaws"
    assert gap.path == "spec.instances[1].source.component"
    assert not any((tmp_path / "out").iterdir())


def test_the_dry_run_checks_the_steps_and_writes_nothing(recorded, tmp_path):
    source, recipe, _ = recorded
    found = replay(source, tmp_path / "out", recipe, dry_run=True)
    assert found.outcome == "ok", found.summary
    assert found.steps[0].result["would_run"][:2] == ["create_draft", "draft_generate"]
    assert not any((tmp_path / "out").iterdir())
    broken = json.loads(json.dumps(recipe))
    del broken["draft"][1]["arguments"]["generator"]
    refused = replay(source, tmp_path / "out2", broken, dry_run=True)
    assert refused.outcome == "bad_input"
    assert refused.steps[0].diagnostics[0].path == "draft[1].arguments.generator"
    without_output = Client([CATALOG], source, None).replay(recipe, dry_run=True)
    assert without_output.steps[0].diagnostics[0].code == "WORKSPACE_READ_ONLY"


def test_cli_replay_save_and_replay_again(recorded, tmp_path, capfd):
    source, recipe, _ = recorded
    path = tmp_path / "demo.recipe.json"
    path.write_text(json.dumps(recipe))
    (tmp_path / "a").mkdir()
    base = ["--catalog-file", str(CATALOG), "--input", str(source)]
    assert cli.main([*base, "--output", str(tmp_path / "a"), "replay", str(path),
                     "--save", str(path)]) == 0
    first = json.loads(capfd.readouterr()[0])
    assert first["outcome"] == "ok"
    saved = json.loads(path.read_text())
    assert saved["sources"]["urdf_sha256"] and saved["draft"] == recipe["draft"]
    (tmp_path / "b").mkdir()
    assert cli.main([*base, "--output", str(tmp_path / "b"), "replay", str(path)]) == 0
    assert json.loads(capfd.readouterr()[0])["changes"] == []


def test_a_recipe_without_draft_steps_is_saved_as_before():
    from rdsa.contracts.recipe import Recipe

    text = dump(Recipe.model_validate({"spec": {"id": "x"}}))
    assert "draft" not in json.loads(text)


def _broken(recipe: dict, how: str) -> dict:
    broken = json.loads(json.dumps(recipe))
    instances = broken["spec"]["instances"]
    if how == "duplicate":
        instances[1]["id"] = "arm"
    elif how == "ghost":
        instances[1]["parent"]["instance"] = "ghost"
    else:
        broken["spec"]["instances"] = [None]
    return broken


@pytest.mark.parametrize("how, code, path", [
    ("duplicate", "SPEC_DUPLICATE_INSTANCE", "instances[1].id"),
    ("ghost", "SPEC_UNKNOWN_PARENT", "instances[1].parent.instance"),
    ("null", "SPEC_INVALID_FIELD", "instances[0]")])
def test_a_broken_assembly_is_refused_alike_by_validate_and_replay_before_writing(
        recorded, tmp_path, how, code, path):
    """#454: the graph is checked with each draft component standing in for its handle."""
    source, recipe, _ = recorded
    broken = _broken(recipe, how)
    checked = replay(source, tmp_path / "dry", broken, dry_run=True)
    real = replay(source, tmp_path / "real", broken)
    for found in (checked, real):
        assert found.outcome == "bad_input", found.summary
        assert [(d.code, d.path) for d in found.steps[0].diagnostics] == [(code, path)]
        assert [s.tool for s in found.steps] == ["validate"]
    assert not any((tmp_path / "dry").iterdir())
    assert not any((tmp_path / "real").iterdir())
    # The corrected recipe then replays into the same folder: nothing was left in its way.
    again = Client([CATALOG], source, tmp_path / "real").replay(recipe)
    assert again.outcome == "ok", again.summary


def test_draft_steps_that_read_files_need_the_input_folder_before_writing(recorded, tmp_path):
    source, recipe, _ = recorded
    for dry in (True, False):
        out = tmp_path / f"out-{dry}"
        out.mkdir()
        found = Client([CATALOG], None, out).replay(recipe, dry_run=dry)
        assert found.outcome != "ok"
        (gap,) = found.steps[0].diagnostics
        assert gap.code == "WORKSPACE_NO_INPUT" and gap.path == "draft[1].arguments.file"
        assert not any(out.iterdir())
    missing = json.loads(json.dumps(recipe))
    missing["draft"][2]["arguments"]["file"] = "gripper/gone.yaml"
    found = replay(source, tmp_path / "missing", missing)
    assert [(d.code, d.path) for d in found.steps[0].diagnostics] == [
        ("WORKSPACE_PATH_MISSING", "draft[2].arguments.file")]
    assert not any((tmp_path / "missing").iterdir())


def test_the_dry_run_lists_what_it_leaves_to_the_replay(recorded, tmp_path):
    source, recipe, _ = recorded
    found = replay(source, tmp_path / "out", recipe, dry_run=True)
    assert found.outcome == "ok"
    assert "frames of the draft components" in found.steps[0].result["deferred"]
    assert not any((tmp_path / "out").iterdir())


@pytest.mark.parametrize(("target", "outcome"), [("ros2_description", "ok"),
                                                 ("xacro", "bad_input"), ("urdf", "bad_input")])
def test_the_dry_run_refuses_a_target_the_authored_robot_cannot_go_to(recorded, tmp_path,
                                                                       target, outcome):
    """The draft components are authored, so the dry run checks the target's declared sources
    as export_model does (#470), and a refused replay writes no project."""
    source, recipe, _ = recorded
    changed = {**json.loads(json.dumps(recipe)), "export": {"target": target}}
    del changed["verify"]
    found = replay(source, tmp_path / "dry", changed, dry_run=True)
    assert found.outcome == outcome, found.steps[0].diagnostics
    if outcome == "ok":
        return
    assert found.steps[0].diagnostics[0].code == "TARGET_LOCAL_PARTS"
    real = replay(source, tmp_path / "real", changed)
    assert real.steps[0].diagnostics[0].code == "TARGET_LOCAL_PARTS"
    assert not any((tmp_path / "real").iterdir())
