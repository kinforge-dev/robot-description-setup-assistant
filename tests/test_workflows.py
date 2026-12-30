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
