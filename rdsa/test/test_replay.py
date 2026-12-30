"""Recipes replayed through the Python API and the CLI (#264), without ROS: the test target and
the stand-in URDF of test_artifacts."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest
import yaml
from rdsa.api import OUTCOMES, Client
from rdsa.contracts.recipe import Recipe
from rdsa.mcp.tools import Context
from rdsa.service import Service
from rdsa.workspace.handles import HandleRegistry
from test_artifacts import VISUAL, Hooks, registry
from test_resolve import DIGESTS, EXPANDED
from test_service import fake_expand, revision
from test_spec import REQUEST

from rdsa import api, cli

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "schemas" / "examples" / "recipe" / "ur10e-2f85-pedestal.yaml"
SCHEMA = ROOT / "schemas" / "recipe-1.schema.json"


def recipe(**change) -> dict:
    data = {"schema": "rdsa.recipe", "version": "1.0", "name": "cell",
            "spec": json.loads(json.dumps(REQUEST)),
            "export": {"target": "files"}, "verify": {"level": "generated"}}
    data.update(change)
    return data


class World:
    """The files a session sees: mesh digests, and xacro's output."""

    def __init__(self) -> None:
        self.digests = dict(DIGESTS)
        self.mesh(b"visual mesh")

    def mesh(self, data: bytes) -> None:
        """The visual mesh the test target copies, and its digest."""
        self.mesh_bytes = data
        self.digests[VISUAL] = hashlib.sha256(data).hexdigest()

    def client(self, folder: Path, catalog, outputs: bool = True) -> Client:
        """A fresh session, as a new process would be."""
        Hooks.mesh_bytes = self.mesh_bytes  # type: ignore[attr-defined]
        service = Service(catalog, expand=fake_expand, revision=revision,
                          expand_fresh=lambda _a: EXPANDED,
                          digests=lambda _urdf: dict(self.digests),
                          installed=lambda _p: None, targets=registry())
        (folder / "in").mkdir(parents=True, exist_ok=True)
        if outputs:
            (folder / "out").mkdir(parents=True, exist_ok=True)
        context = Context(load_catalog=lambda: catalog, registry=service.targets,
                          inputs=folder / "in", outputs=folder / "out" if outputs else None,
                          handles=HandleRegistry())
        context._service = service
        return Client(context=context)


@pytest.fixture
def world():
    Hooks.during, Hooks.fail_files, Hooks.runtime_missing = None, False, False
    return World()


def test_a_saved_recipe_replays_in_a_fresh_session(world, parts_catalog, tmp_path):
    first = world.client(tmp_path / "a", parts_catalog).replay(recipe())
    assert (first.outcome, first.exit_code) == ("ok", 0), first.summary
    assert [s.tool for s in first.steps] == ["resolve_assembly", "export_model",
                                             "verify_artifact"]
    assert first.steps[-1].result["status"] == "pass"
    saved = first.saved
    assert saved is not None and saved.sources is not None
    assert saved.sources.model_revision == first.steps[0].result["model_revision"]
    assert saved.sources.urdf_sha256 == first.steps[0].result["urdf_sha256"]
    assert saved.sources.packages == {"rdsa_parts": None, "ur_description": None,
                                      "robotiq_description": None}
    assert "handle" not in json.dumps(saved.model_dump(mode="json", by_alias=True))
    text = api.dump(saved)
    # Another process, another day: the saved file only, a new output folder.
    second = world.client(tmp_path / "b", parts_catalog).replay(json.loads(text))
    assert second.outcome == "ok" and not second.changes and not second.refreshed
    assert second.sources == first.sources
    digest = [s.result["digest"] for r in (first, second) for s in r.steps
              if s.tool == "export_model"]
    assert digest[0] == digest[1]
    assert first.steps[0].result["handle"] != second.steps[0].result["handle"]
    assert second.versions["python"] and second.versions["rdsa_tools"]


