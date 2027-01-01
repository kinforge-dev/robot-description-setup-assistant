"""Write a new artifact in private, check it, then publish it once without replacing anything.

An artifact is built in <output root>/.rdsa-staging/<random>/, where no one else looks. Its
inventory, the sorted relative paths with their sizes and SHA-256, is checked, and only then is
it moved to its name with one rename that fails if the name is taken. A failure, a full disk or
a cancellation at any point removes the staging folder and leaves the output root as it was.

Retention: a staging folder lives only as long as its call. One left by a killed process is
removed by sweep_stale() once its process is gone and it is older than an hour.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from rdsa.contracts.evidence import InventoryEntry as Entry
from rdsa.contracts.evidence import inventory_digest
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.limits import Limits
from rdsa.workspace.roots import STAGING, Workspace

OWNER = ".owner.json"
PAYLOAD = "payload"


@dataclass(frozen=True)
class Published:
    path: Path
    name: str  # as the caller gave it
    inventory: tuple[Entry, ...]
    digest: str  # of the inventory, see inventory_digest()


def _sha256(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(top: Path, limits: Limits | None = None) -> tuple[Entry, ...]:
    """Every regular file under top, sorted by path. Links and special files are refused."""
    limits = limits or Limits()
    if top.is_file() and not top.is_symlink():
        return (Entry(path=top.name, size=top.stat().st_size, sha256=_sha256(top)),)
    entries: list[Entry] = []
    total = 0
    for folder, folders, names in os.walk(top):
        for name in [*folders, *names]:
            path = Path(folder, name)
            mode = path.lstat().st_mode
            shown = path.relative_to(top).as_posix()
            if stat.S_ISLNK(mode) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise WorkspaceError("INVENTORY_INVALID", "an artifact may hold only regular "
                                     "files and folders", entity=shown,
                                     next_action="Report this as a bug of the exporter.")
            if stat.S_ISREG(mode):
                size = path.stat().st_size
                total += size
                entries.append(Entry(path=shown, size=size, sha256=_sha256(path)))
        if len(entries) > limits.max_files or total > limits.max_total_bytes:
            raise WorkspaceError("OUTPUT_TOO_LARGE", "the artifact is larger than allowed",
                                 next_action="Export fewer parts or raise the limits.")
    return tuple(sorted(entries, key=lambda entry: entry.path))


_RENAME_NOREPLACE = 1
_AT_FDCWD = -100


def _renameat2() -> Callable[..., int] | None:
    name = ctypes.util.find_library("c")
    try:
        function = ctypes.CDLL(name, use_errno=True).renameat2
    except (AttributeError, OSError, TypeError):
        return None
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                         ctypes.c_uint]
    return function


_RENAME = _renameat2()


def rename_noreplace(source: Path, target: Path) -> None:
    """Move source to target in one step; FileExistsError if target exists, whatever it is."""
    if _RENAME is not None:
        if _RENAME(_AT_FDCWD, os.fsencode(source), _AT_FDCWD, os.fsencode(target),
                   _RENAME_NOREPLACE) == 0:
            return
        code = ctypes.get_errno()
        if code not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise OSError(code, os.strerror(code), str(target))
    # No renameat2 (macOS, old kernels, some file systems): claim the name first, atomically.
    if source.is_dir():
        os.mkdir(target)  # FileExistsError if taken
        try:
            os.rename(source, target)  # onto the empty folder just made, ours alone
        except BaseException:
            os.rmdir(target)
            raise
    else:
        os.link(source, target)  # FileExistsError if taken
        os.unlink(source)


def staging_root(workspace: Workspace) -> Path:
    """The private staging folder of the output root, made if needed. Its job-* folders are
    swept by sweep_stale()."""
    root = workspace.output_root / STAGING
    root.mkdir(exist_ok=True)
    if root.is_symlink() or not root.is_dir():
        raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "the staging folder is not a real folder",
                             entity=STAGING, next_action=f"Remove {STAGING} from the output root.")
    return root


def _publish(workspace: Workspace, name: str, build: Callable[[Path], None],
             expected: Iterable[str] | None) -> Published:
    target = workspace.output_path(name)  # refuses a taken name before any work
    work = Path(tempfile.mkdtemp(prefix="job-", dir=staging_root(workspace)))
    try:
        (work / OWNER).write_text(json.dumps({"pid": os.getpid(), "created": time.time()}))
        payload = work / PAYLOAD
        try:
            build(payload)
        except OSError as error:
            raise WorkspaceError("STAGING_FAILED", f"writing the artifact failed: "
                                 f"{os.strerror(error.errno) if error.errno else error}",
                                 entity=name, observed=errno.errorcode.get(error.errno or 0),
                                 next_action="Free disk space or fix the output folder, then "
                                             "export again.") from None
        if not os.path.lexists(payload):
            raise WorkspaceError("STAGING_FAILED", "the exporter wrote nothing", entity=name,
                                 next_action="Report this as a bug of the exporter.")
        entries = inventory(payload, workspace.limits)
        if expected is not None:
            want = {"/".join(Path(path).parts) for path in expected}
            have = {entry.path for entry in entries}
            if want != have:
                raise WorkspaceError("INVENTORY_MISMATCH", "the artifact does not hold the "
                                     "files that were planned", entity=name,
                                     expected=sorted(want - have), observed=sorted(have - want),
                                     next_action="Report this as a bug of the exporter.")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            rename_noreplace(payload, target)
        except FileExistsError:
            raise WorkspaceError("OUTPUT_EXISTS", "another export took this name first",
                                 entity=name, next_action="Choose a new output name.") from None
        if target.is_file():
            entries = (Entry(path=target.name, size=entries[0].size, sha256=entries[0].sha256),)
        return Published(target, name, entries, inventory_digest(entries))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def adopt_directory(workspace: Workspace, name: str, build: Callable[[Path], None]
                    ) -> Published | None:
    """The artifact already at name, if build writes exactly its bytes (#474): a run that
    stopped after publishing takes up its own work. None when nothing is at name. Other bytes
    are ARTIFACT_CHANGED. Nothing is replaced or removed outside the staging folder."""
    from rdsa.contracts.evidence import identify

    parts = Path(name).parts
    existing = workspace.output_root.joinpath(*parts) if parts else None
    if existing is None or not os.path.lexists(existing):
        return None
    if existing.is_symlink():
        raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "the output path is a link",
                             entity=name, next_action="Choose another output name.")
    work = Path(tempfile.mkdtemp(prefix="adopt-", dir=staging_root(workspace)))
    try:
        payload = work / PAYLOAD
        build(payload)
        entries = inventory(payload, workspace.limits)
        if payload.is_file():
            entries = (Entry(path=existing.name, size=entries[0].size,
                             sha256=entries[0].sha256),)
        want = inventory_digest(entries)
        try:
            found = identify(existing)
        except (OSError, ValueError):
            found = None
        if found is None or found.digest != want:
            raise WorkspaceError(
                "ARTIFACT_CHANGED", "something else is at this output path: its bytes are not "
                "what this request writes", entity=name, expected=want,
                observed=found.digest if found else None,
                next_action="Choose a new output name, or look at what is there; RDSA never "
                            "replaces it.")
        return Published(existing, name, tuple(entries), want)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def publish_directory(workspace: Workspace, name: str, build: Callable[[Path], None],
                      expected: Iterable[str] | None = None) -> Published:
    """build(folder) writes the artifact into folder, which does not exist yet."""
    return _publish(workspace, name, build, expected)


def publish_file(workspace: Workspace, name: str,
                 data: bytes | Callable[[Path], None]) -> Published:
    """A single file, such as a package ZIP."""
    def build(path: Path) -> None:
        if callable(data):
            data(path)
        else:
            with path.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
    return _publish(workspace, name, build, None)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def sweep_stale(workspace: Workspace, older_than_s: float = 3600.0) -> list[str]:
    """Remove staging folders whose process has gone. Returns the names removed."""
    root = workspace.output_root / STAGING
    if not root.is_dir() or root.is_symlink():
        return []
    removed = []
    for work in root.iterdir():
        if not work.name.startswith("job-") or work.is_symlink() or not work.is_dir():
            continue
        try:
            owner = json.loads((work / OWNER).read_text())
            pid, created = int(owner["pid"]), float(owner["created"])
        except (OSError, ValueError, KeyError, TypeError):
            pid, created = -1, work.stat().st_mtime
        if time.time() - created > older_than_s and (pid < 0 or not _alive(pid)):
            shutil.rmtree(work, ignore_errors=True)
            removed.append(work.name)
    return removed
