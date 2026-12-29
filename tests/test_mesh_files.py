import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import mesh_files as m

GLB = b"glTF" + (2).to_bytes(4, "little") + (12).to_bytes(4, "little")


def commit(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(content)
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)


@pytest.fixture
def repo(tmp_path):
    for submodule, folder in m.PACKAGES.values():
        commit(tmp_path / submodule, {f"{folder}meshes/a.dae": "a", f"{folder}meshes/b.dae": "b",
                                      f"{folder}urdf/r.xacro": "x"})
    for name in m.CONVERTER:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    use(tmp_path, *(f"{package}/meshes/{name}.dae" for package in m.PACKAGES for name in "ab"))
    return tmp_path


def use(repo: Path, *meshes: str) -> None:
    """Add meshes to the list of those that the catalog uses."""
    with (repo / m.USED).open("a") as file:
        file.writelines(f"{mesh}\n" for mesh in meshes)


def convert(out: Path, ids: dict[str, str]) -> None:
    for mesh in ids:
        (out / m.glb_of(mesh)).parent.mkdir(parents=True, exist_ok=True)
        (out / m.glb_of(mesh)).write_bytes(GLB)
    m.write_lists(out, ids)


def test_only_meshes_textures_and_the_converter_change_the_id(repo):
    ids = m.mesh_ids(repo)
    assert len(ids) == 2 * len(m.PACKAGES)
    assert "robotiq_description/meshes/a.dae" in ids
    abb = repo / m.PACKAGES["abb_robot_descriptions"][0]

    commit(abb, {"urdf/r.xacro": "changed"})
    assert m.mesh_ids(repo) == ids

    commit(abb, {"meshes/a.dae": "changed"})
    changed = m.mesh_ids(repo)
    assert {k for k in ids if ids[k] != changed[k]} == {"abb_robot_descriptions/meshes/a.dae"}
    assert m.bundle_id(changed, {}) != m.bundle_id(ids, {})

    commit(abb, {"meshes/skin.PNG": "new"})
    textured = m.mesh_ids(repo)
    assert {k for k in ids if changed[k] != textured[k]} == {
        "abb_robot_descriptions/meshes/a.dae", "abb_robot_descriptions/meshes/b.dae"}

    (repo / m.CONVERTER[0]).write_text("changed")
    assert not set(m.mesh_ids(repo).values()) & set(textured.values())


def test_only_meshes_that_the_catalog_uses_are_converted(repo):
    before = m.mesh_ids(repo)
    ur = repo / m.PACKAGES["ur_description"][0]
    commit(ur, {"meshes/ur15/base.dae": "own terms", "meshes/ur3/base.dae": "free"})
    assert m.mesh_ids(repo) == before
    use(repo, "ur_description/meshes/ur3/base.dae")
    assert m.mesh_ids(repo).keys() - before.keys() == {"ur_description/meshes/ur3/base.dae"}
    # A mesh that the package no longer has does not stop the app. smoke_test.py reports it.
    (ur / "meshes/ur3/base.dae").unlink()
    commit(ur, {})
    assert m.mesh_ids(repo) == before


def test_the_list_holds_what_the_converter_takes():
    used = m.used_meshes()
    assert used
    assert all(m.is_converted(mesh) and mesh.split("/")[0] in m.PACKAGES for mesh in used)


def test_only_visual_stl_meshes_are_converted(repo):
    assert m.is_converted("meshes/collision/a.dae")
    assert not m.is_converted("meshes/collision/a.stl")
    stl = "abb_robot_descriptions/meshes/visual/a.stl"
    dae = stl.replace(".stl", ".dae")
    before = m.mesh_ids(repo)
    commit(repo / m.PACKAGES["abb_robot_descriptions"][0], {
        "meshes/visual/a.stl": "a", "meshes/visual/a.dae": "a"})
    use(repo, stl, dae)
    ids = m.mesh_ids(repo)
    assert ids.keys() - before.keys() == {stl, dae}
    for mesh in ids:
        assert m.mesh_of(m.glb_of(mesh)) == mesh
    assert len({m.glb_of(mesh) for mesh in ids}) == len(ids)


def test_prune_keeps_only_unchanged_meshes(repo, tmp_path):
    out = tmp_path / "out"
    ids = m.mesh_ids(repo)
    convert(out, ids)
    assert m.prune(out, ids) == len(ids)

    new = dict(ids)
    new["ur_description/meshes/a.dae"] = "changed"
    del new["ur_description/meshes/b.dae"]
    assert m.prune(out, new) == len(new) - 1
    assert not list((out / "ur_description").rglob("*.glb"))
    assert len(json.loads((out / "manifest.json").read_text())["meshes"]) == len(new) - 1
    assert m.bad_glbs(out, new) == ["ur_description/meshes/a.dae"]


def test_a_bundle_without_sources_is_not_reused(repo, tmp_path):
    out = tmp_path / "out"
    ids = m.mesh_ids(repo)
    convert(out, ids)
    (out / "sources.json").unlink()
    assert m.prune(out, ids) == 0


def test_cut_off_files_are_found(repo, tmp_path):
    out = tmp_path / "out"
    ids = m.mesh_ids(repo)
    convert(out, ids)
    assert m.bad_glbs(out, ids) == []
    (out / "ur_description/meshes/a.glb").write_bytes(GLB[:-2])
    assert m.bad_glbs(out, ids) == ["ur_description/meshes/a.dae"]


