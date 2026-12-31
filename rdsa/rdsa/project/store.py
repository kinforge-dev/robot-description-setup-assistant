"""Engineering projects on disk: append-only revisions, checked on every read (#294).

A project is a folder in the output root of a Workspace::

    <name>/
      project.json             schema rdsa.project 1.x; keys RDSA does not know are kept
      revisions/r000001/       one folder per revision, never changed once published
        revision.json          number, parent, op, content (identities), digest, file hashes
        components/<id>.json   a RobotDefinition (to_json)
        assembly.json          an AssemblySpec, if one is chosen
      blobs/sha256/<hex>       bytes of embedded assets, by content, written once
      evidence/00000001.json   records of checks and their results, append-only (#314)
      local/                   bindings of this computer; never archived
      outputs/                 generated files; never archived

A revision is built in the private staging folder and moved to revisions/rN+1 with one rename
that fails if the name is taken. So a save that fails leaves revision N as it was, and of two
saves on the same base exactly one is accepted; the other gets PROJECT_REVISION_CONFLICT with the
components changed on both sides. Undo and redo are revisions too: history only grows, until
retention removes the oldest.

Reading never trusts the folder: each revision's files are compared with the hashes in its
revision.json, and a damaged revision is reported and skipped, so the newest valid one opens.
Paths in a project are relative. A reference asset names a file relative to the input root and
is checked by its SHA-256 when the project opens; nothing stores a path of this computer.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

from rdsa.contracts import definition as rd
from rdsa.contracts import spec as assembly_spec
from rdsa.contracts.diagnostics import Category, Diagnostic, DiagnosticError, errors
from rdsa.contracts.evidence import digest_of
from rdsa.workspace.roots import STAGING, Workspace, relative_parts
from rdsa.workspace.staging import OWNER, rename_noreplace, staging_root

SCHEMA = "rdsa.project"
REVISION_SCHEMA = "rdsa.project-revision"
VERSION = "1.0"
MAJOR = 1
MANIFEST = "project.json"
RECORD = "revision.json"
REVISIONS = "revisions"
BLOBS = "blobs/sha256"
LOCAL = "local"
OUTPUTS = "outputs"
EVIDENCE = "evidence"
EVIDENCE_FILE = re.compile(r"^(\d{8,})\.json$")
ASSEMBLY = "assembly.json"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
REVISION_DIR = re.compile(r"^r(\d{6,})$")
DEFAULT_RETENTION = 200

T = TypeVar("T")
Op = Literal["create", "edit", "undo", "redo", "relink", "refresh", "migrate", "import"]
Mode = Literal["embedded", "reference"]
AssetState = Literal["embedded", "bound", "missing", "changed"]


def problem(code: str, message: str, category: Category = "input", **fields: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, category=category, **fields)


class ProjectError(DiagnosticError):
    """A refused project operation. It wrote nothing outside its staging folder."""

    def __init__(self, code: str, message: str, category: Category = "input",
                 **fields: Any) -> None:
        super().__init__([problem(code, message, category, **fields)])

    @property
    def code(self) -> str:
        return self.diagnostics[0].code

    def again(self) -> ProjectError:
        """A new error with the same diagnostics, without this one's traceback."""
        fresh = ProjectError.__new__(ProjectError)
        DiagnosticError.__init__(fresh, self.diagnostics)
        return fresh


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _json(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _write_new(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _relative(path: str, what: str) -> str:
    """A relative path in / form, or a refusal."""
    try:
        parts = relative_parts(path, what)
    except DiagnosticError as error:
        raise ProjectError("PROJECT_PATH_INVALID", f"the {what} must be relative and stay "
                           "inside its folder", entity=str(path)[:200],
                           observed=error.diagnostics[0].code,
                           next_action="Give a relative path with / and no ..") from None
    if not parts:
        raise ProjectError("PROJECT_PATH_INVALID", f"the {what} is empty", entity=path)
    return "/".join(parts)


# What a revision holds --------------------------------------------------------------------


@dataclass(frozen=True)
class Asset:
    """A file that components use, by its logical path, such as meshes/link1.stl."""

    path: str
    sha256: str
    size: int
    mode: Mode
    ref: str | None = None  # reference: relative to the input root. Not part of the identity.

    def content(self) -> dict[str, Any]:
        return {"sha256": self.sha256, "size": self.size, "mode": self.mode}


@dataclass(frozen=True)
class Revision:
    number: int
    parent: int | None
    op: Op
    created: str
    message: str
    components: Mapping[str, rd.RobotDefinition]
    assembly: assembly_spec.AssemblySpec | None
    assets: Mapping[str, Asset]
    digest: str  # of content(): what a report or a comparison binds to
    record: Mapping[str, Any] = field(repr=False)  # revision.json as read, unknown keys included

    def content(self) -> dict[str, Any]:
        return _content(self.components, self.assembly, self.assets)

    @property
    def id(self) -> str:
        return f"r{self.number:06d}"


def _content(components: Mapping[str, rd.RobotDefinition],
             assembly: assembly_spec.AssemblySpec | None,
             assets: Mapping[str, Asset]) -> dict[str, Any]:
    return {"components": {key: rd.identity(value) for key, value in sorted(components.items())},
            "assembly": digest_of(assembly.dump()) if assembly is not None else None,
            "assets": {key: value.content() for key, value in sorted(assets.items())}}


@dataclass(frozen=True)
class Kept:
    """A revision that verified, by what history, undo and retention need of its record."""

    number: int
    op: str
    embedded: frozenset[str]  # SHA-256 of the blobs it uses


_SHARED: dict[frozenset[str], frozenset[str]] = {}


def _kept(revision: Revision) -> Kept:
    used = frozenset(a.sha256 for a in revision.assets.values() if a.mode == "embedded")
    if len(_SHARED) > 4096:
        _SHARED.clear()
    return Kept(revision.number, revision.op, _SHARED.setdefault(used, used))


@dataclass(frozen=True)
class AssetStatus:
    path: str
    mode: Mode
    state: AssetState
    sha256: str
    ref: str | None = None
    observed_sha256: str | None = None


@dataclass(frozen=True)
class Opened:
    """A project as read now: its newest valid revision and what this computer has of it."""

    name: str
    id: str
    manifest: Mapping[str, Any]
    head: Revision
    history: tuple[int, ...]  # valid revision numbers, oldest first
    can_undo: bool
    can_redo: bool
    assets: tuple[AssetStatus, ...]
    diagnostics: tuple[Diagnostic, ...]

    @property
    def revision(self) -> int:
        return self.head.number


@dataclass(frozen=True)
class Saved:
    revision: Revision
    invalidated: tuple[str, ...] = ()  # components whose identity changed with this revision
    diagnostics: tuple[Diagnostic, ...] = ()


_KEEP: Any = object()


# The store ----------------------------------------------------------------------------------


class ProjectStore:
    """Projects in the output root of a workspace; asset files come from its input root."""

    def __init__(self, workspace: Workspace, retention: int = DEFAULT_RETENTION,
                 clock: Any = None) -> None:
        if retention < 2:
            raise ValueError("retention keeps at least two revisions")
        self.workspace = workspace
        self.retention = retention
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # Paths

    def _name(self, name: str) -> str:
        if not isinstance(name, str) or not NAME.fullmatch(name) or name == STAGING \
                or len(name) > 120:
            raise ProjectError("PROJECT_NAME_INVALID", "a project name is one folder name of "
                               "letters, digits, '.', '_' and '-'", entity=str(name)[:120],
                               next_action="Choose a name such as my_arm.")
        return name

    def folder(self, name: str) -> Path:
        path = self.workspace.output_root / self._name(name)
        if path.is_symlink() or not (path / MANIFEST).is_file():
            raise ProjectError("PROJECT_NOT_FOUND", "there is no project with this name",
                               entity=name, next_action="List the projects or create one.")
        return path

    def names(self) -> list[str]:
        root = self.workspace.output_root
        return sorted(p.name for p in root.iterdir() if not p.is_symlink() and p.is_dir()
                      and p.name != STAGING and (p / MANIFEST).is_file())

    def _stage(self) -> Path:
        work = Path(tempfile.mkdtemp(prefix="job-", dir=staging_root(self.workspace)))
        (work / OWNER).write_text(json.dumps({"pid": os.getpid(), "created": time.time()}))
        return work

    # Creating

    def create(self, name: str, project_id: str, title: str = "", *,
               components: Iterable[rd.RobotDefinition] = (),
               assembly: assembly_spec.AssemblySpec | None = None,
               extra: Mapping[str, Any] | None = None, message: str = "") -> Opened:
        """A new project with its first revision. Fails with OUTPUT_EXISTS if the name is taken."""
        self._name(name)
        if not re.fullmatch(assembly_spec.ID_PATTERN, project_id):
            raise ProjectError("PROJECT_ID_INVALID", "a project id is lower case, digits and _",
                               entity=project_id)
        target = self.workspace.output_path(name)
        manifest = {**dict(extra or {}), "schema": SCHEMA, "version": VERSION, "id": project_id,
                    "name": title}
        found = {c.id: c for c in components}
        work = self._stage()
        try:
            folder = work / "project"
            _write_new(folder / MANIFEST, _json(manifest))
            (folder / REVISIONS).mkdir()
            self._build_revision(folder, folder / REVISIONS / "r000001", 1, None, "create",
                                 message, found, assembly, {})
            try:
                rename_noreplace(folder, target)
            except FileExistsError:
                raise ProjectError("OUTPUT_EXISTS", "another project took this name first",
                                   "policy", entity=name,
                                   next_action="Choose another project name.") from None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return self.open(name)

    # Reading

    def _manifest(self, folder: Path) -> dict[str, Any]:
        try:
            data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ProjectError("PROJECT_MANIFEST_INVALID", f"{MANIFEST} cannot be read: {error}",
                               "artifact", entity=MANIFEST) from None
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ProjectError("PROJECT_MANIFEST_INVALID", f"{MANIFEST} is not an RDSA project",
                               "artifact", entity=MANIFEST, expected=SCHEMA)
        version = str(data.get("version", ""))
        if version.split(".")[0] != str(MAJOR):
            raise ProjectError("PROJECT_UNSUPPORTED_VERSION", f"this RDSA reads project "
                               f"version {MAJOR}.x", entity=MANIFEST, expected=f"{MAJOR}.x",
                               observed=version, next_action="Open it with an RDSA that reads "
                               "this version. Nothing was changed.")
        return data

    def _numbers(self, folder: Path) -> list[int]:
        found = []
        with os.scandir(folder / REVISIONS) as entries:
            for entry in entries:
                match = REVISION_DIR.fullmatch(entry.name)
                if match and entry.is_dir(follow_symlinks=False):
                    found.append(int(match.group(1)))
        return sorted(found)

    def _read_revision(self, folder: Path, number: int) -> Revision:
        """The revision, checked against its own hashes. ProjectError if it is damaged."""
        key, signature = _key(folder, number)
        if signature is None:
            return self._verify_revision(folder, number)
        recent = _RECENT.get(key, signature)
        if isinstance(recent, Revision):
            return recent
        known = _VERIFIED.get(key, signature)
        if isinstance(known, ProjectError):
            raise known.again()
        return self._remember(folder, number, key, signature)

    def _kept(self, folder: Path, number: int) -> Kept:
        """A revision that is verified: in full the first time, then again only once a file of
        it changes (#403). ProjectError if it is damaged."""
        key, signature = _key(folder, number)
        if signature is None:
            return _kept(self._verify_revision(folder, number))
        known = _VERIFIED.get(key, signature)
        if isinstance(known, ProjectError):
            raise known.again()
        if known is not None:
            return known
        return _kept(self._remember(folder, number, key, signature))

    def _remember(self, folder: Path, number: int, key: tuple[str, int],
                  signature: Signature) -> Revision:
        try:
            revision = self._verify_revision(folder, number)
        except ProjectError as error:
            _VERIFIED.put(key, signature, error)
            raise
        _VERIFIED.put(key, signature, _kept(revision))
        _RECENT.put(key, signature, revision)
        return revision

    def _verify_revision(self, folder: Path, number: int) -> Revision:
        """Read every file of the revision and check it against its record."""
        where = folder / REVISIONS / f"r{number:06d}"
        shown = f"{REVISIONS}/r{number:06d}"

        def damaged(why: str) -> ProjectError:
            return ProjectError("PROJECT_REVISION_DAMAGED", f"revision {number} is damaged: "
                                f"{why}", "artifact", entity=shown,
                                next_action="The newest undamaged revision is used. Keep the "
                                            "folder for inspection; RDSA does not delete it.")
        try:
            record = json.loads((where / RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise damaged(f"{RECORD} cannot be read") from None
        if not isinstance(record, dict) or record.get("schema") != REVISION_SCHEMA \
                or record.get("number") != number or not isinstance(record.get("files"), dict):
            raise damaged(f"{RECORD} is not the record of this revision")
        files: dict[str, str] = record["files"]
        present = {p.relative_to(where).as_posix() for p in where.rglob("*")
                   if p.is_file() or p.is_symlink()} - {RECORD}
        if present != set(files):
            raise damaged("its files differ from its record")
        for relative, digest in files.items():
            path = where / relative
            if path.is_symlink() or _sha256_file(path) != digest:
                raise damaged(f"{relative} changed after it was saved")
        components: dict[str, rd.RobotDefinition] = {}
        for relative in sorted(files):
            if relative.startswith("components/"):
                definition, found = rd.load_file(where / relative)
                if definition is None:
                    raise damaged(f"{relative} is no valid definition "
                                  f"({found[0].code if found else 'unknown'})")
                components[definition.id] = definition
        assembly = None
        if ASSEMBLY in files:
            spec, found = assembly_spec.validate(json.loads((where / ASSEMBLY).read_text()))
            if spec is None:
                raise damaged(f"{ASSEMBLY} is no valid assembly")
            assembly = spec
        assets: dict[str, Asset] = {}
        refs = record.get("locations") or {}
        for path, item in (record.get("content", {}).get("assets") or {}).items():
            assets[path] = Asset(path, item["sha256"], int(item["size"]), item["mode"],
                                 refs.get(path))
        revision = Revision(number, record.get("parent"), record.get("op", "edit"),
                            record.get("created", ""), record.get("message", ""), components,
                            assembly, assets, record.get("digest", ""), record)
        if digest_of(revision.content()) != revision.digest:
            raise damaged("its content does not match its digest")
        return revision

    def _valid(self, folder: Path) -> tuple[list[Kept], list[Diagnostic]]:
        """Every undamaged revision, oldest first, by its verified record."""
        kept, found = [], []
        for number in self._numbers(folder):
            try:
                kept.append(self._kept(folder, number))
            except ProjectError as error:
                found += [d.model_copy(update={"severity": "warning"})
                          for d in error.diagnostics]
        return kept, found

    @staticmethod
    def _stacks(revisions: list[Kept]) -> tuple[list[int], list[int]]:
        """Replay the ops: the undo stack (current last) and the redo stack (next last)."""
        done: list[int] = []  # revisions whose content was current, oldest first
        undone: list[int] = []
        for revision in revisions:
            if not done:
                done = [revision.number]  # the oldest kept: what came before is pruned
            elif revision.op == "undo" and len(done) > 1:
                undone.append(done.pop())
            elif revision.op == "redo" and undone:
                done.append(undone.pop())
            else:
                done.append(revision.number)
                undone.clear()
        return done, undone

    def _asset_status(self, asset: Asset) -> AssetStatus:
        if asset.mode == "embedded":
            return AssetStatus(asset.path, asset.mode, "embedded", asset.sha256)
        try:
            source = self.workspace.input_path(asset.ref or "")
        except DiagnosticError:
            return AssetStatus(asset.path, asset.mode, "missing", asset.sha256, asset.ref)
        if not source.is_file():
            return AssetStatus(asset.path, asset.mode, "missing", asset.sha256, asset.ref)
        observed = _sha256_file(source)
        return AssetStatus(asset.path, asset.mode, "bound" if observed == asset.sha256
                           else "changed", asset.sha256, asset.ref, observed)

    def open(self, name: str) -> Opened:
        """Read the newest valid revision and check its assets. Never writes."""
        folder = self.folder(name)
        manifest = self._manifest(folder)
        revisions, found = self._valid(folder)
        if not revisions:
            raise ProjectError("PROJECT_NO_VALID_REVISION", "no revision of this project is "
                               "readable", "artifact", entity=name,
                               next_action="Restore the project folder from a backup or an "
                                           "archive.")
        head = self._read_revision(folder, revisions[-1].number)
        if found and head.number != self._numbers(folder)[-1]:
            found.append(problem("PROJECT_RECOVERED", f"opened revision {head.number}, the "
                                 "newest undamaged one", "artifact", severity="warning",
                                 entity=head.id, observed=head.number))
        statuses = tuple(self._asset_status(a) for _, a in sorted(head.assets.items()))
        for status in statuses:
            if status.state == "missing":
                found.append(problem("PROJECT_ASSET_MISSING", "a linked file is not where the "
                                     "project expects it", "artifact", severity="warning",
                                     entity=status.path, observed=status.ref,
                                     next_action="Relink it to the file at its new place."))
            elif status.state == "changed":
                found.append(problem("PROJECT_ASSET_CHANGED", "a linked file has other bytes "
                                     "than the project recorded", "artifact",
                                     severity="warning", entity=status.path,
                                     expected=status.sha256, observed=status.observed_sha256,
                                     next_action="Refresh the asset to accept the new bytes; "
                                                 "results that used it become stale."))
        done, undone = self._stacks(revisions)
        return Opened(name, manifest["id"], manifest, head,
                      tuple(r.number for r in revisions), len(done) > 1, bool(undone),
                      statuses, tuple(found))

    def revision(self, name: str, number: int) -> Revision:
        return self._read_revision(self.folder(name), number)

    def validate(self, name: str) -> list[Diagnostic]:
        """Everything open() finds, plus the warnings of each component as a draft."""
        opened = self.open(name)
        found = list(opened.diagnostics)
        for component in opened.head.components.values():
            _, more = rd.validate(component.dump())
            found += more
        return found

    # Writing a revision

    def _build_revision(self, project: Path, where: Path, number: int, parent: int | None,
                        op: Op, message: str, components: Mapping[str, rd.RobotDefinition],
                        assembly: assembly_spec.AssemblySpec | None,
                        assets: Mapping[str, Asset], extra: Mapping[str, Any] | None = None
                        ) -> dict[str, Any]:
        where.mkdir()
        files: dict[str, str] = {}
        for key, component in sorted(components.items()):
            data = rd.to_json(component).encode()
            _write_new(where / "components" / f"{key}.json", data)
            files[f"components/{key}.json"] = _sha256(data)
        if assembly is not None:
            data = _json(assembly.dump())
            _write_new(where / ASSEMBLY, data)
            files[ASSEMBLY] = _sha256(data)
        content = _content(components, assembly, assets)
        record = {**dict(extra or {}), "schema": REVISION_SCHEMA, "version": VERSION,
                  "number": number, "parent": parent, "op": op,
                  "created": self.clock().isoformat(timespec="seconds"), "message": message,
                  "content": content, "digest": digest_of(content),
                  "locations": {k: a.ref for k, a in sorted(assets.items()) if a.ref},
                  "files": files}
        _write_new(where / RECORD, _json(record))
        return record

    def _check_components(self, components: Mapping[str, rd.RobotDefinition],
                          assets: Mapping[str, Asset]) -> list[Diagnostic]:
        found = []
        for key, component in components.items():
            if key != component.id:
                found.append(problem("PROJECT_COMPONENT_ID", "a component is stored under its "
                                     "own id", entity=key, expected=component.id))
            for link in component.links:
                for geometry in link.geometry:
                    mesh = geometry.mesh
                    if mesh is None or mesh.path is None:
                        continue
                    where = f"components.{key}.links.{link.id}.geometry.{geometry.id}.mesh"
                    asset = assets.get(mesh.path)
                    if asset is None:
                        found.append(problem(
                            "PROJECT_ASSET_UNKNOWN", "a mesh names a file the project does not "
                            "hold yet", severity="warning", path=where, entity=mesh.path,
                            next_action="Add the file as an asset of the project."))
                    elif mesh.sha256 is not None and mesh.sha256 != asset.sha256:
                        found.append(problem(
                            "PROJECT_ASSET_DIGEST_MISMATCH", "a mesh records other bytes than "
                            "the project's asset", path=where, entity=mesh.path,
                            expected=asset.sha256, observed=mesh.sha256,
                            next_action="Refresh the asset or correct mesh.sha256."))
        return found

    def _commit(self, name: str, base: int, op: Op, message: str,
                components: Mapping[str, rd.RobotDefinition],
                assembly: assembly_spec.AssemblySpec | None, assets: Mapping[str, Asset],
                touched: Iterable[str], blobs: Mapping[str, Path] | None = None,
                extra: Mapping[str, Any] | None = None) -> Saved:
        folder = self.folder(name)
        revisions, _ = self._valid(folder)
        head = self._read_revision(folder, revisions[-1].number) if revisions else None
        self._expect(folder, head, base, touched)
        found = self._check_components(components, assets)
        if errors(found):
            raise DiagnosticError(found)
        number = max(self._numbers(folder)) + 1
        work = self._stage()
        try:
            for digest, source in (blobs or {}).items():
                self._store_blob(folder, work, digest, source)
            staged = work / "revision"
            self._build_revision(folder, staged, number, head.number if head else None, op,
                                 message, components, assembly, assets, extra)
            try:
                rename_noreplace(staged, folder / REVISIONS / f"r{number:06d}")
            except FileExistsError:
                now = self._valid(folder)[0]
                self._expect(folder, self._read_revision(folder, now[-1].number) if now
                             else None, base, touched)
                raise  # not reached: another save took the number, so the base is old
        finally:
            shutil.rmtree(work, ignore_errors=True)
        saved = self._read_revision(folder, number)
        self._prune(folder)
        invalidated = tuple(sorted(
            key for key in set(saved.components) | set(head.components if head else {})
            if head is None or key not in head.components or key not in saved.components
            or rd.identity(head.components[key]) != rd.identity(saved.components[key])))
        return Saved(saved, invalidated, tuple(found))

    def _expect(self, folder: Path, head: Revision | None, base: int,
                touched: Iterable[str]) -> None:
        if head is not None and head.number == base:
            return
        try:
            old = self._read_revision(folder, base)
        except ProjectError:
            old = None
        changed: list[str] = []
        if old is not None and head is not None:
            changed = sorted(k for k in set(old.components) | set(head.components)
                             if (old.components.get(k) and rd.identity(old.components[k]))
                             != (head.components.get(k) and rd.identity(head.components[k])))
            if (old.assembly and old.assembly.dump()) != (head.assembly and head.assembly.dump()):
                changed.append(ASSEMBLY)
            changed += sorted(k for k in set(old.assets) | set(head.assets)
                              if old.assets.get(k) != head.assets.get(k))
        mine = sorted(set(touched))
        raise ProjectError(
            "PROJECT_REVISION_CONFLICT", "the project changed since the revision this edit "
            "started from", entity=folder.name, expected=base,
            observed={"head": head.number if head else None, "changed_since_base": changed,
                      "overlap": sorted(set(changed) & set(mine))},
            next_action="Open the newest revision, apply the edit to it and save with that "
                        "revision as the base. Nothing was written.")

    def _store_blob(self, folder: Path, work: Path, digest: str, source: Path) -> None:
        target = folder / BLOBS / digest
        if target.is_file() and _sha256_file(target) == digest:
            return
        copy = work / f"blob-{digest}"
        shutil.copyfile(source, copy)
        if _sha256_file(copy) != digest:
            raise ProjectError("PROJECT_ASSET_CHANGED", "the file changed while it was read",
                               "artifact", entity=source.name,
                               next_action="Add it again once it is no longer being written.")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            rename_noreplace(copy, target)
        except FileExistsError:
            pass  # the same bytes, by their name; a damaged one is caught on read

    def _prune(self, folder: Path) -> None:
        """Keep the newest ``retention`` revisions and the blobs they use."""
        numbers = self._numbers(folder)
        if len(numbers) <= self.retention:
            return
        work = self._stage()
        try:
            for number in numbers[:-self.retention]:
                try:
                    rename_noreplace(folder / REVISIONS / f"r{number:06d}", work / f"r{number}")
                except OSError:
                    continue  # another process pruned it first
            used = {digest for kept in self._valid(folder)[0] for digest in kept.embedded}
            blobs = folder / BLOBS
            if blobs.is_dir():
                for blob in blobs.iterdir():
                    # a blob of a save still in progress is new: leave it for the next prune
                    if blob.name not in used and time.time() - blob.stat().st_mtime > 3600:
                        try:
                            rename_noreplace(blob, work / f"blob-{blob.name}")
                        except OSError:
                            continue
        finally:
            shutil.rmtree(work, ignore_errors=True)

    # Edits

    def save(self, name: str, base: int, *,
             components: Iterable[rd.RobotDefinition] = (), remove: Iterable[str] = (),
             assembly: assembly_spec.AssemblySpec | None = _KEEP, message: str = "") -> Saved:
        """A new revision from revision ``base`` with these components replaced or added."""
        head = self.open(name).head
        current = dict(head.components)
        touched = []
        for key in remove:
            current.pop(key, None)
            touched.append(key)
        for component in components:
            current[component.id] = component
            touched.append(component.id)
        chosen = head.assembly if assembly is _KEEP else assembly
        if assembly is not _KEEP:
            touched.append(ASSEMBLY)
        return self._commit(name, base, "edit", message, current, chosen, head.assets, touched)

    def add_asset(self, name: str, base: int, path: str, source: str,
                  mode: Mode = "embedded", message: str = "") -> Saved:
        """Add the input-root file ``source`` as the asset ``path``: copied or referenced."""
        logical = _relative(path, "asset path")
        ref = _relative(source, "source path")
        real = self.workspace.input_path(ref)
        if not real.is_file():
            raise ProjectError("PROJECT_ASSET_NOT_FILE", "an asset is one file", entity=ref)
        if real.stat().st_size > self.workspace.limits.max_file_bytes:
            raise ProjectError("PROJECT_ASSET_TOO_LARGE", "the file is larger than allowed",
                               entity=ref, unit="byte",
                               expected=self.workspace.limits.max_file_bytes)
        digest = _sha256_file(real)
        head = self.open(name).head
        if logical in head.assets:
            raise ProjectError("PROJECT_ASSET_EXISTS", "the project already has an asset at "
                               "this path", entity=logical,
                               next_action="Relink or refresh it, or choose another path.")
        assets = dict(head.assets)
        assets[logical] = Asset(logical, digest, real.stat().st_size, mode,
                                ref if mode == "reference" else None)
        return self._commit(name, base, "edit", message or f"add {logical}", head.components,
                            head.assembly, assets, [logical],
                            {digest: real} if mode == "embedded" else None)

    def add_derived(self, name: str, base: int, path: str, source: Path, *,
                    components: Iterable[rd.RobotDefinition], message: str,
                    extra: Mapping[str, Any] | None = None) -> Saved:
        """Add a file RDSA derived (such as a collision proxy, #268) as an embedded asset, with
        the components that use it, in one revision. ``source`` is a file in this project's
        outputs/ folder: nothing from outside the project enters this way."""
        logical = _relative(path, "asset path")
        folder = self.folder(name)
        real = Path(source)
        if real.is_symlink() or not real.is_file() or not real.resolve().is_relative_to(
                (folder / OUTPUTS).resolve()):
            raise ProjectError("PROJECT_ASSET_NOT_FILE", "a derived asset is a file in the "
                               "project's outputs", entity=logical)
        digest = _sha256_file(real)
        head = self.open(name).head
        if logical in head.assets:
            raise ProjectError("PROJECT_ASSET_EXISTS", "the project already has an asset at "
                               "this path", entity=logical)
        assets = dict(head.assets)
        assets[logical] = Asset(logical, digest, real.stat().st_size, "embedded")
        current = dict(head.components)
        touched = [logical]
        for component in components:
            current[component.id] = component
            touched.append(component.id)
        return self._commit(name, base, "edit", message, current, head.assembly, assets,
                            touched, {digest: real}, extra)

    def blob(self, name: str, path: str) -> Path | None:
        """The stored bytes of the embedded asset ``path`` of the newest revision, if any."""
        asset = self.open(name).head.assets.get(_relative(path, "asset path"))
        if asset is None or asset.mode != "embedded":
            return None
        file = self.folder(name) / BLOBS / asset.sha256
        return file if file.is_file() and _sha256_file(file) == asset.sha256 else None

    def relink(self, name: str, base: int, path: str, source: str, *,
               refresh: bool = False) -> Saved:
        """Point a reference asset at a file at another place.

        The same bytes keep the asset's identity and every component's. Other bytes are refused
        unless ``refresh``: then the meshes that use the asset record the new digest, their
        components get new identities and are listed as invalidated.
        """
        head = self.open(name).head
        logical = _relative(path, "asset path")
        asset = head.assets.get(logical)
        if asset is None:
            raise ProjectError("PROJECT_ASSET_UNKNOWN", "the project has no asset at this path",
                               entity=logical)
        ref = _relative(source, "source path")
        real = self.workspace.input_path(ref)
        observed = _sha256_file(real)
        if observed != asset.sha256 and not refresh:
            raise ProjectError("PROJECT_ASSET_CONTENT_CHANGED", "the file at the new place has "
                               "other bytes", "artifact", entity=logical,
                               expected=asset.sha256, observed=observed,
                               next_action="Relink a file with the recorded bytes, or refresh "
                                           "the asset to accept these; results that used it "
                                           "become stale.")
        assets = dict(head.assets)
        mode = asset.mode
        assets[logical] = Asset(logical, observed, real.stat().st_size, mode,
                                ref if mode == "reference" else None)
        components = dict(head.components)
        if observed != asset.sha256:
            for key, component in head.components.items():
                components[key] = _with_mesh_digest(component, logical, asset.sha256, observed)
        op: Op = "refresh" if observed != asset.sha256 else "relink"
        return self._commit(name, base, op, f"{op} {logical}", components, head.assembly,
                            assets, [logical],
                            {observed: real} if mode == "embedded" and observed != asset.sha256
                            else None)

    def undo(self, name: str, base: int) -> Saved:
        folder = self.folder(name)
        revisions, _ = self._valid(folder)
        done, _undone = self._stacks(revisions)
        if len(done) < 2:
            raise ProjectError("PROJECT_NOTHING_TO_UNDO", "there is no earlier revision to "
                               "return to", entity=name)
        back = self._read_revision(folder, done[-2])
        current = self._read_revision(folder, revisions[-1].number)
        return self._commit(name, base, "undo", f"undo revision {done[-1]}", back.components,
                            back.assembly, back.assets, _changed(current, back),
                            extra={"undoes": done[-1], "restores": back.number})

    def redo(self, name: str, base: int) -> Saved:
        folder = self.folder(name)
        revisions, _ = self._valid(folder)
        _done, undone = self._stacks(revisions)
        if not undone:
            raise ProjectError("PROJECT_NOTHING_TO_REDO", "there is no undone revision",
                               entity=name)
        again = self._read_revision(folder, undone[-1])
        current = self._read_revision(folder, revisions[-1].number)
        return self._commit(name, base, "redo", f"redo revision {again.number}",
                            again.components, again.assembly, again.assets,
                            _changed(current, again),
                            extra={"redoes": again.number, "restores": again.number})


    # Evidence (#314): append-only records, archived with the project

    def append_evidence(self, name: str, record: Mapping[str, Any]) -> int:
        """Add one record as evidence/<sequence>.json and return its sequence. Never replaces:
        of two writers of one sequence, the second takes the next one."""
        folder = self.folder(name)
        data = dict(record)
        work = self._stage()
        try:
            for _attempt in range(100):
                sequence = max(self._evidence_numbers(folder), default=0) + 1
                data["sequence"] = sequence
                staged = work / f"{sequence}.json"
                staged.unlink(missing_ok=True)
                _write_new(staged, _json(data))
                (folder / EVIDENCE).mkdir(exist_ok=True)
                try:
                    rename_noreplace(staged, folder / EVIDENCE / f"{sequence:08d}.json")
                    return sequence
                except FileExistsError:
                    continue
            raise ProjectError("PROJECT_EVIDENCE_BUSY", "too many writers at once", "environment",
                               entity=name, next_action="Try again.")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _evidence_numbers(self, folder: Path) -> list[int]:
        where = folder / EVIDENCE
        if not where.is_dir():
            return []
        return sorted(int(m.group(1)) for p in where.iterdir()
                      if (m := EVIDENCE_FILE.fullmatch(p.name)))

    def evidence(self, name: str) -> tuple[list[dict[str, Any]], list[Diagnostic]]:
        """Every readable record, by sequence, and a warning for each one that is not."""
        folder = self.folder(name)
        records, found = [], []
        for number in self._evidence_numbers(folder):
            path = folder / EVIDENCE / f"{number:08d}.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if path.is_symlink() or not isinstance(data, dict) \
                        or data.get("sequence") != number:
                    raise ValueError("not the record of this sequence")
            except (OSError, ValueError):
                found.append(problem("PROJECT_EVIDENCE_DAMAGED", "an evidence record cannot be "
                                     "read", "artifact", severity="warning",
                                     entity=f"{EVIDENCE}/{path.name}"))
                continue
            records.append(data)
        return records, found


# Verified revisions (#403) -------------------------------------------------------------------

@dataclass(frozen=True)
class Signature:
    digest: bytes  # of every entry's path, mode, size, inode, mtime and ctime in ns
    newest_ns: int  # the latest of those times
    fine: bool  # whether the file system keeps times finer than a millisecond


def _signature(where: Path) -> Signature:
    """What the file system says about every entry under a revision folder, by lstat: path,
    type and mode, size, inode, modification and change time in ns. Rewriting a file, even
    with the same size and an mtime set back, changes its ctime; replacing it changes its inode.
    """
    found = []
    stack = [("", os.fspath(where))]
    while stack:
        prefix, folder = stack.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                shown = prefix + entry.name
                found.append((shown, info.st_mode, info.st_size, info.st_ino,
                              info.st_mtime_ns, info.st_ctime_ns))
                if entry.is_dir(follow_symlinks=False):
                    stack.append((shown + "/", entry.path))
    found.sort()
    times = [t for entry in found for t in (entry[4], entry[5])]
    return Signature(hashlib.blake2b(repr(found).encode(), digest_size=16).digest(),
                     max(times, default=0), any(t % 1_000_000 for t in times))


# A file changed less than this before it was verified is verified again next time. A file
# system with whole-second times (FAT keeps 2 s, some network ones 1 s) gets the long window;
# one that records sub-millisecond digits (ext4, XFS, APFS, NTFS) ticks every few ms at most.
RACY_NS = 2_000_000_000
RACY_FINE_NS = 50_000_000


class _Verified(Generic[T]):
    """What this process verified, by revision folder and number, with the folder's
    signature. Shared by every ProjectStore, since a service makes a new store per call.
    Bounded; a value is only returned while the signature is the same."""

    def __init__(self, maximum: int = 2048) -> None:
        self.maximum = maximum
        self._held: OrderedDict[tuple[str, int], tuple[Signature, T]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[str, int], signature: Signature) -> T | None:
        with self._lock:
            held = self._held.get(key)
            if held is None or held[0].digest != signature.digest:
                return None
            self._held.move_to_end(key)
            return held[1]

    def put(self, key: tuple[str, int], signature: Signature, value: T) -> None:
        """Keep it, unless a file changed so recently that a rewrite within the resolution of
        the file system's clock could keep its signature (as git's racy-clean rule)."""
        window = RACY_FINE_NS if signature.fine else RACY_NS
        if time.time_ns() - signature.newest_ns < window:
            return
        with self._lock:
            self._held[key] = (signature, value)
            self._held.move_to_end(key)
            while len(self._held) > self.maximum:
                self._held.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._held.clear()


_VERIFIED: _Verified[Kept | ProjectError] = _Verified()
_RECENT: _Verified[Revision] = _Verified(maximum=2)  # whole revisions: head and the next one


def _key(folder: Path, number: int) -> tuple[tuple[str, int], Signature | None]:
    # The path as given: the signature, with its inodes, tells two folders apart anyway.
    where = folder / REVISIONS / f"r{number:06d}"
    try:
        return (os.fspath(where), number), _signature(where)
    except OSError:
        return (os.fspath(where), number), None  # unreadable: verified in full, which reports it


def _changed(a: Revision, b: Revision) -> list[str]:
    keys = set(a.components) | set(b.components)
    return sorted(k for k in keys if (a.components.get(k) and rd.identity(a.components[k]))
                  != (b.components.get(k) and rd.identity(b.components[k])))


def _with_mesh_digest(component: rd.RobotDefinition, path: str, old: str,
                      new: str) -> rd.RobotDefinition:
    """The component with each mesh at ``path`` recording ``new``; unchanged if none does."""
    data = component.dump()
    hit = False
    for link in data.get("links", []):
        for geometry in link.get("geometry", []):
            mesh = geometry.get("mesh") or {}
            if mesh.get("path") == path and mesh.get("sha256") in (None, old):
                mesh["sha256"] = new
                hit = True
    if not hit:
        return component
    updated, found = rd.validate(data)
    if updated is None:  # pragma: no cover - only a digest changed
        raise DiagnosticError(found)
    return updated
