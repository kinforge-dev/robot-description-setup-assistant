"""Component manifests, the solver and the lock of a workcell (#320).

The sample registry in fixtures/components has two releases of acme/gripper and acme/adapter;
"first" below is the registry without the 1.1.0 releases, as before they were published.
"""
from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest
from rdsa.components import (
    CatalogProvider,
    ComponentError,
    DirectoryProvider,
    Registry,
    Workcell,
    seal,
)
from rdsa.components.__main__ import main
from rdsa.components.version import Constraint
from rdsa.components.workcell import HISTORY, LOCK, WORKCELL

FIXTURE = Path(__file__).parent / "fixtures" / "components"
NEW = ("acme/gripper/1.1.0", "acme/adapter/1.1.0")


def registry_copy(where: Path, first: bool = True, shuffle: int | None = None) -> Path:
    """The sample registry at another place; with shuffle, its folders made in random order."""
    source = FIXTURE / "registry"
    releases = sorted(p.parent.relative_to(source) for p in source.glob("*/*/*/component.json"))
    if first:
        releases = [r for r in releases if r.as_posix() not in NEW]
    if shuffle is not None:
        random.Random(shuffle).shuffle(releases)
    for release in releases:
        shutil.copytree(source / release, where / release)
    return where


def publish(registry: Path, *releases: str) -> None:
    for release in releases:
        shutil.copytree(FIXTURE / "registry" / release, registry / release)


def cell_copy(where: Path, shuffle: int | None = None) -> Path:
    where.mkdir(parents=True)
    data = json.loads((FIXTURE / WORKCELL).read_text())
    if shuffle is not None:  # the same requirements, written in another order
        items = list(data["requires"].items())
        random.Random(shuffle).shuffle(items)
        data["requires"] = dict(items)
    (where / WORKCELL).write_text(json.dumps(data))
    return where


@pytest.fixture
def catalog(parts_catalog):
    return CatalogProvider(parts_catalog)


def workcell(root: Path, catalog, first: bool = True, shuffle: int | None = None) -> Workcell:
    registry = registry_copy(root / "registry", first, shuffle)
    cell = cell_copy(root / "cell", shuffle)
    return Workcell(cell, Registry([catalog, DirectoryProvider("acme", registry)]))


def test_constraints():
    assert Constraint.parse("^1.0").allows("1.9.3") and not Constraint.parse("^1.0").allows("2.0.0")
    assert Constraint.parse("^0.2").allows("0.2.5") and not Constraint.parse("^0.2").allows("0.3.0")
    assert Constraint.parse("~1.2").allows("1.2.9") and not Constraint.parse("~1.2").allows("1.3.0")
    assert Constraint.parse(">=1.1.0,<2.0.0").allows("1.1.0")
    assert not Constraint.parse("*").allows("2.0.0-rc.1")  # a prerelease only when named
    assert Constraint.parse("=2.0.0-rc.1").allows("2.0.0-rc.1")
    assert Constraint.parse("*").allows("unversioned") and not Constraint.parse("^1").allows(
        "unversioned")
    with pytest.raises(ValueError):
        Constraint.parse(">=one")


def test_two_workstations_write_the_same_lock(tmp_path, catalog):
    """Other roots, folders made in another order and requirements written in another order:
    the same lock, byte for byte, with no path of either computer in it."""
    one = workcell(tmp_path / "one", catalog, shuffle=1)
    two = workcell(tmp_path / "elsewhere" / "two", catalog, shuffle=7)
    one.resolve()
    two.resolve()
    text = (one.folder / LOCK).read_text()
    assert text == (two.folder / LOCK).read_text()
    assert str(tmp_path) not in text and "/home" not in text
    lock = json.loads(text)
    ids = [p["id"] for p in lock["packages"]]
    # A catalog arm, a local tool, adapter, gripper and base, each under its namespace.
    assert ids == ["acme/adapter", "acme/gripper", "acme/pedestal", "acme/screwdriver",
                   "catalog/ur10e", "catalog/ur5e"]
    assert {p["id"]: p["release"] for p in lock["packages"]}["acme/gripper"] == "1.0.0"
    gripper = next(p for p in lock["packages"] if p["id"] == "acme/gripper")
    assert gripper["dependencies"] == {"acme/adapter": "1.0.0"}
    assert gripper["requested_by"] == ["workcell"]
    adapter = next(p for p in lock["packages"] if p["id"] == "acme/adapter")
    assert adapter["requested_by"] == ["acme/gripper"]
    # Moved to a third place, the frozen restore of the committed lock passes.
    moved = tmp_path / "third"
    shutil.copytree(one.folder, moved / "cell")
    shutil.move(str(tmp_path / "one" / "registry"), moved / "registry")
    again = Workcell(moved / "cell", Registry([catalog, DirectoryProvider(
        "acme", moved / "registry")]))
    assert [i["id"] for i in again.restore()] == ids


