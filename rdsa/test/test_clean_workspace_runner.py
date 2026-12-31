"""The steps of rdsa/rdsa/verify/clean_workspace.py with stand-ins for ROS, vcs and colcon.

The real tools run in CI (job clean-workspace, tests/acceptance/ros_acceptance.py). Here a fake
ROS whose setup.bash puts small scripts first on the PATH shows the order of the steps, what
each records and how a failure travels, in a second. Needs git.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from rdsa.verify.clean_workspace import Package, Settings, main

STUBS = {
    # ros2 pkg prefix NAME: found only in the workspace, after colcon build.
    "ros2": """#!/bin/bash
[ -n "$WS_BUILT" ] && [ -d "$PWD/install/$3" ] && { echo "$PWD/install/$3"; exit 0; }
[ -n "$IN_BASE" ] && [ "$3" = "$IN_BASE" ] && { echo /opt/ros/jazzy; exit 0; }
exit 1
""",
    # vcs import src < FILE: clones the template repository for each entry.
    "vcs": """#!/bin/bash
grep -E '^  [^ ].*:$' | sed 's/^  //; s/:$//' | while read -r name; do
  [ -d "src/$name" ] || git clone -q "$TEMPLATE" "src/$name"
done
""",
    "rosdep": "#!/bin/bash\nexit 0\n",
    "colcon": """#!/bin/bash
if [ "$1" = list ]; then echo src; exit 0; fi
[ -n "$BUILD_FAILS" ] && { echo "build failed"; exit 1; }
mkdir -p install
for xml in $(find src -name package.xml); do
  mkdir -p "install/$(sed -n 's:.*<name>\\(.*\\)</name>.*:\\1:p' "$xml")"
done
echo 'export WS_BUILT=1' > install/setup.bash
""",
    # check_package.py: writes the report that the real one would.
    "python3": """#!/bin/bash
case "$1" in
  *check_package.py)
    status=${CHECK_STATUS:-pass}
    printf '{"package": "%s", "checks": [{"id": "tf_pose", "status": "%s", "required": true,
      "summary": "s", "diagnostics": []}]}' "$2" "$status" > "$4"
    [ "$status" = pass ];;
  *) exec /usr/bin/python3 "$@";;
