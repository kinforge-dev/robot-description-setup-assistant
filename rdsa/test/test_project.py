"""Persistent engineering projects (#294): each test names the acceptance criterion it covers."""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from rdsa.contracts import definition as rd
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.project import (
    ProjectError,
    ProjectSession,
    ProjectStore,
    describe,
    export_archive,
    import_archive,
    migrate,
)
from rdsa.project import store as store_module
from rdsa.workspace import Workspace, WorkspaceError
from rdsa.workspace.limits import Limits

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "schemas/examples/robot-definition/two_link_arm.yaml"
SAMPLES = REPO / "schemas/examples/project"
BASE_STL = b"solid base\nendsolid base\n"
LINK_STL = b"solid link1\nendsolid link1\n"


def fixed_clock() -> datetime:
    return datetime(2026, 12, 30, 12, 0, 0, tzinfo=timezone.utc)


def arm(**changes) -> rd.RobotDefinition:
    definition, found = rd.load_file(EXAMPLE)
    assert definition is not None, found
    data = definition.dump()
    data["extensions"] = {"vendor_x": {"stiffness_note": "kept as given", "level": 3}}
    data.update(changes)
    definition, found = rd.validate(data)
    assert definition is not None, found
    return definition


@pytest.fixture
def roots(tmp_path: Path) -> dict[str, Path]:
    found = {k: tmp_path / k for k in ("input", "output", "elsewhere")}
    for path in found.values():
        path.mkdir()
    (found["input"] / "cad").mkdir()
    (found["input"] / "cad/base.stl").write_bytes(BASE_STL)
    (found["input"] / "cad/link1.stl").write_bytes(LINK_STL)
    return found


@pytest.fixture
def store(roots: dict[str, Path]) -> ProjectStore:
    return ProjectStore(Workspace(roots["input"], roots["output"]), clock=fixed_clock)


def project(store: ProjectStore, name: str = "demo") -> int:
    """A project with the two-link arm, an embedded and a referenced mesh. Returns its head."""
    opened = store.create(name, "demo_cell", "Demo cell", components=[arm()],
                          extra={"team_note": "unknown to RDSA, kept"})
    saved = store.add_asset(name, opened.revision, "meshes/base.stl", "cad/base.stl")
    saved = store.add_asset(name, saved.revision.number, "meshes/link1.stl", "cad/link1.stl",
                            mode="reference")
    return saved.revision.number


# 1. Move, restart, reopen: same graph and digests under fresh handles -----------------------


def test_moved_project_reopens_after_restart_with_same_digests(roots, store):
    head = project(store)
    session = ProjectSession(store, "s1")
    token, before = session.open("demo")
    assert session.resolve(token).digest == before.head.digest

    shutil.move(roots["output"] / "demo", roots["elsewhere"] / "demo")
    moved = ProjectStore(Workspace(roots["input"], roots["elsewhere"]), clock=fixed_clock)
    restarted = ProjectSession(moved, "s1")  # a new process: a new, empty registry
    with pytest.raises(WorkspaceError) as caught:
        restarted.resolve(token)
    assert caught.value.code == "HANDLE_UNKNOWN"

    fresh, after = restarted.open("demo")
    assert fresh != token
    assert after.revision == head
    assert after.head.digest == before.head.digest
    assert after.head.content() == before.head.content()
    assert {a.path: a.state for a in after.assets} == {"meshes/base.stl": "embedded",
                                                       "meshes/link1.stl": "bound"}
    assert rd.identity(after.head.components["two_link_arm"]) == rd.identity(arm())
    text = json.dumps(describe(after))
    assert str(roots["output"]) not in text and str(roots["input"]) not in text


# 2. Two editors on revision N: one accepted, one visible conflict; a failed save keeps N ----


