"""CI skips the build only for changes that nothing of the build reads."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "tools" / "ci_changes.py"
sys.path.insert(0, str(SCRIPT.parent))
import ci_changes  # noqa: E402

SKIPPED = [
    "README.md",
    "CHANGELOG.md",
    "CLAUDE.md",
    "docs/architecture.md",
    "docs/images/01-start-dark.gif",
    "docs/decisions/0001-join-parts-in-the-browser.md",
    ".github/ISSUE_TEMPLATE/bug.yml",
    ".github/pull_request_template.md",
    ".github/dependabot.yml",
    ".devcontainer/Dockerfile",
    "prototypes/composition/compose.js",
    ".gitignore",
    "frontend/.gitignore",
]

BUILT = [
    # The mesh bundle packs every license file, and its id hashes them.
    "LICENSE",
    "LICENSES/Apache-2.0.txt",
    "LICENSES/motoman_ros2_support_packages/THIRD_PARTY.md",
    "NOTICE",
    # Read by the build, or are the build.
    ".github/workflows/ci.yml",
    ".github/actions/test-robot-package/action.yml",
    ".gitmodules",
    ".dockerignore",
    "vendor/abb_robot_descriptions",  # a submodule commit
    "bootstrap.sh",
    "run.sh",
    "rdsa/package.xml",
    "frontend/src/App.tsx",
    "tools/ci_changes.py",
    # Text beside code can be read by it, so only the files named in SKIP are text.
    "rdsa/README.md",
    "rdsa_parts/README.md",
    "tools/robot_check/README.md",
    "frontend/docs/notes.md",
    "docs",  # a file, not the folder
    "docs/getting-started.md",  # rdsa/test/test_getting_started.py runs its commands (#332)
    "docs/conformance.md",  # rdsa/test/test_conformance.py checks its matrix (#476)
    "xdocs/a.md",
]


@pytest.mark.parametrize("path", SKIPPED)
def test_skipped(path):
    assert ci_changes.can_skip([path])


@pytest.mark.parametrize("path", BUILT)
def test_built(path):
    assert not ci_changes.can_skip([path])
    assert not ci_changes.can_skip(["README.md", path, "docs/catalog.md"])


def test_nothing_changed_builds():
    assert not ci_changes.can_skip([])
    assert not ci_changes.can_skip(["", "  "])


def test_every_skipped_path_is_tracked_or_a_pattern():
    """A skipped path of this list that git no longer has hints that the list is stale."""
    tracked = set(subprocess.run(["git", "-C", str(ROOT), "ls-files"], check=True,
                                 capture_output=True, text=True).stdout.splitlines())
    if not tracked:
        pytest.skip("not a git checkout")
    examples = [path for path in SKIPPED if path != "frontend/.gitignore"]
    assert [path for path in examples if path not in tracked] == []


@pytest.mark.parametrize("files, code", [("README.md\ndocs/a.png\n", 0),
                                         ("README.md\nrdsa/setup.py\n", 1), ("", 1)])
def test_command(files, code):
    done = subprocess.run([sys.executable, str(SCRIPT)], input=files, text=True, check=False)
    assert done.returncode == code
