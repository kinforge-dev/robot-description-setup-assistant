"""The workflow tools for agents (#477), over a real stdio connection: plan without writing,
pause at the missing unit of the demo arm, reconnect, resume by name with the answer, and get
each target's outcome; and the granular tools stay as they were."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests" / "acceptance")]
import authored_robot as A  # noqa: E402
import demo_robot  # noqa: E402

CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"


def exports(source: Path) -> dict:
    """The demo robot from its meshes, DH table and jaw table, to two targets. link_1's unit
    is left out of the bindings on purpose."""
    before = [
        {"id": "create", "operation": "create_draft",
         "arguments": {"project": "demo", "id": "demo", "title": "Demo robot"}},
        {"id": "gen_arm", "operation": "draft_generate", "after": ["create"], "arguments": {
            "project": "demo", "expected_revision": 1, "id": "demo_arm",
            "generator": "dh_table", "file": "arm/dh.csv", "base": A.ZERO}},
        {"id": "gen_jaws", "operation": "draft_generate", "arguments": {
            "project": "demo", "expected_revision": {"$from": "gen_arm.revision"},
            "id": "demo_jaws", "generator": "parallel_jaws", "file": "gripper/jaws.yaml"}},
        {"id": "bind", "operation": "edit_draft", "arguments": {
            "project": "demo", "expected_revision": {"$from": "gen_jaws.revision"},
            "edits": A.binding_edits(source)}},
        {"id": "approve_arm", "operation": "finalize_draft", "after": ["bind"],
         "arguments": {"project": "demo", "component": "demo_arm", "folder": "arm"}},
        {"id": "approve_jaws", "operation": "finalize_draft", "after": ["approve_arm"],
         "arguments": {"project": "demo", "component": "demo_jaws", "folder": "gripper"}},
    ]
    resolve = {"spec": {"id": "demo_cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": {"$from": "approve_arm.handle"}},
         "transform": A.ZERO},
        {"id": "gripper", "source": {"kind": "local",
                                     "handle": {"$from": "approve_jaws.handle"}},
         "parent": {"instance": "arm", "frame": "flange"}, "transform": A.ZERO}]}}
    return {"before": before, "resolve": resolve, "policy": "all", "targets": [
        {"target": "ros2_description", "verify": ["generated"]},
        {"target": "urdf_bundle", "verify": ["static"]}]}


def test_a_stdio_agent_pauses_at_the_unit_reconnects_and_resumes(tmp_path):
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    source, out = tmp_path / "source", tmp_path / "out"
    demo_robot.write(source)
    out.mkdir()
    root = ROOT / "rdsa"
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                      "--input", str(source), "--output", str(out)],
        cwd=str(root), env=with_path(root))

    async def connection(calls):
        async with McpClient(params) as session:
            found = []
            for name, arguments in calls:
                found.append((await session.call_tool(name, arguments)).structured_content)
            return found

    request = exports(source)
    planned, = anyio.run(connection, [("plan_workflow", {"name": "demo", "exports": request})])
    assert planned["status"] == "ok", planned
    assert list(out.iterdir()) == []  # planning wrote nothing
    plan = planned["result"]["plan_document"]
    assert [s["id"] for s in plan["steps"]][-4:] == [
        "export_ros2_description", "verify_ros2_description_generated",
        "export_urdf_bundle", "verify_urdf_bundle_static"]
    asked, listed = anyio.run(connection, [("run_workflow", {"name": "demo", "plan": plan}),
                                           ("list_workflows", {})])
    assert asked["status"] == "needs_input", asked
    assert asked["needs"]["field"] == A.WITHHELD
    assert asked["result"]["next"]["step"] == "approve_arm"
    assert listed["result"]["workflows"] == [{"name": "demo", "state": "awaiting_input"}]
    assert not (out / "demo-urdf_bundle").exists()
    # a new connection, a new server: the plan is taken up by its name
    status, done = anyio.run(connection, [
        ("workflow_status", {"name": "demo"}),
        ("run_workflow", {"name": "demo", "answers": {A.WITHHELD: "mm"}})])
    assert status["result"]["state"] == "awaiting_input"
    assert done["status"] == "ok", done
    result = done["result"]
    assert result["state"] == "completed"
    targets = result["targets"]
    assert {g: t["state"] for g, t in targets.items()} == {
        "ros2_description": "verified", "urdf_bundle": "verified"}
    revisions = {t["artifact"]["model_revision"] for t in targets.values()}
    assert len(revisions) == 1
    assert targets["urdf_bundle"]["checks"] == {"static": "pass"}
    assert all((out / t["artifact"]["path"]).is_dir() for t in targets.values())


def test_planning_refuses_what_a_run_would_refuse_and_writes_nothing(tmp_path):
    from rdsa.api import Client

    source, out = tmp_path / "source", tmp_path / "out"
    demo_robot.write(source)
    out.mkdir()
    c = Client([CATALOG], source, out)
    request = exports(source)
    request["resolve"]["spec"]["instances"][1]["parent"]["instance"] = "nope"
    request["targets"][0]["verify"] = ["build"]  # this process may not build
    refused = c.call("plan_workflow", {"name": "demo", "exports": request})
    assert refused.status == "blocked"
    codes = {d.code for d in refused.diagnostics}
    assert {"SPEC_UNKNOWN_PARENT", "OPERATION_NOT_ALLOWED"} <= codes
    again = c.call("run_workflow", {"name": "demo", "exports": request})
    assert again.status == "blocked"
    assert list(out.iterdir()) == []  # not even the plan is stored
    missing = c.call("run_workflow", {"name": "demo"})
    assert [d.code for d in missing.diagnostics] == ["WORKFLOW_NOT_FOUND"]


def test_a_granular_edit_makes_the_approval_in_the_plan_not_current(tmp_path):
    from rdsa.api import Client

    source, out = tmp_path / "source", tmp_path / "out"
    demo_robot.write(source)
    out.mkdir()
    c = Client([CATALOG], source, out)
    done = c.call("run_workflow", {"name": "demo", "exports": exports(source),
                                   "answers": {A.WITHHELD: "mm"}})
    assert done.status == "ok", done.diagnostics
    opened = c.call("open_draft", {"project": "demo"})
    moved = c.call("edit_draft", {"project": "demo", "expected_revision": opened.result.revision,
                                  "edits": [{"op": "set", "path": A.WITHHELD, "value": "cm"}]})
    assert moved.status == "ok", moved.diagnostics
    held = Client([CATALOG], source, out).call("run_workflow", {"name": "demo"})
    assert held.status == "blocked"
    assert held.diagnostics[0].code == "APPROVAL_NOT_CURRENT"
    assert held.result.next["action"] == "confirm"
    assert held.result.next["step"] == "approve_arm"
    cancelled = c.call("cancel_workflow", {"name": "demo"})
    assert cancelled.result.state == "cancelled"