def test_second_save_on_the_same_base_is_a_conflict(store):
    base = project(store)
    store.save("demo", base, components=[arm(name="Editor A")])
    with pytest.raises(ProjectError) as caught:
        store.save("demo", base, components=[arm(name="Editor B")])
    diagnostic = caught.value.diagnostics[0]
    assert diagnostic.code == "PROJECT_REVISION_CONFLICT"
    assert diagnostic.expected == base
    assert diagnostic.observed == {"head": base + 1, "changed_since_base": ["two_link_arm"],
                                   "overlap": ["two_link_arm"]}
    assert store.open("demo").head.components["two_link_arm"].name == "Editor A"
    _write_sample("stale-edit-response.json", diagnostic.model_dump(mode="json",
                                                                    exclude_none=True))


def test_simultaneous_saves_one_wins_at_the_rename(store, monkeypatch):
    base = project(store)
    real = store_module.rename_noreplace
    state = {"raced": False}

    def racing(source, target):
        if not state["raced"] and Path(target).parent.name == "revisions":
            state["raced"] = True  # the other editor publishes between check and rename
            store.save("demo", base, components=[arm(name="Fast editor")])
        return real(source, target)

    monkeypatch.setattr(store_module, "rename_noreplace", racing)
    with pytest.raises(ProjectError) as caught:
        store.save("demo", base, components=[arm(name="Slow editor")])
    assert caught.value.code == "PROJECT_REVISION_CONFLICT"
    opened = store.open("demo")
    assert opened.revision == base + 1
    assert opened.head.components["two_link_arm"].name == "Fast editor"
    assert not any((store.workspace.output_root / ".rdsa-staging").iterdir())


def test_interrupted_save_leaves_revision_n_readable(store, monkeypatch):
    base = project(store)
    before = store.open("demo").head.digest

    def full_disk(definition):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store_module.rd, "to_json", full_disk)
    with pytest.raises(OSError):
        store.save("demo", base, components=[arm(name="Lost")])
    monkeypatch.undo()
    opened = store.open("demo")
    assert (opened.revision, opened.head.digest) == (base, before)
    assert not any((store.workspace.output_root / ".rdsa-staging").iterdir())
    assert store.save("demo", base, components=[arm(name="Kept")]).revision.number == base + 1


def test_damaged_revision_is_skipped_and_the_last_valid_one_opens(store):
    base = project(store)
    store.save("demo", base, components=[arm(name="Will be damaged")])
    damaged = store.workspace.output_root / "demo/revisions" / f"r{base + 1:06d}"
    (damaged / "components/two_link_arm.json").write_text("{}")
    opened = store.open("demo")
    assert opened.revision == base
    codes = [d.code for d in opened.diagnostics]
    assert "PROJECT_REVISION_DAMAGED" in codes and "PROJECT_RECOVERED" in codes
    saved = store.save("demo", base, components=[arm(name="After recovery")])
    assert (saved.revision.number, saved.revision.parent) == (base + 2, base)
    assert damaged.is_dir()  # kept for inspection


# 3. Relinking: identical bytes keep identity, other bytes need a refresh ---------------------


def test_relink_identical_bytes_keeps_geometry_identity(roots, store):
    base = project(store)
    before = store.open("demo")
    (roots["input"] / "moved").mkdir()
    shutil.move(roots["input"] / "cad/link1.stl", roots["input"] / "moved/link1.stl")
    missing = store.open("demo")
    assert {a.path: a.state for a in missing.assets}["meshes/link1.stl"] == "missing"
    assert "PROJECT_ASSET_MISSING" in [d.code for d in missing.diagnostics]

    saved = store.relink("demo", base, "meshes/link1.stl", "moved/link1.stl")
    assert saved.revision.op == "relink"
    assert saved.revision.digest == before.head.digest
    assert saved.invalidated == ()
    assert store.open("demo").assets[1].state == "bound"