def test_frozen_refuses_missing_changed_and_stale(tmp_path, catalog):
    cell = workcell(tmp_path, catalog)
    cell.resolve()
    registry = tmp_path / "registry"
    publish(registry, *NEW)
    fresh = Workcell(cell.folder, Registry([catalog, DirectoryProvider("acme", registry)]))
    # A newer release is there: frozen keeps the locked one, it never chooses the latest.
    assert {i["id"]: i["release"] for i in fresh.restore()}["acme/gripper"] == "1.0.0"

    mesh = registry / "acme/adapter/1.0.0/meshes/adapter.stl"
    mesh.write_text(mesh.read_text().replace("0.05", "0.5"))
    changed = Workcell(cell.folder, Registry([catalog, DirectoryProvider("acme", registry)]))
    with pytest.raises(ComponentError) as error:
        changed.restore()
    assert [(d.code, d.entity) for d in error.value.diagnostics] == [
        ("COMPONENT_LOCK_CHANGED", "acme/adapter")]
    assert "COMPONENT_ASSET_CHANGED" in error.value.diagnostics[0].evidence

    shutil.rmtree(registry / "acme/adapter/1.0.0")
    missing = Workcell(cell.folder, Registry([catalog, DirectoryProvider("acme", registry)]))
    with pytest.raises(ComponentError) as error:
        missing.restore()
    assert [(d.code, d.entity) for d in error.value.diagnostics] == [
        ("COMPONENT_LOCK_MISSING", "acme/adapter")]

    data = json.loads((cell.folder / WORKCELL).read_text())
    data["requires"]["catalog/ur3e"] = "*"
    (cell.folder / WORKCELL).write_text(json.dumps(data))
    with pytest.raises(ComponentError) as error:
        missing.restore()
    assert error.value.diagnostics[0].code == "COMPONENT_LOCK_STALE"


def test_hand_edited_lock_is_refused(tmp_path, catalog):
    cell = workcell(tmp_path, catalog)
    cell.resolve()
    path = cell.folder / LOCK
    path.write_text(path.read_text().replace('"release": "1.0.0"', '"release": "1.0.1"', 1))
    with pytest.raises(ComponentError) as error:
        cell.restore()
    assert error.value.diagnostics[0].code == "COMPONENT_LOCK_INVALID"


def test_conflict_lists_both_requesters(tmp_path, catalog):
    cell = workcell(tmp_path, catalog, first=False)
    data = json.loads((cell.folder / WORKCELL).read_text())
    data["requires"] |= {"acme/gripper": "=1.1.0", "acme/adapter": "=1.0.0"}
    (cell.folder / WORKCELL).write_text(json.dumps(data))
    with pytest.raises(ComponentError) as error:
        cell.resolve()
    conflict = error.value.diagnostics[0]
    assert conflict.code == "COMPONENT_VERSION_CONFLICT" and conflict.entity == "acme/adapter"
    asked = {(a["requested_by"], a["constraint"]) for a in conflict.observed}
    assert asked == {("workcell", "=1.0.0"), ("acme/gripper@1.1.0", ">=1.1.0,<2.0.0")}
    chains = {tuple(a["chain"]) for a in conflict.observed}
    assert ("workcell", "acme/gripper@1.1.0") in chains
    assert not (cell.folder / LOCK).exists()  # a failed resolve writes nothing


