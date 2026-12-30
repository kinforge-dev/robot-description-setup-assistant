"""An input root to read and a separate output root to write, and nothing outside of them.

Paths from a caller are relative. They are checked twice: as written, so that ".." cannot climb
out, and after the file system has resolved every symlink, so that a link cannot lead out
either. Paths in messages stay relative, so that a report shows no folder of this computer.
"""
from __future__ import annotations

import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath

from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.limits import Limits

STAGING = ".rdsa-staging"  # under the output root, private to RDSA


def _real_folder(path: str | os.PathLike[str], what: str) -> Path:
    try:
        real = Path(path).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise WorkspaceError("WORKSPACE_ROOT_MISSING", f"the {what} root does not exist",
                             observed=type(error).__name__,
                             next_action=f"Create the {what} folder or configure another "
                                         "one.") from None
    if not real.is_dir():
        raise WorkspaceError("WORKSPACE_ROOT_MISSING", f"the {what} root is not a folder",
                             next_action=f"Configure a folder as the {what} root.")
    return real


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def relative_parts(relative: str, what: str = "path") -> tuple[str, ...]:
    """The parts of a relative path, or a refusal if it is absolute, empty or climbs out."""
    if not isinstance(relative, str) or not relative or "\0" in relative:
        raise WorkspaceError("WORKSPACE_PATH_INVALID", f"the {what} is empty or not text",
                             next_action="Give a path relative to the workspace root.")
    windows = PureWindowsPath(relative)
    if PurePosixPath(relative).is_absolute() or windows.drive or windows.root:
        raise WorkspaceError("WORKSPACE_PATH_ABSOLUTE", f"the {what} is absolute", entity=relative,
                             next_action="Give a path relative to the workspace root.")
    if "\\" in relative:
        raise WorkspaceError("WORKSPACE_PATH_INVALID", f"the {what} contains a backslash",
                             entity=relative, next_action="Separate folders with /.")
    parts: list[str] = []
    for part in relative.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise WorkspaceError("WORKSPACE_OUTSIDE_ROOT", f"the {what} leaves the workspace",
                                     entity=relative,
                                     next_action="Give a path inside the workspace root.")
            parts.pop()
        else:
            parts.append(part)
    return tuple(parts)


@dataclass(frozen=True)
class Workspace:
    """Read from input_root, write only to new entries in output_root."""

    input_root: Path
    output_root: Path
    limits: Limits = field(default_factory=Limits)

    def __init__(self, input_root: str | os.PathLike[str], output_root: str | os.PathLike[str],
                 limits: Limits | None = None) -> None:
        source = _real_folder(input_root, "input")
        target = _real_folder(output_root, "output")
        if _within(source, target) or _within(target, source):
            raise WorkspaceError(
                "WORKSPACE_ROOTS_OVERLAP", "the input and output roots overlap",
                next_action="Configure an output folder that is neither the input folder, "
                            "inside it nor around it.")
        object.__setattr__(self, "input_root", source)
        object.__setattr__(self, "output_root", target)
        object.__setattr__(self, "limits", limits or Limits())

    @property
    def id(self) -> str:
        """Names this pair of roots, so that a handle of another workspace is refused."""
        both = f"{self.input_root}\0{self.output_root}".encode()
        return "ws_" + hashlib.sha256(both).hexdigest()[:16]

    def input_path(self, relative: str) -> Path:
        """The real path of an existing file or folder under the input root."""
        parts = relative_parts(relative)
        path = self.input_root.joinpath(*parts)
        try:
            real = path.resolve(strict=True)
        except FileNotFoundError:
            raise WorkspaceError("WORKSPACE_PATH_MISSING", "nothing is at this path",
                                 entity=relative, next_action="Check the path.") from None
        except (OSError, RuntimeError):
            raise WorkspaceError("WORKSPACE_PATH_INVALID", "this path cannot be resolved",
                                 entity=relative, next_action="Check for a symlink loop.") from None
        if not _within(real, self.input_root):
            raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "a symlink leads out of the input root",
                                 entity=relative,
                                 next_action="Copy the files into the workspace instead of "
                                             "linking to them.")
        return real

    def relative(self, path: Path) -> str:
        """A path under the input root as the caller would write it."""
        return path.relative_to(self.input_root).as_posix() or "."

    def output_path(self, name: str) -> Path:
        """Where a new artifact called name would go. Nothing may be there yet."""
        parts = relative_parts(name, "output name")
        if not parts or parts[0] == STAGING:
            raise WorkspaceError("OUTPUT_NAME_INVALID", "this output name is reserved or empty",
                                 entity=name, next_action="Choose another output name.")
        parent = self.output_root
        for part in parts[:-1]:
            parent = parent / part
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise WorkspaceError("WORKSPACE_LINK_ESCAPES" if parent.is_symlink()
                                     else "OUTPUT_EXISTS",
                                     "a part of the output path is a link or a file",
                                     entity=name, next_action="Choose another output name.")
        path = parent / parts[-1]
        if os.path.lexists(path):
            raise WorkspaceError("OUTPUT_EXISTS", "something is already at this output path",
                                 entity=name,
                                 next_action="Choose a new output name. RDSA never replaces "
                                             "an existing file or folder.")
        return path

    def files(self, relative: str = ".") -> tuple[list[Path], list[str]]:
        """The regular files under a folder of the input root, and the links that leave it.

        Links inside the root are followed once; those that leave it are listed, not read.
        Raises if the folder has more files than the limits allow.
        """
        top = self.input_path(relative)
        if top.is_file():
            return [top], []
        found: list[Path] = []
        escaping: list[str] = []
        seen: set[Path] = set()
        for folder, folders, names in os.walk(top, followlinks=True):
            real = Path(folder).resolve()
            if real in seen or not _within(real, self.input_root):
                folders[:] = []
                continue
            seen.add(real)
            for name in sorted(folders):
                child = Path(folder, name)
                if child.is_symlink() and not _within(child.resolve(), self.input_root):
                    escaping.append(self._shown(child))
                    folders.remove(name)
            folders.sort()
            for name in sorted(names):
                file = Path(folder, name)
                target = file.resolve()
                if not _within(target, self.input_root):
                    escaping.append(self._shown(file))
                    continue
                try:
                    mode = target.stat().st_mode
                except OSError:
                    continue  # a dangling link: the caller sees it as a missing file
                if stat.S_ISREG(mode):
                    found.append(file)
                if len(found) > self.limits.max_files:
                    raise WorkspaceError("INPUT_TOO_LARGE", "the folder has too many files",
                                         entity=relative, expected=self.limits.max_files,
                                         next_action="Inspect a smaller folder, such as one "
                                                     "package.")
        return found, escaping

    def _shown(self, path: Path) -> str:
        """The path as written under the input root, without resolving its last link."""
        return Path(os.path.normpath(path)).relative_to(self.input_root).as_posix()