def test_relink_other_bytes_needs_refresh_and_invalidates(roots, store):
    base = project(store)
    (roots["input"] / "cad/link1_v2.stl").write_bytes(b"solid link1\nfacet\nendsolid link1\n")
    with pytest.raises(ProjectError) as caught:
        store.relink("demo", base, "meshes/link1.stl", "cad/link1_v2.stl")
    assert caught.value.code == "PROJECT_ASSET_CONTENT_CHANGED"
    assert store.open("demo").revision == base

    saved = store.relink("demo", base, "meshes/link1.stl", "cad/link1_v2.stl", refresh=True)
    assert saved.revision.op == "refresh"
    assert saved.invalidated == ("two_link_arm",)
    meshes = [g.mesh for link in saved.revision.components["two_link_arm"].links
              for g in link.geometry if g.mesh and g.mesh.path == "meshes/link1.stl"]
    assert meshes[0].sha256 == saved.revision.assets["meshes/link1.stl"].sha256


def test_changed_bytes_in_place_are_reported(roots, store):
    project(store)
    (roots["input"] / "cad/link1.stl").write_bytes(b"other")
    opened = store.open("demo")
    assert {a.path: a.state for a in opened.assets}["meshes/link1.stl"] == "changed"
    assert "PROJECT_ASSET_CHANGED" in [d.code for d in opened.diagnostics]


# 4. Undo, redo and migration keep unknown properties, original units and field sources ------


def _kept(definition: rd.RobotDefinition) -> None:
    assert definition.extensions == {"vendor_x": {"stiffness_note": "kept as given", "level": 3}}
    assert definition.provenance["joints.j1.origin.translation_m"].formula == "[0, 0, 100] mm as m"
    assert definition.provenance["joints.j1.limit.upper"].source == "source:joint_table"
    assert definition.provenance["joints.j1.limit.upper"].formula == "180 deg as rad"


def test_undo_redo_restore_exact_content(store):
    base = project(store)
    original = store.open("demo").head
    edited = store.save("demo", base, components=[arm(name="Renamed")]).revision
    undone = store.undo("demo", edited.number).revision
    assert undone.digest == original.digest
    _kept(undone.components["two_link_arm"])
    opened = store.open("demo")
    assert opened.can_redo
    redone = store.redo("demo", undone.number).revision
    assert redone.digest == edited.digest
    assert redone.components["two_link_arm"].name == "Renamed"
    assert not store.open("demo").can_redo
    # undo twice walks back through the asset additions
    first = store.undo("demo", redone.number).revision
    second = store.undo("demo", first.number).revision
    assert set(second.assets) == {"meshes/base.stl"}
    with pytest.raises(ProjectError) as caught:
        store.redo("demo", first.number)
    assert caught.value.code == "PROJECT_REVISION_CONFLICT"
    # a new edit after an undo drops the redo stack
    store.save("demo", second.number, components=[arm(name="Branch")])
    assert not store.open("demo").can_redo


def test_migration_writes_a_new_project_and_keeps_everything(store):
    project(store)
    folder = store.workspace.output_root / "demo"
    before = (folder / "project.json").read_bytes()
    opened = migrate(store, "demo", "demo_migrated")
    assert (folder / "project.json").read_bytes() == before
    assert opened.manifest["team_note"] == "unknown to RDSA, kept"
    assert opened.manifest["migrated_from"] == "1.0"
    assert opened.head.digest == store.open("demo").head.digest
    _kept(opened.head.components["two_link_arm"])
    with pytest.raises(WorkspaceError) as caught:
        migrate(store, "demo", "demo_migrated")
    assert caught.value.code == "OUTPUT_EXISTS"
    _write_sample("migration-result.json", describe(opened))


def test_newer_major_version_is_refused_without_writing(store):
    project(store)
    manifest = store.workspace.output_root / "demo/project.json"
    data = json.loads(manifest.read_text())
    manifest.write_text(json.dumps({**data, "version": "2.0"}))
    before = manifest.read_bytes()
    with pytest.raises(ProjectError) as caught:
        store.open("demo")
    assert caught.value.code == "PROJECT_UNSUPPORTED_VERSION"
    assert manifest.read_bytes() == before


