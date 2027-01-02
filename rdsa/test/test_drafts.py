"""Drafts an agent edits in checked batches (#298): Python, MCP in process, and a real stdio
client give the same normalized definition and diagnostics."""
from __future__ import annotations

import re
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


FLANGE = "two_link_arm/frames/flange/transform/translation_m"


def answered(c: Client) -> int:
    revision = created(c)
    answer = c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                   "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
    assert answer.status == "ok", answer.diagnostics
    return answer.result.revision


def edit_after_first_open(monkeypatch, c: Client, revision: int):
    """Once: right after the first ProjectStore.open returns, another editor saves the flange
    at x = 0.4 m. Nested calls see the real open."""
    original = ProjectStore.open
    state = {"armed": True}

    def open_then_edit(self, name, *args, **kwargs):
        found = original(self, name, *args, **kwargs)
        if state["armed"]:
            state["armed"] = False
            moved = c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                          "edits": [{"op": "set", "path": FLANGE,
                                                     "value": [0.4, 0, 0]}]})
            assert moved.status == "ok", moved.diagnostics
        return found
    monkeypatch.setattr(ProjectStore, "open", open_then_edit)


def flange_of(c: Client, handle: str):
    resolved = c.call("resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": handle}, "transform": ZERO}]}})
    assert resolved.status == "ok", resolved.diagnostics
    return next(f for f in resolved.result.frames if f.name == "arm.flange").xyz_m


def test_finalize_approves_the_revision_it_reports(folders, monkeypatch):
    """#449: an edit saved while finalize_draft runs cannot pair revision 3's number with
    revision 4's flange."""
    c = client(folders)
    revision = answered(c)
    edit_after_first_open(monkeypatch, c, revision)
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    assert final.status == "ok", final.diagnostics
    monkeypatch.undo()
    expected = {3: (0.2, 0.0, 0.1), 4: (0.4, 0.0, 0.1)}[final.result.revision]
    assert flange_of(c, final.result.handle) == pytest.approx(expected)
    assert f"at revision {final.result.revision}" in final.summary


def test_a_stale_expected_revision_approves_nothing(folders):
    c = client(folders)
    revision = answered(c)
    c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.4, 0, 0]}]})
    before = sorted(p.relative_to(folders[1]) for p in folders[1].rglob("*"))
    handles = len(c.context.handles._held) if hasattr(c.context.handles, "_held") \
        else None
    refused = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                        "folder": "arm", "expected_revision": revision})
    assert refused.status == "blocked" and refused.result is None
    assert [(d.code, d.expected, d.observed) for d in refused.diagnostics] == [
        ("PROJECT_REVISION_CONFLICT", revision, revision + 1)]
    assert sorted(p.relative_to(folders[1]) for p in folders[1].rglob("*")) == before
    if handles is not None:
        assert len(c.context.handles._held) == handles
    pinned = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                       "folder": "arm", "expected_revision": revision + 1})
    assert pinned.status == "ok" and pinned.result.revision == revision + 1
    assert flange_of(c, pinned.result.handle) == pytest.approx((0.4, 0.0, 0.1))


def test_questions_report_the_revision_they_read(folders, monkeypatch):
    """#449: draft_questions read its answers and its revision from one snapshot."""
    c = client(folders)
    revision = created(c)  # the unit is still open at this revision
    original = ProjectStore.open
    state = {"armed": True}

    def open_then_answer(self, name, *args, **kwargs):
        found = original(self, name, *args, **kwargs)
        if state["armed"]:
            state["armed"] = False
            c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                  "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
        return found
    monkeypatch.setattr(ProjectStore, "open", open_then_answer)
    asked = c.call("draft_questions", {"project": "cell", "component": "two_link_arm"})
    monkeypatch.undo()
    # Either the old revision with its open question, or the new one with none: never mixed.
    assert (asked.result.revision, asked.result.open) in ((revision, 1), (revision + 1, 0))
    stale = c.call("draft_questions", {"project": "cell", "component": "two_link_arm",
                                       "expected_revision": revision})
    assert stale.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"


@pytest.mark.parametrize("path,value", [
    ("two_link_arm/joints/j1/name/value", "test"),  # below text
    ("two_link_arm/joints/j1/limit/effort/value", 1.0),  # below a number
])
def test_a_path_below_a_value_is_a_correctable_diagnostic(folders, path, value):
    """#456: not INTERNAL_TOOL_ERROR; the batch keeps its revision, and the fixed edit at the
    same expected revision is accepted."""
    c = client(folders)
    revision = answered(c)
    refused = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.3, 0, 0]},
        {"op": "set", "path": path, "value": value}]})
    assert refused.status == "blocked", refused.diagnostics
    assert [(d.code, d.path) for d in refused.diagnostics] == [("DRAFT_INVALID_PATH",
                                                                 "edits[1]")]
    assert refused.diagnostics[0].next_action.startswith("Set ")
    assert c.call("open_draft", {"project": "cell"}).result.revision == revision
    frame = ProjectStore(Workspace(*folders)).open("cell").head.components[
        "two_link_arm"].frames
    assert next(f for f in frame if f.id == "flange").transform.translation_m[0] != 0.3
    fixed = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.3, 0, 0]}]})
    assert fixed.status == "ok", fixed.diagnostics


