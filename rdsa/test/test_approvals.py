"""Approvals that outlive the process (#466): finalize_draft stores what was approved as an
immutable snapshot, list_approvals tells which still hold, and an approval gives the same part
again after a restart or on another computer."""
from __future__ import annotations

import json
import shutil

import pytest
from local_fixtures import stl
from rdsa.api import Client
from rdsa.project import approval
from rdsa.project.store import ProjectStore
from rdsa.workspace.roots import Workspace
from test_drafts import (
    CATALOG,
    FLANGE,
    UNIT,
    answered,
    client,
    created,
    edit_after_first_open,
    flange_of,
)


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


ARGS = {"project": "cell", "component": "two_link_arm", "folder": "arm"}


def approvals_of(c: Client, component: str | None = None):
    found = c.call("list_approvals", {"project": "cell"} | (
        {"component": component} if component else {}))
    assert found.status == "ok", found.diagnostics
    return found.result


def records(outputs) -> list[dict]:
    folder = outputs / "cell" / "evidence"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))
            if json.loads(p.read_text()).get("kind") == "approval"]


def test_finalize_stores_one_approval_and_a_retry_stores_none(folders):
    c = client(folders)
    revision = answered(c)
    first = c.call("finalize_draft", ARGS)
    assert first.status == "ok", first.diagnostics
    assert first.result.approval.startswith("sha256:") and first.result.current is True
    again = c.call("finalize_draft", ARGS)
    assert again.result.approval == first.result.approval
    assert again.result.handle == first.result.handle
    [stored] = records(folders[1])
    snap = stored["snapshot"]
    assert (snap["revision"], snap["component"], snap["profile"]) == (revision,
                                                                        "two_link_arm", "urdf")
    assert set(snap["inputs"]) == {"arm/meshes/base.stl", "arm/meshes/link1.stl"}
    assert stored["id"] == approval.Snapshot.model_validate(snap).id
    assert not any(k in json.dumps(snap) for k in (str(folders[0]), str(folders[1]), "handle"))
    listed = approvals_of(c)
    assert [(a.id, a.current, a.reason) for a in listed.approvals] == [
        (first.result.approval, True, None)]


def test_an_edit_after_approval_leaves_the_record_but_not_current(folders):
    c = client(folders)
    revision = answered(c)
    first = c.call("finalize_draft", ARGS)
    moved = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.4, 0, 0]}]})
    assert moved.status == "ok"
    listed = approvals_of(c)
    assert listed.revision == revision + 1
    assert [(a.id, a.revision, a.current, a.reason) for a in listed.approvals] == [
        (first.result.approval, revision, False, "component_changed")]
    c.call("dispose_local_part", {"handle": first.result.handle})  # one part per id
    second = c.call("finalize_draft", ARGS)
    assert second.result.approval != first.result.approval
    assert [a.current for a in approvals_of(c).approvals] == [False, True]


def test_an_unrelated_edit_keeps_an_approval_current(folders):
    c = client(folders)
    revision = answered(c)
    first = c.call("finalize_draft", ARGS)
    other = c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "create", "path": "second_arm", "value": _definition(folders, "second_arm")}]})
    assert other.status == "ok", other.diagnostics
    assert [(a.id, a.current) for a in approvals_of(c, "two_link_arm").approvals] == [
        (first.result.approval, True)]


def _definition(where, new_id: str) -> dict:
    store = ProjectStore(Workspace(where[0], where[1]))
    arm = store.open("cell").head.components["two_link_arm"].dump()
    return arm | {"id": new_id}


@pytest.mark.parametrize("path,value", [
    (UNIT, "cm"),  # a unit
    (FLANGE, [0.25, 0, 0]),  # a frame
])
def test_a_changed_unit_or_frame_is_another_approval(folders, path, value):
    c = client(folders)
    revision = answered(c)
    first = c.call("finalize_draft", ARGS).result
    c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": path, "value": value}]})
    c.call("dispose_local_part", {"handle": first.handle})  # one part per id
    assert c.call("finalize_draft", ARGS).result.approval != first.approval


def test_a_changed_mesh_is_another_approval_and_the_old_one_refuses_it(folders):
    c = client(folders)
    answered(c)
    first = c.call("finalize_draft", ARGS).result.approval
    (folders[0] / "arm" / "meshes" / "link1.stl").write_bytes(stl(210, 40, 40))
    c.close()
    fresh = client(folders)  # a restart: the old handle and part are gone
    refused = fresh.call("finalize_draft", ARGS | {"approval": first})
    assert refused.status == "blocked"
    assert [(d.code, d.entity) for d in refused.diagnostics] == [
        ("MESH_CHANGED", "arm/meshes/link1.stl")]
    assert fresh.context.local.items() == []
    assert fresh.call("finalize_draft", ARGS).result.approval != first


def test_an_approval_gives_the_same_part_after_a_restart_even_after_an_edit(folders):
    c = client(folders)
    revision = answered(c)
    first = c.call("finalize_draft", ARGS).result
    c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.4, 0, 0]}]})
    c.close()
    fresh = client(folders)
    again = fresh.call("finalize_draft", ARGS | {"approval": first.approval})
    assert again.status == "ok", again.diagnostics
    assert (again.result.approval, again.result.identity, again.result.revision) == (
        first.approval, first.identity, revision)
    assert again.result.current is False and "the newest revision is" in again.summary
    assert flange_of(fresh, again.result.handle) == pytest.approx((0.2, 0.0, 0.1))
    assert len(records(folders[1])) == 1  # reacquiring writes no new approval