# Archives -----------------------------------------------------------------------------------


def test_archive_round_trip_is_portable_and_deterministic(roots, store):
    project(store)
    store.append_evidence("demo", {"job": "fk_check", "status": "pass"})
    (store.workspace.output_root / "demo/outputs").mkdir()
    (store.workspace.output_root / "demo/outputs/demo.urdf").write_text("<robot/>")
    (store.workspace.output_root / "demo/local").mkdir()
    (store.workspace.output_root / "demo/local/bindings.json").write_text("{}")
    first = export_archive(store, "demo", "demo.zip")
    second = export_archive(store, "demo", "demo-again.zip")
    assert first.inventory[0].sha256 == second.inventory[0].sha256
    data = first.path.read_bytes()
    for root in roots.values():
        assert str(root).encode() not in data
    names = zipfile.ZipFile(first.path).namelist()
    assert not any(n.startswith(("outputs/", "local/")) for n in names)
    assert "evidence/00000001.json" in names

    shutil.copy(first.path, roots["input"] / "demo.zip")
    imported = import_archive(store, "demo.zip", "demo_copy")
    assert imported.head.digest == store.open("demo").head.digest
    assert store.evidence("demo_copy")[0][0]["job"] == "fk_check"
    head = store.open("demo").head
    _write_sample("../../../frontend/src/__tests__/projectArchiveCases.json", {
        "archive_base64": base64.b64encode(data).decode(), "revision": head.number,
        "digest": head.digest, "components": sorted(head.components),
        "embedded": sorted(k for k, a in head.assets.items() if a.mode == "embedded"),
        "references": {k: a.ref for k, a in head.assets.items() if a.mode == "reference"},
        "team_note": "unknown to RDSA, kept"})
    _write_sample("project-inventory.json", {
        "members": sorted(names), "describe": describe(store.open("demo"))})


