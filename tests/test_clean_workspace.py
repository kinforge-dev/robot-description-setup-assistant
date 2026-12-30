"""The steps of clean_workspace.py that read files: no ROS needed. CI runs the rest (#246)."""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from clean_workspace import Package, plain, repositories

HERE = Path(__file__).resolve().parent
UR = "https://github.com/UniversalRobots/Universal_Robots_ROS2_Description.git"
REPOS = f"""# vcs import src < src/<this package>/dependencies.repos
repositories:
  UniversalRobots/Universal_Robots_ROS2_Description:
    type: git
    url: {UR}
    version: 7a03bfd
  sshaizkhan/robot-description-setup-assistant:
    type: git
    url: https://github.com/sshaizkhan/robot-description-setup-assistant
    version: abc1234
"""
README = """# Arm

```bash
vcs import src < src/arm_bringup/dependencies.repos
rosdep update
rosdep install -r -y --ignore-src --from-paths $(colcon list --packages-up-to arm_bringup \\
  --paths-only)
colcon build --packages-up-to arm_bringup --parallel-workers 1
source install/setup.bash
```
"""


def source(repository: str, commit: str, **more) -> dict:
    return {"repository": repository, "commit": commit, "folder": "", "changed": False,
            "published": True, "compressed": False, **more}


def make_zip(tmp_path: Path, repos: str = REPOS, packages: dict | None = None,
             readme: str = README, extra: dict | None = None) -> Path:
    packages = packages if packages is not None else {
        "ur_description": source(UR, "7a03bfd"),
        "rdsa_parts": source("https://github.com/sshaizkhan/robot-description-setup-assistant",
                             "abc1234")}
    depends = "".join(f"<exec_depend>{name}</exec_depend>" for name in packages)
    files = {
        "assembly.json": json.dumps({"version": 1, "packages": packages}),
        "dependencies.repos": repos,
        "package.xml": f"<package format='3'><name>arm_bringup</name>{depends}</package>",
        "README.md": readme,
        **(extra or {}),
    }
    path = tmp_path / "arm_bringup.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name if name.startswith("/") or ".." in name
                             else f"arm_bringup/{name}", content)
    return path


def package(tmp_path: Path, archive: Path) -> Package:
    options = argparse.Namespace(skip_rosdep=False, expect=[], screenshots=None)
    found = Package(archive, tmp_path / "workspaces", 40, "jazzy", options)
    assert found.unpack()
    found.needed = list(found.recipe()["packages"])
    return found


def by_id(found: Package, step: str) -> dict:
    return next(r for r in found.results if r["id"] == step)


def test_dependencies_repos_is_read_without_yaml():
    assert repositories(REPOS) == {plain(UR): "7a03bfd",
                                   "https://github.com/sshaizkhan/robot-description-setup-assistant":
                                   "abc1234"}
    assert list(repositories(REPOS, keys=True)) == [
        "UniversalRobots/Universal_Robots_ROS2_Description",
        "sshaizkhan/robot-description-setup-assistant"]
    assert repositories("repositories: {}\n") == {}


def test_every_needed_package_is_pinned(tmp_path):
    found = package(tmp_path, make_zip(tmp_path))
    assert found.check_pins() and found.check_readme()
    assert by_id(found, "pins")["status"] == "pass"
    assert (tmp_path / "workspaces/arm_bringup/src/arm_bringup/package.xml").exists()


def test_a_missing_pin_is_named_with_what_to_do(tmp_path):
    repos = REPOS.split("  sshaizkhan/")[0].replace(
        "  UniversalRobots/Universal_Robots_ROS2_Description:\n    type: git\n"
        f"    url: {UR}\n    version: 7a03bfd\n", "")
    found = package(tmp_path, make_zip(tmp_path, repos=repos))
    assert not found.check_pins()
    pins = by_id(found, "pins")
    assert pins["status"] == "fail"
    codes = {(d["code"], d["entity"]) for d in pins["diagnostics"]}
    assert codes == {("DEPENDENCY_PIN_MISSING", "ur_description"),
                     ("DEPENDENCY_PIN_MISSING", "rdsa_parts")}
    missing = pins["diagnostics"][0]
    assert missing["next_action"].startswith(f"Add {UR} at 7a03bfd to dependencies.repos")


