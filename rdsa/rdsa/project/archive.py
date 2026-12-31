"""A project as one portable ZIP, and back; and migration to the current version (#294).

The archive holds project.json, the revisions (the head only, or all that are kept), the blobs
of embedded assets they use and the evidence records. It never holds local/ or outputs/, and no
path of this computer: reference assets keep only their path relative to the input root, to be
relinked where they are opened. Members are stored uncompressed, sorted, with one fixed time, so
the same project gives the same bytes, and the browser reads them with frontend/src/zip.ts.

Importing unpacks with rdsa.workspace.archives (no links, no "..", no duplicate members, bounded
sizes), then checks every revision and blob by its hash before the project is published with one
rename under a name that must be free.
"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path
from typing import Any

from rdsa.contracts import definition as rd
from rdsa.workspace.archives import extract_zip
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.staging import Published, publish_file, rename_noreplace

from .store import (
    BLOBS,
    EVIDENCE,
    MANIFEST,
    REVISIONS,
    VERSION,
    Opened,
    ProjectError,
    ProjectStore,
    _json,
    _sha256_file,
)

FIXED_TIME = (1980, 1, 1, 0, 0, 0)
TOP = {MANIFEST, REVISIONS, "blobs", EVIDENCE}


def _members(store: ProjectStore, name: str, history: bool) -> list[tuple[str, Path]]:
    folder = store.folder(name)
    opened = store.open(name)
    numbers = opened.history if history else (opened.head.number,)
    members = [(MANIFEST, folder / MANIFEST)]
    used: set[str] = set()
    for number in numbers:
        where = folder / REVISIONS / f"r{number:06d}"
        for path in sorted(where.rglob("*")):
            if path.is_file():
                members.append((path.relative_to(folder).as_posix(), path))
        revision = store.revision(name, number)
        used |= {a.sha256 for a in revision.assets.values() if a.mode == "embedded"}
    for digest in sorted(used):
        members.append((f"{BLOBS}/{digest}", folder / BLOBS / digest))
    evidence = folder / EVIDENCE
    if evidence.is_dir():
        members += [(f"{EVIDENCE}/{p.name}", p) for p in sorted(evidence.iterdir())
                    if p.is_file() and not p.is_symlink()]
    return sorted(members)


def export_archive(store: ProjectStore, name: str, output: str,
                   history: bool = False) -> Published:
    """Write the project as a new ZIP at ``output`` in the output root."""
    members = _members(store, name, history)

    def build(path: Path) -> None:
        with zipfile.ZipFile(path, "x", zipfile.ZIP_STORED) as archive:
            for member, source in members:
                info = zipfile.ZipInfo(member, FIXED_TIME)
                info.external_attr = 0o100644 << 16
                with archive.open(info, "w") as out, source.open("rb") as stream:
                    shutil.copyfileobj(stream, out, 1 << 20)
    return publish_file(store.workspace, output, build)


def _check_tree(store: ProjectStore, folder: Path) -> None:
    extra = sorted(p.name for p in folder.iterdir() if p.name not in TOP)
    if extra:
        raise ProjectError("PROJECT_ARCHIVE_UNEXPECTED_MEMBER", "the archive holds more than a "
                           "project", "artifact", entity=extra[0],
                           next_action="Export the project again with RDSA.")
    store._manifest(folder)
    if not (folder / REVISIONS).is_dir():
        raise ProjectError("PROJECT_NO_VALID_REVISION", "the archive holds no revision",
                           "artifact")
    for number in store._numbers(folder):
        revision = store._read_revision(folder, number)  # raises if damaged
        for asset in revision.assets.values():
            if asset.mode != "embedded":
                continue
            blob = folder / BLOBS / asset.sha256
            if not blob.is_file() or _sha256_file(blob) != asset.sha256:
                raise ProjectError("PROJECT_ASSET_MISSING", "an embedded asset is missing or "
                                   "damaged in the archive", "artifact", entity=asset.path,
                                   expected=asset.sha256)
    blobs = folder / BLOBS
    if blobs.is_dir():
        for blob in blobs.iterdir():
            if _sha256_file(blob) != blob.name:
                raise ProjectError("PROJECT_ASSET_MISSING", "a blob does not match its name",
                                   "artifact", entity=f"{BLOBS}/{blob.name}")


def import_archive(store: ProjectStore, archive: str, name: str) -> Opened:
    """Unpack the ZIP ``archive`` (relative to the input root) as the new project ``name``."""
    store._name(name)
    source = store.workspace.input_path(archive)
    target = store.workspace.output_path(name)
    work = store._stage()
    try:
        folder = work / "project"
        try:
            extract_zip(source, folder, store.workspace.limits)
        except WorkspaceError as error:
            raise ProjectError(error.code, error.diagnostics[0].message, "artifact",
                               entity=error.diagnostics[0].entity,
                               next_action=error.diagnostics[0].next_action) from None
        _check_tree(store, folder)
        try:
            rename_noreplace(folder, target)
        except FileExistsError:
            raise ProjectError("OUTPUT_EXISTS", "another project took this name first",
                               "policy", entity=name) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return store.open(name)


def migrate(store: ProjectStore, name: str, new_name: str) -> Opened:
    """Write ``name`` in the current 1.x version as the new project ``new_name``.

    The source stays as it was. Keys of project.json and revision.json that this version does
    not know are kept, and each definition goes through rdsa.contracts.definition.upgrade,
    which only adds keys, so units as given, sources and provenance survive.
    """
    store._name(new_name)
    folder = store.folder(name)
    manifest = store._manifest(folder)
    target = store.workspace.output_path(new_name)
    work = store._stage()
    try:
        copy = work / "project"
        copy.mkdir()
        (copy / MANIFEST).write_bytes(_json({**manifest, "version": VERSION,
                                              "migrated_from": manifest.get("version")}))
        (copy / REVISIONS).mkdir()
        for number in store._numbers(folder):
            try:
                revision = store._read_revision(folder, number)
            except ProjectError:
                continue  # damaged: not carried over; the source keeps it
            components = {}
            for key, component in revision.components.items():
                data = rd.upgrade(component.dump())
                upgraded, found = rd.validate({**data, "version": rd.VERSION})
                if upgraded is None:
                    raise ProjectError("PROJECT_MIGRATION_FAILED", "a definition does not "
                                       "validate after migration", entity=key,
                                       observed=[d.code for d in found])
                components[key] = upgraded
            extra: dict[str, Any] = {k: v for k, v in revision.record.items()
                                     if k not in {"schema", "version", "number", "parent", "op",
                                                  "created", "message", "content", "digest",
                                                  "locations", "files"}}
            store._build_revision(copy, copy / REVISIONS / f"r{number:06d}", number,
                                  revision.parent, revision.op, revision.message, components,
                                  revision.assembly, revision.assets, extra)
        for part in ("blobs", EVIDENCE):
            if (folder / part).is_dir():
                shutil.copytree(folder / part, copy / part, symlinks=True)
        _check_tree(store, copy)
        try:
            rename_noreplace(copy, target)
        except FileExistsError:
            raise ProjectError("OUTPUT_EXISTS", "another project took this name first",
                               "policy", entity=new_name) from None
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return store.open(new_name)


def describe(opened: Opened) -> dict[str, Any]:
    """The project as JSON for an agent or a page: no absolute path, no handle."""
    head = opened.head
    return {"project": opened.id, "name": opened.name, "version": opened.manifest["version"],
            "revision": head.number, "digest": head.digest, "op": head.op,
            "history": list(opened.history), "can_undo": opened.can_undo,
            "can_redo": opened.can_redo, "content": head.content(),
            "assets": [{"path": a.path, "mode": a.mode, "state": a.state, "sha256": a.sha256,
                        **({"ref": a.ref} if a.ref else {})} for a in opened.assets],
            "diagnostics": [d.model_dump(mode="json", exclude_none=True)
                            for d in opened.diagnostics]}