def test_changed_sources_stop_the_replay_until_refreshed(world, parts_catalog, tmp_path):
    saved = world.client(tmp_path / "a", parts_catalog).replay(recipe()).saved
    world.mesh(b"a visual mesh, edited")
    stopped = world.client(tmp_path / "b", parts_catalog).replay(saved)
    assert (stopped.outcome, stopped.exit_code) == ("sources_changed", 7)
    assert [s.tool for s in stopped.steps] == ["resolve_assembly", "compare_sources"]
    paths = [d.path for d in stopped.changes]
    assert "sources.model_revision" in paths and "sources.assets_sha256" in paths
    assert stopped.changes[0].code == "REPLAY_SOURCES_CHANGED"
    assert not list((tmp_path / "b" / "out").iterdir())  # nothing was exported
    accepted = world.client(tmp_path / "c", parts_catalog).replay(saved, refresh=True)
    assert accepted.outcome == "ok" and accepted.refreshed
    assert accepted.saved.sources.model_revision != saved.sources.model_revision
    assert "accepted" in accepted.summary


def test_a_changed_package_commit_is_a_change(world, parts_catalog, tmp_path):
    saved = world.client(tmp_path / "a", parts_catalog).replay(recipe()).saved
    pinned = saved.model_copy(update={"sources": saved.sources.model_copy(
        update={"packages": {**saved.sources.packages, "ur_description": "abc123"}})})
    found = world.client(tmp_path / "b", parts_catalog).replay(pinned)
    assert found.outcome == "sources_changed"
    assert [(d.entity, d.expected, d.observed) for d in found.changes] == \
        [("ur_description", "abc123", None)]


def test_a_dry_run_writes_nothing(world, parts_catalog, tmp_path):
    client = world.client(tmp_path, parts_catalog)
    found = client.replay(recipe(), dry_run=True)
    assert (found.outcome, found.dry_run) == ("ok", True)
    assert found.steps[0].result == {"would_run": ["resolve_assembly", "export_model",
                                                   "verify_artifact"]}
    assert found.sources is None and found.saved is None
    assert not list((tmp_path / "out").iterdir())
    assert not client.context.handles._held  # not even a handle


def with_gripper(part: str) -> dict:
    data = recipe()
    data["spec"]["instances"][2]["source"]["part"] = part
    return data


@pytest.mark.parametrize("data, outputs, outcome, code", [
    (with_gripper("ur10"), True, "bad_input", "SPEC_UNSUPPORTED_COMBINATION"),
    (with_gripper("gripper_x"), True, "bad_input", "PART_NOT_FOUND"),
    (recipe(), False, "policy_refused", "WORKSPACE_READ_ONLY"),
    (recipe(export={"target": "mujoco"}), True, "bad_input", "TARGET_UNKNOWN"),
    (recipe(verify={"level": "nonsense"}), True, "bad_input", "RECIPE_VERIFY_LEVEL"),
    (recipe(export=None), True, "bad_input", "RECIPE_VERIFY_LEVEL"),
    (recipe(version="2.0"), True, "bad_input", "RECIPE_UNSUPPORTED_VERSION"),
    (recipe(model="model_abc"), True, "bad_input", "RECIPE_INVALID"),  # no handles
    (recipe(payload_kg=10), True, "needs_input", None),
    (recipe(payload_kg=10, payload_meaning="workpiece_mass"), True, "bad_input",
     "GRIPPER_PAYLOAD_EXCEEDED"),
])
def test_dry_run_refusals(world, parts_catalog, tmp_path, data, outputs, outcome, code):
    found = world.client(tmp_path, parts_catalog, outputs).replay(data, dry_run=True)
    assert found.outcome == outcome, found.summary
    assert found.exit_code == OUTCOMES[outcome]
    if code:
        assert found.steps[-1].diagnostics[0].code == code
    else:
        assert found.steps[-1].result["needs"]["field"] == "payload_meaning"


