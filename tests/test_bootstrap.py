"""bootstrap.sh unpacks the meshes of a bad clone, and leaves everything else alone."""
from __future__ import annotations

import gzip
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "bootstrap.sh"
XML = b'<?xml version="1.0"?><COLLADA/>'


@pytest.fixture
def git(tmp_path, monkeypatch):
    """Run git without the settings of this computer."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    (tmp_path / "home").mkdir()

    def run(folder: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(folder), *args], check=True, text=True,
                              capture_output=True).stdout

    run(tmp_path, "config", "--global", "protocol.file.allow", "always")
    run(tmp_path, "config", "--global", "user.name", "Test")
    run(tmp_path, "config", "--global", "user.email", "test@example.com")
    return run


@pytest.fixture
def robots(tmp_path, git) -> Path:
    """The submodule of a clone that was made without the filter."""
    source, app = tmp_path / "source", tmp_path / "ws/src/app"
    for folder in (source / "meshes", app):
        folder.mkdir(parents=True)
    for name in ("one", "two", "with space", "gone"):
        packed = subprocess.run(["gzip", "-n", "-9"], input=XML + name.encode(), check=True,
                                capture_output=True).stdout  # as the filter does
        (source / f"meshes/{name}.dae").write_bytes(packed)
    (source / "meshes/broken.dae").write_bytes(b"\x1f\x8bbroken")
    (source / "catalog.yaml").write_text("name: original")
    (source / "notes.txt").write_text("original")
    git(source, "init", "-q", "-b", "master")
    git(source, "add", ".")
    git(source, "commit", "-qm", "compressed")
    (source / ".gitattributes").write_text("*.dae filter=daegz\n")
    git(source, "add", ".gitattributes")
    git(source, "commit", "-qm", "attributes")
    shutil.copy(SCRIPT, app)
    git(app, "init", "-q")
    git(app, "submodule", "add", "-q", str(source), "vendor/abb_robot_descriptions")
    git(app, "add", "bootstrap.sh")
    git(app, "commit", "-qm", "app")
    return app / "vendor/abb_robot_descriptions"


def bootstrap(robots: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", "bootstrap.sh"], cwd=robots.parents[1], text=True,
                          capture_output=True, env={**os.environ, "BUILD": "0"}, check=False)


def test_unpacks_only_what_nobody_changed(robots, git):
    meshes = robots / "meshes"
    assert (meshes / "one.dae").read_bytes()[:2] == b"\x1f\x8b"
    edited = gzip.compress(b"my own mesh")
    (meshes / "two.dae").write_bytes(edited)
    (meshes / "gone.dae").unlink()
    (meshes / "new.dae").write_bytes(edited)  # git does not know it
    (robots / "catalog.yaml").write_text("name: edited")
    (robots / "notes.txt").write_text("staged")
    git(robots, "add", "notes.txt")

    result = bootstrap(robots)
    assert result.returncode == 0, result.stderr
    assert (meshes / "one.dae").read_bytes() == XML + b"one"
    assert (meshes / "with space.dae").read_bytes() == XML + b"with space"
    assert (meshes / "two.dae").read_bytes() == edited
    assert (meshes / "new.dae").read_bytes() == edited
    assert (meshes / "broken.dae").read_bytes() == b"\x1f\x8bbroken"
    assert "left alone, because it was changed: vendor/abb_robot_descriptions/meshes/two.dae" \
        in result.stderr
    assert "could not unpack vendor/abb_robot_descriptions/meshes/broken.dae" in result.stderr
    status = set(git(robots, "status", "--porcelain").splitlines())
    assert status == {"?? meshes/new.dae", " D meshes/gone.dae", " M catalog.yaml",
                      " M meshes/broken.dae", " M meshes/two.dae", "M  notes.txt"}
    assert (robots / "catalog.yaml").read_text() == "name: edited"

    before = {path: path.read_bytes() for path in robots.rglob("*") if path.is_file()}
    bootstrap(robots)
    assert before == {path: path.read_bytes() for path in robots.rglob("*") if path.is_file()}


def test_a_new_clone_has_unpacked_meshes(robots, git, tmp_path):
    git(tmp_path / "source", "rm", "-q", "meshes/broken.dae")
    git(tmp_path / "source", "commit", "-qm", "no broken mesh")
    git(robots, "pull", "-q", "origin", "master")
    app = robots.parents[1]
    git(app, "commit", "-qam", "newer robots")
    clone = tmp_path / "ws/src/clone"
    git(tmp_path, "clone", "-q", str(app), str(clone))
    again = clone / "vendor/abb_robot_descriptions"
    result = bootstrap(again)
    assert result.returncode == 0, result.stderr
    assert "the meshes are unpacked" in result.stdout
    assert (again / "meshes/one.dae").read_bytes() == XML + b"one"
    assert git(again, "status", "--porcelain") == ""
    # The settings of the user stay as they are.
    assert "daegz" not in git(tmp_path, "config", "--global", "--list")