def test_the_same_approved_content_has_the_same_id_on_another_computer(folders, tmp_path):
    c = client(folders)
    answered(c)
    first = c.call("finalize_draft", ARGS).result
    archive = c.call("export_draft", {"project": "cell"})
    assert archive.status == "ok", archive.diagnostics
    other_in, other_out = tmp_path / "other" / "in", tmp_path / "other" / "out"
    shutil.copytree(folders[0], other_in)
    other_out.mkdir(parents=True)
    from rdsa.project.archive import import_archive

    shutil.copyfile(folders[1] / archive.result.file, other_in / "cell.zip")
    store = ProjectStore(Workspace(other_in, other_out))
    import_archive(store, "cell.zip", "cell")
    there = Client([CATALOG], other_in, other_out)
    assert [(a.id, a.current) for a in approvals_of(there).approvals] == [(first.approval,
                                                                           True)]
    again = there.call("finalize_draft", ARGS | {"approval": first.approval})
    assert again.status == "ok", again.diagnostics
    assert again.result.identity == first.identity
    assert there.call("finalize_draft", ARGS).result.approval == first.approval


def test_an_incomplete_profile_asks_and_approves_nothing(folders):
    c = client(folders)
    created(c)
    refused = c.call("finalize_draft", ARGS)
    assert refused.status == "blocked" and refused.diagnostics[0].path == UNIT
    assert records(folders[1]) == [] and approvals_of(c).approvals == []
    dynamic = c.call("finalize_draft", ARGS | {"profile": "dynamic"})
    assert dynamic.status == "blocked" and records(folders[1]) == []


def test_a_stale_expected_revision_gives_no_handle_and_no_record(folders):
    c = client(folders)
    revision = answered(c)
    c.call("edit_draft", {"project": "cell", "expected_revision": revision, "edits": [
        {"op": "set", "path": FLANGE, "value": [0.4, 0, 0]}]})
    refused = c.call("finalize_draft", ARGS | {"expected_revision": revision})
    assert refused.diagnostics[0].code == "PROJECT_REVISION_CONFLICT"
    assert refused.result is None and records(folders[1]) == []
    assert c.context.local.items() == []


def test_an_edit_during_approval_still_approves_one_coherent_revision(folders, monkeypatch):
    """The edit barrier of #466: the flange moves right after finalize_draft opens the draft.
    The handle's flange, the answer's revision and the stored snapshot all name one revision."""
    c = client(folders)
    revision = answered(c)
    edit_after_first_open(monkeypatch, c, revision)
    final = c.call("finalize_draft", ARGS)
    monkeypatch.undo()
    assert final.status == "ok", final.diagnostics
    [stored] = records(folders[1])
    snap = approval.Snapshot.model_validate(stored["snapshot"])
    assert snap.revision == final.result.revision
    store = ProjectStore(Workspace(folders[0], folders[1]))
    assert store.revision("cell", snap.revision).digest == snap.revision_digest
    expected = {revision: (0.2, 0.0, 0.1), revision + 1: (0.4, 0.0, 0.1)}[snap.revision]
    assert flange_of(c, final.result.handle) == pytest.approx(expected)
    exported = c.call("export_draft", {"project": "cell"})
    assert exported.result.revision == revision + 1
    assert exported.result.file == f"cell-r{revision + 1}.zip"


def test_a_project_without_approvals_opens_and_lists_none(folders):
    c = client(folders)
    answered(c)
    assert approvals_of(c).approvals == []
    assert c.call("open_draft", {"project": "cell"}).status == "ok"


def test_a_damaged_approval_record_is_a_warning_and_counts_as_none(folders):
    c = client(folders)
    answered(c)
    first = c.call("finalize_draft", ARGS).result.approval
    path = next(p for p in sorted((folders[1] / "cell" / "evidence").glob("*.json"))
                if json.loads(p.read_text()).get("kind") == "approval")
    data = json.loads(path.read_text())
    data["snapshot"]["revision"] = 99  # no longer the digest its id names
    path.write_text(json.dumps(data))
    listed = c.call("list_approvals", {"project": "cell"})
    assert listed.result.approvals == []
    assert [d.code for d in listed.diagnostics] == ["APPROVAL_RECORD_UNREADABLE"]
    refused = c.call("finalize_draft", ARGS | {"approval": first})
    assert refused.diagnostics[0].code == "APPROVAL_NOT_FOUND"
    (folders[1] / "cell" / "evidence" / "99999999.json").write_text("{not json")
    assert c.call("list_approvals", {"project": "cell"}).status == "ok"


def test_an_approval_of_another_component_or_a_bad_id_is_refused(folders):
    c = client(folders)
    answered(c)
    first = c.call("finalize_draft", ARGS).result.approval
    other = c.call("finalize_draft", ARGS | {"approval": first, "profile": "planning"})
    assert other.diagnostics[0].code in ("APPROVAL_SNAPSHOT_MISMATCH",)
    bad = c.call("finalize_draft", ARGS | {"approval": "sha256:1234"})
    assert bad.diagnostics[0].code == "APPROVAL_ID_INVALID"


def test_a_missing_linked_asset_asks_for_a_relink(folders, tmp_path):
    """A reference asset of the approved revision that went away is named, with a relink."""
    c = client(folders)
    revision = answered(c)
    (folders[0] / "drawing.pdf").write_bytes(b"%PDF-1.4 synthetic")
    store = ProjectStore(Workspace(folders[0], folders[1]))
    store.add_asset("cell", revision, "docs/drawing.pdf", "drawing.pdf", mode="reference")
    first = c.call("finalize_draft", ARGS).result.approval
    (folders[0] / "drawing.pdf").unlink()
    refused = c.call("finalize_draft", ARGS | {"approval": first})
    assert [(d.code, d.entity) for d in refused.diagnostics] == [
        ("PROJECT_ASSET_MISSING", "docs/drawing.pdf")]
    assert "Relink" in refused.diagnostics[0].next_action