def test_other_commits_unknown_sources_and_undeclared_packages(tmp_path):
    packages = {"ur_description": source(UR, "fffffff"), "mystery": None,
                "rdsa_parts": source("https://github.com/sshaizkhan/robot-description-setup-"
                                     "assistant", "abc1234", published=False)}
    archive = make_zip(tmp_path, packages=packages)
    found = package(tmp_path, archive)
    xml = found.workspace / "src/arm_bringup/package.xml"
    xml.write_text(xml.read_text().replace("<exec_depend>mystery</exec_depend>", ""))
    assert not found.check_pins()
    codes = {d["code"]: d for d in by_id(found, "pins")["diagnostics"]}
    assert codes["DEPENDENCY_PIN_CHANGED"]["expected"] == "fffffff"
    assert codes["DEPENDENCY_PIN_CHANGED"]["observed"] == "7a03bfd"
    assert codes["DEPENDENCY_SOURCE_UNKNOWN"]["entity"] == "mystery"
    assert codes["DEPENDENCY_NOT_DECLARED"]["entity"] == "mystery"
    assert codes["DEPENDENCY_NOT_REPRODUCIBLE"]["severity"] == "warning"


def test_the_readme_must_name_exactly_the_commands(tmp_path):
    found = package(tmp_path, make_zip(tmp_path, readme="# Arm\n\n```bash\nmake\n```\n"))
    assert not found.check_readme()
    assert {d["code"] for d in by_id(found, "readme")["diagnostics"]} == {
        "README_COMMAND_UNKNOWN"}
    short = README.replace("colcon build --packages-up-to arm_bringup --parallel-workers 1\n", "")
    (tmp_path / "other").mkdir()
    found = package(tmp_path / "other", make_zip(tmp_path / "other", readme=short))
    assert not found.check_readme()
    assert [d["code"] for d in by_id(found, "readme")["diagnostics"]] == [
        "README_COMMAND_MISSING"]


def test_an_entry_outside_of_the_package_is_refused(tmp_path):
    archive = make_zip(tmp_path, extra={"../evil.sh": "rm -rf /"})
    options = argparse.Namespace(skip_rosdep=False, expect=[], screenshots=None)
    found = Package(archive, tmp_path / "workspaces", 40, "jazzy", options)
    assert not found.unpack()
    assert by_id(found, "unpack")["diagnostics"][0]["code"] == "ARCHIVE_ENTRY_OUTSIDE"
    assert not (tmp_path / "workspaces" / "evil.sh").exists()


def test_the_environment_of_a_package_has_nothing_of_the_caller(tmp_path, monkeypatch):
    monkeypatch.setenv("AMENT_PREFIX_PATH", "/somewhere/install")
    monkeypatch.setenv("COLCON_PREFIX_PATH", "/somewhere/install")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:1")
    found = package(tmp_path, make_zip(tmp_path))
    env = found.env()
    assert "AMENT_PREFIX_PATH" not in env and "COLCON_PREFIX_PATH" not in env
    assert env["ROS_DOMAIN_ID"] == "40" and env["ROS_AUTOMATIC_DISCOVERY_RANGE"] == "LOCALHOST"
    assert env["HTTPS_PROXY"] == "http://proxy:1"


def test_two_zips_of_one_name_are_refused(tmp_path):
    ros = tmp_path / "ros"
    (ros / "jazzy").mkdir(parents=True)
    (ros / "jazzy/setup.bash").write_text("")
    archive = make_zip(tmp_path)
    (tmp_path / "other").mkdir()
    copy = tmp_path / "other" / archive.name
    copy.write_bytes(archive.read_bytes())
    done = subprocess.run([sys.executable, str(HERE / "clean_workspace.py"), "--workspace",
                           str(tmp_path / "ws"), str(archive), str(copy)],
                          capture_output=True, text=True, check=False,
                          env={"PATH": "/usr/bin:/bin", "ROS_DISTRO": "jazzy",
                               "RDSA_ROS_ROOT": str(ros)})
    assert done.returncode != 0 and "two ZIPs of the same name" in done.stderr


def load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_expected_poses_are_those_the_script_works_out(capsys):
    """The JSON is what expectations.py prints, so a change of either shows."""
    expectations = load(HERE / "acceptance" / "expectations.py")
    expectations.main()
    printed = json.loads(capsys.readouterr().out)
    committed = json.loads((HERE / "acceptance/ur10e_robotiq_2f85_pedestal_large.json")
                           .read_text())
    assert printed == committed
    # By hand: at zero, tool0 of a UR10e is a2 + a3 out and d4 + d6 to the side, d1 - d5 up,
    # in its base frame, which stands at 270 degrees about z, 0.1 m along x and 0.6 m up.
    tool0 = committed["cases"]["zero"]["frames"]["tool0"]["xyz"]
    assert tool0 == pytest.approx([0.1 - (0.17415 + 0.11655), 0.6127 + 0.57155,
                                   0.6 + 0.1807 - 0.11985])
