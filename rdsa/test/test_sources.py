"""Where packages come from, with git repositories that the test makes."""
import json
import os
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml

from rdsa.assembly import Assembly
from rdsa.catalog import Catalog
from rdsa.export import package_files
from rdsa.sources import from_git, main, public, source_of


@pytest.fixture(autouse=True)
def no_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("RDSA_SOURCES", raising=False)


def git(folder, *command):
    return subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com",
         *command], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repository(workspace, tmp_path):
    """One repository with two of the installed packages, linked as by --symlink-install."""
    top = tmp_path / "acme"
    for package in ("acme_descriptions", "parts"):
        (top / package).mkdir(parents=True)
        (top / package / "package.xml").write_text(f"<package><name>{package}</name></package>")
        (workspace / "share" / package / "package.xml").symlink_to(top / package / "package.xml")
    git(top, "init", "-q", "-b", "main")
    git(top, "add", ".")
    git(top, "commit", "-qm", "x")
    git(top, "remote", "add", "origin", "https://me:secret@example.com/acme/robots.git")
    git(top, "update-ref", "refs/remotes/origin/main", "HEAD")
    return top


def files(*ids):
    catalog = Catalog.installed()
    assembly = Assembly.of(*(catalog.get(part_id) for part_id in ids))
    return package_files(assembly, assembly.urdf())


def test_each_repository_is_listed_once_at_its_commit(repository):
    commit = git(repository, "rev-parse", "HEAD")
    source = source_of("parts")
    assert (source.commit, source.folder) == (commit, "parts")
    assert source.published and not source.changed and not source.compressed
    made = files("m_10ia", "stand")
    assert yaml.safe_load(made["dependencies.repos"])["repositories"] == {
        "acme/robots": {"type": "git", "url": "https://example.com/acme/robots.git",
                        "version": commit}}
    assert "WARNING" not in made["dependencies.repos"]
    assert "**But" not in made["README.md"]
    assert not any("secret" in text for text in made.values())
    assert files("m_10ia", "stand") == made


def test_what_others_cannot_get_is_said(repository):
    (repository / "acme_descriptions/new.txt").write_text("x")
    made = files("m_10ia", "hand", "stand")
    assert "WARNING: acme_descriptions: it had local changes" in made["dependencies.repos"]
    assert "WARNING: parts" not in made["dependencies.repos"]
    assert "MISSING: nobody knows where other_tools" in made["dependencies.repos"]
    assert "**But it had local changes" in made["README.md"]
    assert "`other_tools`. **Its source is not known" in made["README.md"]
    git(repository, "add", ".")
    git(repository, "commit", "-qm", "not pushed")
    assert "commit is only on the computer" in files("m_10ia")["dependencies.repos"]


def test_nothing_known_is_still_a_valid_file(workspace):
    made = files("hand")
    assert yaml.safe_load(made["dependencies.repos"]) == {"repositories": {}}
    assert json.loads(made["assembly.json"])["packages"] == {"other_tools": None}


def test_an_installed_copy_inside_another_repository_is_not_from_there(repository):
    copy = repository / "install/share/parts"
    copy.mkdir(parents=True)
    (copy / "package.xml").write_text("<package/>")
    assert from_git(copy) is None


def test_a_file_replaces_git_in_docker(repository, tmp_path, monkeypatch):
    listed = {"parts": asdict(source_of("parts"))}
    (tmp_path / "sources.json").write_text(json.dumps(listed))
    (repository / "parts/new.txt").write_text("x")
    monkeypatch.setenv("RDSA_SOURCES", str(tmp_path / "sources.json"))
    assert asdict(source_of("parts")) == listed["parts"]
    assert source_of("acme_descriptions") is None


def test_the_file_is_read_once_until_it_changes(repository, tmp_path, monkeypatch):
    """#199: not again for each package of each download."""
    listed = tmp_path / "sources.json"
    listed.write_text(json.dumps({"parts": asdict(source_of("parts"))}))
    monkeypatch.setenv("RDSA_SOURCES", str(listed))
    reads = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: reads.append(self) or real(
        self, *a, **k))
    for _ in range(3):
        assert source_of("parts") is not None
    assert reads.count(listed) == 1
    listed.write_text("{}")
    os.utime(listed, ns=(1, 1))
    assert source_of("parts") is None


def test_compressed_meshes_need_one_more_step(repository):
    assert "GIT_CONFIG" not in files("m_10ia")["README.md"]
    (repository / ".gitattributes").write_text("*.dae filter=daegz\n")
    assert 'VALUE_0="gzip -d"' in files("m_10ia")["README.md"]


def test_the_recipe_and_the_model_go_with_the_package(repository, workspace):
    made = files("m_10ia", "hand", "stand")
    recipe = json.loads(made["assembly.json"])
    assert [part["id"] for part in recipe["parts"]] == ["stand", "m_10ia", "hand"]
    assert recipe["checks"]["links"] == 5 and recipe["checks"]["joints"] == 4
    robot = ET.fromstring(made["urdf/m_10ia_hand_stand.urdf"])
    assert len(robot.findall("link")) == 5


def test_packages_with_only_meshes_count_too(repository, workspace):
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(path.read_text().replace('<link name="${prefix}tool0"/>', """
      <link name="${prefix}tool0"><visual><geometry>
        <mesh filename="package://parts/urdf/stand_macro.xacro"/></geometry></visual></link>"""))
    assert "<exec_depend>parts</exec_depend>" in files("cobot")["package.xml"]


def test_a_package_that_only_a_comment_names_is_no_dependency(repository, workspace):
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(path.read_text().replace('<link name="${prefix}tool0"/>', """
      <link name="${prefix}tool0">
        <!-- <mesh filename="package://parts/urdf/stand_macro.xacro"/> --></link>"""))
    assert "<exec_depend>parts</exec_depend>" not in files("cobot")["package.xml"]


@pytest.mark.parametrize("address, expected", [
    ("git@github.com:a/b.git", "https://github.com/a/b.git"),
    ("ssh://git@github.com/a/b.git", "https://github.com/a/b.git"),
    ("https://token@github.com/a/b", "https://github.com/a/b"),
    ("https://github.com/a/b", "https://github.com/a/b"),
    ("ssh://git@github.com:22/a/b.git", "https://github.com/a/b.git"),
    ("ssh://git@gitlab.example.com:2222/grp/b.git", "https://gitlab.example.com/grp/b.git"),
    ("ssh://someone@host.example.com/a/b.git", "https://host.example.com/a/b.git"),
    ("deploy@host.example.com:a/b.git", "https://host.example.com/a/b.git"),
    ("https://user:p@ss@host.example.com/a/b", "https://host.example.com/a/b"),
    ("https://host.example.com:8443/a/b", "https://host.example.com:8443/a/b"),
    ("/home/me/robots", "/home/me/robots"),
])
def test_addresses_without_secrets(address, expected):
    assert public(address) == expected


def test_a_package_file_without_a_name_is_left_out(repository, monkeypatch, capsys):
    """It is no package that anybody can name, and the others are still listed (#179)."""
    (repository / "broken").mkdir()
    (repository / "broken" / "package.xml").write_text("<package><version>1</version></package>")
    (repository / "bad xml").mkdir()
    (repository / "bad xml" / "package.xml").write_text("<package>")
    monkeypatch.setattr("sys.argv", ["sources", str(repository)])
    main()
    out, err = capsys.readouterr()
    assert sorted(json.loads(out)) == ["acme_descriptions", "parts"]
    assert "broken/package.xml" in err and "bad xml/package.xml" in err
