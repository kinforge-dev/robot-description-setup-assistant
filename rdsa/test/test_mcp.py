"""The MCP server over a real stdio connection (#240): what an agent's client sees."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("mcp")
anyio = pytest.importorskip("anyio")

from conftest import with_path  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.client.stdio import StdioServerParameters  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent  # rdsa/, where the rdsa module is
CATALOG = ROOT.parent / "rdsa_parts" / "catalog.yaml"
FAKE = HERE / "mcp_fake_server.py"


def server(*extra: str, module: bool = True) -> StdioServerParameters:
    args = ["-m", "rdsa.mcp"] if module else [str(FAKE)]
    return StdioServerParameters(command=sys.executable, args=[*args, *extra], cwd=str(ROOT),
                                 env=with_path(ROOT))


def run(main):
    return anyio.run(main)


def test_lists_tools_and_answers_capabilities():
    async def main():
        async with Client(server("--catalog-file", str(CATALOG))) as client:
            names = [tool.name for tool in (await client.list_tools()).tools]
            result = await client.call_tool("get_capabilities", {})
            return names, result

    names, result = run(main)
    assert "get_capabilities" in names
    assert not result.is_error
    data = result.structured_content
    assert data["status"] == "ok"
    assert data["result"]["catalog"]["parts"] > 100
    assert data["result"]["catalog"]["revision"]
    assert data["result"]["workspace"]["writable"] is False
    assert "ros2_description" in [t["id"] for t in data["result"]["targets"]]


def test_without_a_catalog_it_says_so_and_keeps_serving():
    async def main():
        async with Client(server("--catalog-file", "/nonexistent/catalog.yaml")) as client:
            first = await client.call_tool("get_capabilities", {})
            second = await client.call_tool("get_capabilities", {})
            return first, second

    first, second = run(main)
    for result in (first, second):
        assert not result.is_error  # capabilities are what is missing, not a failure
        codes = [d["code"] for d in result.structured_content["diagnostics"]]
        assert "RUNTIME_CATALOG_UNAVAILABLE" in codes


def test_invalid_then_valid_call_and_unknown_tool():
    async def main():
        async with Client(server("--catalog-file", str(CATALOG))) as client:
            bad = await client.call_tool("get_capabilities", {"surprise": 1})
            with pytest.raises(MCPError) as unknown:
                await client.call_tool("no_such_tool", {})
            good = await client.call_tool("get_capabilities", {})
            return bad, unknown.value, good

    bad, unknown, good = run(main)
    assert bad.is_error
    assert bad.structured_content["status"] == "error"
    assert bad.structured_content["diagnostics"][0]["code"] == "ARGUMENT_INVALID"
    assert bad.structured_content["diagnostics"][0]["path"] == "surprise"
    assert "no_such_tool" in str(unknown)  # a protocol error, not a tool result
    assert not good.is_error


def test_a_broken_tool_is_an_error_result_and_the_server_lives():
    async def main():
        async with Client(server("--catalog-file", str(CATALOG), module=False)) as client:
            broken = await client.call_tool("test_broken", {})
            after = await client.call_tool("get_capabilities", {})
            return broken, after

    broken, after = run(main)
    assert broken.is_error
    assert broken.structured_content["diagnostics"][0]["code"] == "INTERNAL_TOOL_ERROR"
    assert broken.structured_content["diagnostics"][0]["category"] == "internal"
    assert not after.is_error


def test_stray_prints_do_not_reach_the_protocol_stream():
    # The slow tool prints to stdout; the client would fail to parse that line.
    async def main():
        async with Client(server(module=False)) as client:
            return await client.call_tool("test_slow", {"seconds": 0})

    assert run(main).structured_content["summary"] == "slept"


def raw(process: subprocess.Popen, message: dict) -> None:
    assert process.stdin
    process.stdin.write((json.dumps(message) + "\n").encode())
    process.stdin.flush()


def start_raw(tmp_path: Path) -> subprocess.Popen:
    params = server(module=False)
    process = subprocess.Popen([params.command, *params.args], cwd=params.cwd, env=params.env,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=open(tmp_path / "stderr.log", "wb"))
    raw(process, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"}}})
    assert process.stdout
    reply = json.loads(process.stdout.readline())
    assert reply["id"] == 1 and "result" in reply
    raw(process, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    return process


def wait_for(path: Path, present: bool, seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while path.exists() != present:
        assert time.monotonic() < end, f"{path} {'never appeared' if present else 'stayed'}"
        time.sleep(0.05)


def test_end_of_input_during_a_slow_call_stops_the_server(tmp_path):
    process = start_raw(tmp_path)
    marker = tmp_path / "running"
    raw(process, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "test_slow", "arguments": {"seconds": 60, "marker": str(marker)}}})
    wait_for(marker, True)
    assert process.stdin
    process.stdin.close()  # the client went away
    assert process.wait(timeout=10) == 0
    assert not marker.exists()  # the tool was told to stop and cleaned up
    assert process.stdout
    for line in process.stdout.read().splitlines():  # only protocol messages, no stray print
        assert json.loads(line)["jsonrpc"] == "2.0"
    assert "STRAY OUTPUT" in (tmp_path / "stderr.log").read_text()


def test_a_tool_that_ignores_stop_does_not_keep_the_server_alive(tmp_path):
    process = start_raw(tmp_path)
    raw(process, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "test_stubborn", "arguments": {"marker": str(tmp_path / "started")}}})
    wait_for(tmp_path / "started", True)
    process.stdin.close()  # type: ignore[union-attr]
    assert process.wait(timeout=15) == 0
    assert "did not stop" in (tmp_path / "stderr.log").read_text()


def test_cancelling_a_slow_call_answers_the_next_one(tmp_path):
    process = start_raw(tmp_path)
    marker = tmp_path / "running"
    raw(process, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
        "name": "test_slow", "arguments": {"seconds": 60, "marker": str(marker)}}})
    wait_for(marker, True)
    raw(process, {"jsonrpc": "2.0", "method": "notifications/cancelled",
                  "params": {"requestId": 2, "reason": "user stopped it"}})
    raw(process, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "test_slow", "arguments": {"seconds": 0}}})
    assert process.stdout
    reply = json.loads(process.stdout.readline())
    assert reply["id"] == 3  # no answer to the cancelled call comes first
    assert reply["result"]["structuredContent"]["status"] == "ok"
    wait_for(marker, False)  # the cancelled call stopped and cleaned up
    process.stdin.close()  # type: ignore[union-attr]
    assert process.wait(timeout=10) == 0


# In the test process, without a connection: the same answers, counted by coverage. -------------

from rdsa.mcp import server as mcp_server  # noqa: E402
from rdsa.mcp.tools import TOOLS, Context, run_with_stop, stop_requested  # noqa: E402


def context(tmp_path: Path | None = None, catalog: Path = CATALOG) -> Context:
    options = mcp_server.arguments(["--catalog-file", str(catalog)]
                                   + (["--output", str(tmp_path)] if tmp_path else []))
    return mcp_server.context_of(options)


def test_call_in_process(tmp_path):
    answer = mcp_server.call(context(tmp_path), TOOLS["get_capabilities"], None)
    assert answer.status == "ok"
    assert answer.result.workspace.writable  # type: ignore[union-attr]
    assert "WORKSPACE_READ_ONLY" not in [d.code for d in answer.diagnostics]
    assert answer.result.catalog.source == str(CATALOG)  # type: ignore[union-attr]

    bad = mcp_server.call(context(), TOOLS["get_capabilities"], {"surprise": 1})
    assert bad.status == "error" and bad.diagnostics[0].code == "ARGUMENT_INVALID"

    missing = context(catalog=tmp_path / "none.yaml")
    with pytest.raises(Exception) as first:
        missing.service()
    with pytest.raises(Exception) as again:  # remembered, not loaded twice
        missing.service()
    assert first.value.diagnostics[0].code == "RUNTIME_CATALOG_UNAVAILABLE"  # type: ignore
    assert again.value.diagnostics == first.value.diagnostics  # type: ignore


def test_refusals_are_blocked_and_bugs_are_errors():
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
    from rdsa.mcp.tools import Model, Tool

    def refuse(_c, _a):
        raise DiagnosticError([Diagnostic(code="GRIPPER_PAYLOAD_EXCEEDED", message="too heavy")])

    def fail(_c, _a):
        raise DiagnosticError([Diagnostic(code="RUNTIME_XACRO_FAILED", message="xacro broke")])

    def bug(_c, _a):
        raise KeyError("x")

    def answer(run):
        return mcp_server.call(context(), Tool("t", "t", "t", Model, Model, run), {})

    assert answer(refuse).status == "blocked"
    assert answer(fail).status == "error"
    broken = answer(bug)
    assert broken.status == "error" and broken.diagnostics[0].code == "INTERNAL_TOOL_ERROR"
    assert mcp_server._result(answer(refuse)).is_error


def test_listing_publishes_schemas_and_hints():
    listing = mcp_server._listing(TOOLS["get_capabilities"])
    assert listing.input_schema["type"] == "object"
    assert set(listing.output_schema["properties"]) >= {"status", "summary", "diagnostics"}
    assert listing.annotations.read_only_hint  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        from rdsa.mcp.tools import register
        register(TOOLS["get_capabilities"])


def test_stop_event_reaches_the_tool():
    import threading

    assert not stop_requested().is_set()  # outside a call: never set
    stop = threading.Event()
    stop.set()
    assert run_with_stop(stop, lambda: stop_requested().is_set())
    assert not stop_requested().is_set()


def test_log_lines_are_bounded():
    import logging

    record = logging.LogRecord("rdsa.mcp", logging.WARNING, __file__, 1, "x" * 5000 + "\nnext",
                               None, None)
    line = mcp_server._Bounded("%(message)s").format(record)
    assert len(line) <= mcp_server.LOG_LINE + 2 and "\n" not in line


def test_web_install_needs_no_mcp_sdk():
    code = ("import sys; sys.modules['mcp'] = None; sys.modules['mcp_types'] = None\n"
            "import rdsa.mcp.tools, rdsa.service\n"
            "import runpy\n"
            "try:\n    runpy.run_module('rdsa.mcp', run_name='__main__')\n"
            "except SystemExit as e:\n    sys.exit(e.code)\n")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, check=False,
                          text=True, env=with_path(ROOT))
    assert done.returncode == 2, done.stderr
    assert "pip install -r rdsa/requirements-mcp.txt" in done.stderr


def test_in_memory_client_runs_the_handlers(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("mcp_fake_server", FAKE)
    assert spec and spec.loader
    if "test_slow" not in TOOLS:
        spec.loader.exec_module(importlib.util.module_from_spec(spec))

    async def main():
        async with Client(mcp_server.build(context())) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            slow = await client.call_tool("test_slow", {"seconds": 0})
            with pytest.raises(MCPError):
                await client.call_tool("nope", {})
            return names, slow

    names, slow = run(main)
    assert "get_capabilities" in names
    assert slow.structured_content["summary"] == "slept"


def test_capabilities_without_ros_say_what_works(tmp_path):
    """#483: optional runtimes are warnings on their targets, given once; the reply names the
    authoring route, and the missing catalog is not an error of it."""
    from rdsa.api import Client
    from rdsa.mcp.tools import Context
    from rdsa.targets.builtin import default_registry

    def no_ros():  # as without ament_index_python, also where CI has ROS sourced
        raise ModuleNotFoundError("No module named 'ament_index_python'")

    def client(outputs):
        return Client(context=Context(load_catalog=no_ros, registry=default_registry(),
                                      outputs=outputs))
    answer = client(tmp_path).get_capabilities()
    assert answer.status == "ok"
    assert not [d for d in answer.diagnostics if d.severity == "error"]
    seen = [(d.code, d.entity) for d in answer.diagnostics]
    assert len(seen) == len(set(seen))  # each missing runtime once
    catalog = next(d for d in answer.diagnostics if d.code == "RUNTIME_CATALOG_UNAVAILABLE")
    assert "local" in catalog.next_action and "drafts" in catalog.next_action
    for d in answer.diagnostics:
        if d.code == "RUNTIME_MISSING":
            assert "cannot be exported here" in d.message
    assert "authoring from raw geometry and DH tables" in answer.summary
    assert any("draft_generate" in line for line in answer.result.works)
    assert any(line.startswith("exports to ") and "urdf_bundle" in line
               for line in answer.result.works)
    read_only = client(None).get_capabilities()
    assert "authoring" not in read_only.summary


def test_capabilities_are_short_unless_detail_is_asked(tmp_path):
    """#499: 31 KB of option schemas went into every later turn of an agent that only needed
    the target ids. detail true still has the whole of each target."""
    import json

    short_answer = mcp_server.call(context(tmp_path), TOOLS["get_capabilities"], {})
    full = mcp_server.call(context(tmp_path), TOOLS["get_capabilities"], {"detail": True})
    size = len(json.dumps(short_answer.model_dump(mode="json")))
    assert size * 2 < len(json.dumps(full.model_dump(mode="json")))
    brief = {t["id"]: t for t in short_answer.result.targets}
    whole = {t["id"]: t for t in full.result.targets}
    assert brief.keys() == whole.keys()
    for target_id, target in brief.items():
        assert target["export"] == whole[target_id]["export"]  # what is missing stays
        assert target["options"] == sorted(whole[target_id]["options"].get("properties", {}))
        assert set(target["verify"]) == set(whole[target_id]["verify"] or {})
    assert all("operations" not in reader for reader in short_answer.result.geometry)
    assert all("operations" in reader for reader in full.result.geometry)


@pytest.mark.parametrize("hidden,named", [
    ((), "build_robot runs the whole route"),
    (("build_robot",), "plan_workflow plans the whole route"),
    (("build_robot", "plan_workflow", "run_workflow", "workflow_status", "list_workflows",
      "cancel_workflow"), "one tool at a time")])
def test_hidden_tools_are_neither_listed_nor_called_nor_named(hidden, named):
    """#477: to compare routes, the benchmark's operator can keep tools from the agent. A hidden
    tool is not listed, not callable, not in get_capabilities, and the instructions name only
    tools the client has."""
    flags = [arg for tool in hidden for arg in ("--hide-tool", tool)]

    async def main():
        async with Client(server("--catalog-file", str(CATALOG), *flags)) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            refused = []
            for tool in hidden:
                with pytest.raises(MCPError) as error:
                    await client.call_tool(tool, {})
                refused.append(str(error.value))
            capabilities = await client.call_tool("get_capabilities", {})
            return names, refused, capabilities, client.instructions

    names, refused, capabilities, instructions = run(main)
    assert not set(hidden) & set(names)
    assert "edit_draft" in names and "get_capabilities" in names
    assert all("there is no tool" in r for r in refused)
    assert set(capabilities.structured_content["result"]["tools"]) == set(names)
    assert named in instructions
    assert not [t for t in hidden if t in instructions]


@pytest.mark.parametrize("name", ["no_such_tool", "get_capabilities"])
def test_hiding_an_unknown_tool_or_get_capabilities_is_refused_at_start(name):
    done = subprocess.run([sys.executable, "-m", "rdsa.mcp", "--hide-tool", name], cwd=ROOT,
                          env=with_path(ROOT), capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 2
    assert "--hide-tool" in done.stderr


def test_tool_descriptors_are_built_once_per_server_and_answered_as_copies(monkeypatch):
    """#543: every tools/list built all 57 descriptors again (0.3-0.4 s). Now a server builds
    each once, again only for a tool registered anew under its name, and answers copies."""
    import dataclasses

    from rdsa.mcp import server as S

    built = []
    real = S._listing
    monkeypatch.setattr(S, "_listing", lambda tool: built.append(tool.name) or real(tool))
    context = S.context_of(S.arguments([]))
    hidden = S.context_of(S.arguments(["--hide-tool", "build_robot"]))

    def listing(built_server):
        handler = built_server._request_handlers["tools/list"].handler
        return anyio.run(handler, None, None).tools

    one = S.build(context)
    first, second = listing(one), listing(one)
    assert [t.model_dump() for t in first] == [t.model_dump() for t in second]
    assert len(built) == len(first)  # the second listing built nothing
    first[0].description = "changed by a caller"
    assert listing(one)[0].description != "changed by a caller"
    other = listing(S.build(hidden))  # its own visibility
    assert "build_robot" in {t.name for t in first} - {t.name for t in other}
    name = first[0].name
    replaced = dataclasses.replace(S.TOOLS[name], description="registered anew")
    monkeypatch.setitem(S.TOOLS, name, replaced)
    assert listing(one)[0].description == "registered anew"
