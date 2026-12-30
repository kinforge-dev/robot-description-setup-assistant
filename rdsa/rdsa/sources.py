"""Where the installed packages come from: repository and commit.

Read from git, because colcon build --symlink-install links an installed package to its source.
A Docker image has no git repositories, so docker/image.sh writes the same to a file before:

    PYTHONPATH=rdsa python3 -m rdsa.sources vendor rdsa_parts > docker/sources.json

The variable RDSA_SOURCES holds the path of that file.
"""
from __future__ import annotations

import functools
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from rdsa.packages import in_package


@dataclass(frozen=True)
class Source:
    repository: str
    commit: str
    folder: str  # of the package in the repository
    changed: bool  # it has edits that are in no commit
    published: bool  # false if the commit is only on this computer
    compressed: bool  # its meshes are stored with the git filter daegz

    @property
    def name(self) -> str:
        """<owner>/<repository>. Two owners can have a repository of the same name."""
        return "/".join(re.split(r"[/:]", self.repository.removesuffix(".git"))[-2:])


def public(address: str) -> str:
    """Without a password, and in the form that needs no key."""
    # user@host:path, as git writes it for SSH. Not C:/path or a URL.
    short = re.fullmatch(r"[^@/:]+@([^@/:]+):(?!//)(.+)", address)
    if short:
        return f"https://{short[1]}/{short[2].lstrip('/')}"
    parts = urlsplit(address)
    if parts.scheme not in ("ssh", "git+ssh", "http", "https") or not parts.hostname:
        return address
    host = parts.hostname  # without the user, its password and the port
    # The port of SSH is not that of the web page. That of HTTPS is.
    if parts.scheme in ("http", "https") and parts.port:
        host = f"{host}:{parts.port}"
    scheme = "http" if parts.scheme == "http" else "https"
    return urlunsplit((scheme, host, parts.path, "", ""))


def from_git(folder: Path) -> Source | None:
    """The source of the package in this folder. None if it is not in a repository."""
    def git(*command: str) -> str:
        return subprocess.run(["git", "-C", str(folder), *command], check=True, text=True,
                              capture_output=True, timeout=30).stdout.strip()

    try:
        # A copy in the install folder can be inside of another repository.
        git("ls-files", "--error-unmatch", "package.xml")
        commit, top = git("rev-parse", "HEAD", "--show-toplevel").splitlines()
        # A shallow clone, such as our submodules, cannot tell. It got its commit from there.
        published = (git("rev-parse", "--is-shallow-repository") == "true"
                     or bool(git("for-each-ref", "--contains", "HEAD", "refs/remotes")))
        attributes = Path(top, ".gitattributes")
        return Source(
            repository=public(git("remote", "get-url", "origin")),
            commit=commit,
            folder=git("rev-parse", "--show-prefix").rstrip("/"),
            changed=bool(git("status", "--porcelain", "--", ".")),
            published=published,
            compressed=attributes.is_file() and "filter=daegz" in attributes.read_text(),
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


@functools.lru_cache(maxsize=4)
def _listed(path: str, changed: int) -> dict:
    """The file of RDSA_SOURCES, read once while it stays the same (#199)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def source_of(package: str) -> Source | None:
    """The source of an installed package, or None if nothing says it."""
    listed = os.environ.get("RDSA_SOURCES")
    if listed:
        found = _listed(listed, os.stat(listed).st_mtime_ns).get(package)
        return Source(**found) if found else None
    description = in_package(package, "package.xml")
    return from_git(description.resolve().parent) if description else None


def license_of(package: str) -> str | None:
    """The licenses its package.xml names, such as "BSD-3-Clause", or None if none is read."""
    description = in_package(package, "package.xml")
    if description is None:
        return None
    try:
        names = [e.text.strip() for e in ET.parse(description).iter("license")
                 if e.text and e.text.strip()]
    except ET.ParseError:
        return None
    return ", ".join(names) or None


def main() -> None:
    found = {}
    for folder in sys.argv[1:]:
        for path in sorted(Path(folder).rglob("package.xml")):
            try:
                name = (ET.parse(path).getroot().findtext("name") or "").strip()
            except ET.ParseError as error:
                print(f"WARNING: {path} is left out: {error}", file=sys.stderr)
                continue
            if not name:
                print(f"WARNING: {path} is left out: it has no <name>", file=sys.stderr)
                continue
            source = from_git(path.parent)
            if source:
                found[name] = asdict(source)
    if not found:
        sys.exit("ERROR: no package from a git repository here")
    print(json.dumps(found, indent=2))


if __name__ == "__main__":
    main()