@pytest.mark.parametrize("leaf", ["text", 3, 2.5, True])
def test_every_kind_of_value_refuses_a_path_below_it(leaf):
    """#456 at the batch boundary, for text, whole numbers, numbers and booleans."""
    document = {"links": [{"id": "a", "flag": leaf}]}
    out, changed, found = drafts.apply({"c": document}, [
        drafts.Edit("set", "c/links/a/name", "ok"),
        drafts.Edit("set", "c/links/a/flag/value", 1)])
    assert [(d.code, d.path, d.observed) for d in found] == [
        ("DRAFT_INVALID_PATH", "edits[1]", "c/links/a/flag/value")]
    assert document == {"links": [{"id": "a", "flag": leaf}]}  # the input is untouched


def test_finalizing_the_same_component_again_gives_the_same_handle(folders):
    """#499: an agent that approved a gripper twice got LOCAL_PART_NAME_CONFLICT for its own
    part and one more call to make. A changed component of that id is still a conflict."""
    c = client(folders)
    revision = answered(c)
    args = {"project": "cell", "component": "two_link_arm", "folder": "arm"}
    first = c.call("finalize_draft", args)
    again = c.call("finalize_draft", args)
    assert first.status == again.status == "ok", again.diagnostics
    assert again.result.handle == first.result.handle
    assert "already" in again.summary
    changed = c.call("edit_draft", {"project": "cell", "expected_revision": revision,
                                    "edits": [{"op": "set", "path": UNIT, "value": "cm"}]})
    assert changed.status == "ok", changed.diagnostics
    other = c.call("finalize_draft", args)
    assert [d.code for d in other.diagnostics] == ["LOCAL_PART_NAME_CONFLICT"]


def test_build_robot_runs_the_authoring_route_and_continues_after_a_question(tmp_path):
    """#500: the route of example:author-robot-from-dh-table in one call, stopping at the
    question an edit_draft batch leaves open, and finishing when called again with its answer."""
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
    import authored_robot
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    zero = authored_robot.ZERO
    edits = authored_robot.binding_edits(source)  # link_1's unit is left out on purpose
    args = {"project": "demo", "id": "demo", "targets": ["ros2_description", "urdf_bundle"],
            "edits": edits, "components": [
                {"id": "demo_arm", "generator": "dh_table", "file": "arm/dh.csv",
                 "folder": "arm", "base": zero, "transform": zero},
                {"id": "demo_jaws", "generator": "parallel_jaws", "file": "gripper/jaws.yaml",
                 "folder": "gripper", "parent": {"component": "demo_arm"}, "transform": zero}]}
    asked = server.call(context, TOOLS["build_robot"], args)
    assert asked.status == "needs_input"
    assert asked.result.stopped_at == "draft_questions"
    assert asked.needs.field == authored_robot.WITHHELD
    assert {f.id for f in asked.result.frames["demo_jaws"]} >= {"finger_left", "pad_right"}
    assert not asked.result.handles and not (work / "demo-urdf_bundle").exists()
    args["edits"] = [*edits, {"op": "set", "path": asked.needs.field, "value": "mm"}]
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    assert [s.tool for s in built.result.steps][:2] == ["open_draft", "edit_draft"]
    assert "draft_generate" not in [s.tool for s in built.result.steps]
    assert set(built.result.handles) == {"demo_arm", "demo_jaws"}
    assert built.result.tcp_xyz_m == pytest.approx((0.62, 0.0, 0.75))
    verified = {e.target: e.verified for e in built.result.exports}
    assert verified["urdf_bundle"] == "static: pass"
    assert all((work / e.path).is_dir() for e in built.result.exports)


def _bodies_call(source):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot

    zero = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
    bodies = []
    for component, link, path, unit, _size, _centre in demo_robot.PIECES:
        body = {"link": f"{component}/{link}", "mesh": path.split("/", 1)[1], "unit": unit}
        if link.startswith("link_"):
            body["in_frame"] = f"dh_{link[5:]}"
        if link.startswith("finger"):  # drawn in the palm frame, closed: the pad is 0.1 up
            body["origin"] = {"translation_m": [0, 0, -0.1], "rpy_rad": [0, 0, 0]}
        bodies.append(body)
    return {"project": "demo", "id": "demo", "targets": ["ros2_description", "urdf_bundle"],
            "bodies": bodies, "masses_file": "masses.yaml", "profile": "dynamic",
            "components": [
                {"id": "demo_arm", "generator": "dh_table", "file": "arm/dh.csv",
                 "folder": "arm", "base": zero, "transform": zero},
                {"id": "demo_jaws", "generator": "parallel_jaws", "file": "gripper/jaws.yaml",
                 "folder": "gripper", "parent": {"component": "demo_arm"}, "transform": zero}]}


