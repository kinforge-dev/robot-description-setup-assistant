"""The workflows use actions by commit (#202), cache what they download (#203) and test
Humble before a merge and a release (#201)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

GITHUB = Path(__file__).parents[1] / ".github"
FILES = sorted([*GITHUB.glob("workflows/*.yml"), *GITHUB.glob("actions/*/action.yml")])


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_commit(path):
    for line in path.read_text().splitlines():
        found = re.search(r"uses:\s*([^\s#]+)", line)
        if not found or found.group(1).startswith("./"):
            continue
        assert re.search(r"@[0-9a-f]{40} # v\d+(\.\d+)*$", line), f"{path.name}: {line.strip()}"


def test_node_downloads_are_cached():
    for name in ["ci.yml", "website.yml"]:
        text = (GITHUB / "workflows" / name).read_text()
        lines = text.splitlines()
        starts = [n for n, line in enumerate(lines) if "uses: actions/setup-node@" in line]
        assert starts, name
        for start in starts:
            step = []
            for line in lines[start + 1:]:
                if not line.strip():
                    break
                step.append(line)
            assert any("cache: npm" in line for line in step), name


def test_humble_is_tested_before_a_merge_and_a_release():
    humble = (GITHUB / "workflows/humble.yml").read_text()
    assert "pull_request:" in humble and "ros: humble" in humble
    for path in ["rdsa/**", "vendor/**", "bootstrap.sh", "run.sh"]:
        assert f'"{path}"' in humble or f"- {path}" in humble, path
    release = (GITHUB / "workflows/release.yml").read_text()
    assert re.search(r"needs: \[version, ci, humble\]", release)
    assert "needs.humble.result == 'success'" in release


def test_the_required_checks_run_in_the_merge_queue():
    """#378: master requires lint and build-and-test; a queued group waits for them."""
    ci = (GITHUB / "workflows/ci.yml").read_text()
    triggers = ci.split("\njobs:", 1)[0]
    assert re.search(r"^  merge_group:", triggers, re.M)
    for job in ["lint", "build-and-test"]:
        assert re.search(rf"^  {job}:", ci, re.M), job
    # The mesh bundle and the release come only from master itself.
    assert "github.ref == 'refs/heads/master' && github.event_name != 'pull_request'" in ci
    release = (GITHUB / "workflows/release.yml").read_text()
    assert "github.event.workflow_run.event == 'push'" in release


def test_the_image_is_made_of_pinned_parts():
    """#198: base images by digest, Python packages by exact version."""
    root = GITHUB.parent
    dockerfile = (root / "docker/Dockerfile").read_text()
    bases = re.findall(r"^FROM (\S+)", dockerfile, re.M)
    assert bases and all("@sha256:" in base for base in bases), bases
    assert "-c rdsa/requirements-image.txt" in dockerfile
    pinned = [line for line in (root / "rdsa/requirements-image.txt").read_text().splitlines()
              if line and not line.startswith("#")]
    assert pinned and all(re.fullmatch(r"[\w.-]+==[\w.]+", line) for line in pinned)
    names = {line.split("==")[0].lower().replace("_", "-") for line in pinned}
    assert {"fastapi", "uvicorn", "starlette"} <= names


def test_the_website_uses_the_image_of_its_release():
    website = (GITHUB / "workflows/website.yml").read_text()
    assert 'docker pull "$image"' in website and 'docker tag "$image" rdsa' in website
    # #380: releases from before the move to an organization are still found under the old owner.
    assert '"ghcr.io/$GITHUB_REPOSITORY:${REF#v}"' in website
    assert '"ghcr.io/sshaizkhan/robot-description-setup-assistant:${REF#v}"' in website


