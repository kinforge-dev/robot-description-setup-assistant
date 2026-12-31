"""A transfer bundle for a disconnected computer, and the preflight that checks it (#322).

Two computers, two permissions:

- prepare, on an authorized connected machine, with explicit permission to acquire: clones each
  pinned repository at its commit, keeps its files without .git, and writes manifest.json with
  the digest of every file. Optionally pip wheels and container images (by image id).
- preflight, install and rollback, on the disconnected machine: read files and compare digests.
  Nothing from the bundle is executed, imported or unpacked by a script of its own, and nothing
  is fetched. A missing pin, a changed file or a missing tool is named with what was expected,
  why it is needed and how to supply it.

Every path in the manifest is relative, so a bundle can be moved to another folder. Offline does
not mean trusted: preflight proves the bytes are those that were prepared, not that they are
safe. Building them still needs the operator's --allow-build.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FORMAT = "rdsa-offline-bundle"
VERSION = 1
MANIFEST = "manifest.json"
COMMIT = re.compile(r"^[0-9a-f]{40}$")
# The only git filter RDSA configures: meshes kept compressed in some vendor repositories, as
# vcs import gets them with the README of an export. No filter or hook of a repository runs.
GIT_FILTERS = ("-c", "filter.daegz.smudge=gzip -d", "-c", "filter.daegz.clean=gzip -n -9",
               "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=always")
LICENSE_NAMES = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|THIRD_PARTY)", re.I)


class BundleError(Exception):
    def __init__(self, code: str, message: str, next_action: str, **extra: Any) -> None:
        super().__init__(message)
        self.problem = {"code": code, "message": message, "next_action": next_action, **extra}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def tree_digest(files: dict[str, str]) -> str:
    """One digest of relative path -> file digest: the same files give the same digest."""
    text = "".join(f"{path}\0{digest}\n" for path, digest in sorted(files.items()))
    return hashlib.sha256(text.encode()).hexdigest()


def plain(url: str) -> str:
    return url.removesuffix(".git").removesuffix("/").lower()


def repositories(text: str) -> dict[str, dict[str, str]]:
    """name -> {url, version} of a dependencies.repos, without a YAML library."""
    found: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"^  (\S[^\n]*):\n((?:    [^\n]*\n?)+)", text, re.M):
        fields = dict(re.findall(r"^    (\w+): *(\S+)", match[2], re.M))
        if "version" in fields and "url" in fields:
            found[match[1]] = {"url": fields["url"], "version": fields["version"]}
    return found


def safe_url(url: str) -> str:
    """The URL as the manifest may keep it: never with a user name, password or token."""
    parts = urlsplit(url)
    if parts.username or parts.password or "@" in parts.netloc:
        raise BundleError("BUNDLE_CREDENTIAL_IN_URL", "a repository URL holds credentials",
                          "Give the URL without user or token; use a credential helper on the "
                          "connected machine. Nothing was written.", entity=parts.hostname)
    return url


# The manifest --------------------------------------------------------------------------------

@dataclass
class Manifest:
    created: str
    profile: str  # native or container
    host: dict[str, str]
    ros_distro: str | None
    python: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    wheels: list[dict[str, str]] = field(default_factory=list)
    images: list[dict[str, str]] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)  # programs the disconnected side needs
    files: dict[str, str] = field(default_factory=dict)  # relative path -> sha256
    excluded: list[str] = field(default_factory=list)
    attribution: list[str] = field(default_factory=list)  # license files, relative
    format: str = FORMAT
    version: int = VERSION

    @property
    def id(self) -> str:
        return "bundle-" + tree_digest(self.files)[:16]

    def to_json(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["id"] = self.id
        return data

    @classmethod
    def read(cls, root: Path) -> Manifest:
        path = root / MANIFEST
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise BundleError("BUNDLE_MANIFEST_MISSING", "the folder has no manifest.json",
                              "Give the folder that rdsa-offline prepare wrote.") from None
        except (OSError, ValueError) as error:
            raise BundleError("BUNDLE_MANIFEST_INVALID", f"manifest.json cannot be read: "
                              f"{type(error).__name__}", "Prepare the bundle again.") from None
        if data.get("format") != FORMAT or data.get("version") != VERSION:
            raise BundleError("BUNDLE_VERSION_UNSUPPORTED", "this is not a bundle of this "
                              "version", f"Prepare it with this RDSA ({FORMAT} {VERSION}).",
                              expected=f"{FORMAT} {VERSION}",
                              observed=f"{data.get('format')} {data.get('version')}")
        data.pop("id", None)
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


# Prepare, on the connected machine ----------------------------------------------------------

Runner = Callable[[Sequence[str], Path | None], str]


def _git(args: Sequence[str], cwd: Path | None) -> str:
    done = subprocess.run(["git", *GIT_FILTERS, *args], cwd=cwd, capture_output=True,
                          text=True, check=False, stdin=subprocess.DEVNULL,
                          env={**_clean_env(), "GIT_TERMINAL_PROMPT": "0"})
    if done.returncode != 0:
        raise BundleError("BUNDLE_ACQUIRE_FAILED", f"git {args[0]} failed: "
                          f"{done.stderr.strip()[-300:]}", "Check the URL, the commit and the "
                          "network of the connected machine.")
    return done.stdout


def _clean_env() -> dict[str, str]:
    keep = ("PATH", "HOME", "LANG", "LC_ALL", "http_proxy", "https_proxy", "HTTP_PROXY",
            "HTTPS_PROXY", "no_proxy", "NO_PROXY", "SSL_CERT_FILE", "GIT_SSL_CAINFO")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _fetch_source(name: str, url: str, commit: str, into: Path, git: Runner) -> None:
    with tempfile.TemporaryDirectory(prefix="rdsa-prepare-") as scratch:
        clone = Path(scratch) / "clone"
        git(["clone", "--quiet", "--no-checkout", url, str(clone)], None)
        git(["checkout", "--quiet", "--detach", commit], clone)
        head = git(["rev-parse", "HEAD"], clone).strip()
        if head != commit:
            raise BundleError("BUNDLE_COMMIT_MISMATCH", f"{name} checked out {head}",
                              "Pin a full 40-character commit.", expected=commit, observed=head)
        shutil.copytree(clone, into, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def prepare(out: Path, repos: Iterable[Path], *, allow_acquisition: bool,
            profile: str = "native", ros_distro: str | None = "jazzy",
            wheels: Path | None = None, images: Sequence[str] = (),
            exclude: Sequence[str] = (), tools: Sequence[str] = ("colcon", "rosdep"),
            git: Runner = _git, docker: Callable[[Sequence[str]], str] | None = None) -> Manifest:
    """Write a new bundle folder out from the pins of these dependencies.repos files."""
    if not allow_acquisition:
        raise BundleError("NETWORK_DISABLED", "preparing a bundle downloads the pinned sources",
                          "Run prepare on a connected machine with --allow-network. The "
                          "disconnected machine only needs preflight and install.")
    if profile not in ("native", "container"):
        raise BundleError("ARGUMENT_INVALID", f"no profile {profile}", "Use native or container.")
    if out.exists() and any(out.iterdir()):
        raise BundleError("OUTPUT_EXISTS", "the bundle folder is not empty",
                          "Give a new or empty folder; a bundle is never written over another.")
    pins: dict[str, dict[str, str]] = {}
    for file in repos:
        for name, pin in repositories(file.read_text(encoding="utf-8")).items():
            safe_url(pin["url"])
            if not COMMIT.fullmatch(pin["version"]):
                raise BundleError("BUNDLE_PIN_NOT_A_COMMIT", f"{name} is pinned to "
                                  f"{pin['version']}, not a commit", "Pin a full commit so the "
                                  "bundle is reproducible.", entity=name)
            if name in pins and pins[name] != pin:
                raise BundleError("BUNDLE_PIN_CONFLICT", f"{name} is pinned twice, differently",
                                  "Use one commit per repository in one bundle.", entity=name)
            pins[name] = pin
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".rdsa-bundle-", dir=out.parent))
    stage.chmod(0o755)
    try:
        manifest = Manifest(created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                            profile=profile, host={"machine": platform.machine(),
                                                   "system": platform.system()},
                            ros_distro=ros_distro, python=platform.python_version(),
                            tools=list(tools))
        for name, pin in sorted(pins.items()):
            folder = stage / "sources" / name
            _fetch_source(name, pin["url"], pin["version"], folder, git)
            manifest.sources.append({"name": name, "url": pin["url"], "commit": pin["version"],
                                     "path": f"sources/{name}"})
        if wheels is not None:
            for wheel in sorted(wheels.glob("*.whl")):
                target = stage / "wheels" / wheel.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(wheel, target)
                manifest.wheels.append({"file": f"wheels/{wheel.name}"})
        for ref in images:
            if docker is None:
                raise BundleError("RUNTIME_MISSING", "a container image needs docker",
                                  "Install docker on the connected machine, or use the native "
                                  "profile.")
            image_id = docker(["image", "inspect", "--format", "{{.Id}}", ref]).strip()
            tar = stage / "images" / (re.sub(r"[^A-Za-z0-9_.-]", "_", ref) + ".tar")
            tar.parent.mkdir(parents=True, exist_ok=True)
            docker(["image", "save", "-o", str(tar), image_id])
            manifest.images.append({"ref": ref, "id": image_id,
                                    "file": tar.relative_to(stage).as_posix()})
        _seal(stage, manifest, exclude)
        out.mkdir(parents=True, exist_ok=True)
        for item in stage.iterdir():
            os.replace(item, out / item.name)
        out.chmod(out.stat().st_mode & ~(stat.S_IWGRP | stat.S_IWOTH))
        return manifest
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _seal(root: Path, manifest: Manifest, exclude: Sequence[str]) -> None:
    for path in [root, *root.rglob("*")]:  # writable only by its owner, whatever the umask
        if not path.is_symlink():
            path.chmod(path.stat().st_mode & ~(stat.S_IWGRP | stat.S_IWOTH))
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            target = Path(os.path.normpath(path.parent / os.readlink(path)))
            if root not in target.parents:
                path.unlink()  # a link out of the bundle would not survive the move
                manifest.excluded.append(f"{relative} (link outside the bundle)")
            continue
        if not path.is_file():
            continue
        if any(fnmatch(relative, pattern) for pattern in exclude):
            path.unlink()
            manifest.excluded.append(relative)
            continue
        manifest.files[relative] = sha256(path)
        if LICENSE_NAMES.match(path.name):
            manifest.attribution.append(relative)
    for source in manifest.sources:
        prefix = source["path"] + "/"
        source["tree_sha256"] = tree_digest({k[len(prefix):]: v for k, v in
                                             manifest.files.items() if k.startswith(prefix)})
    for wheel in manifest.wheels:
        wheel["sha256"] = manifest.files.get(wheel["file"], "")
    (root / MANIFEST).write_text(json.dumps(manifest.to_json(), indent=2, sort_keys=True) + "\n",
                                 encoding="utf-8")
    (root / MANIFEST).chmod(0o644)


# Preflight, on the disconnected machine ------------------------------------------------------

@dataclass
class Item:
    """One thing preflight looked at."""

    kind: str  # manifest, file, source, tool, ros, python, image, wheel, permissions
    name: str
    status: str  # PASS, FAIL, UNKNOWN, NOT_RUN
    expected: str | None = None
    observed: str | None = None
    reason: str | None = None
    supply: str | None = None  # the approved way to provide it

    def to_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class Preflight:
    bundle: str | None
    items: list[Item] = field(default_factory=list)

    @property
    def status(self) -> str:
        found = {i.status for i in self.items}
        return next((s for s in ("FAIL", "UNKNOWN", "NOT_RUN") if s in found), "PASS")

    @property
    def missing(self) -> list[Item]:
        return [i for i in self.items if i.status != "PASS"]

    def to_json(self) -> dict[str, Any]:
        return {"bundle": self.bundle, "status": self.status,
                "items": [i.to_json() for i in self.items],
                "missing": [i.to_json() for i in self.missing]}


PREPARE = ("On the connected machine: rdsa-offline prepare NEW_FOLDER --allow-network "
           "--repos <dependencies.repos>, then copy the folder over.")


def preflight(root: Path, *, repos: Iterable[str] = (), which: Callable[[str], Any] = shutil.which,
              ros_root: Path | None = None, docker: Callable[[Sequence[str]], str] | None = None,
              check_files: bool = True) -> Preflight:
    """What is there and what is not, reading only. repos are dependencies.repos texts that the
    verification of a package will need."""
    report = Preflight(bundle=None)
    try:
        manifest = Manifest.read(root)
    except BundleError as error:
        report.items.append(Item("manifest", MANIFEST, "FAIL", reason=error.problem["message"],
                                 supply=error.problem["next_action"]))
        return report
    report.bundle = manifest.id
    report.items.append(Item("manifest", MANIFEST, "PASS", expected=f"{FORMAT} {VERSION}"))
    host = platform.machine()
    report.items.append(Item("host", "architecture", "PASS" if host == manifest.host.get(
        "machine") else "FAIL", expected=manifest.host.get("machine"), observed=host,
        reason=None if host == manifest.host.get("machine") else "the wheels and images are "
        "built for another architecture", supply=None if host == manifest.host.get("machine")
        else "Prepare a bundle on a machine of this architecture."))
    if check_files:
        report.items += _files(root, manifest)
    held = {plain(s["url"]): s for s in manifest.sources}
    for text in repos:
        for name, pin in repositories(text).items():
            source = held.get(plain(pin["url"]))
            if source is None:
                report.items.append(Item(
                    "source", name, "FAIL", expected=f"{pin['url']} at {pin['version']}",
                    reason="the package pins it and the bundle does not have it",
                    supply=PREPARE))
            elif source["commit"] != pin["version"]:
                report.items.append(Item(
                    "source", name, "FAIL", expected=pin["version"], observed=source["commit"],
                    reason="the bundle has another commit of this repository", supply=PREPARE))
            else:
                report.items.append(Item("source", name, "PASS", expected=pin["version"]))
    ros = ros_root or Path(os.environ.get("RDSA_ROS_ROOT", "/opt/ros"))
    if manifest.ros_distro:
        there = (ros / manifest.ros_distro / "setup.bash").is_file()
        report.items.append(Item(
            "ros", f"ros2 {manifest.ros_distro}", "PASS" if there else "FAIL",
            expected=str(manifest.ros_distro), reason=None if there else "build and runtime "
            "verification source it", supply=None if there else f"Install ros-"
            f"{manifest.ros_distro}-ros-base from a local mirror, or use the container profile "
            "with a pinned image."))
    for tool in manifest.tools:
        found = which(tool)
        report.items.append(Item(
            "tool", tool, "PASS" if found else "FAIL", reason=None if found else
            "build verification runs it", supply=None if found else
            f"Install {tool} from a local package mirror or the pinned image."))
    python_ok = _same_minor(manifest.python) or not manifest.wheels
    report.items.append(Item(
        "python", "python", "PASS" if python_ok else "FAIL", expected=manifest.python,
        observed=platform.python_version(), reason=None if python_ok else
        "the wheels were downloaded for another Python", supply=None if python_ok else
        "Prepare the wheels with this Python version."))
    for image in manifest.images:
        report.items.append(_image(image, docker))
    report.items.append(_permissions(root))
    return report


def _same_minor(version: str) -> bool:
    return version.split(".")[:2] == platform.python_version().split(".")[:2]


def _files(root: Path, manifest: Manifest) -> list[Item]:
    items: list[Item] = []
    damaged = 0
    for relative, digest in sorted(manifest.files.items()):
        path = root / relative
        if path.is_symlink() or not path.is_file():
            items.append(Item("file", relative, "FAIL", expected=digest, reason="missing",
                              supply="Copy the bundle again from the prepared folder."))
            damaged += 1
        elif sha256(path) != digest:
            items.append(Item("file", relative, "FAIL", expected=digest, observed=sha256(path),
                              reason="its bytes changed since the bundle was prepared",
                              supply="Copy the bundle again; do not edit it in place."))
            damaged += 1
    extra = sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                   if p.is_file() and not p.is_symlink() and p.name != MANIFEST
                   and p.relative_to(root).as_posix() not in manifest.files)
    for relative in extra:
        items.append(Item("file", relative, "FAIL", reason="this file is not in the manifest",
                          supply="Remove it; a bundle holds only what was prepared."))
    if not damaged and not extra:
        items.append(Item("file", f"{len(manifest.files)} files", "PASS",
                          expected=manifest.id))
    return items


def _image(image: dict[str, str], docker: Callable[[Sequence[str]], str] | None) -> Item:
    if docker is None:
        return Item("image", image["ref"], "NOT_RUN", expected=image["id"],
                    reason="docker is not available here", supply="Install docker, then "
                    f"docker load -i {image['file']}.")
    try:
        found = docker(["image", "inspect", "--format", "{{.Id}}", image["id"]]).strip()
    except Exception:
        found = ""
    if found == image["id"]:
        return Item("image", image["ref"], "PASS", expected=image["id"])
    return Item("image", image["ref"], "FAIL", expected=image["id"], observed=found or None,
                reason="the pinned image is not loaded", supply=f"docker load -i "
                f"{image['file']} (from the bundle; never docker pull).")


def _permissions(root: Path) -> Item:
    loose = []
    for path in [root, *root.rglob("*")]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode
        if mode & (stat.S_IWGRP | stat.S_IWOTH):
            loose.append(path.relative_to(root).as_posix() or ".")
    if loose:
        return Item("permissions", f"{len(loose)} writable by others", "FAIL",
                    observed=", ".join(loose[:5]), reason="someone else could change the "
                    "bundle after it was checked", supply=f"chmod -R go-w {root}")
    return Item("permissions", "bundle", "PASS")


# Install and roll back -----------------------------------------------------------------------

def install(bundle: Path, home: Path, *, repos: Iterable[str] = (),
            which: Callable[[str], Any] = shutil.which) -> tuple[Path, Preflight]:
    """Copy a checked bundle into home/<id> and point home/current at it. The previous one
    stays, so that rollback can return to it. Runs nothing of the bundle."""
    found = preflight(bundle, repos=repos, which=which)
    damaged = [i for i in found.items if i.kind in ("manifest", "file", "permissions")
               and i.status != "PASS"]
    if damaged:
        raise BundleError("BUNDLE_DAMAGED", f"{damaged[0].name}: {damaged[0].reason}",
                          damaged[0].supply or PREPARE, items=[i.to_json() for i in damaged])
    assert found.bundle is not None
    home.mkdir(parents=True, exist_ok=True)
    target = home / found.bundle
    if not target.exists():
        scratch = Path(tempfile.mkdtemp(prefix=".install-", dir=home))
        shutil.copytree(bundle, scratch / "b", symlinks=True)
        os.replace(scratch / "b", target)
        scratch.rmdir()
    _point(home, target.name)
    return target, preflight(target, repos=repos, which=which)


def _point(home: Path, name: str) -> None:
    current = home / "current"
    previous = os.readlink(current) if current.is_symlink() else None
    if previous == name:
        return
    link = home / ".current.new"
    if link.is_symlink():
        link.unlink()
    os.symlink(name, link)
    os.replace(link, current)
    history = home / "history"
    lines = history.read_text().splitlines() if history.exists() else []
    if previous:
        lines.append(previous)
    history.write_text("\n".join(lines) + ("\n" if lines else ""))


def rollback(home: Path) -> str:
    """Point home/current back at the bundle that was current before."""
    history = home / "history"
    lines = history.read_text().splitlines() if history.exists() else []
    if not lines:
        raise BundleError("BUNDLE_NO_PREVIOUS", "there is no earlier bundle to return to",
                          "Install the earlier bundle again.")
    previous = lines.pop()
    if not (home / previous).is_dir():
        raise BundleError("BUNDLE_NO_PREVIOUS", f"{previous} was removed",
                          "Install the earlier bundle again.")
    link = home / ".current.new"
    if link.is_symlink():
        link.unlink()
    os.symlink(previous, link)
    os.replace(link, home / "current")
    history.write_text("\n".join(lines) + ("\n" if lines else ""))
    return previous


def docker_cli(args: Sequence[str]) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False,
                          stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(done.stderr.strip()[-300:])
    return done.stdout


def available_docker() -> Callable[[Sequence[str]], str] | None:
    return docker_cli if shutil.which("docker") else None


if __name__ == "__main__":  # pragma: no cover
    sys.exit("use python -m rdsa.offline")
