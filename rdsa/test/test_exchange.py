"""A draft handed between an agent and the Robot Designer as files (#304).

The agent's side is here; the browser's is frontend/src/__tests__/draftExchange.test.ts. This
test writes the draft's ZIP for it (frontend/src/__tests__/exchangeCases.json, with
RDSA_WRITE_CASES=1) and applies the change file it writes (exchangeChange.json) in a fresh MCP
process, as an agent would after the engineer fixed the draft.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import os
import shutil
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from local_fixtures import stl
from rdsa.api import Client
from rdsa.authoring import exchange
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.project.archive import export_archive
from rdsa.project.store import ProjectStore
from rdsa.workspace.roots import Workspace

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "rdsa_parts" / "catalog.yaml"
CASES = ROOT / "frontend" / "src" / "__tests__" / "exchangeCases.json"
CHANGE = ROOT / "frontend" / "src" / "__tests__" / "exchangeChange.json"
ZERO = {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}
TCP = "two_link_arm/frames/tool/transform"


def arm_without_tcp() -> dict:
    """The two-link arm of #292 whose TCP has no known place: the agent stops on it."""
    arm = yaml.safe_load((ROOT / "schemas/examples/robot-definition/two_link_arm.yaml").read_text())
    tool = next(f for f in arm["frames"] if f["id"] == "tool")
    tool.pop("transform")
    return arm


def clock() -> datetime:
    return datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def drafted(c: Client) -> int:
    """The agent's draft: created, the arm added, stopped on the TCP. Revision 2."""
    assert c.call("create_draft", {"project": "cell", "id": "cell", "title": "Cell"}).status == "ok"
    answer = c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "two_link_arm", "value": arm_without_tcp()}]})
    assert answer.status == "ok", answer.diagnostics
    return answer.result.revision


def change() -> dict:
    if not CHANGE.exists():
        pytest.skip("run the frontend test draftExchange.test.ts with RDSA_WRITE_CASES=1 first")
    return json.loads(CHANGE.read_text())


def given(inputs: Path, data: dict, name: str = "change.json") -> str:
    (inputs / name).write_text(json.dumps(data))
    return name


def test_the_draft_stops_on_the_tcp_and_is_exported_for_the_browser(folders):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    asked = c.call("draft_questions", {"project": "cell", "component": "two_link_arm"})
    assert asked.status == "needs_input"
    fields = [d.path for d in asked.diagnostics]
    assert TCP in fields
    store = ProjectStore(Workspace(inputs, outputs), clock=clock)
    # The browser's case is made with a fixed clock, so the committed file can be compared.
    shutil.rmtree(outputs / "cell")
    store.create("cell", "cell", "Cell", message="new draft")
    from rdsa.authoring import drafts
    drafts.edit(store, "cell", 1, [drafts.Edit(op="create", path="two_link_arm",
                                               value=arm_without_tcp())])
    export_archive(store, "cell", "cell.zip")
    data = (outputs / "cell.zip").read_bytes()
    # Meanwhile the agent goes on: a newer revision that places the TCP its own way.
    drafts.edit(store, "cell", 2, [
        drafts.Edit(op="set", path="two_link_arm/name", value="Renamed by the agent"),
        drafts.Edit(op="set", path=TCP, value={"translation_m": [0.25, 0, 0.05],
                                                "rpy_rad": [0, 0, 0]})])
    export_archive(store, "cell", "cell-r3.zip")
    newer = (outputs / "cell-r3.zip").read_bytes()
    case = {"archive_base64": base64.b64encode(data).decode(), "project_id": "cell",
            "revision": revision, "component": "two_link_arm", "questions": sorted(fields),
            "newer_base64": base64.b64encode(newer).decode(), "newer_revision": 3}
    text = json.dumps(case, indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES") == "1":
        CASES.write_text(text)
    assert CASES.read_text() == text, "run RDSA_WRITE_CASES=1 pytest test_exchange.py"


def test_the_browsers_change_resolves_in_a_new_mcp_process(folders):
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    inputs, outputs = folders
    drafted(Client([CATALOG], inputs, outputs))  # the agent's first session ends here
    name = given(inputs, change())
    root = Path(__file__).resolve().parents[1]

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--catalog-file", str(CATALOG),
                                          "--input", str(inputs), "--output", str(outputs)],
            cwd=str(root), env=with_path(root))
        async with McpClient(params) as session:
            async def call(tool, arguments):
                return (await session.call_tool(tool, arguments)).structured_content
            applied = await call("apply_draft_change", {"project": "cell", "file": name})
            again = await call("apply_draft_change", {"project": "cell", "file": name})
            asked = await call("draft_questions", {"project": "cell",
                                                   "component": "two_link_arm"})
            final = await call("finalize_draft", {"project": "cell", "component":
                                                  "two_link_arm", "folder": "arm"})
            resolved = await call("resolve_assembly", {"spec": {"id": "cell", "instances": [
                {"id": "arm", "source": {"kind": "local", "handle": final["result"]["handle"]},
                 "transform": ZERO}]}})
            return applied, again, asked, final, resolved

    applied, again, asked, final, resolved = anyio.run(main)
    assert applied["status"] == "ok", applied
    assert applied["result"]["revision"] == 3 and TCP in applied["result"]["changed"]
    assert "DEFINITION_MISSING_TRANSFORM" in applied["result"]["answered"]
    assert again["result"]["reused"] is True and again["result"]["revision"] == 3
    assert asked["status"] == "ok", asked
    assert final["status"] == "ok", final
    assert resolved["status"] == "ok", resolved
    tool = next(f for f in resolved["result"]["frames"] if f["name"] == "arm.tcp")
    # The frame of role tcp. link1 is 0.1 m up at the reference pose; the engineer placed the
    # TCP at (0.2, 0.03, 0.05) on it, turned 90 degrees about y.
    assert tool["xyz_m"] == pytest.approx([0.2, 0.03, 0.15])
    assert tool["rpy_rad"] == pytest.approx([0.0, math.pi / 2, 0.0])