def _zip(members: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


def test_archive_with_duplicate_or_unexpected_members_is_refused(roots, store):
    (roots["input"] / "dupe.zip").write_bytes(_zip([("project.json", b"{}"),
                                                    ("PROJECT.json", b"{}")]))
    with pytest.raises(ProjectError) as caught:
        import_archive(store, "dupe.zip", "dupe")
    assert caught.value.code == "ARCHIVE_DUPLICATE_MEMBER"
    (roots["input"] / "extra.zip").write_bytes(_zip([("project.json", b"{}"),
                                                     ("run.sh", b"rm -rf /")]))
    with pytest.raises(ProjectError) as caught:
        import_archive(store, "extra.zip", "extra")
    assert caught.value.code == "PROJECT_ARCHIVE_UNEXPECTED_MEMBER"
    assert store.names() == []


def test_oversized_archive_is_refused(roots):
    small = ProjectStore(Workspace(roots["input"], roots["output"],
                                   Limits(max_file_bytes=1000, max_total_bytes=1000)))
    (roots["input"] / "big.zip").write_bytes(_zip([("project.json", b"x" * 5000)]))
    with pytest.raises(ProjectError) as caught:
        import_archive(small, "big.zip", "big")
    assert caught.value.code == "ARCHIVE_TOO_LARGE"
    assert small.names() == []


def test_archive_with_tampered_revision_is_refused(roots, store):
    project(store)
    published = export_archive(store, "demo", "demo.zip")
    with zipfile.ZipFile(published.path) as archive:
        members = [(n, archive.read(n)) for n in archive.namelist()]
    members = [(n, b'{"schema": "rdsa.robot-definition"}' if n.endswith("two_link_arm.json")
                else d) for n, d in members]
    (roots["input"] / "bad.zip").write_bytes(_zip(members))
    with pytest.raises(ProjectError) as caught:
        import_archive(store, "bad.zip", "bad")
    assert caught.value.code == "PROJECT_REVISION_DAMAGED"


# Retention, refusals, evidence --------------------------------------------------------------


def test_retention_keeps_the_newest_revisions_and_their_blobs(roots):
    store = ProjectStore(Workspace(roots["input"], roots["output"]), retention=3)
    base = project(store)
    (roots["input"] / "cad/base2.stl").write_bytes(b"solid other\nendsolid other\n")
    old_blob = store.open("demo").head.assets["meshes/base.stl"].sha256
    base = store.relink("demo", base, "meshes/base.stl", "cad/base2.stl",
                        refresh=True).revision.number
    old = store.workspace.output_root / "demo/blobs/sha256" / old_blob
    os.utime(old, (old.stat().st_atime - 7200, old.stat().st_mtime - 7200))
    for name in ("b", "c", "d"):
        base = store.save("demo", base, components=[arm(name=name)]).revision.number
    opened = store.open("demo")
    assert len(opened.history) == 3 and opened.history[-1] == base
    blobs = os.listdir(store.workspace.output_root / "demo/blobs/sha256")
    assert blobs == [opened.head.assets["meshes/base.stl"].sha256]
    assert old_blob not in blobs


def test_refusals(roots, store):
    project(store)
    with pytest.raises(ProjectError) as caught:
        store.create("../escape", "x")
    assert caught.value.code == "PROJECT_NAME_INVALID"
    with pytest.raises(ProjectError) as caught:
        store.open("absent")
    assert caught.value.code == "PROJECT_NOT_FOUND"
    with pytest.raises(ProjectError) as caught:
        store.add_asset("demo", 3, "/abs/mesh.stl", "cad/base.stl")
    assert caught.value.code == "PROJECT_PATH_INVALID"
    with pytest.raises(ProjectError) as caught:
        store.add_asset("demo", 3, "meshes/x.stl", "../outside.stl")
    assert caught.value.diagnostics[0].observed == "WORKSPACE_OUTSIDE_ROOT"
    with pytest.raises(ProjectError) as caught:
        store.add_asset("demo", 3, "meshes/base.stl", "cad/base.stl")
    assert caught.value.code == "PROJECT_ASSET_EXISTS"
    wrong = arm().dump()
    wrong["links"][0]["geometry"][0]["mesh"]["sha256"] = "0" * 64
    definition, _ = rd.validate(wrong)
    with pytest.raises(DiagnosticError) as caught:
        store.save("demo", 3, components=[definition])
    assert caught.value.diagnostics[0].code == "PROJECT_ASSET_DIGEST_MISMATCH"
    store.create("fresh", "fresh")
    with pytest.raises(ProjectError) as caught:
        store.undo("fresh", 1)
    assert caught.value.code == "PROJECT_NOTHING_TO_UNDO"
    unknown = store.save("demo", 3, components=[arm(name="x")]).diagnostics
    assert unknown == ()
    assert [d.code for d in store.validate("demo") if d.severity == "error"] == []


def test_evidence_is_append_only(store):
    project(store)
    assert store.append_evidence("demo", {"job": "a"}) == 1
    assert store.append_evidence("demo", {"job": "b", "sequence": 1}) == 2
    records, found = store.evidence("demo")
    assert [r["job"] for r in records] == ["a", "b"] and found == []
    (store.workspace.output_root / "demo/evidence/00000003.json").write_text("not json")
    records, found = store.evidence("demo")
    assert len(records) == 2 and found[0].code == "PROJECT_EVIDENCE_DAMAGED"


# Samples for the docs and the browser test --------------------------------------------------


def _write_sample(name: str, value: object) -> None:
    """With RDSA_WRITE_CASES=1, write the sample; otherwise check the committed one matches."""
    data = value if isinstance(value, bytes) else (
        json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()
    path = SAMPLES / name
    if os.environ.get("RDSA_WRITE_CASES") == "1":
        SAMPLES.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    elif path.exists():
        assert path.read_bytes() == data, f"{name} is out of date: RDSA_WRITE_CASES=1"


# Verified revisions are reused (#403) -------------------------------------------------------


@pytest.fixture
def counted(monkeypatch):
    """Counts full verifications; the racy window is off, so each one is cached at once."""
    monkeypatch.setattr(store_module, "RACY_NS", -1)
    monkeypatch.setattr(store_module, "RACY_FINE_NS", -1)
    store_module._VERIFIED.clear()
    store_module._RECENT.clear()
    calls: list[int] = []
    real = ProjectStore._verify_revision

    def verify(self, folder, number):
        calls.append(number)
        return real(self, folder, number)

    monkeypatch.setattr(ProjectStore, "_verify_revision", verify)
    yield calls
    store_module._VERIFIED.clear()
    store_module._RECENT.clear()


def test_an_edit_verifies_only_new_revisions(store, counted):
    base = project(store)
    for name in ("a", "b", "c", "d", "e", "f", "g", "h"):
        base = store.save("demo", base, components=[arm(name=name)]).revision.number
    counted.clear()
    fresh = ProjectStore(store.workspace, clock=fixed_clock)  # a store per call, as MCP does
    opened = fresh.open("demo")
    saved = fresh.save("demo", opened.revision, components=[arm(name="i")])
    assert counted == [saved.revision.number]  # only the revision just written
    assert fresh.open("demo").history == tuple(range(1, saved.revision.number + 1))


@pytest.mark.parametrize("change", ["rewrite", "same_size_backdated", "replace", "add", "link"])
def test_a_verified_revision_changed_later_is_still_damaged(store, counted, change):
    base = project(store)
    store.save("demo", base, components=[arm(name="Verified once")])
    store.open("demo")  # verifies and caches every revision
    where = store.workspace.output_root / "demo/revisions" / f"r{base + 1:06d}"
    component = where / "components/two_link_arm.json"
    if change == "rewrite":
        component.write_text("{}")
    elif change == "same_size_backdated":
        info = component.stat()
        data = component.read_bytes()
        component.write_bytes(data.replace(b"Verified once", b"Verified twice"[:13]))
        os.utime(component, ns=(info.st_atime_ns, info.st_mtime_ns))
        assert component.stat().st_size == info.st_size
    elif change == "replace":
        copy = where / "copy"
        copy.write_bytes(component.read_bytes().replace(b"Verified once", b"Verified 1nce"))
        os.replace(copy, component)
    elif change == "add":
        (where / "components/extra.json").write_text("{}")
    else:
        component.unlink()
        component.symlink_to(where / "revision.json")
    opened = store.open("demo")
    assert opened.revision == base
    assert "PROJECT_REVISION_DAMAGED" in [d.code for d in opened.diagnostics]


def test_a_revision_changed_within_the_racy_window_is_not_cached(store, monkeypatch):
    # The windows are set before anything is read, and the cache is emptied before each
    # check, so how long setup takes on the runner cannot matter (#416).
    monkeypatch.setattr(store_module, "RACY_FINE_NS", 10**18)
    monkeypatch.setattr(store_module, "RACY_NS", 10**18)
    project(store)
    store_module._VERIFIED.clear()
    store_module._RECENT.clear()
    store.open("demo")
    assert store_module._VERIFIED._held == {}
    monkeypatch.setattr(store_module, "RACY_FINE_NS", -1)
    monkeypatch.setattr(store_module, "RACY_NS", -1)
    store.open("demo")
    assert len(store_module._VERIFIED._held) == 3
    store_module._VERIFIED.clear()
    store_module._RECENT.clear()


def test_the_cache_is_bounded():
    cache = store_module._Verified(maximum=2)
    old = store_module.Signature(b"a", 1, True)
    for number in range(5):
        cache.put(("p", number), old, ProjectError("PROJECT_X", "x"))
    assert list(cache._held) == [("p", 3), ("p", 4)]
    assert cache.get(("p", 4), old).code == "PROJECT_X"
    assert cache.get(("p", 4), store_module.Signature(b"b", 1, True)) is None