def make(registry: Path, namespace: str, name: str, release: str, **fields) -> Path:
    folder = registry / namespace / name / release
    folder.mkdir(parents=True)
    (folder / "part.stl").write_text(f"solid {name}\nendsolid {name}\n")
    (folder / "component.json").write_text(json.dumps({
        "schema": "rdsa.component", "version": "1.0", "namespace": namespace, "name": name,
        "release": release, "type": "tool"} | fields))
    seal(folder)
    return folder


def test_cycle_lists_the_chain(tmp_path):
    registry = tmp_path / "loop"
    make(registry, "x", "a", "1.0.0", dependencies={"x/b": "^1"})
    make(registry, "x", "b", "1.0.0", dependencies={"x/c": "^1"})
    make(registry, "x", "c", "1.0.0", dependencies={"x/a": "^1"})
    cell = tmp_path / "cell"
    cell.mkdir()
    (cell / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                             "requires": {"x/a": "*"}}))
    with pytest.raises(ComponentError) as error:
        Workcell(cell, Registry([DirectoryProvider("loop", registry)])).resolve()
    cycle = error.value.diagnostics[0]
    assert cycle.code == "COMPONENT_DEPENDENCY_CYCLE"
    assert "x/a -> x/b -> x/c -> x/a" in cycle.message


def test_namespace_collisions(tmp_path, catalog):
    one = registry_copy(tmp_path / "one")
    two = registry_copy(tmp_path / "two")
    make(tmp_path / "fake", "catalog", "ur5e", "9.0.0")
    cell = cell_copy(tmp_path / "cell")
    both = Workcell(cell, Registry([catalog, DirectoryProvider("acme", one),
                                    DirectoryProvider("mirror", two)]))
    with pytest.raises(ComponentError) as error:
        both.resolve()
    found = error.value.diagnostics[0]
    assert found.code == "COMPONENT_NAMESPACE_COLLISION" and found.observed == ["acme", "mirror"]
    fake = Registry([catalog, DirectoryProvider("fake", tmp_path / "fake")])
    assert "COMPONENT_NAMESPACE_COLLISION" in {d.code for d in fake.collisions}


def test_update_changes_only_affected_entries_and_rolls_back(tmp_path, catalog):
    cell = workcell(tmp_path, catalog)
    cell.resolve()
    before = (cell.folder / LOCK).read_text()
    publish(tmp_path / "registry", *NEW)
    cell = Workcell(cell.folder, Registry([catalog, DirectoryProvider(
        "acme", tmp_path / "registry")]))
    # A re-resolve keeps the lock: nothing asked to move.
    assert cell.resolve(write=False).changes == {"added": [], "removed": [], "changed": []}

    plan = cell.update("acme/gripper")
    assert not plan.applied and (cell.folder / LOCK).read_text() == before  # staged only
    assert [(c["id"], c["from"], c["to"]) for c in plan.changes["changed"]] == [
        ("acme/adapter", "1.0.0", "1.1.0"), ("acme/gripper", "1.0.0", "1.1.0")]
    assert plan.changes["added"] == plan.changes["removed"] == []
    assert plan.affected_assemblies == ["cell_a"]  # cell_b has no gripper
    assert not plan.review_required

    with pytest.raises(ComponentError) as error:  # a failed update leaves the lock as it was
        cell.update("acme/gripper", "^3.0", apply=True)
    assert error.value.diagnostics[0].code == "COMPONENT_VERSION_CONFLICT"
    assert (cell.folder / LOCK).read_text() == before

    applied = cell.update("acme/gripper", apply=True)
    assert applied.applied
    after = json.loads((cell.folder / LOCK).read_text())
    old = {p["id"]: p for p in json.loads(before)["packages"]}
    for entry in after["packages"]:
        if entry["id"] not in ("acme/gripper", "acme/adapter"):
            assert entry == old[entry["id"]]  # untouched, byte for byte

    back = cell.rollback()
    assert back.applied and (cell.folder / LOCK).read_text() == before
    assert {i["id"]: i["release"] for i in cell.restore()}["acme/gripper"] == "1.0.0"
    assert [e["entry"] for e in cell.history()] == [1, 2, 3]
    assert (cell.folder / HISTORY).is_dir()