def test_build_robot_reads_bodies_and_masses_and_delivers_where_asked(tmp_path):
    """#519 (benchmark #437, pair 6): the MCP agent spent about 30 s typing every mesh binding and
    mass into two build_robot calls and 19 s copying the exports into the folders asked for.
    Now bodies and masses_file say it in a few lines, and deliver writes the package and one
    URDF there. The result is scored by the benchmark's own scorer against case set v2."""
    import json
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    sys.path.insert(0, str(ROOT / "benchmarks" / "mcp-agents"))
    import demo_robot
    from agentbench import cases, score, urdf
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    args = {**_bodies_call(source), "deliver": {"package": "package", "urdf": "robot.urdf"}}
    assert len(json.dumps(args)) < 3000  # pair 6's second call was 5.7 KB
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    assert built.result.delivered == {"package": "package", "urdf": "robot.urdf"}
    assert (work / "package" / "package.xml").is_file()
    robot = urdf.parse((work / "robot.urdf").read_text())
    _digest, found = cases.load(2)
    status, notes = score.compare_bodies(robot, found["custom-arm-valid"].bodies())
    assert status == "PASS", notes
    assert score.compare_frames(robot, found["custom-arm-valid"].frames())[0] == "PASS"
    meshes = urdf.collisions(robot, work / "robot.urdf", work)
    assert meshes and not [g.problem for g in meshes if g.problem]  # into the package
    # #437 pair 7: the agent moved the draft's exports out of output/ (7 s) and wrote its own
    # check of the frames against dh.csv (16 s). The exports now stay inside the draft's folder,
    # and the check is RDSA's, against the delivered file.
    assert sorted(p.name for p in work.iterdir() if p.name != ".rdsa-staging") == [
        "demo", "package", "robot.urdf"]
    assert all(e.path.startswith("demo/outputs/") for e in built.result.exports)
    checked = built.result.checks[0]
    assert [c.id for c in built.result.checks] == ["kinematics.dh_table", "delivery.urdf"]
    assert (checked.id, checked.status) == ("kinematics.dh_table", "pass"), checked
    assert checked.summary.startswith("robot.urdf: DH frames 1-6 and the flange of demo_arm")
    assert "51 joint vectors: 0 differences" in checked.summary
    again = server.call(context, TOOLS["build_robot"], args)
    assert [(d.code, d.path) for d in again.diagnostics] == [  # never over anything, and
        ("OUTPUT_EXISTS", "deliver.package"), ("OUTPUT_EXISTS", "deliver.urdf")]  # both named
    assert again.result.stopped_at == "build_robot" and not again.result.steps  # before writing
    assert built.result.status == "pass"


@pytest.mark.parametrize("change,code", [
    ({"masses_file": "arm/dh.csv"}, "ARGUMENT_INVALID"),
    ({"bodies": [{"link": "nobody/link_1", "mesh": "x.stl", "unit": "mm"}]},
     "ARGUMENT_INVALID"),
    ({"deliver": {"package": "package"}, "targets": ["urdf_bundle"]}, "ARGUMENT_CONFLICT")])
def test_build_robot_refuses_bodies_masses_or_deliveries_it_cannot_use(tmp_path, change, code):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    answer = server.call(context, TOOLS["build_robot"], {**_bodies_call(source), **change})
    assert answer.status != "ok"
    assert [d.code for d in answer.diagnostics][:1] == [code], answer.diagnostics


def _demo(tmp_path):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    return source, work, server.context_of(server.arguments(
        ["--input", str(source), "--output", str(work)]))


def _paused(context, source):
    """#535 step 1: the first call stops at draft_questions with both components generated."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    args = {**_bodies_call(source), "deliver": {"package": "package", "urdf": "robot.urdf"}}
    asked = server.call(context, TOOLS["build_robot"], {**args, "bodies": [],
                                                        "masses_file": None})
    assert asked.status == "needs_input" and asked.result.stopped_at == "draft_questions"
    return args


@pytest.mark.parametrize("change", ["base", "tool", "csv"])
def test_build_robot_refuses_a_draft_generated_from_other_inputs(tmp_path, change):
    """#535: resumed with the arm's base moved by a metre, build_robot kept the generated arm
    and exported the old geometry; the DH check saw it only after delivery. Now a changed base,
    tool or table at the same path is refused before anything is written, and the same inputs
    again still continue (user edits stay)."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _demo(tmp_path)
    args = _paused(context, source)
    arm = args["components"][0]
    if change == "base":
        arm["base"] = {"translation_m": [1, 0, 0], "rpy_rad": [0, 0, 0]}
    elif change == "tool":
        arm["tool"] = {"translation_m": [0, 0, 0.1], "rpy_rad": [0, 0, 0]}
    else:
        table = source / "arm" / "dh.csv"
        lines = table.read_text().splitlines()
        row = lines[-1].split(",")
        row[4] = str(float(row[4]) + 10)  # j6: d 10 mm longer
        table.write_text("\n".join([*lines[:-1], ",".join(row)]) + "\n")
    before = sorted(p.relative_to(work) for p in work.rglob("*"))
    answer = server.call(context, TOOLS["build_robot"], args)
    assert answer.status == "blocked"
    assert [(d.code, d.entity) for d in answer.diagnostics] == [
        ("DRAFT_INPUTS_CHANGED", "demo_arm")], answer.diagnostics
    assert "new project" in answer.diagnostics[0].next_action
    assert not answer.result.steps
    assert sorted(p.relative_to(work) for p in work.rglob("*")) == before
    fresh = server.call(context, TOOLS["build_robot"], {**args, "project": "moved"})
    assert fresh.status == "ok", fresh.diagnostics  # a new project takes the new inputs
    assert fresh.result.status == "pass"


