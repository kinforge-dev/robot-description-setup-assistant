#!/usr/bin/env python3
"""Tell CI whether a change can skip the build: exit 0 when every changed path is in SKIP.

Reads the changed paths, one a line, from standard input (git diff --name-only --no-renames).
No paths, or any path that is not in SKIP, exits 1: the build runs. Used by the job "changes"
of .github/workflows/ci.yml.

SKIP holds only paths that nothing of build-and-test, docker or clean-workspace reads. Before
adding one, look for what reads it: Dockerfile and .dockerignore, bootstrap.sh, run.sh, tools/
(mesh_files.py packs every LICENSE*, LICENSES/*, NOTICE* and THIRD_PARTY.md into the mesh
bundle), tests/ and the workflows. tests/test_ci_changes.py has both sides of the line.
"""
from __future__ import annotations

import re
import sys

SKIP = re.compile(
    r"""
    docs/(?!(getting-started|conformance)\.md$).*  # text and pictures; .dockerignore drops
                                             # it. A test runs the commands of
                                             # getting-started.md (#332); test_conformance.py
                                             # checks the matrix of conformance.md (#476)
    | (README|CHANGELOG|CLAUDE)\.md          # of this folder only: release.yml reads the changelog
    | \.github/ISSUE_TEMPLATE/.*
    | \.github/pull_request_template\.md     # enforce-pr-template.yml checks with it on its own
    | \.github/dependabot\.yml
    | \.devcontainer/.*                      # weekly.yml builds it
    | prototypes/.*                          # no build or test uses it; lint still checks it
    | (.*/)?\.gitignore
    """,
    re.VERBOSE,
)


def can_skip(paths: list[str]) -> bool:
    paths = [path for path in (line.strip() for line in paths) if path]
    return bool(paths) and all(SKIP.fullmatch(path) for path in paths)


if __name__ == "__main__":
    sys.exit(0 if can_skip(sys.stdin.read().splitlines()) else 1)