def test_same_release_with_other_content_needs_review(tmp_path, catalog):
    cell = workcell(tmp_path, catalog)
    cell.resolve()
    folder = tmp_path / "registry/acme/pedestal/1.0.0"
    data = json.loads((folder / "component.json").read_text())
    data["frames"]["flange"] = "pedestal_plate"
    (folder / "component.json").write_text(json.dumps(data))
    seal(folder)  # republished under the same number
    cell = Workcell(cell.folder, Registry([catalog, DirectoryProvider(
        "acme", tmp_path / "registry")]))
    with pytest.raises(ComponentError) as error:
        cell.restore()
    assert error.value.diagnostics[0].code == "COMPONENT_LOCK_CHANGED"
    with pytest.raises(ComponentError) as error:
        cell.resolve()
    assert error.value.diagnostics[0].code == "COMPONENT_REVIEW_REQUIRED"
    plan = cell.resolve(accept_review=True)
    assert [c["id"] for c in plan.changes["changed"] if c["identity_changed"]] == [
        "acme/pedestal"]
    assert plan.affected_assemblies == ["cell_a", "cell_b"]


def test_blocked_component_keeps_its_requirement_not_its_geometry(tmp_path, catalog):
    cell = workcell(tmp_path, catalog)
    cell.resolve()
    out = cell.bundle(tmp_path / "bundle")
    assert sorted(b["id"] for b in out["bundled"]) == ["acme/adapter", "acme/gripper",
                                                       "acme/pedestal"]
    files = {p.relative_to(tmp_path / "bundle").as_posix()
             for p in (tmp_path / "bundle").rglob("*") if p.is_file()}
    assert not [f for f in files if "screwdriver" in f]
    assert "components/acme/gripper/1.0.0/meshes/gripper.stl" in files
    required = json.loads((tmp_path / "bundle/requirements.json").read_text())["components"]
    screwdriver = next(r for r in required if r["id"] == "acme/screwdriver")
    assert screwdriver["policy"] == "blocked" and screwdriver["release"] == "2.0.0"
    assert {a["path"] for a in screwdriver["assets"]} == {"LICENSE", "meshes/screwdriver.stl"}
    assert all(len(a["sha256"]) == 64 for a in screwdriver["assets"])
    # Catalog parts come from their ROS packages, whose terms RDSA does not decide.
    assert {r["id"] for r in required} == {"acme/screwdriver", "catalog/ur10e", "catalog/ur5e"}
    assert next(r for r in required if r["id"] == "catalog/ur5e")["origins"][0]["package"] \
        == "ur_description"


def test_manifest_scripts_are_never_run(tmp_path):
    marker = tmp_path / "ran"
    registry = tmp_path / "reg"
    make(registry, "x", "tool", "1.0.0",
         scripts={"postinstall": f"touch {marker}"}, hooks=["touch " + str(marker)])
    cell = tmp_path / "cell"
    cell.mkdir()
    (cell / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                             "requires": {"x/tool": "^1"}}))
    found = Workcell(cell, Registry([DirectoryProvider("reg", registry)]))
    plan = found.resolve()
    assert "COMPONENT_SCRIPTS_IGNORED" in {d.code for d in plan.notes}
    found.restore()
    found.bundle(tmp_path / "out")
    assert not marker.exists()


def test_damaged_releases_are_not_chosen(tmp_path):
    registry = tmp_path / "reg"
    make(registry, "x", "tool", "1.0.0")
    newer = make(registry, "x", "tool", "1.1.0")
    (newer / "part.stl").write_text("changed after sealing")
    escape = make(registry, "x", "bad", "1.0.0")
    data = json.loads((escape / "component.json").read_text())
    data["assets"][0]["path"] = "../../../../outside"
    (escape / "component.json").write_text(json.dumps(data))
    provider = DirectoryProvider("reg", registry)
    cell = tmp_path / "cell"
    cell.mkdir()
    (cell / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                             "requires": {"x/tool": "*"}}))
    plan = Workcell(cell, Registry([provider])).resolve()
    assert plan.lock["packages"][0]["release"] == "1.0.0"
    assert provider.get("x/bad", "1.0.0") is None
    assert {"COMPONENT_ASSET_CHANGED", "COMPONENT_ASSET_PATH"} <= {
        d.code for d in provider.problems}