def test_a_stopped_conversion_keeps_what_it_made(repo, tmp_path):
    out = tmp_path / "out"
    ids = m.mesh_ids(repo)
    m.prune(out, ids)  # the start of a build
    done, cut_off = list(ids)[:2]
    for mesh, data in ((done, GLB), (cut_off, GLB[:-2])):
        (out / m.glb_of(mesh)).parent.mkdir(parents=True, exist_ok=True)
        (out / m.glb_of(mesh)).write_bytes(data)

    assert m.record(out, ids) == 1
    assert not (out / m.glb_of(cut_off)).exists()
    assert m.prune(out, ids) == 1  # the next build
    assert (out / m.glb_of(done)).read_bytes() == GLB


def test_the_license_texts_go_with_the_meshes(repo, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(SystemExit, match="no license"):
        m.write_licenses(out, repo)
    for submodule in {submodule for submodule, _ in m.PACKAGES.values()}:
        commit(repo / submodule, {"LICENSE": "all of it"})
    commit(repo, {"LICENSE": "the page", "LICENSES/Apache-2.0.txt": "Draco"})
    ur = {"meshes/ur20/LICENSE.txt": "only this robot", "LICENSES/BSD.txt": "b",
          "THIRD_PARTY.md": "sources"}
    commit(repo / m.PACKAGES["ur_description"][0], ur)
    m.write_licenses(out, repo)
    written = {path.relative_to(out / "licenses").as_posix()
               for path in out.rglob("*") if path.is_file()}
    assert written == {f"{package}/LICENSE" for package in m.PACKAGES} | {
        f"ur_description/{name}" for name in ur} | {"rdsa/LICENSE", "rdsa/LICENSES/Apache-2.0.txt"}


@pytest.fixture
def licensed(repo):
    for submodule in {submodule for submodule, _ in m.PACKAGES.values()}:
        commit(repo / submodule, {"LICENSE": "all of it"})
    commit(repo, {"LICENSE": "the page", "LICENSES/Apache-2.0.txt": "Draco"})
    return repo


def test_every_change_of_a_license_gives_a_new_bundle_with_the_same_meshes(licensed):
    ur = licensed / m.PACKAGES["ur_description"][0]
    ids = m.mesh_ids(licensed)

    def bundle() -> str:
        assert m.mesh_ids(licensed) == ids  # so no mesh is converted again
        return m.bundle_id(ids, m.license_files(licensed))

    seen = [bundle()]
    assert bundle() == seen[0]
    commit(ur, {"urdf/r.xacro": "changed"})
    assert bundle() == seen[0]
    commit(ur, {"meshes/ur20/LICENSE.txt": "ask first"})  # added
    seen.append(bundle())
    commit(ur, {"meshes/ur20/LICENSE.txt": "ask twice"})  # modified
    seen.append(bundle())
    (ur / "meshes/ur20").rename(ur / "meshes/ur30")
    commit(ur, {})
    seen.append(bundle())
    commit(ur, {"THIRD_PARTY.md": "sources"})
    seen.append(bundle())
    commit(licensed, {"LICENSE": "another page"})  # of this repository
    seen.append(bundle())
    assert len(set(seen)) == len(seen)
    (ur / "THIRD_PARTY.md").unlink()  # removed
    (ur / "meshes/ur30/LICENSE.txt").unlink()
    commit(ur, {})
    commit(licensed, {"LICENSE": "the page"})
    assert bundle() == seen[0]


def test_a_license_next_to_meshes_belongs_to_their_package_alone(licensed, tmp_path):
    """Also in a repository with many packages, such as those of FANUC and KUKA."""
    submodule, folder = m.PACKAGES["fanuc_crx_description"]
    commit(licensed / submodule, {f"{folder}meshes/r/LICENSE.txt": "ask first",
                                  f"{folder}LICENSE": "of crx"})
    m.write_licenses(tmp_path / "out", licensed)
    written = tmp_path / "out/licenses"
    assert (written / "fanuc_crx_description/meshes/r/LICENSE.txt").read_text() == "ask first"
    assert (written / "fanuc_crx_description/LICENSE").read_text() == "of crx"
    assert [path.name for path in (written / "fanuc_cr_description").rglob("*")] == ["LICENSE"]
    assert (written / "fanuc_cr_description/LICENSE").read_text() == "all of it"


def test_license_texts_for_a_repository_that_has_none(repo, tmp_path):
    submodule = m.PACKAGES["motoman_gp7_support"][0]
    for other in {folder for folder, _ in m.PACKAGES.values()} - {submodule}:
        commit(repo / other, {"LICENSE": "x"})
    commit(repo, {"LICENSE": "x", "LICENSES/Apache-2.0.txt": "x",
                  f"LICENSES/{Path(submodule).name}/LICENSE-BSD.txt": "ours"})
    m.write_licenses(tmp_path / "out", repo)
    assert (tmp_path / "out/licenses/motoman_gp7_support/LICENSE-BSD.txt").read_text() == "ours"


def test_missing_submodule_is_an_error(tmp_path):
    (tmp_path / "vendor").mkdir()
    with pytest.raises(SystemExit, match="bootstrap"):
        m.committed_files(tmp_path / "vendor")
