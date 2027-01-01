"""The session of one client of the operations (#467): the operator's configuration and what
the session owns. MCP, the Python API and the CLI each make one; ``Context`` is its old name.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from . import Needs

HANDLE_TTL_S = 3600.0  # a resolved model's handle is good for an hour of this process


@dataclass(frozen=True)
class Config:
    """What the operator chose when starting the server or the CLI. Arguments of a call, a
    recipe or an agent never change it."""

    load_catalog: Callable[[], Any]
    registry: Any
    inputs: Path | None
    outputs: Path | None
    expand: Callable[[Any], str] | None
    renderer: str | None
    locate: Callable[[str], Any] | None
    components: tuple[tuple[str, Path], ...]
    offline: Path | None
    privacy: tuple[Any, ...]  # the policy's levels, network, execution and runners


@dataclass
class Session:
    """What the operations of one client work with: the operator's configuration (catalog,
    targets, folders, policy, offline bundle) and what this session owns (its id, handles,
    exports, previews, parts of its own, jobs, scratch folders). The catalog is loaded once,
    when an operation first needs it.

    ``config()`` is the configuration alone, which cannot change; ``new_session()`` gives
    another session with the same configuration and nothing of this one's; ``close()``, or
    leaving a ``with`` block, removes what this session made for itself."""

    load_catalog: Callable[[], Any]
    registry: Any = None
    inputs: Path | None = None  # read-only input root, or none
    outputs: Path | None = None  # where exports may be published, or none: read-only
    session: str = field(default_factory=lambda: uuid.uuid4().hex)
    expand: Callable[[Any], str] | None = None
    handles: Any = None  # rdsa.workspace.handles.HandleRegistry of resolutions and artifacts
    exported: dict[str, str] = field(default_factory=dict)  # export request -> artifact handle
    previews: Any = None  # rdsa.service.preview.Previews: pictures by everything they show
    renderer: str | None = "auto"  # None: draw no pictures, answer in text (#244)
    locate: Callable[[str], Any] | None = None  # mesh address to file; default ROS packages
    local: Any = None  # rdsa.local.LocalStore: parts of the user's own, for this session
    repairs: dict[str, int] = field(default_factory=dict)  # input path -> repairs applied
    jobs: Any = None  # rdsa.jobs.JobManager; a local runner only, made when first needed
    components: dict[str, Path] = field(default_factory=dict)  # registry name -> folder (#320)
    privacy: Any = None  # rdsa.privacy.DisclosurePolicy: what a reply may hold (#319)
    offline: Path | None = None  # a bundle of rdsa.offline for build and runtime (#322)
    hidden: frozenset[str] = frozenset()  # tools the operator keeps from clients (#477)
    _service: Any = None
    _catalog_error: Diagnostic | None = None
    _local_service: Any = None  # without a catalog, for local components only (#451)
    # Session-owned placeholders for a side of the workspace that was not configured, made
    # once and removed by close() or when the context goes (#457). Never inputs or outputs.
    _scratch: dict[str, Path] = field(default_factory=dict)
    _cleanups: list[Any] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.handles is None:
            from rdsa.workspace.handles import HandleRegistry

            self.handles = HandleRegistry(ttl_s=HANDLE_TTL_S)
        if self.privacy is None:
            from rdsa.privacy import DisclosurePolicy, local_roots

            self.privacy = DisclosurePolicy(roots=local_roots(self.inputs, self.outputs),
                                            salt=self.session)
        if self.previews is None:
            from rdsa.service.preview import Previews

            self.previews = Previews()
        if self.local is None:
            from rdsa.local import LocalStore

            self.local = LocalStore()

    def local_part(self, handle: str) -> Any:
        """The part of a local handle of this session, or HANDLE_* / LOCAL_PART_DISPOSED."""

        self.handles.resolve(handle, "local", session=self.session, workspace=self.workspace)
        part = self.local.get(handle)
        if part is None:
            raise DiagnosticError([Diagnostic(
                code="LOCAL_PART_DISPOSED", entity=handle,
                message="this part was disposed of", next_action="Import it again.")])
        return part

    @property
    def workspace(self) -> str:
        return str(self.outputs) if self.outputs else "read-only"

    def folders(self, write: bool = True) -> Any:
        """rdsa.workspace.Workspace of the input and output folders; exports need one."""
        from rdsa.workspace.roots import Workspace

        if not write:
            if self.inputs is None:
                raise DiagnosticError([Diagnostic(
                    code="WORKSPACE_NO_INPUT", message="this server was started without an "
                    "input folder, so it reads no files of yours",
                    next_action="Restart rdsa-mcp with --input <folder> holding the files.")])
            return Workspace(self.inputs, self.outputs or self._scratch_root("scratch"))
        if self.outputs is None:
            raise DiagnosticError([Diagnostic(
                code="WORKSPACE_READ_ONLY", message="this server was started without an output "
                "folder, so it writes nothing",
                next_action="Restart rdsa-mcp with --output <folder>.")])
        # Nothing to read: an empty folder of its own, which is not advertised as an input and
        # does not make input operations work (#457).
        return Workspace(self.inputs or self._scratch_root("input"), self.outputs)

    def _scratch_root(self, kind: str) -> Path:
        """One empty private folder of this session per kind, removed by close() (#457)."""
        import shutil
        import tempfile
        import weakref

        held = self._scratch.get(kind)
        if held is None or not held.is_dir():
            held = Path(tempfile.mkdtemp(prefix=f"rdsa-mcp-{kind}-"))
            self._scratch[kind] = held
            self._cleanups.append(weakref.finalize(self, shutil.rmtree, held, True))
        return held

    def close(self) -> None:
        """Remove what this session made for itself: scratch folders and its parts' copies.
        The configured input and output folders are never touched."""
        for cleanup in self._cleanups:
            cleanup()
        self._cleanups.clear()
        self._scratch.clear()
        if self.local is not None:
            self.local.close()

    def resolution(self, handle: str) -> Any:
        """The resolution behind a handle of this session, checked again: a mesh or source
        commit that changed since gives HANDLE_STALE, and the handle is dropped."""

        found = self.handles.resolve(handle, "model", session=self.session,
                                     workspace=self.workspace)
        changed = self.service_for(found.spec).recheck(found)
        if changed:
            self.handles.revoke(handle)
            raise DiagnosticError(changed)
        return found

    def service_for(self, spec: Any) -> Any:
        """The service for a spec, by the sources it declares (#469): local components only
        need no catalog; a catalog instance needs it, and when it cannot be loaded each such
        instance is named, with the part it asks for."""
        needs = catalog_needs(spec)
        if needs == []:
            return self.service(catalog=False)
        try:
            return self.service(catalog=True)
        except DiagnosticError as error:
            first = error.diagnostics[0] if error.diagnostics else None
            if not needs or first is None or first.code != "RUNTIME_CATALOG_UNAVAILABLE":
                raise
            raise DiagnosticError([first.model_copy(update={
                "path": path, "entity": ident, "observed": part,
                "message": f"the instance {ident} is the catalog part {part}, and "
                           f"{first.message}"}) for path, ident, part in needs]) from None

    def service(self, catalog: bool = True) -> Any:
        """rdsa.service.Service, or a DiagnosticError that says why there is no catalog.

        catalog=False: the work names no catalog part, such as an assembly of the user's own
        components or the handle of one (#451). Without a catalog, that gets a service with an
        empty catalog instead of the error; a catalog part in it is then unknown. It never
        loads the catalog either (#469): finding one means asking ament, which a fully local
        request does not need; a catalog loaded already is used."""
        from rdsa.service import Service

        found = self._catalog_service() if catalog else self._service
        if found is not None and found.local is None:
            found.local = self.local_part
            found.local_file = self.local.by_address
        if found is not None or catalog:
            if found is None:
                assert self._catalog_error is not None
                raise DiagnosticError([self._catalog_error])
            return found
        if self._local_service is None:
            from rdsa.catalog import Catalog

            self._local_service = Service(Catalog([], []), targets=self.registry,
                                          sources=_quiet("source_of"),
                                          licenses=_quiet("license_of"))
            if self.expand:
                self._local_service.expand = self.expand
        if self._local_service.local is None:
            self._local_service.local = self.local_part
            self._local_service.local_file = self.local.by_address
        return self._local_service

    def _catalog_service(self) -> Any:
        """The service with the catalog, loaded once; None when it cannot be loaded."""
        from rdsa.service import Service

        if self._service is None and self._catalog_error is None:
            try:
                catalog = self.load_catalog()
            except Exception as error:  # a missing ROS overlay is not a crash
                self._catalog_error = Diagnostic(
                    code="RUNTIME_CATALOG_UNAVAILABLE", category="environment",
                    message=f"the catalog could not be loaded: {type(error).__name__}: "
                            f"{str(error)[:200]}",
                    next_action="Source a ROS 2 workspace with the robot packages, or start "
                                "rdsa-mcp with --catalog-file. Catalog parts need it; "
                                "inspection, drafts and assemblies of local components only "
                                "(source.kind local) work without it.")
            else:
                self._service = Service(catalog, targets=self.registry,
                                        sources=_quiet("source_of"),
                                        licenses=_quiet("license_of"))
                if self.expand:
                    self._service.expand = self.expand
        if self._service is not None and self._service.local is None:
            self._service.local = self.local_part
            self._service.local_file = self.local.by_address
        return self._service


    # Configuration and ownership (#467) --------------------------------------------------

    def config(self) -> Config:
        """The operator's configuration of this session, which no operation can change."""
        return Config(load_catalog=self.load_catalog, registry=self.registry,
                      inputs=self.inputs, outputs=self.outputs, expand=self.expand,
                      renderer=self.renderer, locate=self.locate,
                      components=tuple(sorted(self.components.items())),
                      offline=self.offline, privacy=(
                          tuple(sorted(self.privacy.levels.items())), self.privacy.network,
                          self.privacy.execution, tuple(sorted(self.privacy.runners))))

    def new_session(self) -> Session:
        """Another session of the same operator: the same catalog, targets, folders and policy
        levels, with its own id, handles, exports, parts, previews, jobs and scratch
        folders. Its disclosure policy is this one's as it is now: what this session narrowed
        stays narrowed, so a new session is never wider than the one it came from."""
        from dataclasses import replace

        other = Session(load_catalog=self.load_catalog, registry=self.registry,
                        inputs=self.inputs, outputs=self.outputs, expand=self.expand,
                        renderer=self.renderer, locate=self.locate,
                        components=dict(self.components), offline=self.offline)
        other.privacy = replace(self.privacy, levels=dict(self.privacy.levels),
                                salt=other.session, revoked=list(self.privacy.revoked),
                                redactions=0)
        return other

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def catalog_needs(spec: Any) -> list[tuple[str, str, str | None]] | None:
    """The instances of a spec that come from the catalog, as (path, instance id, part), in
    order (#469). None: the spec cannot be read as one, so the catalog decides."""
    try:
        instances = spec.instances if hasattr(spec, "instances") else spec["instances"]
        found = []
        for index, instance in enumerate(instances):
            source = instance.source if hasattr(instance, "source") else instance["source"]
            kind = source.kind if hasattr(source, "kind") else source["kind"]
            if kind == "local":
                continue
            ident = instance.id if hasattr(instance, "id") else instance.get("id")
            part = getattr(source, "part", None) if hasattr(source, "kind") else \
                source.get("part")
            found.append((f"instances[{index}].source", str(ident), part))
    except (KeyError, TypeError, AttributeError):
        return None
    return found if instances else None


def _names_catalog(spec: Any) -> bool:
    """Whether a spec (an AssemblySpec or its mapping) needs the catalog: any instance that is
    not a local component does, and so does a spec that cannot be read as one (#451)."""
    try:
        instances = spec.instances if hasattr(spec, "instances") else spec["instances"]
        kinds = [i.source.kind if hasattr(i, "source") else i["source"]["kind"]
                 for i in instances]
    except (KeyError, TypeError, AttributeError):
        return True
    return not kinds or any(kind != "local" for kind in kinds)


def _quiet(name: str) -> Callable[[str], Any]:
    """rdsa.sources.<name>, or None where there is no ROS to ask."""
    def look(package: str) -> Any:
        import rdsa.sources

        try:
            return getattr(rdsa.sources, name)(package)
        except ImportError:
            return None
    return look


Context = Session  # the old name


def load_catalog(files: Sequence[Path]) -> Any:
    """The catalog of these catalog.yaml files, or of the sourced ROS packages."""
    from rdsa.catalog import Catalog, read_file

    if files:
        brands, parts = [], []
        for path in files:
            new_brands, new_parts = read_file(path, package=path.parent.name)
            brands += new_brands
            parts += new_parts
        catalog = Catalog(brands, parts)
        catalog.source = ", ".join(map(str, files))  # type: ignore[attr-defined]
        return catalog
    return Catalog.installed()


def with_payload(args: Any) -> dict[str, Any] | Needs:
    """The spec with the load the user named in its task, or the question to ask first.
    TASK_CONFLICT where the spec's task already says otherwise."""
    from rdsa.rules.payload import Question, meaning_of

    spec = dict(args.spec)
    if args.payload_kg is None:
        return spec
    meant = meaning_of(args.payload_kg, args.payload_meaning)
    if isinstance(meant, Question):
        return Needs(field=meant.field, question=meant.question, options=list(meant.options))
    task = dict(spec.get("task") or {})
    for key, value in meant.items():
        if task.get(key) not in (None, value):
            raise DiagnosticError([Diagnostic(
                code="TASK_CONFLICT", path=f"task.{key}", observed=value,
                expected=task[key], message=f"payload_kg says {key} {value:g}, the spec's "
                f"task says {task[key]}", next_action="Keep one of them.")])
        task[key] = value
    spec["task"] = task
    return spec
