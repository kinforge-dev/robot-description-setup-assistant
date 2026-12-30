"""The URDF with its meshes beside it, moved and opened again without the packages (#247)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from rdsa.export.portable import (
    License,
    check_bundle,
    editable_xacro,
    license_of,
    portable_bundle,
)
from rdsa.packages import inside

CASE = json.loads((Path(__file__).resolve().parents[2] /
                   "frontend/src/__tests__/portableCases.json").read_text())


@pytest.fixture
def packages(tmp_path) -> dict[str, Path]:
    """pkg_a and pkg_b in repositories of their own, each with a license at its top."""
    roots = {}
    for package in ("pkg_a", "pkg_b"):
        repository = tmp_path / "src" / f"repo_{package}"
        (repository / ".git").mkdir(parents=True)
        (repository / "LICENSE").write_text(f"BSD of {package}")
        root = repository / package
        root.mkdir()
        (root / "package.xml").write_text(f"<package><name>{package}</name></package>")
        roots[package] = root
    (roots["pkg_a"].parent / "THIRD_PARTY.md").write_text("thanks")
    for path, content in CASE["packageFiles"].items():
        package, relative = path.split("/", 1)
        (roots[package] / relative).parent.mkdir(parents=True, exist_ok=True)
        (roots[package] / relative).write_text(content)
    return roots


def options(roots: dict[str, Path]) -> dict:
    return {"resolve": lambda package, relative: roots.get(package) and inside(
                roots[package], relative),
            "licenses": lambda package, file: license_of(package, file, roots[package])}


def test_the_same_folder_as_the_browser_with_licenses_and_digests(packages, tmp_path):
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages), revision="abc")
    assert bundle.complete and not bundle.diagnostics
    written = {path: data.decode() for path, data in bundle.files.items()}
    shared = {path: text for path, text in written.items()
              if "/licenses/" not in path and not path.endswith("bundle.json")}
    assert shared == CASE["bundle"]  # frontend/src/__tests__/urdfFiles.test.ts checks the same
    assert written["two_tools/licenses/pkg_a/LICENSE"] == "BSD of pkg_a"
    assert written["two_tools/licenses/pkg_a/THIRD_PARTY.md"] == "thanks"
    assert written["two_tools/licenses/pkg_b/LICENSE"] == "BSD of pkg_b"
    manifest = json.loads(written["two_tools/bundle.json"])
    assert manifest["revision"] == "abc" and manifest["complete"] is True
    by_address = {(a["address"], a["role"]): a for a in manifest["assets"]}
    dae = by_address["package://pkg_a/meshes/visual/skin.dae", "visual"]
    assert dae["dae_unit_m"] == 0.001 and dae["path"] == "meshes/pkg_a/meshes/visual/skin.dae"
    texture = by_address["package://pkg_a/meshes/visual/textures/steel.png", "texture"]
    assert texture["owners"] == ["package://pkg_a/meshes/visual/skin.dae"]
    assert by_address["package://pkg_b/meshes/visual/link.stl", "visual"]["scale"] == \
        "0.001 0.001 0.001"
    # One collision file for two links, named once with both.
    assert by_address["package://pkg_a/meshes/collision/link.stl", "collision"]["owners"] == [
        "arm", "skin"]
    assert {loss["kind"] for loss in manifest["losses"]} <= {"unchecked"}


def test_it_opens_after_moving_without_the_packages(packages, tmp_path):
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    first = bundle.write(tmp_path / "out")
    moved = tmp_path / "somewhere else" / "copy"
    shutil.move(first, moved)
    shutil.rmtree(tmp_path / "src")
    check = check_bundle(moved)
    assert check.status == "pass", check.diagnostics
    assert "6 mesh references" in check.summary
    # Visual and collision link.stl of one package, and link.stl of two, stay apart.
    contents = {(moved / "meshes" / p).read_text() for p in (
        "pkg_a/meshes/visual/link.stl", "pkg_a/meshes/collision/link.stl",
        "pkg_b/meshes/visual/link.stl")}
    assert len(contents) == 3


def test_changed_and_lost_files_are_found(packages, tmp_path):
    folder = portable_bundle(CASE["urdf"], CASE["name"], **options(packages)).write(
        tmp_path / "out")
    (folder / "meshes/pkg_b/meshes/visual/link.stl").write_text("solid other")
    (folder / "meshes/pkg_a/meshes/visual/textures/steel.png").unlink()
    (folder / "meshes/pkg_b/meshes/collision/my link.stl").unlink()
    codes = {(d.code, d.entity) for d in check_bundle(folder).diagnostics}
    assert ("BUNDLE_FILE_CHANGED", "meshes/pkg_b/meshes/visual/link.stl") in codes
    assert ("BUNDLE_FILE_MISSING", "meshes/pkg_a/meshes/visual/textures/steel.png") in codes
    assert ("BUNDLE_TEXTURE_MISSING", "meshes/pkg_a/meshes/visual/skin.dae") in codes
    assert ("BUNDLE_FILE_MISSING", "meshes/pkg_b/meshes/collision/my link.stl") in codes


def test_a_missing_collision_mesh_makes_it_incomplete(packages, tmp_path):
    (packages["pkg_b"] / "meshes/collision/my link.stl").unlink()
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    assert not bundle.complete
    assert [(d.code, d.entity) for d in bundle.diagnostics] == [
        ("COLLISION_ASSET_MISSING", "package://pkg_b/meshes/collision/my link.stl")]
    assert bundle.diagnostics[0].next_action
    check = check_bundle(bundle.write(tmp_path / "out"))
    assert check.status == "fail"
    assert {"BUNDLE_INCOMPLETE", "BUNDLE_REFERENCE_NOT_LOCAL"} <= {
        d.code for d in check.diagnostics}


def test_files_with_terms_of_their_own_are_never_copied(packages, tmp_path):
    # As the UR20 and UR30 meshes of Universal Robots: a license file in their folder.
    (packages["pkg_b"] / "meshes/visual/LICENSE.txt").write_text("only for this robot")
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    assert not bundle.complete
    diagnostic, = bundle.diagnostics
    assert diagnostic.code == "ASSET_NOT_REDISTRIBUTABLE"
    assert "meshes/visual/LICENSE.txt has terms of its own" in diagnostic.message
    urdf = bundle.files["two_tools/two_tools.urdf"].decode()
    assert 'filename="package://pkg_b/meshes/visual/link.stl"' in urdf
    assert not any(data == b"solid visual of pkg_b" for data in bundle.files.values())
    assert "two_tools/licenses/pkg_b/LICENSE.txt" not in bundle.files
    assert {"kind": "unsupported", "feature": "visual asset",
            "source_entity": "package://pkg_b/meshes/visual/link.stl", "target_entity": None,
            "detail": diagnostic.message.split(": ", 1)[1]} in bundle.losses


def test_no_license_means_no_copy(packages):
    (packages["pkg_a"].parent / "LICENSE").unlink()
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    reasons = {d.message for d in bundle.diagnostics}
    assert any("no license file was found for pkg_a" in reason for reason in reasons)
    assert not any(path.startswith("two_tools/meshes/pkg_a") for path in bundle.files)


def test_compressed_meshes_and_outside_textures(packages):
    (packages["pkg_a"] / "meshes/visual/link.stl").write_bytes(b"\x1f\x8bsolid")
    skin = packages["pkg_a"] / "meshes/visual/skin.dae"
    skin.write_text(skin.read_text().replace(
        "textures/steel.png</init_from>",
        "../../../../etc/passwd</init_from><init_from>http://x/y.png</init_from>"))
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    assert [d.message for d in bundle.diagnostics] == [
        "visual package://pkg_a/meshes/visual/link.stl: the file is still compressed by git "
        "(filter daegz): unpack the package first"]
    details = {loss["detail"] for loss in bundle.losses if loss["feature"] == "texture"}
    assert details == {"../../../../etc/passwd is outside of pkg_a",
                       "http://x/y.png is not beside the mesh"}


def test_paths_out_of_the_bundle_are_not_followed(packages, tmp_path):
    folder = portable_bundle(CASE["urdf"], CASE["name"], **options(packages)).write(
        tmp_path / "out")
    (tmp_path / "secret.stl").write_text("outside")
    urdf = folder / "two_tools.urdf"
    urdf.write_text(urdf.read_text().replace("meshes/pkg_a/meshes/visual/link.stl",
                                             "../../secret.stl"))
    codes = {d.code for d in check_bundle(folder).diagnostics}
    assert "BUNDLE_FILE_MISSING" in codes and "BUNDLE_FILE_CHANGED" in codes
    (folder / "bundle.json").write_text("{")
    assert [d.code for d in check_bundle(folder).diagnostics] == ["BUNDLE_UNREADABLE"]


def test_it_writes_only_into_an_empty_folder(packages, tmp_path):
    bundle = portable_bundle(CASE["urdf"], CASE["name"], **options(packages))
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "mine.txt").write_text("keep")
    with pytest.raises(FileExistsError):
        bundle.write(tmp_path / "out")
    assert (tmp_path / "out" / "mine.txt").read_text() == "keep"
    with pytest.raises(ValueError, match="folder name"):
        portable_bundle(CASE["urdf"], "../up", **options(packages))


def test_other_addresses_are_listed_as_unchecked(packages):
    urdf = CASE["urdf"].replace("package://pkg_a/meshes/visual/link.stl", "file:///x/link.stl")
    bundle = portable_bundle(urdf, CASE["name"], **options(packages))
    assert {"kind": "unchecked", "feature": "mesh", "source_entity": "file:///x/link.stl",
            "target_entity": None, "detail": "not a package:// address, so left as it is"} \
        in bundle.losses


def test_a_custom_license_policy(packages):
    def nothing(package, file):
        return License(False, "not today")
    bundle = portable_bundle(CASE["urdf"], CASE["name"], resolve=options(packages)["resolve"],
                             licenses=nothing)
    assert {a.status for a in bundle.assets} == {"referenced"}


def test_an_imported_urdf_has_no_editable_xacro():
    files, diagnostics = editable_xacro(None)
    assert files == {} and diagnostics[0].code == "EDITABLE_XACRO_UNAVAILABLE"


def test_license_of_installed_packages(workspace):
    """With ament: the share folder of a package, whose license is at its top."""
    share = workspace / "share" / "acme_descriptions"
    (share / "LICENSE").write_text("Apache")
    (share / "package.xml").write_text("<package/>")
    terms = license_of("acme_descriptions", share / "meshes/base.stl")
    assert terms.redistributable and terms.files[0][0] == "licenses/acme_descriptions/LICENSE"
    assert not license_of("not_installed", share / "meshes/base.stl").redistributable