def test_cli_transcript(tmp_path, capsys):
    registry = registry_copy(tmp_path / "registry")
    cell = cell_copy(tmp_path / "cell")
    catalog = str(Path(__file__).resolve().parents[2] / "rdsa_parts" / "catalog.yaml")
    base = ["--workcell", str(cell), "--registry", f"acme={registry}", "--catalog-file", catalog]

    def run(*args: str) -> tuple[int, dict]:
        code = main(base + list(args))
        return code, json.loads(capsys.readouterr().out)

    code, found = run("search", "gripper")
    assert code == 0 and [c["id"] for c in found["result"]] == ["acme/gripper"]
    code, found = run("add", "acme/adapter", "^2.0")
    assert code == 1 and found["diagnostics"][0]["code"] == "COMPONENT_VERSION_CONFLICT"
    code, found = run("lock")
    assert code == 0 and found["result"]["packages"]["acme/gripper"] == "1.0.0"
    code, found = run("restore")
    assert code == 0 and len(found["result"]) == 6
    code, found = run("explain", "acme/adapter")
    assert found["result"]["asked"][0]["chain"] == ["workcell", "acme/gripper@1.0.0",
                                                    "acme/adapter@1.0.0"]
    publish(registry, *NEW)
    code, found = run("update", "acme/gripper")
    assert code == 0 and not found["result"]["applied"]
    assert found["result"]["affected_assemblies"] == ["cell_a"]
    code, found = run("update", "acme/gripper", "--apply")
    assert code == 0 and found["result"]["packages"]["acme/gripper"] == "1.1.0"
    code, found = run("rollback")
    assert code == 0 and found["result"]["packages"]["acme/gripper"] == "1.0.0"
    code, found = run("bundle", str(tmp_path / "bundle"))
    assert code == 0 and {r["id"] for r in found["result"]["required"]} >= {"acme/screwdriver"}
    assert main(["--registry", "nonsense", "lock"]) == 2
    capsys.readouterr()


def test_mcp_tools(tmp_path, parts_catalog):
    from rdsa.mcp.server import call
    from rdsa.mcp.tools import TOOLS, Context

    registry = registry_copy(tmp_path / "registry")
    out = tmp_path / "out"
    cell_copy(out / "cell")
    context = Context(load_catalog=lambda: parts_catalog, outputs=out,
                      components={"acme": registry})
    found = call(context, TOOLS["search_components"], {"type": "tool"})
    assert found.status == "ok"
    assert [c.id for c in found.result.components] == ["acme/screwdriver"]
    locked = call(context, TOOLS["lock_components"], {"workcell": "cell"})
    assert locked.status == "ok" and locked.result.packages["catalog/ur5e"] == "unversioned"
    frozen = call(context, TOOLS["lock_components"], {"workcell": "cell", "frozen": True})
    assert frozen.status == "ok" and len(frozen.result.inventory) == 6
    why = call(context, TOOLS["explain_component"], {"workcell": "cell",
                                                     "component": "acme/adapter"})
    assert why.result.assemblies == ["cell_a"]
    publish(registry, *NEW)
    staged = call(context, TOOLS["update_component"], {"workcell": "cell",
                                                       "component": "acme/gripper"})
    assert staged.status == "ok" and not staged.result.applied
    assert "acme/gripper 1.0.0 -> 1.1.0" in staged.summary
    conflict = call(context, TOOLS["update_component"], {
        "workcell": "cell", "component": "acme/gripper", "constraint": "^9", "apply": True})
    assert conflict.status == "blocked"
    assert conflict.diagnostics[0].code == "COMPONENT_VERSION_CONFLICT"
    outside = call(context, TOOLS["lock_components"], {"workcell": "../registry"})
    assert outside.status == "blocked"
    text = json.dumps([e.model_dump(mode="json") for e in (locked, frozen, why, staged)])
    assert str(tmp_path) not in text
