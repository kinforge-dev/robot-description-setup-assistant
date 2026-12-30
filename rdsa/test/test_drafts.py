"""Drafts an agent edits in checked batches (#298): Python, MCP in process, and a real stdio
client give the same normalized definition and diagnostics."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from local_fixtures import stl
from rdsa.api import Client
from rdsa.authoring import drafts
from rdsa.contracts import definition as D
from rdsa.project.store import ProjectStore
from rdsa.workspace.roots import Workspace

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
ARM = yaml.safe_load((ROOT / "schemas/examples/robot-definition/two_link_arm.yaml").read_text())
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
UNIT = "two_link_arm/links/link1/geometry/body/mesh/unit"


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def client(folders, write=True) -> Client:
    return Client([CATALOG], folders[0], folders[1] if write else None)


def created(c: Client) -> int:
    assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
    answer = c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "two_link_arm", "value": ARM}]})
    assert answer.status == "ok", answer.diagnostics
    return answer.result.revision


def test_a_draft_asks_for_the_missing_unit_and_resolves_after_the_answer(folders):
    c = client(folders)
    geometry = c.call("inspect_geometry", {"folder": "arm"})
    assert {a.path for a in geometry.result.assets} == {"arm/meshes/base.stl",
                                                         "arm/meshes/link1.stl"}
    revision = created(c)
    asked = c.call("draft_questions", {"project": "cell", "component": "two_link_arm"})
    assert asked.status == "needs_input"
    assert asked.needs.field == UNIT and asked.result.open == 1
    answered = c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                     "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
    assert answered.status == "ok" and answered.result.changed == [UNIT]
    assert c.call("draft_questions", {"project": "cell", "component": "two_link_arm"}
                  ).status == "ok"
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    assert final.status == "ok", final.diagnostics
    resolved = c.call("resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": final.result.handle},
         "transform": ZERO}]}})
    assert resolved.status == "ok", resolved.diagnostics
    flange = next(f for f in resolved.result.frames if f.name == "arm.flange")
    assert flange.xyz_m == pytest.approx((0.2, 0.0, 0.1))


def test_finalize_refuses_an_incomplete_draft(folders):
    c = client(folders)
    created(c)
    refused = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                        "folder": "arm"})
    assert refused.status == "blocked"
    assert refused.diagnostics[0].path == UNIT


def test_a_batch_with_one_invalid_edit_applies_nothing(folders):
    c = client(folders)
    revision = created(c)
    refused = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "add", "path": "two_link_arm/links", "value": {"id": "link2"}},
        {"op": "add", "path": "two_link_arm/joints", "value": {
            "id": "j2", "type": "revolute", "parent": "nowhere", "child": "link2",
            "origin": ZERO, "axis": [0, 0, 1]}}]})
    assert refused.status == "blocked"
    assert {d.code for d in refused.diagnostics} == {"DEFINITION_UNKNOWN_LINK"}
    assert refused.diagnostics[0].path.startswith("two_link_arm/joints/j2/")
    opened = c.call("open_draft", {"project": "cell"})
    assert opened.result.revision == revision
    store = ProjectStore(Workspace(*folders))
    assert [link.id for link in store.open("cell").head.components["two_link_arm"].links] == [
        "base_link", "link1"]


def test_a_retry_is_not_duplicated_and_a_reused_key_is_refused(folders):
    c = client(folders)
    revision = created(c)
    request = {"project": "cell", "expected_revision": revision, "idempotency_key": "k-0001-abc",
               "edits": [{"op": "add", "path": "two_link_arm/frames", "value": {
                   "id": "camera", "role": "attachment", "link": "link1", "transform": ZERO}}]}
    first = c.call("edit_draft", request)
    again = c.call("edit_draft", request)
    assert first.status == again.status == "ok"
    assert again.result.reused and again.result.revision == first.result.revision
    frames = ProjectStore(Workspace(*folders)).open("cell").head.components[
        "two_link_arm"].frames
    assert [f.id for f in frames].count("camera") == 1
    changed = {**request, "edits": [{**request["edits"][0], "value": {
        **request["edits"][0]["value"], "link": "base_link"}}]}
    refused = c.call("edit_draft", changed)
    assert refused.status == "blocked" and refused.diagnostics[0].code == "DRAFT_KEY_REUSED"


def test_an_edit_from_an_old_revision_is_a_conflict(folders):
    c = client(folders)
    revision = created(c)
    c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                          "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
    stale = c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                  "edits": [{"op": "set", "path": UNIT, "value": "cm"}]})
    assert stale.status == "blocked"
    assert stale.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"


def test_units_on_numbers_are_converted_once(folders):
    c = client(folders)
    revision = created(c)
    c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": "two_link_arm/joints/j1/origin/translation_m",
         "value": [0, 0, 250], "unit": "mm"}]})
    j1 = ProjectStore(Workspace(*folders)).open("cell").head.components["two_link_arm"].joints[0]
    assert j1.origin.translation_m == (0.0, 0.0, 0.25)


def test_a_read_only_client_inspects_but_keeps_nothing(folders):
    c = client(folders, write=False)
    assert c.call("inspect_geometry", {"folder": "arm"}).status == "ok"
    refused = c.call("create_draft", {"project": "cell", "id": "cell"})
    assert refused.status == "blocked" and refused.diagnostics[0].code == "WORKSPACE_READ_ONLY"


def test_a_new_session_reopens_only_the_draft_it_names(folders):
    first = client(folders)
    revision = created(first)
    first.call("create_draft", {"project": "other", "id": "other"})
    fresh = client(folders)  # a new session: no handle and no part of the old one
    assert fresh.context.session != first.context.session
    assert fresh.call("list_local_parts").result.parts == []
    opened = fresh.call("open_draft", {"project": "cell"})
    assert (opened.result.revision, opened.result.components) == (revision, ["two_link_arm"])
    assert fresh.context.local.items() == []


def test_python_and_mcp_make_the_same_definition(folders, tmp_path):
    c = client(folders)
    revision = created(c)
    c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                          "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
    store = ProjectStore(Workspace(*folders))
    store.create("direct", "direct")
    applied = drafts.edit(store, "direct", 1, [drafts.Edit("create", "two_link_arm", ARM)])
    drafts.edit(store, "direct", applied.revision, [drafts.Edit("set", UNIT, "mm")])
    via_mcp = store.open("cell").head.components["two_link_arm"]
    direct = store.open("direct").head.components["two_link_arm"]
    assert D.to_json(via_mcp) == D.to_json(direct)
    bad = [drafts.Edit("set", "two_link_arm/joints/j1/parent", "nowhere")]
    with pytest.raises(drafts.DiagnosticError) as raised:
        drafts.edit(store, "direct", store.open("direct").revision, bad)
    mcp = c.call("edit_draft", {"project": "cell", "expected_revision": revision + 1, "edits": [
        {"op": "set", "path": "two_link_arm/joints/j1/parent", "value": "nowhere"}]})
    assert [d.model_dump() for d in mcp.diagnostics] == [
        d.model_dump() for d in raised.value.diagnostics]


def test_paths_name_ids_not_positions():
    document = {"links": [{"id": "a", "geometry": [{"id": "g"}]}, {"id": "b"}]}
    assert drafts.entity_path("c", document, "links[0].geometry[0].mesh.unit") == \
        "c/links/a/geometry/g/mesh/unit"
    _out, _changed, found = drafts.apply({"c": document}, [drafts.Edit("set", "c/links/zz/x", 1),
                                                           drafts.Edit("set", "c/../x", 1)])
    assert [d.code for d in found] == ["DRAFT_UNKNOWN_ENTITY", "DRAFT_INVALID_PATH"]


def test_a_real_stdio_client_drafts_answers_and_resolves(folders):
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    inputs, outputs = folders

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--input", str(inputs), "--output", str(outputs)],
            cwd=str(root), env=with_path(root))
        async with McpClient(params) as session:
            async def call(name, arguments):
                return (await session.call_tool(name, arguments)).structured_content
            await call("create_draft", {"project": "cell", "id": "cell"})
            await call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
                {"op": "create", "path": "two_link_arm", "value": ARM}]})
            asked = await call("draft_questions", {"project": "cell",
                                                   "component": "two_link_arm"})
            await call("edit_draft", {"project": "cell", "expected_revision": 2, "edits": [
                {"op": "set", "path": asked["needs"]["field"], "value": "mm"}]})
            final = await call("finalize_draft", {"project": "cell", "component":
                                                  "two_link_arm", "folder": "arm"})
            resolved = await call("resolve_assembly", {"spec": {"id": "cell", "instances": [
                {"id": "arm", "source": {"kind": "local", "handle": final["result"]["handle"]},
                 "transform": ZERO}]}})
            return asked, final, resolved

    asked, final, resolved = anyio.run(main)
    assert asked["status"] == "needs_input" and asked["needs"]["field"] == UNIT
    assert final["status"] == "ok", final
    assert resolved["status"] == "ok", resolved