esac
""",
}


@pytest.fixture
def ros(tmp_path, monkeypatch) -> Path:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    for name, text in STUBS.items():
        (stubs / name).write_text(text)
        (stubs / name).chmod(0o755)
    root = tmp_path / "ros"
    (root / "jazzy").mkdir(parents=True)
    (root / "jazzy/setup.bash").write_text(f'export PATH="{stubs}:$PATH"\n')
    template = tmp_path / "template"
    template.mkdir()
    (template / "package.xml").write_text("<package><name>ur_description</name></package>")
    for command in (["init", "-q"], ["add", "."],
                    ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "t"]):
        subprocess.run(["git", "-C", str(template), *command], check=True)
    monkeypatch.setenv("RDSA_ROS_ROOT", str(root))
    monkeypatch.setenv("ROS_DISTRO", "jazzy")  # also where CI runs this on Humble
    monkeypatch.setenv("TEMPLATE", str(template))
    monkeypatch.setattr("rdsa.verify.clean_workspace.KEPT",
                        ("HOME", "TEMPLATE", "IN_BASE", "BUILD_FAILS", "CHECK_STATUS"))
    return template


def commit(template: Path) -> str:
    return subprocess.run(["git", "-C", str(template), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()


def make_zip(tmp_path: Path, version: str, pinned: bool = True) -> Path:
    url = "https://example.com/acme/ur"
    repos = "repositories:\n" + (f"  ur_description:\n    type: git\n    url: {url}\n"
                                 f"    version: {version}\n" if pinned else "")
    files = {
        "assembly.json": json.dumps({"packages": {"ur_description": {
            "repository": url, "commit": version, "folder": "", "changed": False,
            "published": True, "compressed": False}}}),
        "dependencies.repos": repos,
        "package.xml": "<package><name>arm_bringup</name>"
                       "<exec_depend>ur_description</exec_depend></package>",
        "README.md": "```bash\nvcs import src < src/arm_bringup/dependencies.repos\n"
                     "rosdep update\nrosdep install -r -y --ignore-src --from-paths "
                     "$(colcon list --packages-up-to arm_bringup --paths-only)\n"
                     "colcon build --packages-up-to arm_bringup --parallel-workers 1\n"
                     "source install/setup.bash\n```\n",
    }
    path = tmp_path / ("arm_bringup.zip" if pinned else "nopin/arm_bringup.zip")
    path.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(f"arm_bringup/{name}", content)
    return path


def statuses(report: dict) -> dict[str, str]:
    return {check["id"]: check["status"] for check in report["checks"]}


def go(tmp_path: Path, archive: Path, level: str = "runtime", **settings) -> dict:
    return Package(archive, tmp_path / f"ws-{level}-{len(list(tmp_path.iterdir()))}", 5,
                   "jazzy", Settings(**settings)).go(level)


def test_every_step_passes_in_order(ros, tmp_path):
    report = go(tmp_path, make_zip(tmp_path, commit(ros)))
    assert list(statuses(report).items()) == [
        ("unpack", "pass"), ("base", "pass"), ("pins", "pass"), ("readme", "pass"),
        ("acquire", "pass"), ("rosdep", "pass"), ("build", "pass"), ("resolved", "pass"),
        ("check", "pass"), ("rviz", "not_run"), ("again", "pass")]
    assert report["status"] == "pass" and report["zip"]["sha256"]
    acquire = next(c for c in report["checks"] if c["id"] == "acquire")
    assert acquire["commits"] == {"ur_description": commit(ros)}
    resolved = next(c for c in report["checks"] if c["id"] == "resolved")
    assert resolved["prefixes"]["ur_description"].endswith("/install/ur_description")


def test_a_missing_pin_fails_where_it_is_and_where_it_shows(ros, tmp_path):
    report = go(tmp_path, make_zip(tmp_path, commit(ros), pinned=False))
    found = statuses(report)
    assert found["pins"] == "fail" and found["resolved"] == "fail"
    assert found["again"] == "not_run" and report["status"] == "fail"


def test_a_package_in_the_base_and_a_failed_build(ros, tmp_path, monkeypatch):
    monkeypatch.setenv("IN_BASE", "ur_description")
    monkeypatch.setenv("BUILD_FAILS", "1")
    found = statuses(go(tmp_path, make_zip(tmp_path, commit(ros))))
    assert found["base"] == "fail" and found["build"] == "fail"
    assert found["resolved"] == "not_run" and found["check"] == "not_run"


def test_a_failed_check_and_another_commit(ros, tmp_path, monkeypatch):
    monkeypatch.setenv("CHECK_STATUS", "fail")
    report = go(tmp_path, make_zip(tmp_path, "0" * 40))
    # Independent of each other: a failed check does not hide the commits.
    assert statuses(report)["check"] == "fail" and statuses(report)["again"] == "fail"
    again = next(c for c in report["checks"] if c["id"] == "again")
    assert again["diagnostics"][0]["code"] == "COMMIT_NOT_REPRODUCED"


def test_levels_stop_where_they_should(ros, tmp_path):
    archive = make_zip(tmp_path, commit(ros))
    assert list(statuses(go(tmp_path, archive, "generated"))) == ["unpack", "pins", "readme"]
    assert list(statuses(go(tmp_path, archive, "build")))[-1] == "resolved"


def test_the_program_writes_a_report_per_package(ros, tmp_path, monkeypatch, capsys):
    archive = make_zip(tmp_path, commit(ros))
    monkeypatch.setattr("sys.argv", ["clean_workspace.py", "--workspace", str(tmp_path / "w"),
                                     "--reports", str(tmp_path / "r"), str(archive)])
    assert main() == 0
    assert json.loads((tmp_path / "r/arm_bringup.json").read_text())["status"] == "pass"
    assert "arm_bringup: pass" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["clean_workspace.py", "--workspace", str(tmp_path / "w"),
                                     str(archive)])
    with pytest.raises(SystemExit, match="not empty"):
        main()


def authored(tmp_path: Path) -> Path:
    """The package of authored components that export_model writes for the #300 robot."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "acceptance"))
    import authored_robot

    out = tmp_path / "demo"
    authored_robot.main(out)
    report = json.loads((out / "report.json").read_text())
    export = out / "work" / report["delivery"]["ros2_description"]["path"]
    return next(p for p in export.iterdir() if (p / "package.xml").is_file())


def test_an_authored_package_has_nothing_to_pin_or_fetch(ros, tmp_path):
    """#501: no assembly.json and no dependencies.repos, only provenance.json."""
    pytest.importorskip("mcp")
    folder = authored(tmp_path)
    assert (folder / "provenance.json").is_file() and not (folder / "assembly.json").exists()
    generated = go(tmp_path, folder, "generated")
    assert statuses(generated) == {"unpack": "pass", "pins": "pass", "readme": "pass"}
    assert generated["status"] == "pass"
    report = go(tmp_path, folder)
    assert list(statuses(report).items()) == [
        ("unpack", "pass"), ("base", "pass"), ("pins", "pass"), ("readme", "pass"),
        ("acquire", "pass"), ("rosdep", "pass"), ("build", "pass"), ("resolved", "pass"),
        ("check", "pass"), ("rviz", "not_run"), ("again", "pass")]


def test_a_package_that_rdsa_did_not_write_fails_without_a_crash(ros, tmp_path):
    folder = tmp_path / "foreign"
    folder.mkdir()
    (folder / "package.xml").write_text("<package><name>foreign</name></package>")
    report = go(tmp_path, folder, "generated")
    assert statuses(report) == {"unpack": "pass", "pins": "fail"}
    assert report["checks"][-1]["diagnostics"][0]["code"] == "PACKAGE_RECIPE_MISSING"
    (folder / "provenance.json").write_text("{}")
    broken = go(tmp_path, folder, "generated")
    assert next(c for c in broken["checks"] if c["id"] == "pins")["diagnostics"][0]["code"] \
        == "PROVENANCE_INVALID"