def test_the_agent_exports_its_draft_for_the_designer_and_never_overwrites(folders):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    exported = c.call("export_draft", {"project": "cell"})
    assert exported.status == "ok", exported.diagnostics
    assert exported.result.file == f"cell-r{revision}.zip" and exported.result.revision == revision
    data = (outputs / exported.result.file).read_bytes()
    assert exported.result.sha256 == hashlib.sha256(data).hexdigest()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
    assert "project.json" in names and not any(n.startswith(("local/", "outputs/")) for n in names)
    again = c.call("export_draft", {"project": "cell"})
    assert again.status != "ok"  # the file is there: nothing is replaced


def test_a_stale_change_cannot_replace_newer_agent_edits(folders):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    newer = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": "two_link_arm/name", "value": "Renamed by the agent"}]})
    assert newer.result.revision == revision + 1
    stale = c.call("apply_draft_change", {"project": "cell", "file": given(inputs, change())})
    assert stale.status == "blocked"
    assert stale.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"
    opened = c.call("open_draft", {"project": "cell"})
    assert opened.result.revision == revision + 1  # nothing was written


def test_a_change_names_its_project(folders):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    drafted(c)
    other = {**change(), "project_id": "another_cell"}
    refused = c.call("apply_draft_change", {"project": "cell", "file": given(inputs, other)})
    assert refused.diagnostics[0].code == "DRAFT_CHANGE_OTHER_PROJECT"


@pytest.mark.parametrize("edit, code", [
    ({"unknown_field": 1}, "DRAFT_CHANGE_INVALID"),
    ({"edits": [{"op": "set", "path": "another/name", "value": "x"}]}, "DRAFT_INVALID_PATH"),
    ({"edits": [{"op": "create", "path": "two_link_arm", "value": {}}]}, "DRAFT_CHANGE_INVALID"),
    ({"version": "2.0"}, "DRAFT_CHANGE_UNSUPPORTED_VERSION"),
    ({"idempotency_key": "short"}, "DRAFT_CHANGE_INVALID"),
    ({"expected_revision": True}, "DRAFT_CHANGE_INVALID"),
])
def test_a_change_file_is_checked_before_anything_is_read_into_the_draft(edit, code):
    with pytest.raises(DiagnosticError) as error:
        exchange.parse({**change(), **edit})
    assert error.value.diagnostics[0].code == code


