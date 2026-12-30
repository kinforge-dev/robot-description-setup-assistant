"""The acceptance request of #225 through a real MCP stdio client, with the real catalog (#266).

All seven tools: capabilities, search, describe, resolve (asked, blocked, unknown part, then
fixed), export of a ROS 2 package and a URDF bundle of one revision, their verification, an
existing destination, an unknown handle, and a broken user package that is inspected and not
run. Needs ROS 2 with the UR, Robotiq and rdsa_parts packages, as CI's build-and-test has them.
The clean builds, poses and relocation of the exported files are tests/acceptance (#246, #247).

With RDSA_ACCEPTANCE_REPORT set, writes every call and answer there as JSON.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("ament_index_python", reason="source ROS 2 to run this test")
pytest.importorskip("mcp")

import anyio
from conftest import with_path
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from test_inspect_tool import BROKEN, package
from test_spec import REQUEST

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {"get_capabilities", "search_parts", "describe_part", "resolve_assembly",
         "inspect_description", "export_model", "verify_artifact"}


def task(**values) -> dict:
    spec = json.loads(json.dumps(REQUEST))
    spec["task"] = {**spec["task"], **values}
    return spec


def codes(answer: dict) -> set[str]:
    return {d["code"] for d in answer.get("diagnostics", [])}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """The whole session, once: each test reads its part of the answers."""
    from rdsa.catalog import Catalog

    if not all(Catalog.installed().get(p) for p in ("ur10e", "robotiq_2f85", "pedestal_large")):
        pytest.skip("the UR, Robotiq and rdsa_parts packages are not installed")
    folder = tmp_path_factory.mktemp("acceptance")
    inputs, outputs = folder / "in", folder / "out"
    package(inputs / "broken_arm", "broken_arm", {"arm.urdf": BROKEN})
    outputs.mkdir()
    before = {p.relative_to(inputs).as_posix(): p.read_bytes()
              for p in inputs.rglob("*") if p.is_file()}
    log: list[dict] = []

    async def session() -> dict:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rdsa.mcp", "--input", str(inputs), "--output", str(outputs)],
            cwd=str(ROOT), env=with_path(ROOT))
        async with Client(params) as client:
            async def call(name: str, **arguments) -> dict:
                answer = (await client.call_tool(name, arguments)).structured_content or {}
                log.append({"call": name, "arguments": arguments, "answer": answer})
                return answer

            got: dict = {"tools": {t.name for t in (await client.list_tools()).tools}}
            got["capabilities"] = await call("get_capabilities")
            got["search"] = await call("search_parts", type="arm", min_rated_payload_kg=10,
                                       min_reach_mm=1300, text="UR10e")
            got["describe"] = {p: await call("describe_part", id=p)
                               for p in ("ur10e", "robotiq_2f85", "pedestal_large")}
            got["unclear"] = await call("resolve_assembly", spec=REQUEST, payload_kg=10)
            got["workpiece"] = await call("resolve_assembly", spec=task(workpiece_mass_kg=10))
            unknown = json.loads(json.dumps(REQUEST))
            unknown["instances"][1]["source"]["part"] = "ur99"
            got["unknown"] = await call("resolve_assembly", spec=unknown)
            got["resolved"] = resolved = await call("resolve_assembly", spec=REQUEST)
            handle = resolved["result"]["handle"]
            revision = resolved["result"]["model_revision"]
            got["ros"] = await call("export_model", model=handle, target="ros2_description",
                                    options={"ros_distro": "jazzy"}, expected_revision=revision)
            got["bundle"] = await call("export_model", model=handle, target="urdf_bundle",
                                       expected_revision=revision)
            written = {name: got[name].get("result") or {} for name in ("ros", "bundle")}
            got["taken"] = await call("export_model", model=handle, target="urdf",
                                      output_name=written["ros"].get("path") or "ros")
            # The first level each target offers that needs no network: generated or static.
            levels = {t["id"]: [level for level, state in (t["verify"] or {}).items()
                                if level in ("generated", "static") and state["available"]]
                      for t in got["capabilities"]["result"]["targets"]}
            got["verify"] = {
                name: await call("verify_artifact", artifact=result["artifact"],
                                 level=levels[result["target"]][0])
                for name, result in written.items()
                if result.get("artifact") and levels.get(result["target"])}
            got["no_handle"] = await call("export_model", model="h_unknown", target="urdf")
            got["inspect"] = await call("inspect_description", path="broken_arm")
            return got

    got = anyio.run(session)
    got["inputs_unchanged"] = before == {p.relative_to(inputs).as_posix(): p.read_bytes()
                                         for p in inputs.rglob("*") if p.is_file()}
    got["outputs"] = outputs
    if os.environ.get("RDSA_ACCEPTANCE_REPORT"):
        Path(os.environ["RDSA_ACCEPTANCE_REPORT"]).write_text(
            json.dumps(log, indent=1, default=str).replace(str(folder), "<tmp>"))
    return got


def test_all_seven_tools_and_the_catalog(run):
    assert TOOLS <= run["tools"]
    capabilities = run["capabilities"]
    assert capabilities["status"] == "ok"
    assert capabilities["result"]["catalog"]["available"]
    assert {"ros2_description", "urdf_bundle"} <= {t["id"] for t in
                                                   capabilities["result"]["targets"]}
    assert [i["id"] for i in run["search"]["result"]["items"]] == ["ur10e"]
    assert all(answer["status"] == "ok" for answer in run["describe"].values())


def test_an_unclear_load_is_a_question_and_too_heavy_a_workpiece_is_refused(run):
    unclear = run["unclear"]
    assert unclear["status"] == "needs_input" and unclear["needs"]["field"]
    workpiece = run["workpiece"]
    assert workpiece["status"] == "blocked"
    assert "GRIPPER_PAYLOAD_EXCEEDED" in codes(workpiece)
    assert workpiece["result"]["handle"] is None
    assert run["unknown"]["status"] == "blocked" and "PART_NOT_FOUND" in codes(run["unknown"])


def test_one_revision_gives_a_ros_package_and_a_bundle(run):
    resolved = run["resolved"]["result"]
    assert run["resolved"]["status"] == "ok" and resolved["handle"]
    for name in ("ros", "bundle"):
        answer = run[name]
        assert answer["status"] == "ok", answer["diagnostics"]
        assert answer["result"]["model_revision"] == resolved["model_revision"]
        assert (run["outputs"] / answer["result"]["path"]).is_dir()
    ros = run["ros"]["result"]
    assert (run["outputs"] / ros["path"] / ros["entry"] / "package.xml").is_file()
    bundle = run["bundle"]["result"]
    assert (run["outputs"] / bundle["path"] / bundle["entry"]).is_file()


def test_reports_are_bound_to_the_exported_files(run):
    assert set(run["verify"]) == {"ros", "bundle"}  # generated and static: no network
    for name in run["verify"]:
        assert run["verify"][name]["status"] == "ok", run["verify"][name]["diagnostics"]
        report = run["verify"][name]["result"]
        assert report["subject"]["artifact"]["digest"] == run[name]["result"]["digest"]
        required = [c for c in report["checks"] if c.get("required", True)]
        if any(c["status"] in ("fail", "error") for c in required):
            assert report["status"] != "pass"  # a failed prerequisite is never green
        assert report["status"] == "pass", report["checks"]


def test_refusals_have_their_own_codes_and_change_nothing(run):
    assert run["taken"]["status"] in ("blocked", "error")
    assert "OUTPUT_EXISTS" in codes(run["taken"])
    assert "HANDLE_UNKNOWN" in codes(run["no_handle"])
    inspected = run["inspect"]
    assert inspected["result"]["status"] == "fail"
    assert {"JOINT_LINK_MISSING", "MESH_MISSING"} <= codes(inspected["result"])
    assert run["inputs_unchanged"]
