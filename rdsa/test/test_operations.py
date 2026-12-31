"""The operation layer (#467): rdsa.operations holds the descriptor, the registry and call();
rdsa.mcp.tools re-exports them under their old names, and the moved operations answer exactly as
before through every caller."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from rdsa.api import Client

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
DRAFTS = ["inspect_geometry", "create_draft", "open_draft", "edit_draft", "draft_questions",
          "finalize_draft", "list_approvals", "draft_generate"]
ARTIFACTS = ["resolve_assembly", "export_model", "verify_artifact"]


def test_the_operation_layer_loads_without_the_mcp_adapter():
    code = ("import json, sys, rdsa.operations, rdsa.operations.catalog, "
            "rdsa.operations.authoring, rdsa.operations.artifacts; "
            "print(json.dumps(sorted(m for m in sys.modules if m.startswith('rdsa.mcp')))); "
            "print(json.dumps(sorted(rdsa.operations.OPERATIONS)))")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT / "rdsa", capture_output=True,
                          text=True, check=True)
    adapters, moved = (json.loads(line) for line in done.stdout.splitlines())
    assert adapters == []
    assert moved == sorted(["describe_part", "search_parts", *DRAFTS, *ARTIFACTS])


def test_the_old_names_are_the_same_objects():
    import rdsa.mcp.tools as tools
    import rdsa.operations as ops

    assert tools.TOOLS is ops.OPERATIONS and ops.operations() is ops.OPERATIONS
    assert tools.Tool is ops.Operation and tools.call is ops.call
    for name in ("Envelope", "Model", "Needs", "failure", "register", "short", "VERSION"):
        assert getattr(tools, name) is getattr(ops, name), name
    assert tools.search_parts is ops.catalog.search_parts
    assert list(ops.OPERATIONS)[:3] == ["get_capabilities", "search_parts", "describe_part"]


def test_the_draft_operations_keep_their_old_module_name():
    import rdsa.mcp.authoring_tools as old
    import rdsa.operations as ops
    import rdsa.operations.authoring as new

    assert old is new
    for name in DRAFTS:
        assert ops.OPERATIONS[name].run is getattr(new, name), name


def test_resolve_export_and_verify_keep_their_old_names():
    import rdsa.mcp.tools as tools
    import rdsa.operations as ops
    from rdsa.operations import artifacts

    for name in ARTIFACTS:
        assert ops.OPERATIONS[name].run is getattr(artifacts, name) is getattr(tools, name)
    order = list(ops.OPERATIONS)
    assert order.index("study_pick_place") < order.index("resolve_assembly") < order.index(
        "export_model") < order.index("verify_artifact") < order.index("inspect_description")


def test_a_moved_operation_answers_the_same_through_call_and_the_client():
    from rdsa.operations import call, operations

    arguments = {"type": "arm", "min_rated_payload_kg": 10}
    with Client([CATALOG]) as client:
        direct = call(client.context, operations()["search_parts"], arguments)
        through = client.search_parts(**arguments)
    assert direct.model_dump() == through.model_dump()
    assert direct.status == "ok" and direct.result.total > 0


def test_invalid_arguments_are_refused_the_same_way():
    from rdsa.operations import call, operations

    with Client([CATALOG]) as client:
        found = call(client.context, operations()["describe_part"], {"identifier": "x"})
    assert found.status == "error"
    assert {d.code for d in found.diagnostics} == {"ARGUMENT_INVALID"}


def test_a_session_keeps_configuration_apart_from_what_it_owns(tmp_path):
    from rdsa.operations.session import Config, Context, Session

    assert Context is Session
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    inputs.mkdir()
    outputs.mkdir()
    first = Session(load_catalog=lambda: None, inputs=inputs, outputs=outputs)
    first.exported["request"] = "artifact-1"
    first.repairs["a.urdf"] = 2
    scratch = first._scratch_root("input")
    second = first.new_session()

    assert isinstance(first.config(), Config)
    assert first.config() == second.config()
    assert second.session != first.session
    assert second.privacy.salt == second.session
    assert second.handles is not first.handles and second.local is not first.local
    assert not second.exported and not second.repairs and not second._scratch
    with second:
        pass
    assert scratch.is_dir()  # closing one session leaves the other's folders
    first.close()
    assert not scratch.exists() and inputs.is_dir() and outputs.is_dir()


def test_a_new_session_is_never_wider_than_the_one_it_came_from(tmp_path):
    from rdsa.operations.session import Session

    first = Session(load_catalog=lambda: None)
    first.privacy.levels["path"] = "release"
    second = first.new_session()
    second.privacy.levels["path"] = "opaque"
    assert first.privacy.levels["path"] == "release"
    assert second.config() != first.config()


def test_every_operation_loads_without_the_mcp_adapter_in_the_order_of_the_tool_list():
    code = ("import json, sys, rdsa.operations as o; ops = o.operations(); "
            "print(json.dumps(sorted(m for m in sys.modules if m.startswith('rdsa.mcp')))); "
            "print(json.dumps(list(ops)))")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT / "rdsa", capture_output=True,
                          text=True, check=True)
    adapters, names = (json.loads(line) for line in done.stdout.splitlines())
    surface = json.loads((Path(__file__).with_name("fixtures") / "surface" /
                          "public-surface.json").read_text())
    assert adapters == []
    assert sorted(names) == sorted(surface["mcp"]["tools"])
    import rdsa.mcp.tools as tools

    assert names == [n for n in tools.TOOLS if not n.startswith("test_")]


def test_every_operation_has_one_owner_module():
    """Each operation is defined in one module of rdsa.operations that everything.ORDER lists,
    and each listed module defines at least one: a new operation module needs its place."""
    from rdsa.operations import everything, operations

    owners: dict[str, list[str]] = {}
    for name, operation in operations().items():
        if name.startswith("test_"):
            continue  # registered by test_mcp.py
        owners.setdefault(operation.run.__module__, []).append(name)
    listed = [f"rdsa.operations.{name}" for name in everything.ORDER]
    assert set(owners) == set(listed)


def test_the_old_module_names_are_the_new_modules():
    import importlib

    for old, new in [("authoring_tools", "authoring"), ("axis_tools", "axes"),
                     ("build_tool", "build"), ("datasheet_tools", "datasheets"),
                     ("exchange_tools", "exchange"), ("jobs", "jobs"),
                     ("proxy_tools", "proxies"), ("target_tools", "compatibility")]:
        assert (importlib.import_module(f"rdsa.mcp.{old}")
                is importlib.import_module(f"rdsa.operations.{new}")), old
