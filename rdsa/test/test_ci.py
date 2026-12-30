"""rdsa-ci (#315) on a sample consumer repository, with pull-request-style base and head commits.

fixtures/ci_consumer holds two synthetic arms that share one tool package, its policy and its
accepted baseline. Each test copies it into a new git repository, commits the base, changes the
working tree as a pull request would and checks it against the base.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml
from rdsa.ci import CheckOptions, check
from rdsa.ci.check import accept
from rdsa.ci.cli import main
from rdsa.ci.report import junit, markdown, normalized, workflow_commands
from rdsa.doctor import profiles as doctor_profiles

HERE = Path(__file__).resolve().parent
CONSUMER = HERE / "fixtures" / "ci_consumer"
EXAMPLES = HERE.parents[1] / "docs" / "ci-examples"
JOINT_2 = '<origin xyz="0 0 0.3" rpy="0 0 0"/>'
MARKERS = [Path(f"/tmp/rdsa-ci-marker-{n}") for n in ("launch", "setup", "cmake", "readme")]


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """The sample consumer as a git repository with one base commit, tagged base."""
    folder = tmp_path / "consumer"
    shutil.copytree(CONSUMER, folder)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "base")
    git(folder, "tag", "base")
    return folder


def commit(repo: Path, message: str = "head") -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def run(repo: Path, **options) -> object:
    return check(repo, CheckOptions(base_rev="base", **options))


def model(report, name):
    return next(m for m in report.models if m.name == name)


def codes(items) -> set[str]:
    return {i.code for i in items}


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_the_fixture_baseline_is_the_accepted_state(tmp_path):
    copy = tmp_path / "c"
    shutil.copytree(CONSUMER, copy)
    accept(copy, reason="sample consumer: initial approved state")
    for name in ("baseline.json", "arm_a.urdf", "arm_b.urdf"):
        assert (copy / ".rdsa/baseline" / name).read_text() == \
            (CONSUMER / ".rdsa/baseline" / name).read_text(), name


def test_unchanged_inputs_pass(repo):
    report = run(repo)
    assert report.outcome == "pass" and report.exit_code == 0
    assert report.policy_source == "git:base" and report.baseline_update == "none"
    for result in report.models:
        assert result.doctor_status == "pass" and result.diff_status == "equivalent"
        assert not (result.new_failures or result.unrun_required or result.changes)


def test_a_shifted_tcp_fails_with_its_cause(repo):
    edit(repo / "arm_a/urdf/arm.urdf", JOINT_2, '<origin xyz="0 0 0.315" rpy="0 0 0"/>')
    commit(repo)
    report = run(repo)
    assert report.outcome == "new_failures" and report.exit_code == 1
    a = model(report, "arm_a")
    assert {"JOINT_ORIGIN_MOVED", "CI_POSE_MOVED"} <= codes(a.new_failures)
    moved = [i for i in a.new_failures if i.code == "CI_POSE_MOVED"]
    assert {i.id for i in moved} == {"tool0@zero", "tool0@home"}
    for item in moved:
        assert "15.000 mm" in item.message and item.detail["attributed_to"]["joint"] == "joint_2"
        assert item.file == "arm_a/urdf/arm.urdf"
    zero = next(i for i in moved if i.id == "tool0@zero")
    assert zero.detail["delta_xyz_m"] == pytest.approx([0, 0, 0.015], abs=1e-12)
    assert model(report, "arm_b").diff_status == "equivalent"
    assert not model(report, "arm_b").new_failures


def test_a_missing_collision_file_fails_with_its_cause(repo):
    (repo / "arm_b/meshes/collision/link_1.stl").unlink()
    commit(repo)
    report = run(repo)
    assert report.exit_code == 1
    b = model(report, "arm_b")
    missing = next(i for i in b.new_failures if i.code == "MESH_MISSING")
    assert missing.entity == "link:link_1" and missing.id.startswith("dx_")
    assert missing.detail["observed"] == "package://arm_b/meshes/collision/link_1.stl"
    assert "MESH_UNREAD" in codes(b.unrun_required)  # the diff cannot call it unchanged
    assert not model(report, "arm_a").new_failures


def test_a_changed_shared_mesh_fails_both_models(repo):
    mesh = repo / "shared_tools/meshes/collision/tool0.stl"
    data = bytearray(mesh.read_bytes())
    data[100] ^= 1  # same length, other bytes
    mesh.write_bytes(bytes(data))
    commit(repo)
    report = run(repo)
    assert report.exit_code == 1
    for name in ("arm_a", "arm_b"):
        result = model(report, name)
        assert result.doctor_status == "pass"  # nothing is wrong with the file itself
        changed = [i for i in result.new_failures if i.code == "MESH_CONTENT_CHANGED"]
        assert [i.entity for i in changed] == ["tool0"]
        assert "package://shared_tools/meshes/collision/tool0.stl" in changed[0].message


def test_a_fork_cannot_run_its_scripts_or_accept_its_own_baseline(repo):
    for marker in MARKERS:
        marker.unlink(missing_ok=True)
    # The contribution: scripts that would leave markers, a policy that asks for a runtime
    # and a shifted TCP, with a baseline it accepted itself.
    (repo / "arm_a/launch").mkdir()
    (repo / "arm_a/launch/view.launch.py").write_text(
        f"open({str(MARKERS[0])!r}, 'w')\n")
    (repo / "arm_a/setup.py").write_text(f"open({str(MARKERS[1])!r}, 'w')\n")
    (repo / "arm_a/CMakeLists.txt").write_text(
        f"execute_process(COMMAND touch {MARKERS[2]})\n")
    (repo / "README.md").write_text(f"```bash\ntouch {MARKERS[3]}\n```\n")
    edit(repo / "arm_a/urdf/arm.urdf", JOINT_2, '<origin xyz="0 0 0.315" rpy="0 0 0"/>')
    edit(repo / "rdsa-ci.yaml", "    frames: [tool0]\n    poses:",
         "    frames: [tool0]\n    profiles: [mujoco]\n    poses:")
    accept(repo, reason="the contribution accepts itself")
    commit(repo, "fork")
    report = run(repo)
    assert report.outcome == "new_failures" and report.baseline_update == "proposed"
    assert report.policy_source == "git:base"
    assert "JOINT_ORIGIN_MOVED" in codes(model(report, "arm_a").new_failures)
    assert model(report, "arm_a").profiles == {}  # the base policy asks for none
    assert "CI_BASELINE_EDITED" in codes(model(report, "arm_a").notices)
    assert not [m for m in MARKERS if m.exists()]
    # A reviewed, trusted run may take the edit; the profile then counts as required.
    trusted = run(repo, allow_baseline_update=True)
    assert trusted.baseline_update == "applied"
    assert "JOINT_ORIGIN_MOVED" not in codes(model(trusted, "arm_a").new_failures)
    assert "CI_PROFILE_NOT_RUN" in codes(model(trusted, "arm_a").unrun_required)
    assert trusted.outcome == "incomplete" and trusted.exit_code == 3


def _with_profile(repo: Path) -> None:
    edit(repo / "rdsa-ci.yaml", "    frames: [tool0]\n    poses:",
         "    frames: [tool0]\n    profiles: [mujoco]\n    poses:")
    commit(repo, "require mujoco")
    git(repo, "tag", "-f", "base")


def test_a_missing_required_runner_is_incomplete(repo, monkeypatch):
    _with_profile(repo)
    untrusted = run(repo)
    assert untrusted.outcome == "incomplete" and untrusted.exit_code == 3
    item = model(untrusted, "arm_a").unrun_required[0]
    assert item.code == "CI_PROFILE_NOT_RUN" and item.entity == "mujoco"
    monkeypatch.setattr(doctor_profiles, "mujoco_version", lambda: None)
    trusted = run(repo, mode="trusted")
    assert trusted.outcome == "incomplete" and trusted.exit_code == 3
    assert "CI_CHECK_NOT_RUN" in codes(model(trusted, "arm_a").unrun_required)
    assert model(trusted, "arm_a").profiles == {"mujoco": "not_run"}


@pytest.mark.skipif(doctor_profiles.mujoco_version() is None, reason="MuJoCo is not installed")
def test_a_trusted_run_runs_and_then_reuses_the_profile(repo):
    _with_profile(repo)
    first = run(repo, mode="trusted")
    assert first.outcome == "pass" and model(first, "arm_a").profiles == {"mujoco": "pass"}
    accept(repo, reason="mujoco passed", mode="trusted")
    commit(repo, "record the profile")
    git(repo, "tag", "-f", "base")
    again = run(repo, mode="trusted")
    assert model(again, "arm_a").profiles == {"mujoco": "reused"}
    edit(repo / "arm_a/urdf/arm.urdf", 'effort="50"', 'effort="51"')  # other bytes
    assert model(run(repo, mode="trusted"), "arm_a").profiles == {"mujoco": "pass"}


def test_an_accepted_warning_does_not_hide_a_new_error(repo):
    urdf = repo / "arm_a/urdf/arm.urdf"
    text = urdf.read_text()
    start = text.index("<collision>", text.index('<link name="link_1">'))
    end = text.index("</collision>", start) + len("</collision>")
    urdf.write_text(text[:start] + text[end:])  # link_1 without collision: a warning
    accept(repo, reason="LINK-7: link_1 never touches anything")
    commit(repo, "legacy debt")
    git(repo, "tag", "-f", "base")
    debt_only = run(repo)
    assert debt_only.outcome == "pass"
    assert codes(model(debt_only, "arm_a").accepted_debt) == {"LINK_WITHOUT_COLLISION"}
    assert model(debt_only, "arm_a").accepted_debt[0].detail["reason"].startswith("LINK-7")
    edit(urdf, '<axis xyz="0 1 0"/>', '<axis xyz="0 0 0"/>')
    commit(repo)
    report = run(repo)
    assert report.outcome == "new_failures"
    a = model(report, "arm_a")
    assert "JOINT_AXIS_ZERO" in codes(a.new_failures)
    assert codes(a.accepted_debt) == {"LINK_WITHOUT_COLLISION"}


def test_debt_that_is_gone_is_listed(repo):
    urdf = repo / "arm_a/urdf/arm.urdf"
    original = urdf.read_text()
    edit(urdf, '<axis xyz="0 1 0"/>', '<axis xyz="0 0 0"/>')
    accept(repo, reason="known")
    commit(repo, "debt")
    git(repo, "tag", "-f", "base")
    urdf.write_text(original)
    report = run(repo)
    a = model(report, "arm_a")
    assert codes(a.resolved_debt) == {"JOINT_AXIS_ZERO"}
    # A zero axis cannot be compared with a real one: the comparison says so.
    assert a.diff_status != "equivalent" and a.unrun_required


def test_local_and_ci_json_agree_and_every_form_is_written(repo, tmp_path, monkeypatch, capsys):
    for name in ("GITHUB_ACTIONS", "GITLAB_CI", "GITHUB_STEP_SUMMARY", "GITHUB_SHA",
                 "CI_COMMIT_SHA"):
        monkeypatch.delenv(name, raising=False)  # the local run, also when CI runs this test
    (repo / "arm_b/meshes/collision/link_1.stl").unlink()
    commit(repo)
    assert main(["--repo", str(repo), "check", "--base-rev", "base", "--evidence",
                 str(tmp_path / "local"), "--json"]) == 1
    local = json.loads(capsys.readouterr().out)
    summary = tmp_path / "step-summary.md"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_SHA", "0" * 40)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert main(["--repo", str(repo), "check", "--base-rev", "base", "--evidence",
                 str(tmp_path / "ci")]) == 1
    printed = capsys.readouterr().out
    ci = json.loads((tmp_path / "ci" / "report.json").read_text())
    assert local["run"]["provider"] == "local" and ci["run"]["provider"] == "github"
    assert ci["run"]["commit"] == "0" * 40
    local.pop("run")
    ci.pop("run")
    assert local == ci
    assert "::error file=arm_b/urdf/arm.urdf,title=arm_b MESH_MISSING::" in printed
    assert "## Robot regression checks: FAIL" in summary.read_text()
    suites = ET.parse(tmp_path / "ci" / "junit.xml").getroot()
    assert suites.get("failures") == "2"  # doctor, and the mesh the diff could not read
    failure = suites.find("testsuite[@name='arm_b']/testcase[@name='doctor']/failure")
    assert failure is not None and failure.get("type") == "MESH_MISSING"
    assert (tmp_path / "ci" / "summary.md").read_text() == summary.read_text()
    # With --json, stdout holds the JSON only; the annotations go to stderr.
    assert main(["--repo", str(repo), "check", "--base-rev", "base", "--json"]) == 1
    both = capsys.readouterr()
    assert json.loads(both.out)["outcome"] == "new_failures"
    assert "::error file=arm_b/urdf/arm.urdf" in both.err


def test_report_forms_of_a_passing_run(repo):
    report = run(repo)
    assert workflow_commands(report, "github") == []
    assert ET.fromstring(junit(report).split("\n", 1)[1]).get("failures") == "0"
    assert "PASS" in markdown(report)
    assert normalized(report) == normalized(run(repo))


def test_invalid_configuration_and_infrastructure_errors(repo, tmp_path, capsys):
    policy = repo / "rdsa-ci.yaml"
    policy.write_text(policy.read_text().replace("entry: arm_b/urdf/arm.urdf",
                                                 "entry: arm_b/urdf/arm.urdf.xacro"))
    report = check(repo)  # the working tree's policy, with no base
    assert report.outcome == "invalid_config" and report.exit_code == 2
    assert report.errors[0].code == "CI_POLICY_INVALID"
    policy.write_text("version: 1\nmodels: []\n")
    assert check(repo).exit_code == 2
    policy.write_text(": not yaml :\n  - [")
    assert check(repo).errors[0].code == "CI_POLICY_INVALID"
    git(repo, "checkout", "-q", "--", "rdsa-ci.yaml")
    assert check(repo, CheckOptions(base_rev="--upload-pack=x")).exit_code == 2
    assert check(repo, CheckOptions(policy="missing.yaml")).errors[0].code == \
        "CI_POLICY_MISSING"
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert main(["--repo", str(repo), "check", "--evidence", str(blocked / "x")]) == 70
    assert "CI_INFRASTRUCTURE" in capsys.readouterr().err
    assert main(["--repo", str(repo), "accept", "--reason", " "]) == 2


def test_a_new_policy_without_a_trusted_baseline_is_incomplete(tmp_path):
    folder = tmp_path / "adopt"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    (folder / "README.md").write_text("x\n")
    commit(folder, "before rdsa-ci")
    git(folder, "tag", "base")
    for item in CONSUMER.iterdir():
        target = folder / item.name
        if item.is_dir():
            shutil.copytree(item, target)
        else:
            shutil.copy(item, target)
    commit(folder, "adopt rdsa-ci")
    report = run(folder)
    assert report.baseline_update == "proposed" and report.policy_source == "working-tree"
    assert report.outcome == "incomplete"
    assert all("CI_BASELINE_MISSING" in codes(m.unrun_required) for m in report.models)


def test_the_ci_examples_run_the_same_command():
    gitlab = yaml.safe_load((EXAMPLES / "gitlab-ci.yml").read_text())
    assert gitlab["stages"] == ["robots"]
    static, runtime = gitlab["robots:static"], gitlab["robots:runtime"]
    assert static["extends"] == runtime["extends"] == ".rdsa"
    assert any("rdsa-ci check" in line and "--mode" not in line for line in static["script"])
    assert any("rdsa-ci check --mode trusted" in line for line in runtime["script"])
    assert runtime["rules"] == [{"if": "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"}]
    assert gitlab[".rdsa"]["artifacts"]["reports"]["junit"] == "rdsa-evidence/junit.xml"
    assert "NOT EXERCISED" in (EXAMPLES / "gitlab-ci.yml").read_text()
    github = yaml.safe_load((EXAMPLES / "github-consumer.yml").read_text())
    assert "pull_request_target" not in github[True]  # "on" reads as True in YAML 1.1
    assert github["jobs"]["robots"]["uses"].endswith("/.github/workflows/rdsa-check.yml@master")
    reusable = yaml.safe_load((HERE.parents[1] / ".github/workflows/rdsa-check.yml").read_text())
    static_job = reusable["jobs"]["static"]
    assert static_job["permissions"] == {"contents": "read"}
    assert "secrets" not in reusable[True]["workflow_call"]
    assert reusable["jobs"]["runtime"]["if"] == "${{ inputs.trusted }}"
    assert all(step.get("with", {}).get("persist-credentials") is False
               for job in reusable["jobs"].values() for step in job["steps"]
               if step.get("uses", "").startswith("actions/checkout"))
    docker = (EXAMPLES / "Dockerfile").read_text()
    assert 'ENTRYPOINT ["/opt/rdsa/bin/rdsa-ci"' in docker and "--network none" in docker