def test_the_replay_refuses_what_the_dry_run_refuses(world, parts_catalog, tmp_path):
    data = recipe(payload_kg=10, payload_meaning="workpiece_mass")
    dry = world.client(tmp_path / "a", parts_catalog).replay(data, dry_run=True)
    real = world.client(tmp_path / "b", parts_catalog).replay(data)
    assert dry.outcome == real.outcome == "bad_input"
    assert dry.steps[-1].diagnostics[0].code == real.steps[-1].diagnostics[0].code
    assert not list((tmp_path / "b" / "out").iterdir())


@pytest.mark.parametrize("hook, outcome", [("fail_files", "verification_failed"),
                                           ("runtime_missing", "toolchain_unavailable")])
def test_verification_outcomes(world, parts_catalog, tmp_path, hook, outcome):
    setattr(Hooks, hook, True)
    found = world.client(tmp_path, parts_catalog).replay(recipe())
    assert (found.outcome, found.exit_code) == (outcome, OUTCOMES[outcome])
    assert found.steps[-1].tool == "verify_artifact"


def test_an_unreadable_recipe(world, parts_catalog, tmp_path):
    (tmp_path / "bad.yaml").write_text("spec: [unclosed\n")
    client = world.client(tmp_path, parts_catalog)
    for path in (tmp_path / "bad.yaml", tmp_path / "missing.yaml"):
        found = client.replay(path)
        assert found.outcome == "bad_input"
        assert found.steps[0].diagnostics[0].code == "RECIPE_UNREADABLE"
    found = client.replay(["not", "a", "mapping"])  # type: ignore[arg-type]
    assert found.steps[0].diagnostics[0].code == "RECIPE_INVALID"


def test_the_python_methods_are_the_tools(world, parts_catalog, tmp_path):
    client = world.client(tmp_path, parts_catalog)
    assert client.get_capabilities().status == "ok"
    assert client.search_parts(type="arm", brand="universal_robots").result.total > 0
    assert client.describe_part(id="ur10e").result.name
    assert client.resolve_assembly(spec=REQUEST).result.handle
    assert client.inspect_description(path="nothing").status in ("blocked", "error")
    assert client.export_model(model="model_nope", target="files").status == "blocked"
    assert client.verify_artifact(level="generated").status == "blocked"
    with pytest.raises(ValueError, match="no tool"):
        client.call("no_such_tool")


# The CLI --------------------------------------------------------------------------------------


def run_cli(capfd, argv, client) -> tuple[int, dict]:
    code = cli.main(argv, client=client)
    out, _err = capfd.readouterr()
    return code, json.loads(out)


def test_cli_replay_save_and_replay_again(world, parts_catalog, tmp_path, capfd):
    path = tmp_path / "cell.yaml"
    path.write_text(yaml.safe_dump(recipe()))
    saved = tmp_path / "saved.json"
    code, out = run_cli(capfd, ["replay", str(path), "--save", str(saved)],
                        world.client(tmp_path / "a", parts_catalog))
    assert (code, out["outcome"], out["exit_code"]) == (0, "ok", 0)
    assert out["replay_command"] == f"rdsa replay {path} --save {saved}"
    assert Recipe.model_validate_json(saved.read_text()).sources.model_revision
    world.mesh(b"another visual mesh")
    code, out = run_cli(capfd, ["replay", str(saved)], world.client(tmp_path / "b",
                                                                    parts_catalog))
    assert (code, out["outcome"]) == (7, "sources_changed")
    code, out = run_cli(capfd, ["replay", str(saved), "--refresh", "--output-name", "again"],
                        world.client(tmp_path / "c", parts_catalog))
    assert code == 0 and (tmp_path / "c" / "out" / "again").is_dir()


def test_cli_stdout_holds_only_the_json(world, parts_catalog, tmp_path, capfd):
    def noisy():
        print("a stray line from an exporter")
        os.system("echo a child process too")

    Hooks.during = noisy
    path = tmp_path / "cell.json"
    path.write_text(json.dumps(recipe()))
    code, out = run_cli(capfd, ["replay", str(path)], world.client(tmp_path, parts_catalog))
    assert code == 0 and out["outcome"] == "ok"  # json.loads read the whole of stdout