def test_a_change_file_holds_no_bytes_and_no_absolute_path():
    text = CHANGE.read_text() if CHANGE.exists() else pytest.skip("no change file yet")
    data = json.loads(text)
    assert set(data) <= exchange.FIELDS
    assert "/home/" not in text and "base64" not in text and "file://" not in text


def _edit_once_after_first_open(monkeypatch, inputs, outputs, hook: str = "open"):
    """Save a newer revision once, right after the first ProjectStore.open, or after the
    first ProjectStore.revision read while members are collected (#450)."""
    from rdsa.authoring import drafts

    real = getattr(ProjectStore, hook)
    seen = {"done": False}

    def read_then_edit(self, name, *more):
        got = real(self, name, *more)
        if not seen["done"]:
            seen["done"] = True
            other = ProjectStore(Workspace(inputs, outputs))
            drafts.edit(other, name, other.open(name).revision, [drafts.Edit(
                op="set", path="two_link_arm/name", value="Edited meanwhile")])
        return got
    monkeypatch.setattr(ProjectStore, hook, read_then_edit)
    return seen


def _zip_revisions(path: Path) -> tuple[set[str], dict]:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        folders = {n.split("/")[1] for n in names if n.startswith("revisions/")}
        manifest = json.loads(archive.read("project.json"))
    return folders, manifest


@pytest.mark.parametrize("output", [None, "handoff.zip"])
@pytest.mark.parametrize("hook", ["open", "revision"])
def test_export_draft_keeps_name_answer_and_zip_on_one_revision(folders, monkeypatch, output,
                                                                hook):
    """An edit between reading the revision and building the ZIP must not mix revisions."""
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    seen = _edit_once_after_first_open(monkeypatch, inputs, outputs, hook)
    answer = c.call("export_draft", {"project": "cell", **({"output": output} if output else {})})
    assert seen["done"]
    assert answer.status == "ok", answer.diagnostics
    assert answer.result.revision == revision
    name = output or f"cell-r{revision}.zip"
    assert answer.result.file == name
    folders_in_zip, _ = _zip_revisions(outputs / name)
    assert folders_in_zip == {f"r{revision:06d}"}
    data = (outputs / name).read_bytes()
    assert answer.result.sha256 == hashlib.sha256(data).hexdigest()
    # The archive opens again as the revision it names.
    shutil.copy(outputs / name, inputs / "back.zip")
    from rdsa.project.archive import import_archive
    store = ProjectStore(Workspace(inputs, outputs))
    monkeypatch.undo()
    back = import_archive(store, "back.zip", "back")
    assert back.revision == revision
    assert back.head.components["two_link_arm"].name != "Edited meanwhile"


def test_an_unchanged_draft_exports_the_same_bytes_twice(folders):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    first = c.call("export_draft", {"project": "cell"})
    second = c.call("export_draft", {"project": "cell", "output": "again.zip"})
    assert first.result.revision == second.result.revision == revision
    assert first.result.sha256 == second.result.sha256
    assert (outputs / first.result.file).read_bytes() == (outputs / "again.zip").read_bytes()


def test_history_export_holds_every_kept_revision_of_one_snapshot(folders, monkeypatch):
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    store = ProjectStore(Workspace(inputs, outputs))
    _edit_once_after_first_open(monkeypatch, inputs, outputs)
    published = export_archive(store, "cell", "history.zip", history=True)
    assert published.revision == revision
    folders_in_zip, _ = _zip_revisions(outputs / "history.zip")
    assert folders_in_zip == {f"r{n:06d}" for n in range(1, revision + 1)}


def test_a_revision_that_goes_away_meanwhile_publishes_no_zip(folders, monkeypatch):
    """Pruning removes a revision after it was named: an explicit conflict, no partial ZIP."""
    inputs, outputs = folders
    c = Client([CATALOG], inputs, outputs)
    revision = drafted(c)
    real = ProjectStore.revision

    def read_then_prune(self, name, number):
        got = real(self, name, number)
        shutil.rmtree(outputs / name / "revisions" / f"r{number:06d}")
        return got
    monkeypatch.setattr(ProjectStore, "revision", read_then_prune)
    answer = c.call("export_draft", {"project": "cell"})
    assert answer.status != "ok"
    assert answer.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"
    assert not (outputs / f"cell-r{revision}.zip").exists()
    assert not [p for p in outputs.iterdir() if p.suffix == ".zip"]
