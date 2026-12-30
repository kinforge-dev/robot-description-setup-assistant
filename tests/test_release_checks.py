"""A release has every small mesh (#181), and only Jazzy hands its meshes on (#187)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github/workflows"


@pytest.fixture
def checkout(tmp_path):
    """docker/image.sh in a copy of the repository whose mesh download always fails."""
    (tmp_path / "docker").mkdir()
    shutil.copy(ROOT / "docker/image.sh", tmp_path / "docker/image.sh")
    (tmp_path / "bootstrap.sh").write_text("#!/bin/sh\n")
    (tmp_path / "bootstrap.sh").chmod(0o755)
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/mesh-bundle.sh").write_text(
        '#!/bin/sh\n[ "$1" = hash ] && echo abc\n[ "$1" = download ] && exit 1\nexit 0\n')
    (tmp_path / "rdsa/rdsa").mkdir(parents=True)
    (tmp_path / "rdsa/rdsa/__init__.py").write_text("")
    (tmp_path / "rdsa/rdsa/sources.py").write_text("print('{}')\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/built\n')
    (bin_ / "docker").chmod(0o755)
    return tmp_path


def build(checkout: Path, **env: str) -> subprocess.CompletedProcess:
    env = {**{k: v for k, v in os.environ.items() if k != "REQUIRE_BUNDLE"},
           "PATH": f"{checkout / 'bin'}:{os.environ['PATH']}", **env}
    return subprocess.run(["bash", str(checkout / "docker/image.sh"), "build"],
                          capture_output=True, text=True, env=env, check=False)


def test_a_build_on_your_computer_goes_on_without_the_bundle(checkout):
    done = build(checkout)
    assert done.returncode == 0, done.stderr
    assert (checkout / "built").exists()


def test_a_release_build_stops_without_the_bundle(checkout):
    done = build(checkout, REQUIRE_BUNDLE="1")
    assert done.returncode != 0
    assert "could not be downloaded" in done.stderr
    assert not (checkout / "built").exists()


@pytest.mark.parametrize("workflow, step", [
    ("release.yml", "Publish the Docker image"),
    ("website.yml", "Build the app and check every catalog entry"),
])
def test_releases_and_the_website_need_the_bundle(workflow, step):
    text = (WORKFLOWS / workflow).read_text()
    found = re.search(rf"- name: {re.escape(step)}\n(.*?)\n\s+run:", text, re.S)
    assert found and "REQUIRE_BUNDLE: 1" in found.group(1), f"{workflow}: {step}"


def test_only_jazzy_keeps_the_meshes_that_publish_meshes_takes():
    text = (WORKFLOWS / "ci.yml").read_text()
    step = re.search(r"- name: Keep the new mesh bundle\n\s+if: (.*)\n", text)
    assert step and "'jazzy'" in step.group(1)


def test_the_docker_job_waits_only_for_jazzy():
    text = (WORKFLOWS / "ci.yml").read_text()
    tested = re.search(r"tested\(\) \{\n(.*?)\n\s+\}", text, re.S)
    assert tested and 'startswith("humble") | not' in tested.group(1)