def test_cli_validate_and_tool_commands(world, parts_catalog, tmp_path, capfd):
    path = tmp_path / "cell.yaml"
    path.write_text(yaml.safe_dump(with_gripper("ur10")))
    code, out = run_cli(capfd, ["validate", str(path)], world.client(tmp_path, parts_catalog))
    assert (code, out["outcome"], out["dry_run"]) == (2, "bad_input", True)
    client = world.client(tmp_path, parts_catalog)
    code, out = run_cli(capfd, ["search", "--set", "type=arm", "--set",
                                "min_rated_payload_kg=10"], client)
    assert code == 0 and out["status"] == "ok" and out["result"]["total"] > 0
    code, out = run_cli(capfd, ["search", "--set", "surprise=1"], client)
    assert (code, out["diagnostics"][0]["code"]) == (2, "ARGUMENT_INVALID")
    code, out = run_cli(capfd, ["search", "--args", "[1]"], client)
    assert (code, out["diagnostics"][0]["code"]) == (2, "ARGUMENT_INVALID")
    (tmp_path / "args.yaml").write_text(yaml.safe_dump({"spec": REQUEST, "payload_kg": 10}))
    code, out = run_cli(capfd, ["resolve", "--args", f"@{tmp_path / 'args.yaml'}"], client)
    assert (code, out["status"], out["needs"]["field"]) == (6, "needs_input",
                                                            "payload_meaning")
    code, out = run_cli(capfd, ["export", "--args", json.dumps(
        {"spec": REQUEST, "export": {"target": "files"}})], client)
    assert code == 0 and [s["tool"] for s in out["steps"]] == ["resolve_assembly",
                                                               "export_model"]
    code, out = run_cli(capfd, ["export", "--set", "spec"], client)
    assert (code, out["steps"][0]["diagnostics"][0]["code"]) == (2, "ARGUMENT_INVALID")


def test_cli_schemas_come_from_the_tools(capfd):
    from rdsa.mcp.tools import TOOLS

    assert cli.main(["schema", "resolve"]) == 0
    out, _ = capfd.readouterr()
    assert json.loads(out) == TOOLS["resolve_assembly"].input.model_json_schema(by_alias=True)
    assert cli.main(["schema", "recipe"]) == 0
    assert json.loads(capfd.readouterr()[0])["properties"]["schema"]["const"] == "rdsa.recipe"
    assert cli.main(["schema", "nothing"]) == 2
    capfd.readouterr()
    for command, tool in cli.COMMANDS.items():  # help text is the tool's own
        help_text = cli.parser()._subparsers._group_actions[0].choices[command].description
        assert TOOLS[tool].description in help_text


def test_the_exit_codes_are_documented():
    for outcome, code in OUTCOMES.items():
        words = outcome.replace("_", " ").replace("policy refused", "refused by policy")
        assert f"{code} {words}" in cli.EPILOG, outcome
    docs = (ROOT / "docs" / "replay.md").read_text(encoding="utf-8")
    for outcome, code in OUTCOMES.items():
        assert f"| {code} | `{outcome}` |" in docs, outcome


def test_the_published_schema_is_current():
    document = Recipe.model_json_schema(by_alias=True)
    document["$id"] = "https://github.com/sshaizkhan/robot-description-setup-assistant/" \
        "schemas/recipe-1.schema.json"
    document["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    text = json.dumps(document, indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        SCHEMA.write_text(text, encoding="utf-8")
    assert SCHEMA.read_text(encoding="utf-8") == text


def test_the_example_recipe_is_valid(parts_catalog, tmp_path):
    from rdsa.targets.builtin import default_registry

    context = Context(load_catalog=lambda: parts_catalog, registry=default_registry(),
                      outputs=tmp_path)
    found = Client(context=context).replay(EXAMPLE, dry_run=True)
    assert found.outcome == "ok", found.summary