def test_build_robot_continues_a_draft_with_the_same_inputs_and_keeps_its_edits(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _demo(tmp_path)
    args = _paused(context, source)
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    assert not [d for d in built.diagnostics if d.code.startswith("DRAFT_INPUTS")]
    assert "draft_generate" not in [s.tool for s in built.result.steps]
    assert built.result.status == "pass"


def test_build_robot_result_fails_when_a_check_fails(tmp_path, monkeypatch):
    """#536: 10 pose diagnostics and kinematics.dh_table fail came back as status ok and
    outcome ok. The answer is still a report (status ok), but result.status is fail, the summary
    leads with it, and rdsa.api.outcome says verification_failed."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS
    from rdsa.operations import build

    from rdsa import api

    source, work, context = _demo(tmp_path)
    passing = server.call(context, TOOLS["build_robot"], _bodies_call(source))
    assert passing.result.status == "pass" and api.outcome(passing) == "ok"
    real = build._check_tables

    def failing(context, args, out):
        found = real(context, args, out)
        out.checks[0] = out.checks[0].model_copy(update={"status": "fail"})
        return found

    monkeypatch.setattr(build, "_check_tables", failing)
    answer = server.call(context, TOOLS["build_robot"], {**_bodies_call(source), "project": "b"})
    assert answer.status == "ok"
    assert answer.result.status == "fail"
    assert answer.summary.startswith("CHECKS FAIL: kinematics.dh_table")
    assert api.outcome(answer) == "verification_failed"
    reply = server._result(answer)
    assert reply.structured_content["result"]["status"] == "fail"


@pytest.mark.parametrize("deliver,taken", [
    ({"package": "partial", "urdf": "occupied.urdf"}, "occupied.urdf"),
    ({"package": "partial", "urdf": "occupied.urdf"}, "partial"),
    ({"urdf": "occupied.urdf"}, "meshes")])
def test_build_robot_checks_every_delivery_path_before_writing(tmp_path, deliver, taken):
    """#537: with occupied.urdf taken, build_robot published the package, then refused the URDF,
    and a retry with a free URDF name was refused for the package it had left. Now every path is
    checked first, before the draft is written; a free retry then succeeds."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _demo(tmp_path)
    (work / taken).write_text("original")
    args = {**_bodies_call(source), "deliver": deliver}
    if "package" not in deliver:
        args["targets"] = ["urdf_bundle"]
    answer = server.call(context, TOOLS["build_robot"], args)
    assert answer.status == "blocked"
    assert [d.code for d in answer.diagnostics] == ["OUTPUT_EXISTS"], answer.diagnostics
    assert (work / taken).read_text() == "original"
    assert sorted(p.name for p in work.iterdir() if p.name != ".rdsa-staging") in (
        [taken], ["demo", taken])
    assert not (work / "partial").is_dir()
    if taken == "meshes":  # found only once the export names its folders: nothing delivered
        assert answer.result.stopped_at == "deliver" and answer.result.exports
    else:
        assert answer.result.stopped_at == "build_robot" and not (work / "demo").exists()
    free = {k: ("free.urdf" if k == "urdf" else "package2") for k in deliver}
    if taken == "meshes":
        free = {"urdf": "robot/free.urdf"}
    retry = server.call(context, TOOLS["build_robot"], {**args, "deliver": free})
    assert retry.status == "ok", retry.diagnostics
    assert set(retry.result.delivered.values()) >= set(free.values())


def test_build_robot_refuses_a_urdf_inside_the_package(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _demo(tmp_path)
    answer = server.call(context, TOOLS["build_robot"], {
        **_bodies_call(source), "deliver": {"package": "pkg", "urdf": "pkg/robot.urdf"}})
    assert [d.code for d in answer.diagnostics] == ["ARGUMENT_CONFLICT"]
    assert not any(p.name != ".rdsa-staging" for p in work.iterdir())


def test_build_robot_names_what_a_late_delivery_conflict_left(tmp_path, monkeypatch):
    """#537: a path taken between the check and its write stops the delivery; nothing that was
    there is removed and the answer lists what was written."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS
    from rdsa.workspace import roots

    source, work, context = _demo(tmp_path)
    real = roots.Workspace.output_path
    seen = []

    def racing(self, name):
        path = real(self, name)
        if name == "late.urdf":
            seen.append(name)
            if len(seen) == 2:  # the write's own check: another program took it
                path.write_text("theirs")
        return path

    monkeypatch.setattr(roots.Workspace, "output_path", racing)
    answer = server.call(context, TOOLS["build_robot"], {
        **_bodies_call(source), "deliver": {"package": "pkg", "urdf": "late.urdf"}})
    assert answer.status == "blocked"
    codes = [d.code for d in answer.diagnostics]
    assert codes[-1] == "OUTPUT_PARTIAL", answer.diagnostics
    assert answer.result.delivered == {"package": "pkg"}
    assert (work / "late.urdf").read_text() == "theirs"
    assert (work / "pkg" / "package.xml").is_file()


def test_build_robot_refuses_a_parent_outside_the_call(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    context = server.context_of(server.arguments(["--output", str(tmp_path)]))
    zero = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
    answer = server.call(context, TOOLS["build_robot"], {
        "project": "p", "id": "p", "components": [
            {"id": "jaws", "generator": "parallel_jaws", "file": "j.yaml", "folder": ".",
             "parent": {"component": "arm"}, "transform": zero}]})
    assert answer.status == "blocked"
    assert [d.code for d in answer.diagnostics] == ["SPEC_UNKNOWN_PARENT"]
    assert not any(tmp_path.iterdir())  # nothing was written



@pytest.mark.parametrize("generator,file,component", [
    ("dh_table", "arm/dh.csv", "demo_arm"), ("parallel_jaws", "gripper/jaws.yaml", "demo_jaws")])
def test_draft_generate_says_where_the_frames_of_its_links_are(tmp_path, generator, file,
                                                               component):
    """#502: an agent places meshes and centres of mass in these frames, so it must not have to
    read the generator's source to know them."""
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.authoring import frames as F
    from rdsa.mcp import server
    from rdsa.mcp.authoring_tools import _store
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    server.call(context, TOOLS["create_draft"], {"project": "p", "id": "p"})
    made = server.call(context, TOOLS["draft_generate"], {
        "project": "p", "expected_revision": 1, "id": component, "generator": generator,
        "file": file, **({"base": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}
                         if generator == "dh_table" else {})})
    assert made.status == "ok", made.diagnostics
    definition = _store(context, write=False).open("p").head.components[component]
    poses = F.link_poses(definition)
    links = {f.id: f for f in made.result.frames if f.kind == "link"}
    assert set(links) == {link.id for link in definition.links}
    assert f"{len(links)} link frames" in made.summary
    named = {f.id: f for f in made.result.frames if f.kind == "frame"}
    assert set(named) == {f.id for f in definition.frames if f.transform is not None}
    for found in made.result.frames:
        want = F.to_transform(F.frame_pose(definition, found.id, poses=poses))
        assert found.translation_m == pytest.approx(want.translation_m, abs=1e-12)
        assert found.rpy_rad == pytest.approx(want.rpy_rad, abs=1e-12)
    if generator == "parallel_jaws":  # the pads face each other on the palm's z axis
        assert links["finger_left"].translation_m[1] == pytest.approx(
            -links["finger_right"].translation_m[1])
        assert named["pad_right"].rpy_rad[2] == pytest.approx(3.141592653589793)


def test_inspect_geometry_gives_what_it_measured_of_each_mesh(tmp_path):
    """#503: bounds, triangles and watertight, so an agent does not parse meshes itself."""
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source = tmp_path / "source"
    demo_robot.write(source)
    context = server.context_of(server.arguments(["--input", str(source)]))
    found = server.call(context, TOOLS["inspect_geometry"], {"folder": "."})
    assets = {a.path: a for a in found.result.assets}
    assert assets["masses.yaml"].mesh is None
    for _component, _link, path, unit, size, centre in demo_robot.PIECES:
        mesh = assets[path].mesh
        scale = 1000.0 if unit == "mm" else 1.0
        assert mesh.watertight == "pass" and mesh.bodies == 1 and mesh.triangles == 12
        for i in range(3):
            assert mesh.bounds_min[i] == pytest.approx((centre[i] - size[i] / 2) * scale)
            assert mesh.bounds_max[i] == pytest.approx((centre[i] + size[i] / 2) * scale)


def test_edit_draft_shows_the_shapes_of_a_geometry_and_an_inertial():
    """#503: the schema says what a geometry list and an inertial look like, and a value
    written that way is accepted (authored_robot.binding_edits writes them so)."""
    from rdsa.mcp.authoring_tools import VALUE_SHAPES, EditInput

    schema = EditInput.model_json_schema()
    text = str(schema)
    for word in ("links/<link>/geometry", "links/<link>/inertial", "mass_kg", "center_of_mass",
                 "ixx", "translation_m", "rpy_rad", "role"):
        assert word in VALUE_SHAPES and word in text


def _demo_draft(tmp_path):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    server.call(context, TOOLS["create_draft"], {"project": "p", "id": "p"})
    server.call(context, TOOLS["draft_generate"], {
        "project": "p", "expected_revision": 1, "id": "demo_arm", "generator": "dh_table",
        "file": "arm/dh.csv", "base": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}})
    server.call(context, TOOLS["draft_generate"], {
        "project": "p", "expected_revision": 2, "id": "demo_jaws",
        "generator": "parallel_jaws", "file": "gripper/jaws.yaml"})
    return context


def test_an_origin_given_in_a_frame_of_its_link_is_written_in_the_link_frame(tmp_path):
    """#505: data drawn in DH frame 3 or at a pad needs no rotation math from the agent."""
    from rdsa.authoring import frames as F
    from rdsa.mcp import server
    from rdsa.mcp.authoring_tools import _store
    from rdsa.mcp.tools import TOOLS

    context = _demo_draft(tmp_path)
    given = {"translation_m": [0.01, 0.02, 0.03], "rpy_rad": [0.1, 0.2, 0.3]}
    edited = server.call(context, TOOLS["edit_draft"], {
        "project": "p", "expected_revision": 3, "edits": [
            {"op": "set", "path": "demo_arm/links/link_3/geometry", "value": [
                {"id": "body", "role": "both", "shape": "mesh", "in_frame": "dh_3",
                 "mesh": {"path": "arm/meshes/link_3.obj", "unit": "mm"}, "origin": given}]},
            {"op": "set", "path": "demo_arm/links/link_3/inertial", "value": {
                "mass_kg": 2.7, "in_frame": "dh_3", "center_of_mass": given,
                "inertia": {"ixx": 1e-3, "ixy": 0, "ixz": 0, "iyy": 1e-3, "iyz": 0,
                            "izz": 1e-3}}},
            {"op": "set", "path": "demo_jaws/links/finger_right/geometry", "value": [
                {"id": "body", "role": "both", "shape": "mesh", "in_frame": "pad_right",
                 "mesh": {"path": "gripper/meshes/finger.obj", "unit": "mm"}}]}]})
    assert edited.status == "ok", edited.diagnostics
    head = _store(context, write=False).open("p").head.components
    arm, jaws = head["demo_arm"], head["demo_jaws"]
    link_3 = next(link for link in arm.links if link.id == "link_3")
    dh_3 = next(f for f in arm.frames if f.id == "dh_3")
    want = F.to_transform(F.times(F.from_transform(dh_3.transform),
                                  F.from_transform(F.Transform(**given))))
    for got in (link_3.geometry[0].origin, link_3.inertial.center_of_mass):
        assert got.translation_m == pytest.approx(want.translation_m, abs=1e-12)
        assert got.rpy_rad == pytest.approx(want.rpy_rad, abs=1e-12)
    finger = next(link for link in jaws.links if link.id == "finger_right")
    assert finger.geometry[0].origin.rpy_rad[2] == pytest.approx(3.141592653589793)


@pytest.mark.parametrize("frame,code", [("dh_4", "FRAME_ON_OTHER_LINK"),
                                        ("nowhere", "ARGUMENT_UNKNOWN_FRAME")])
def test_an_origin_in_a_frame_of_another_link_or_none_is_refused(tmp_path, frame, code):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    context = _demo_draft(tmp_path)
    refused = server.call(context, TOOLS["edit_draft"], {
        "project": "p", "expected_revision": 3, "edits": [
            {"op": "set", "path": "demo_arm/links/link_3/inertial", "value": {
                "mass_kg": 2.7, "in_frame": frame}}]})
    assert refused.status != "ok"
    assert refused.diagnostics[0].code == code


def _pair8(source, *, base=True, at_zero=True):
    """The arguments of #437 pair 8, written the way the prompt words them: the base in DH
    frame 0, each arm link in its DH frame, the palm and the fingers in the palm frame, closed."""
    args = _bodies_call(source)
    for body in args["bodies"]:
        component, link = body["link"].split("/")
        if link == "base_link":
            body["in_frame"] = "dh_0"
        if component == "demo_jaws":
            body.pop("origin", None)
            body["in_frame"] = "palm"
            if at_zero and link != "palm":
                body["at_zero"] = True
    if not base:
        del args["components"][0]["base"]
    return args


def _pair8_context(tmp_path):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    return source, work, server.context_of(server.arguments(["--input", str(source),
                                                             "--output", str(work)]))


def test_build_robot_reports_every_argument_problem_before_writing(tmp_path):
    """#530 (benchmark #437, pair 8): three calls in a row were refused, one problem each, and
    the agent read the draft's files to find the frames. Now the arguments are checked against
    the components made in memory first, and every problem comes back in one answer."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _pair8_context(tmp_path)
    answer = server.call(context, TOOLS["build_robot"], _pair8(source, base=False,
                                                              at_zero=False))
    assert answer.status == "blocked"
    codes = sorted(d.code for d in answer.diagnostics)
    # the base, and each finger's mesh and its mass: one answer where pair 8 needed three
    assert codes == ["DH_MISSING_BASE", *["FRAME_ON_OTHER_LINK"] * 4], codes
    assert "at_zero" in next(d.next_action for d in answer.diagnostics
                             if d.code == "FRAME_ON_OTHER_LINK")
    assert answer.result.stopped_at == "build_robot" and not answer.result.steps
    assert {f.id for f in answer.result.frames["demo_jaws"]} >= {"palm", "pad_left"}
    assert [p.name for p in work.iterdir() if p.name != ".rdsa-staging"] == []  # nothing written


def test_build_robot_takes_dh_0_and_frames_drawn_at_zero(tmp_path):
    """#530: the base drawn in DH frame 0 and the fingers drawn in the palm frame with the jaws
    closed, as the case says it, give the same robot the scorer expects, in one call, and the
    answer says where every mesh and mass is in world."""
    import sys

    sys.path.insert(0, str(ROOT / "benchmarks" / "mcp-agents"))
    from agentbench import cases, score, urdf
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _pair8_context(tmp_path)
    args = {**_pair8(source), "deliver": {"package": "package", "urdf": "robot.urdf"}}
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    robot = urdf.parse((work / "robot.urdf").read_text())
    _digest, found = cases.load(2)
    status, notes = score.compare_bodies(robot, found["custom-arm-valid"].bodies())
    assert status == "PASS", notes
    placed = {p.link: p for p in built.result.bodies}
    assert set(placed) == {b["link"] for b in args["bodies"]}
    assert placed["demo_arm/base_link"].mesh_xyz_m == pytest.approx((0, 0, 0))
    # the fingers' meshes sit where the palm frame is: the case draws them there, closed
    palm = placed["demo_jaws/palm"].mesh_xyz_m
    assert placed["demo_jaws/finger_left"].mesh_xyz_m == pytest.approx(palm)
    assert all(p.com_xyz_m is not None for p in placed.values())
    # #533 (pair 9): the names and mesh files of the delivered URDF, which the agent listed
    # with its own script
    delivery = next(c for c in built.result.checks if c.id == "delivery.urdf")
    assert delivery.status == "pass", delivery.summary
    assert "demo_arm_link_6" in delivery.summary and "demo_jaws_finger_left_joint (prismatic)" \
        in delivery.summary and "all 20 mesh files it names are there" in delivery.summary
    from rdsa.operations.build import _delivery

    # pair 10: the agent computed every link's box in world to ask about link_4 (350 mm wide)
    # and the closed fingers overlapping: the answer now carries both
    boxes = {b.link: b for b in built.result.boxes}
    assert len(boxes) == 10
    assert {b.watertight for b in boxes.values()} == {"pass"}  # 3 of 5 agents inspected them
    assert boxes["demo_arm_link_4"].min_m[1] == pytest.approx(-0.175)
    assert boxes["demo_arm_link_4"].max_m[1] == pytest.approx(0.175)
    met = {(n.a, n.b): n for n in built.result.neighbours}
    fingers = met[("demo_jaws_finger_left", "demo_jaws_finger_right")]
    assert fingers.relation == "siblings" and fingers.overlap_m == pytest.approx(0.01)
    assert met[("demo_arm_link_6", "demo_jaws_palm")].gap_m == pytest.approx(0.02)  # via flange
    assert met[("demo_arm_link_4", "demo_arm_link_5")].gap_m == pytest.approx(0.1)
    (work / "package" / "meshes" / "demo_jaws" / "meshes" / "finger.obj").unlink()
    [broken] = _delivery(context, built.result)
    assert broken.status == "fail" and "4 of 20 mesh files missing" in broken.summary


def test_in_link_frame_knows_dh_0_and_needs_at_zero_across_links():
    from rdsa.authoring import dh, gripper
    from rdsa.authoring import frames as F
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.contracts.spec import Transform

    text = ("# convention: standard\n# length_unit: m\n# angle_unit: rad\n"
            "joint,type,a,alpha,d,theta,lower,upper\nj1,revolute,0.1,0,0.3,0,-3,3\n")
    table, _ = dh.read_csv(text)
    base = Transform(translation_m=(0.0, 0.0, 0.5), rpy_rad=(0.0, 0.0, 0.0))
    arm, _ = dh.build(table.model_copy(update={"base": base}), id="arm")
    zero = Transform(translation_m=(0.0, 0.0, 0.0), rpy_rad=(0.0, 0.0, 0.0))
    assert F.in_link_frame(arm, "base_link", "dh_0", zero).translation_m == pytest.approx(
        (0, 0, 0.5))
    assert "dh_0" in F.frame_names(arm)
    with pytest.raises(DiagnosticError) as refused:
        F.in_link_frame(arm, "base_link", "dh_9", zero)
    assert refused.value.diagnostics[0].code == "ARGUMENT_UNKNOWN_FRAME"
    assert "dh_0" in refused.value.diagnostics[0].expected
    jaws, _ = gripper.parallel_jaws("jaws", closed_gap_m=0.02, open_gap_m=0.08,
                                    pad_height_m=0.1, palm_to_tcp=Transform(
                                        translation_m=(0, 0, 0.15), rpy_rad=(0, 0, 0)))
    with pytest.raises(DiagnosticError) as refused:
        F.in_link_frame(jaws, "finger_left", "palm", zero)
    assert refused.value.diagnostics[0].code == "FRAME_ON_OTHER_LINK"
    placed = F.in_link_frame(jaws, "finger_left", "palm", zero, at_zero=True)
    finger = F.link_poses(jaws)["finger_left"]
    assert placed.translation_m == pytest.approx(tuple(-finger[i][3] for i in range(3)))


def test_edit_draft_reports_every_in_frame_problem_at_once(tmp_path):
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _pair8_context(tmp_path)
    call = lambda tool, args: server.call(context, TOOLS[tool], args)  # noqa: E731
    call("create_draft", {"project": "p", "id": "p"})
    made = call("draft_generate", {"project": "p", "expected_revision": 1, "id": "jaws",
                                   "generator": "parallel_jaws", "file": "gripper/jaws.yaml"})
    assert made.status == "ok", made.diagnostics
    box = {"id": "b", "role": "both", "shape": "box", "size_m": [0.01, 0.01, 0.01]}
    answer = call("edit_draft", {"project": "p", "expected_revision": made.result.revision,
                                 "edits": [
        {"op": "set", "path": "jaws/links/finger_left/geometry",
         "value": [{**box, "in_frame": "palm"}]},
        {"op": "set", "path": "jaws/links/finger_right/geometry",
         "value": [{**box, "in_frame": "nowhere"}]}]})
    assert answer.status == "blocked"
    assert [d.code for d in answer.diagnostics] == ["FRAME_ON_OTHER_LINK",
                                                    "ARGUMENT_UNKNOWN_FRAME"]


def test_build_robot_takes_the_unit_a_collada_file_states(tmp_path):
    """#548 (benchmark #437, pairs 16-20): every MCP agent left out the unit of the two COLLADA
    meshes, which state it in <asset><unit meter>, and every first call stopped at
    DEFINITION_MISSING_UNIT. The unit the file states is now taken, and the robot is the same
    as with the unit given; a file that states none is still a question."""
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    results = []
    for drop in (False, True):
        source, work, context = _pair8_context(tmp_path / str(drop))
        args = {**_pair8(source), "deliver": {"package": "package", "urdf": "robot.urdf"}}
        for body in args["bodies"]:
            if drop and body["mesh"].endswith(".dae"):
                body.pop("unit")
        built = server.call(context, TOOLS["build_robot"], args)
        assert built.status == "ok", built.diagnostics
        results.append((built.result.model_revision, (work / "robot.urdf").read_text()))
    assert results[0] == results[1]
    source, work, context = _pair8_context(tmp_path / "plain")
    dae = source / "arm" / "meshes" / "link_5.dae"
    dae.write_text(re.sub(r"<unit[^>]*/>", "", dae.read_text()))
    args = _pair8(source)
    for body in args["bodies"]:
        if body["mesh"].endswith(".dae"):
            body.pop("unit")
    asked = server.call(context, TOOLS["build_robot"], args)
    assert asked.status == "needs_input"
    assert [d.path for d in asked.diagnostics] == ["demo_arm/links/link_5/geometry/body/mesh/unit"]


def test_build_robot_warns_when_the_mount_repeats_the_adapter(tmp_path):
    """#561 (benchmark #437, pairs 21-25): two agents mounted the jaws with the adapter of
    jaws.yaml, which the component already holds, saw the palm 20 mm out and built again. The
    description now says so, and the answer warns, without refusing: both may be meant."""
    import yaml
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work, context = _pair8_context(tmp_path)
    adapter = yaml.safe_load((source / "gripper" / "jaws.yaml").read_text())["adapter"]
    assert any(adapter["translation_m"])
    args = _pair8(source)
    args["components"][1]["transform"] = adapter
    built = server.call(context, TOOLS["build_robot"], args)
    assert built.status == "ok", built.diagnostics
    [warned] = [d for d in built.diagnostics if d.code == "MOUNT_REPEATS_ADAPTER"]
    assert warned.severity == "warning" and warned.path == "components.1.transform"
    again = server.call(context, TOOLS["build_robot"], {**_pair8(source), "project": "zero"})
    assert not [d for d in again.diagnostics if d.code == "MOUNT_REPEATS_ADAPTER"]


def test_plan_workflow_plans_the_build_robot_route_from_local_files(tmp_path):
    """#571: on the workflow route no agent could start from raw files, because plan_workflow
    took only a written plan, a recipe or an approved model's exports. Now it takes build, the
    arguments of build_robot, and plans the same tools one step each; run_workflow runs them
    and delivers the same robot."""
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    sys.path.insert(0, str(ROOT / "benchmarks" / "mcp-agents"))
    import demo_robot
    from agentbench import cases, score, urdf
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    build = _bodies_call(source)
    planned = server.call(context, TOOLS["plan_workflow"], {"name": "demo", "build": build})
    assert planned.status == "ok", planned.diagnostics
    assert not any(work.iterdir())  # planning writes nothing
    document = planned.result.plan_document
    assert [s["operation"] for s in document["steps"]][:5] == [
        "create_draft", "draft_generate", "draft_generate", "edit_draft", "draft_questions"]
    operations = [s["operation"] for s in document["steps"]]
    assert operations.count("finalize_draft") == 2 and "resolve_assembly" in operations
    assert operations.count("export_model") == 2
    ran = server.call(context, TOOLS["run_workflow"], {"name": "demo", "build": build})
    assert ran.status == "ok", (ran.summary, ran.diagnostics)
    assert ran.result.state == "completed"
    package = work / "demo-ros2_description" / "demo_description"
    assert (package / "package.xml").is_file()
    robot = urdf.parse(next((package / "urdf").glob("*.urdf")).read_text())
    _digest, found = cases.load(2)
    assert score.compare_bodies(robot, found["custom-arm-valid"].bodies())[0] == "PASS"
    assert score.compare_frames(robot, found["custom-arm-valid"].frames())[0] == "PASS"
    verified = ran.result.targets["urdf_bundle"]
    assert verified["state"] == "verified", verified


@pytest.mark.parametrize("change,code", [
    ({"deliver": {"package": "package"}}, "ARGUMENT_UNSUPPORTED"),
    ({"masses_file": "arm/dh.csv"}, "ARGUMENT_INVALID")])
def test_plan_workflow_refuses_build_arguments_it_cannot_use(tmp_path, change, code):
    import sys

    sys.path.insert(0, str(ROOT / "tools"))
    import demo_robot
    from rdsa.mcp import server
    from rdsa.mcp.tools import TOOLS

    source, work = tmp_path / "source", tmp_path / "work"
    demo_robot.write(source)
    work.mkdir()
    context = server.context_of(server.arguments(["--input", str(source), "--output",
                                                  str(work)]))
    answer = server.call(context, TOOLS["plan_workflow"], {
        "name": "demo", "build": {**_bodies_call(source), **change}})
    assert answer.status in ("blocked", "error")
    assert code in [d.code for d in answer.diagnostics], answer.diagnostics
    assert not any(work.iterdir())