def test_rdsa_mcp_is_installed_and_checked_without_ros():
    """#265: one version, the rdsa-mcp command, a ROS-free job and the image's command."""
    root = GITHUB.parent
    project = (root / "rdsa/pyproject.toml").read_text()
    package = (root / "rdsa/package.xml").read_text()
    version = re.search(r"<version>(.+)</version>", package).group(1)
    assert f'version = "{version}"' in project
    assert 'rdsa-mcp = "rdsa.mcp.__main__:run"' in project
    assert 'rdsa = "rdsa.cli:console"' in project  # #264
    ci = (GITHUB / "workflows/ci.yml").read_text()
    job = ci[ci.index("  mcp-install:"):ci.index("  clean-workspace:")]
    assert "tests/mcp_smoke.py\" --ros-free" in job and "container:" in job
    assert "working-directory: /tmp" in job
    assert "/opt/rdsa/bin/rdsa --catalog-file" in job  # the CLI of #264, outside the checkout
    dockerfile = (root / "docker/Dockerfile").read_text()
    assert "-r rdsa/requirements-mcp.txt -c rdsa/requirements-image.txt" in dockerfile
    assert "COPY docker/rdsa-mcp /usr/local/bin/rdsa-mcp" in dockerfile
    assert "rdsa-mcp --input /in --output /out" in (root / "docker/image.sh").read_text()
    pinned = (root / "rdsa/requirements-image.txt").read_text()
    assert re.search(r"^mcp==", pinned, re.M)


def test_the_merge_queue_runs_only_what_it_waits_for():
    """Runners are few: in the queue only the required checks run, and the Humble run repeats
    no job that does not depend on ROS. A required job skipped there would count as passed."""
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load((GITHUB / "workflows/ci.yml").read_text())["jobs"]
    required = {"lint", "build-and-test"}
    for name in required | {"changes"}:  # build-and-test needs changes
        assert "merge_group" not in str(jobs[name].get("if", "")), name
    assert "humble" not in str(jobs["build-and-test"].get("if", ""))
    for name, job in jobs.items():
        if name not in required | {"changes", "publish-meshes"}:
            assert "github.event_name != 'merge_group'" in str(job.get("if", "")), name
    for name in ["lint", "mcp-install"]:
        assert "(inputs.ros || 'jazzy') == 'jazzy'" in str(jobs[name]["if"]), name


def test_master_takes_build_and_test_only_from_the_queue_run_of_the_same_commit():
    """A push to master skips build-and-test only when a merge_group run of the very same
    commit passed it, and the jobs that need its artifacts then take them from that run."""
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load((GITHUB / "workflows/ci.yml").read_text())["jobs"]
    queue = jobs["changes"]["steps"][0]
    assert queue["id"] == "queue"
    assert "github.event_name == 'push' && github.ref == 'refs/heads/master'" in queue["if"]
    assert "(inputs.ros || 'jazzy') == 'jazzy'" in queue["if"]  # Humble never ran in the queue
    for text in ["event=merge_group", "head_sha=$GITHUB_SHA", "select(.head_sha == env.GITHUB_SHA)",
                 '.name == "build-and-test" and .conclusion == "success"', "packages-app-jazzy"]:
        assert text in queue["run"], text
    # A failed "changes" leaves the output empty, so build-and-test still runs.
    assert "needs.changes.outputs.queue_run == ''" in jobs["build-and-test"]["if"]
    assert "needs.changes.result" not in jobs["build-and-test"]["if"]
    for name in ["clean-workspace", "simulator-models", "gazebo-models", "publish-meshes"]:
        steps = [s for s in jobs[name]["steps"] if "download-artifact" in s.get("uses", "")]
        assert any(s["with"].get("run-id") == "${{ needs.changes.outputs.queue_run }}"
                   for s in steps), name
    assert "needs.changes.outputs.queue_meshes != ''" in jobs["publish-meshes"]["if"]
    # A pattern that matches one artifact alone unpacks it without its folder, as on a master
    # push whose packages-app-jazzy is in the queue run.
    for step in jobs["clean-workspace"]["steps"]:
        if "download-artifact" in step.get("uses", ""):
            assert "pattern" not in step["with"], step
            assert step["with"]["path"] == f"packages/{step['with']['name']}", step
