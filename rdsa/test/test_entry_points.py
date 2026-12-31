"""The same requests through the Python API, a CLI process and an MCP stdio client (#264): the
answers must be the same JSON, diagnostic codes and entities included. With ROS sourced, the
example recipe is also replayed in two fresh CLI processes and an MCP session."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

import anyio
from conftest import with_path
from mcp import Client as McpClient
from mcp.client.stdio import StdioServerParameters
from rdsa.api import OUTCOMES, Client
from test_inspect_tool import BROKEN, package
from test_spec import REQUEST

ROOT = Path(__file__).resolve().parents[1]  # rdsa/
CATALOG = ROOT.parent / "rdsa_parts" / "catalog.yaml"
EXAMPLE = ROOT.parent / "schemas" / "examples" / "recipe" / "ur10e-2f85-pedestal.yaml"
CLI_ONLY = ("command", "outcome", "exit_code", "replay_command")
# rdsa-mcp filters what leaves through the client (#319); the API and the CLI answer on this
# computer. With every category released, the three answers must be the same.
RELEASE_ALL = [f"--release={c}=release" for c in ("source_text", "render", "log",
                                                   "artifact_body")]


def bad_gripper(part: str) -> dict:
    data = json.loads(json.dumps(REQUEST))
    data["instances"][2]["source"]["part"] = part
    return data


# (tool, CLI command, arguments, expected outcome, code, entity)
CASES = [
    ("search_parts", "search", {"type": "end_effector", "min_rated_payload_kg": 5}, "ok",
     None, None),
    ("describe_part", "describe", {"id": "robotiq_2f85"}, "ok", None, None),
    ("resolve_assembly", "resolve", {"spec": bad_gripper("ur10")}, "bad_input",
     "SPEC_UNSUPPORTED_COMBINATION", "gripper"),
    ("resolve_assembly", "resolve", {"spec": bad_gripper("gripper_x")}, "bad_input",
     "PART_NOT_FOUND", "gripper_x"),
    ("inspect_description", "inspect", {"path": "broken_arm"}, "verification_failed",
     "MESH_MISSING", "link:base"),
    ("inspect_description", "inspect", {"path": "../outside"}, "policy_refused", None, None),
]


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    package(inputs / "broken_arm", "broken_arm", {"arm.urdf": BROKEN})
    outputs.mkdir()
    return inputs, outputs


def cli(*argv: str, cwd: Path = ROOT) -> tuple[int, dict, str]:
    process = subprocess.run([sys.executable, "-m", "rdsa.cli", *argv], cwd=cwd,
                             env=with_path(ROOT), capture_output=True, text=True, timeout=600,
                             check=False)
    return process.returncode, json.loads(process.stdout), process.stderr


def through_mcp(inputs: Path, outputs: Path, calls: list[tuple[str, dict]]) -> list[dict]:
    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--input", str(inputs), "--output", str(outputs),
                                          *RELEASE_ALL],
            cwd=str(ROOT), env=with_path(ROOT))
        async with McpClient(params) as client:
            return [(await client.call_tool(name, arguments)).structured_content
                    for name, arguments in calls]
    return anyio.run(main)


def comparable(found: dict) -> dict:
    """An answer without what only one session has."""
    text = json.dumps({k: v for k, v in found.items() if k not in CLI_ONLY}, sort_keys=True)
    return json.loads(text)


def first_error(found: dict, code: str | None) -> dict | None:
    pool = found["diagnostics"] + (found.get("result") or {}).get("diagnostics", [])
    return next((d for d in pool if code is None or d["code"] == code), None)


def test_python_cli_and_mcp_give_the_same_answers(folders):
    inputs, outputs = folders
    python = Client([CATALOG], inputs, outputs)
    over_mcp = through_mcp(inputs, outputs, [(tool, args) for tool, _, args, *_ in CASES])
    for (tool, command, args, outcome, code, entity), mcp_answer in zip(CASES, over_mcp,
                                                                       strict=True):
        from_python = python.call(tool, args).model_dump(mode="json", by_alias=True)
        exit_code, from_cli, stderr = cli("--catalog-file", str(CATALOG), "--input",
                                          str(inputs), "--output", str(outputs), command,
                                          "--args", json.dumps(args))
        assert (from_cli["outcome"], exit_code) == (outcome, OUTCOMES[outcome]), stderr
        assert comparable(from_cli) == comparable(from_python) == comparable(mcp_answer), tool
        if code:
            found = first_error(from_cli, code)
            assert found and found["entity"] == entity, from_cli["diagnostics"]
    assert not list(outputs.iterdir())  # nothing of this was written


def test_a_cli_run_without_a_catalog_says_toolchain_unavailable(tmp_path):
    code, found, _ = cli("--catalog-file", str(tmp_path / "none.yaml"), "validate",
                         str(EXAMPLE))
    assert (code, found["outcome"]) == (3, "toolchain_unavailable")
    assert found["steps"][0]["diagnostics"][0]["code"] == "RUNTIME_CATALOG_UNAVAILABLE"


def test_the_cli_reports_bad_command_lines_with_exit_2():
    process = subprocess.run([sys.executable, "-m", "rdsa.cli", "no-such-command"], cwd=ROOT,
                             env=with_path(ROOT), capture_output=True, text=True, check=False)
    assert process.returncode == 2 and process.stdout == ""


# With ROS: the example recipe, end to end --------------------------------------------------------

def ros_ready() -> bool:
    try:
        from rdsa.catalog import Catalog
    except ImportError:
        return False
    if shutil.which("xacro") is None or not os.environ.get("AMENT_PREFIX_PATH"):
        return False
    try:
        catalog = Catalog.installed()
    except Exception:
        return False
    return all(catalog.get(p) for p in ("ur10e", "robotiq_2f85", "pedestal_large"))


@pytest.mark.skipif(not ros_ready(), reason="source ROS 2 with the UR, Robotiq and rdsa_parts "
                    "packages to replay the example recipe")
def test_the_example_recipe_replays_in_fresh_processes(tmp_path):
    first_out, second_out = tmp_path / "first", tmp_path / "second"
    first_out.mkdir()
    second_out.mkdir()
    saved = tmp_path / "cell.json"
    code, first, err = cli("--output", str(first_out), "replay", str(EXAMPLE),
                           "--save", str(saved))
    assert code == 0, (first["summary"], err[-2000:])
    assert [s["tool"] for s in first["steps"]] == ["resolve_assembly", "export_model",
                                                   "verify_artifact"]
    assert first["steps"][-1]["result"]["status"] == "pass"
    recorded = json.loads(saved.read_text())["sources"]
    assert recorded["model_revision"] and recorded["packages"]["ur_description"] is not None
    code, second, err = cli("--output", str(second_out), "replay", str(saved))
    assert code == 0 and not second["changes"], (second["summary"], err[-2000:])
    assert second["sources"] == first["sources"]
    digests = [r["steps"][1]["result"]["digest"] for r in (first, second)]
    assert digests[0] == digests[1]
    # An MCP session resolves the same spec to the same model.
    import yaml

    spec = yaml.safe_load(EXAMPLE.read_text())["spec"]
    answer, = through_mcp_installed(tmp_path, [("resolve_assembly", {"spec": spec})])
    assert answer["result"]["model_revision"] == recorded["model_revision"]
    assert answer["result"]["urdf_sha256"] == recorded["urdf_sha256"]
    # A pinned commit that is not the installed one stops the replay.
    data = json.loads(saved.read_text())
    data["sources"]["packages"]["ur_description"] = "0" * 40
    saved.write_text(json.dumps(data))
    code, third, _ = cli("--output", str(second_out), "replay", str(saved))
    assert (code, third["outcome"]) == (7, "sources_changed")
    published = [p.name for p in second_out.iterdir() if not p.name.startswith(".")]
    assert len(published) == 1, published  # only the second replay's export


def through_mcp_installed(tmp_path: Path, calls: list[tuple[str, dict]]) -> list[dict]:
    async def main():
        params = StdioServerParameters(command=sys.executable, args=["-m", "rdsa.mcp"],
                                       cwd=str(ROOT), env=with_path(ROOT))
        async with McpClient(params) as client:
            return [(await client.call_tool(name, arguments)).structured_content
                    for name, arguments in calls]
    return anyio.run(main)
