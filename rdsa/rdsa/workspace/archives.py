"""Unpack a ZIP from an unknown source into a staging folder, refusing anything ambiguous.

Every member is checked before one byte is written: no absolute paths, no "..", no links, no
two members that would land on one file (also by case, for macOS and Windows), not too many
members. Sizes are counted while writing, since the sizes in the archive can lie.
"""
from __future__ import annotations

import shutil
import stat
import zipfile
from pathlib import Path

from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.limits import Limits
from rdsa.workspace.roots import relative_parts


def _refuse(code: str, message: str, member: str | None, **fields: object) -> WorkspaceError:
    return WorkspaceError(code, message, entity=member,
                          next_action="Unpack the archive with a tool you trust, check it and "
                                      "inspect the folder instead.", **fields)


Plan = list[tuple[zipfile.ZipInfo, tuple[str, ...]]]


def _plan(archive: zipfile.ZipFile, limits: Limits) -> Plan:
    members = archive.infolist()
    if len(members) > limits.max_files:
        raise _refuse("ARCHIVE_TOO_MANY_MEMBERS", "the archive has too many members", None,
                      expected=limits.max_files, observed=len(members))
    plan: Plan = []
    files: dict[str, str] = {}
    folders: set[str] = set()
    for info in members:
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise _refuse("ARCHIVE_LINK", "the archive contains a symbolic link", info.filename)
        if stat.S_IFMT(mode) and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
            raise _refuse("ARCHIVE_UNSAFE_MEMBER", "the archive contains a special file",
                          info.filename)
        try:
            parts = relative_parts(info.filename, "archive member")
        except WorkspaceError:
            raise _refuse("ARCHIVE_UNSAFE_MEMBER", "a member path is absolute or leaves the folder",
                          info.filename) from None
        if not parts:
            continue
        key = "/".join(parts).casefold()
        if info.is_dir():
            folders.add(key)
            continue
        if key in files:
            raise _refuse("ARCHIVE_DUPLICATE_MEMBER", "two members write the same file",
                          info.filename, observed=files[key])
        files[key] = info.filename
        for depth in range(1, len(parts)):
            folders.add("/".join(parts[:depth]).casefold())
        plan.append((info, parts))
    clash = sorted(set(files) & folders)
    if clash:
        raise _refuse("ARCHIVE_DUPLICATE_MEMBER", "a member is both a file and a folder", clash[0])
    return plan


def extract_zip(source: Path, destination: Path, limits: Limits | None = None) -> list[str]:
    """Unpack into destination, which must be new and empty. Returns the member paths.

    On any refusal destination is removed again, so nothing half unpacked stays behind.
    """
    limits = limits or Limits()
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, OSError) as error:
        raise _refuse("ARCHIVE_INVALID", f"not a ZIP archive: {error}", source.name) from None
    with archive:
        plan = _plan(archive, limits)
        destination.mkdir()
        total = 0
        try:
            for info, parts in plan:
                target = destination.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                size = 0
                with archive.open(info) as stream, target.open("xb") as out:
                    while block := stream.read(1 << 16):
                        size += len(block)
                        total += len(block)
                        if size > limits.max_file_bytes or total > limits.max_total_bytes:
                            raise _refuse("ARCHIVE_TOO_LARGE", "the archive expands to more "
                                          "bytes than allowed", info.filename, unit="byte",
                                          expected=min(limits.max_file_bytes,
                                                       limits.max_total_bytes))
                        out.write(block)
        except zipfile.BadZipFile as error:
            shutil.rmtree(destination, ignore_errors=True)
            raise _refuse("ARCHIVE_INVALID", f"a member is damaged: {error}", None) from None
        except BaseException:
            shutil.rmtree(destination, ignore_errors=True)
            raise
    return ["/".join(parts) for _, parts in plan]
