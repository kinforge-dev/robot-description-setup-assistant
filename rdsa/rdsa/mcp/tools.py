"""The MCP tools of RDSA, without the MCP SDK.

Every tool answers with the same envelope: a ``status``, a one-line ``summary``, the
``diagnostics`` and the tool's own ``result``:

- ``ok``: done; ``result`` holds the answer.
- ``needs_input``: the request is ambiguous; ``needs`` names the one field to give next and why.
  Not a failure: nothing was refused.
- ``blocked``: the request is understood and refused, such as a gripper too weak for the
  workpiece; the diagnostics say why and what to do. No artifact was made.
- ``error``: the arguments are wrong, a runtime is missing or RDSA broke.

A tool that does not exist or a request that is not MCP is a protocol error, which the SDK
answers; the envelope is for everything a well-formed call can lead to.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import shutil
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from rdsa.applications.pick_place import Screen
from rdsa.applications.pose_study import Box, PoseStudy, Settings
from rdsa.cancel import run_with_stop, stop_requested  # noqa: F401  (re-exported)
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.evidence import VerificationReport
from rdsa.contracts.scene import SceneReport
from rdsa.doctor import DoctorInput, DoctorReport
from rdsa.guidance.model import Entry, Page
from rdsa.inspection.report import InspectionReport
from rdsa.readiness.matrix import Matrix
from rdsa.service.artifacts import ArtifactOut, ExportInput, VerifyInput
from rdsa.service.parts import DescribeQuery, Description, PartQuery, SearchResult
from rdsa.service.resolved import ResolveInput, Summary
from rdsa.service.resolved import summary as summarize

log = logging.getLogger("rdsa.mcp")
SERVER = "rdsa"
VERSION = "0.1.0"  # of the tools: a tool whose answer changes meaning gets a new version
SUMMARY = 300  # characters of a summary at most
HANDLE_TTL_S = 3600.0  # a resolved model's handle is good for an hour of this process
Status = Literal["ok", "needs_input", "blocked", "error"]
T = TypeVar("T")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Needs(Model):
    field: str  # the field of the input to give next, such as task.workpiece_mass_kg
    question: str
    options: list[str] = Field(default_factory=list)


class Envelope(Model, Generic[T]):
    status: Status
    summary: str
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    needs: Needs | None = None
    result: T | None = None
    _png: bytes | None = PrivateAttr(default=None)  # sent as image content, not in result


@dataclass
class Context:
    """What the tools work with. The catalog is loaded once, when a tool first needs it."""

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
        from rdsa.contracts.diagnostics import DiagnosticError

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
        from rdsa.contracts.diagnostics import DiagnosticError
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
        from rdsa.contracts.diagnostics import DiagnosticError

        found = self.handles.resolve(handle, "model", session=self.session,
                                     workspace=self.workspace)
        changed = self.service(catalog=_names_catalog(found.spec)).recheck(found)
        if changed:
            self.handles.revoke(handle)
            raise DiagnosticError(changed)
        return found

    def service(self, catalog: bool = True) -> Any:
        """rdsa.service.Service, or a DiagnosticError that says why there is no catalog.

        catalog=False: the work names no catalog part, such as an assembly of the user's own
        components or the handle of one (#451). Without a catalog, that gets a service with an
        empty catalog instead of the error; a catalog part in it is then unknown."""
        from rdsa.contracts.diagnostics import DiagnosticError
        from rdsa.service import Service

        found = self._catalog_service()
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


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input: type[BaseModel]
    output: type[BaseModel]  # the result inside the envelope
    run: Callable[[Context, Any], Envelope]
    read_only: bool = True
    slow: bool = False  # runs in a worker thread and can be cancelled


def short(text: str) -> str:
    return text if len(text) <= SUMMARY else text[: SUMMARY - 1] + "…"


# get_capabilities ----------------------------------------------------------------------------


class CapabilitiesInput(Model):
    detail: bool = Field(
        default=False, description="true: also each target's options schema and verification "
        "levels with what they lack, and each geometry reader's operations. Leave it out to "
        "start: the short answer names every target, tool and what works here.")


class CatalogState(Model):
    available: bool
    parts: int = 0
    revision: str | None = None  # of the part ids and their packages, so a change is seen
    source: str


class RosState(Model):
    distro: str | None  # from ROS_DISTRO, as the sourced setup file sets it
    ament_index: bool
    xacro: bool
    colcon: bool


class WorkspaceState(Model):
    inputs: str | None
    outputs: str | None
    writable: bool


class ExecutionState(Model):
    general_shell: bool = False  # never: only operations declared in code run
    runs_programs: list[str]  # what can start a program here, such as verify_artifact build
    network: str  # disabled, or allowed by the operator
    egress: dict[str, Any] | None = None  # the guard of this process, when it is installed
    build: str = "disabled"  # --allow-build: may exports be built and launched here (#322)
    offline: dict[str, Any] | None = None  # the bundle and its preflight status (#322)


class Capabilities(Model):
    server: dict[str, Any]
    catalog: CatalogState
    ros: RosState
    works: list[str] = []  # what this installation can do, in words (#483)
    readable: list[str]
    targets: list[dict[str, Any]]
    workspace: WorkspaceState
    tools: list[str]
    execution: ExecutionState | None = None  # (#319)
    privacy: dict[str, Any] | None = None  # levels, grants, account and telemetry (#319)
    geometry: list[dict[str, Any]] | None = None  # each geometry reader and its operations (#310)


def _short_target(target: dict[str, Any]) -> dict[str, Any]:
    """A target without its options schema and with each verification level as available or
    not: the whole of it is get_capabilities with detail true. An agent pays for every byte of
    a reply in every later turn (#499)."""
    keep: dict[str, Any] = {k: target[k] for k in ("id", "title", "format", "version")
                            if k in target}
    keep["export"] = target["export"]
    keep["verify"] = {level: {"available": state.get("available", False)}
                      for level, state in (target.get("verify") or {}).items()}
    keep["options"] = sorted((target.get("options") or {}).get("properties", {}))
    return keep


def get_capabilities(context: Context, args: CapabilitiesInput) -> Envelope:
    """What this server can do here, without starting anything."""
    from rdsa.contracts.diagnostics import DiagnosticError

    missing: list[Diagnostic] = []
    try:
        service = context.service()
        parts = list(service.catalog.parts)
        catalog = CatalogState(available=True, parts=len(parts),
                               revision=service.catalog_revision,
                               source=getattr(service.catalog, "source", "installed packages"))
    except DiagnosticError as error:
        # Not an error here: only catalog parts need it, the authoring route does not (#483).
        missing += [d.model_copy(update={"severity": "warning"}) for d in error.diagnostics]
        catalog = CatalogState(available=False, source="none")
    ros = RosState(distro=os.environ.get("ROS_DISTRO") or None,
                   ament_index=importlib.util.find_spec("ament_index_python") is not None,
                   xacro=shutil.which("xacro") is not None,
                   colcon=shutil.which("colcon") is not None)
    if not ros.xacro:
        missing.append(Diagnostic(
            code="RUNTIME_XACRO_UNAVAILABLE", severity="warning", category="environment",
            message="xacro is not on the PATH, so catalog parts cannot be expanded here",
            next_action="Source ROS 2 (Jazzy or Humble) and the robot packages."))
    targets = context.registry.capabilities() if context.registry is not None else []
    missing += _target_runtimes(targets)
    workspace = WorkspaceState(
        inputs=str(context.inputs) if context.inputs else None,
        outputs=str(context.outputs) if context.outputs else None,
        writable=context.outputs is not None)
    if context.outputs is None:
        missing.append(Diagnostic(
            code="WORKSPACE_READ_ONLY", severity="info", category="policy",
            message="no output folder was given, so nothing can be exported",
            next_action="Start rdsa-mcp with --output <folder> to allow exports there."))
    from rdsa.geometry.formats import readers as geometry_readers
    from rdsa.privacy import egress

    guard = egress.installed()
    privacy = context.privacy.state()
    privacy.pop("boundaries")  # get_disclosure_policy has them
    offline = None
    if context.offline is not None:
        from rdsa.offline import preflight

        found = preflight(context.offline, check_files=False)
        offline = {"bundle": found.bundle, "status": found.status,
                   "missing": [i.to_json() for i in found.missing][:10]}
    execution = ExecutionState(
        runs_programs=[f"verify_artifact {level}" for level in ("build", "runtime")]
        if context.outputs is not None and context.privacy.execution else [],
        network=privacy["network"], egress=guard.state() if guard else None,
        build=privacy["execution"], offline=offline)
    if not context.privacy.network:
        missing.append(Diagnostic(
            code="NETWORK_DISABLED", severity="info", category="policy",
            message="RDSA reaches no other computer here; verification levels that fetch "
                    "sources are refused", next_action="The user can restart rdsa-mcp with "
                    "--allow-network for build and runtime verification."))
    works = _works_here(context, catalog, targets)
    result = Capabilities(
        server={"name": SERVER, "version": VERSION, "session": context.session},
        catalog=catalog, ros=ros, works=works,
        readable=["assembly-spec 1.x", "assembly.json 1", "URDF", "ROS 2 package folder",
                  "package ZIP", "STL, OBJ or COLLADA mesh of a part of your own"],
        targets=targets if args.detail else [_short_target(t) for t in targets],
        workspace=workspace, tools=sorted(TOOLS), execution=execution, privacy=privacy,
        geometry=[r.model_dump(mode="json") if args.detail else
                  {k: v for k, v in r.model_dump(mode="json").items() if k != "operations"}
                  for r in geometry_readers()])
    summary = (f"{catalog.parts} catalog parts" if catalog.available else "no catalog") + \
        f", ROS {ros.distro or 'not sourced'}, {len(targets)} targets, " + \
        ("exports allowed" if workspace.writable else "read-only")
    if workspace.writable:  # the route that works, before what is missing (#483)
        exports = [t["id"] for t in targets if t["export"]["available"]]
        summary += ". Works here: authoring from raw geometry and DH tables" + (
            "" if catalog.available else " (no catalog needed)") + (
            f"; exports to {', '.join(exports)}" if exports else "")
    return Envelope[Capabilities](status="ok", summary=short(summary), diagnostics=missing,
                                  result=result)


def _target_runtimes(targets: list[dict[str, Any]]) -> list[Diagnostic]:
    """What each target lacks, once per missing runtime with the targets it holds back. An
    optional module one target needs is a warning on that target, not an error of the server
    (#483)."""
    found: dict[tuple[str, str | None], tuple[Diagnostic, list[str]]] = {}
    for target in targets:
        for problem in target["export"]["missing"]:
            diagnostic = Diagnostic.model_validate(problem)
            key = (diagnostic.code, diagnostic.entity or diagnostic.message)
            found.setdefault(key, (diagnostic, []))[1].append(target["id"])
    out = []
    for diagnostic, ids in found.values():
        names = ", ".join(ids)
        out.append(diagnostic.model_copy(update={
            "severity": "warning",
            "message": f"{diagnostic.message}; only {names} cannot be exported here "
                       "because of it"}))
    return out


def _works_here(context: Context, catalog: CatalogState,
                targets: list[dict[str, Any]]) -> list[str]:
    """What this installation can do, in words, so a client sees the route that works and not
    only what is missing (#483)."""
    exports = [t["id"] for t in targets if t["export"]["available"]]
    works = ["inspection of URDFs, ROS 2 packages and meshes" if context.inputs else
             "inspection of URDFs and ROS 2 packages (no input folder: none of your files)"]
    if context.outputs is not None:
        works.append("authoring a robot from raw geometry, DH tables and gripper parameters "
                     "(create_draft, draft_generate, edit_draft, draft_questions, "
                     "finalize_draft), then resolve_assembly with source.kind local, "
                     "export_model and verify_artifact, or all of it in one build_robot call; "
                     "search_guidance 'author a robot' has the steps")
        if exports:
            works.append(f"exports to {', '.join(exports)}")
    else:
        works.append("no drafts or exports: start with --output <folder> for them")
    if catalog.available:
        works.append(f"assemblies of the {catalog.parts} catalog parts")
    return works


TOOLS: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in TOOLS:
        raise ValueError(f"the tool {tool.name} is registered already")
    TOOLS[tool.name] = tool
    return tool


register(Tool(
    name="get_capabilities", title="What RDSA can do here",
    description="List the catalog, the sourced ROS 2 distribution, the formats RDSA reads, the "
                "targets it can write and verify, the workspace folders, what works here (works) "
                "and what is missing. Optional runtimes one target needs are warnings on that "
                "target. Starts no simulator and scans no folders. Call it first.",
    input=CapabilitiesInput, output=Capabilities, run=get_capabilities))


# search_parts and describe_part (#241) ---------------------------------------------------------



def search_parts(context: Context, query: PartQuery) -> Envelope:
    result, notes = context.service().search_parts(query)
    if result.total:
        shown = ", ".join(item.id for item in result.items[:8])
        more = f" and {len(result.items) - 8} more on this page" if len(result.items) > 8 else ""
        summary = f"{result.total} parts match: {shown}{more}"
        if result.next_cursor:
            summary += " (more pages)"
    else:
        summary = "no part meets every constraint; " + (notes[0].next_action or "")
    return Envelope[SearchResult](status="ok", summary=short(summary), diagnostics=notes,
                                  result=result)


def describe_part(context: Context, query: DescribeQuery) -> Envelope:
    result, notes = context.service().describe_part(query)
    known = {k: q.value for k, q in result.specifications.items() if q.value is not None}
    facts = ", ".join(f"{k} {v:g}" for k, v in known.items())
    summary = f"{result.name} ({result.type}): {facts or 'no data sheet values'}"
    if result.joints is not None:
        movable = sum(j.type != "fixed" for j in result.joints)
        summary += f"; {movable} movable joints, {len(result.meshes or [])} meshes"
    return Envelope[Description](status="ok", summary=short(summary), diagnostics=notes,
                                 result=result)


register(Tool(
    name="search_parts", title="Search catalog parts",
    description="Find arms, grippers and bases by kind, brand, rated payload, reach, axes and "
    "words. Unknown values never match a range. An empty result explains which constraint to "
    "change instead of dropping one. Pages are stable; pass next_cursor for the next.",
    input=PartQuery, output=SearchResult, run=search_parts))
register(Tool(
    name="describe_part", title="Describe a catalog part",
    description="Everything known about one part: data sheet values with their source, mass "
    "and rated payload apart, mount, flange and nominal TCP frames, joints with limits and "
    "mimics, mesh files, source commit and license, and what is unknown.",
    input=DescribeQuery, output=Description, run=describe_part, slow=True))


# screen_pick_place (#326) ----------------------------------------------------------------------


class ScreenInput(Model):
    task: dict[str, Any] = Field(description="An rdsa.pick-place-task 1.x: frames, masses, "
                                 "tool, adapters, base poses and waypoints; see "
                                 "schemas/pick-place-task-1.schema.json")
    catalog_revision: str | None = Field(
        default=None, description="The revision you saw; a changed catalog is refused")


def screen_pick_place(context: Context, args: ScreenInput) -> Envelope:
    result: Screen = context.service().screen_pick_place(args.task, args.catalog_revision)
    counts = {s: sum(c.status == s for c in result.candidates) for s in ("candidate",
                                                                         "incomplete")}
    summary = (f"at least {result.carried_lower_bound_kg:g} kg carried; "
               f"{counts['candidate']} candidates, {counts['incomplete']} incomplete, "
               f"{len(result.excluded)} excluded; advisory, no pose study")
    if result.question is None:
        return Envelope[Screen](status="ok", summary=short(summary),
                                diagnostics=list(result.diagnostics), result=result)
    q = result.question
    return Envelope[Screen](
        status="needs_input", summary=short(f"{summary}. Next: {q.field}"),
        diagnostics=list(result.diagnostics),
        needs=Needs(field=f"task.{q.field}", question=q.question), result=result)


register(Tool(
    name="screen_pick_place", title="Screen arms for a pick-and-place task",
    description="Screen every catalog arm against a pick-and-place task: the masses the arm "
    "carries (workpiece, tool, adapters) by the payload rules, the gripper on its own, arm "
    "constraints and a nominal reach screen from each candidate base pose. Each arm is a "
    "candidate, incomplete or excluded, with a trace to the catalog revision and rule. Unknowns "
    "stay unknown; the one most useful missing field comes back as needs. Advisory: no "
    "inverse kinematics, wrist load or collision check.",
    input=ScreenInput, output=Screen, run=screen_pick_place))


# compose_scene (#263) --------------------------------------------------------------------------


class SceneInput(Model):
    scene: dict[str, Any] = Field(description="An rdsa.scene 1.x (schemas/scene-1.schema.json): "
                                  "robots, fixtures, sensor frames and task poses in one world")
    include_urdf: bool = Field(default=False, description="Return the cell URDF as text too")


def compose_scene(context: Context, args: SceneInput) -> Envelope:
    result: SceneReport = context.service().compose_scene(args.scene, args.include_urdf)
    robots = len(result.names)
    whole = [t.target for t in result.targets if t.holds == "whole_cell"]
    summary = (f"{result.scene}: {len(result.frames)} frames, {robots} robots resolved; "
               f"whole cell in {', '.join(whole)}, other targets per robot or not at all")
    errors = [d for d in result.diagnostics if d.severity == "error"]
    return Envelope[SceneReport](status="error" if errors else "ok", summary=short(summary),
                                 diagnostics=list(result.diagnostics), result=result)


register(Tool(
    name="compose_scene", title="Compose a workcell scene",
    description="Check a workcell scene (several robot instances with their own TF prefix and "
    "namespace, fixtures, sensor frames and task poses under one world) and compose it once: "
    "every frame in world, each robot's assembly resolved and prefixed into one cell URDF, the "
    "name map per robot, and which export targets hold the whole cell, one robot at a time or "
    "none. Fixtures are envelopes, sensors frames only. Writes nothing.",
    input=SceneInput, output=SceneReport, run=compose_scene))


# study_pick_place (#327) -----------------------------------------------------------------------


class StudyInput(Model):
    task: dict[str, Any] = Field(description="An rdsa.pick-place-task 1.x with base poses, "
                                 "waypoints and the complete tool transform")
    arm: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100,
                     description="Catalog id, such as a candidate of screen_pick_place")
    settings: Settings = Field(default_factory=Settings,
                               description="Solver, seeds, budget and tolerances; recorded")
    obstacles: list[Box] = Field(default_factory=list,
                                 description="Boxes in world, m. None: collisions unknown")
    link_radius_m: float | None = Field(default=None, gt=0, description="Capsule radius that "
                                        "stands in for the arm's links; needed with obstacles")


def study_pick_place(context: Context, args: StudyInput) -> Envelope:
    result: PoseStudy = context.service().study_pick_place(
        args.task, args.arm, args.settings.model_dump(),
        [b.model_dump() for b in args.obstacles], args.link_radius_m)
    parts = [f"{c.base}: {c.feasible}/{c.total} feasible, cycle {c.cycle}"
             for c in result.coverage]
    return Envelope[PoseStudy](status="ok", summary=short(f"{args.arm}: " + "; ".join(parts)
                                                          + ". Sampled, not a motion plan"),
                               result=result)


register(Tool(
    name="study_pick_place", title="Study the poses of a pick-and-place task",
    description="For one arm, solve every base pose and waypoint of a task by bounded inverse "
    "kinematics from recorded seeds, check each witness with independent forward kinematics, "
    "and report joint margins, manipulability, sampled collisions with box obstacles and "
    "coverage per base. Timeouts are unresolved, never impossible; without obstacles collisions "
    "are unknown. Needs ROS and xacro for catalog arms. Advisory: not a motion plan.",
    input=StudyInput, output=PoseStudy, run=study_pick_place, slow=True))


# resolve_assembly (#243) -----------------------------------------------------------------------



def with_payload(args: ResolveInput) -> dict[str, Any] | Needs:
    """The spec with the load the user named in its task, or the question to ask first.
    TASK_CONFLICT where the spec's task already says otherwise."""
    from rdsa.contracts.diagnostics import DiagnosticError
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


def resolve_assembly(context: Context, args: ResolveInput) -> Envelope:
    from rdsa.contracts.diagnostics import Check

    spec = with_payload(args)
    if isinstance(spec, Needs):
        return Envelope[Summary](status="needs_input", summary=short(spec.question), needs=spec)
    service = context.service(catalog=_names_catalog(spec))
    resolution = service.resolution(spec)
    blocking = resolution.task.blocking
    incomplete = [] if blocking else _incomplete(resolution)
    handle = None
    if not blocking and not incomplete:
        handle = context.handles.issue("model", resolution, session=context.session,
                                       workspace=context.workspace)
    extra = [Check(id="model_complete", status="fail", diagnostics=tuple(incomplete))] \
        if incomplete else []
    result = summarize(resolution, handle, HANDLE_TTL_S if handle else None, extra)
    names = ", ".join(f"{p.part or p.instance}" for p in result.parts)
    if blocking:
        first = blocking[0]
        return Envelope[Summary](
            status="blocked", summary=short(f"{first.code}: {first.message}. The candidate "
                                            "is shown; no handle was made."),
            diagnostics=list(blocking), result=result)
    if incomplete:
        return Envelope[Summary](
            status="error", summary=short(f"{names} resolved, but {len(incomplete)} mesh files "
                                          "cannot be read; no handle was made"),
            diagnostics=incomplete, result=result)
    tcp = next((f for f in result.frames if f.name.endswith(".tcp")), None)
    where = f"; TCP at {', '.join(f'{v:.4f}' for v in tcp.xyz_m)} m" if tcp else ""
    return Envelope[Summary](
        status="ok", summary=short(f"{names}: revision {result.model_revision}{where}; "
                                   f"handle {handle}"), result=result)


def _incomplete(resolution: Any) -> list[Diagnostic]:
    from rdsa.service.resolved import unreadable_meshes

    return unreadable_meshes(resolution.model)


register(Tool(
    name="resolve_assembly", title="Resolve an assembly",
    description="Resolve an AssemblySpec into one model: parts in order, transforms, named "
    "frames (mount, flange, TCP) in world, payload and mounting checks, and unknowns. A model "
    "that resolves completely gets a handle for export_model; a blocked task is shown but gets "
    "no handle. Give a load the user named as payload_kg with payload_meaning, or leave the "
    "meaning unspecified to get the question to ask.",
    input=ResolveInput, output=Summary, run=resolve_assembly, slow=True))


# export_model and verify_artifact (#245) -------------------------------------------------------

def export_model(context: Context, args: ExportInput) -> Envelope:
    from rdsa.service.artifacts import answer, check_revision, export, request_key

    workspace = context.folders()
    resolution = context.resolution(args.model)
    check_revision(resolution, args.expected_revision)  # before any reuse (#447)
    name_hint = args.output_name
    service = context.service(catalog=_names_catalog(resolution.spec))
    if name_hint is None:
        revision = resolution.model.identity.model_revision or "unpinned"
        name_hint = f"{resolution.model.name}-{args.target}-{revision[:8]}"
    key = request_key(resolution, args, name_hint)
    earlier = context.exported.get(key)
    if earlier is not None:  # the same request again: the same artifact, if it is unchanged
        from rdsa.contracts.diagnostics import DiagnosticError
        from rdsa.contracts.evidence import identify

        try:
            held = context.handles.resolve(earlier, "artifact", session=context.session,
                                           workspace=context.workspace)
            if identify(held.path).digest == held.identity.digest:
                result = answer(held, earlier, held.output, held.preflight, resolution, True)
                return Envelope[ArtifactOut](status="ok", summary=short(
                    f"already written: {result.path} ({result.digest[:19]}…)"), result=result)
        except (DiagnosticError, OSError, ValueError):
            pass
    artifact, output, preflight = export(service, workspace, resolution,
                                         args.model_copy(update={"output_name": name_hint}),
                                         stop_requested())
    artifact.output, artifact.preflight = output, preflight  # type: ignore[attr-defined]
    handle = context.handles.issue("artifact", artifact, session=context.session,
                                   workspace=context.workspace)
    context.exported[key] = handle
    result = answer(artifact, handle, output, preflight, resolution, False)
    return Envelope[ArtifactOut](status="ok", summary=short(
        f"wrote {result.path}: {result.files} files, {result.digest[:19]}…; not verified yet"),
        result=result)


def verify_artifact(context: Context, args: VerifyInput) -> Envelope:
    from rdsa.service.artifacts import NETWORK_LEVELS, verify

    # The operator's permissions, not the model's (#319, #322); the same check as a recipe's
    # dry run (#458).
    offline = context.privacy.authorize_verification(args.level, args.allow_network,
                                                     NETWORK_LEVELS) \
        and context.offline is not None
    artifact = artifact_of(context, args)
    if offline:  # every pin must be in the bundle first: there is no network fallback
        _offline_ready(context, artifact.path)
    found = verify(context.service(catalog=False).targets, artifact, args.level, args.allow_network,
                   stop_requested(), offline=offline)
    blocking = f"; {found.blocking.code}: {found.blocking.message}" if found.blocking else ""
    summary = f"{args.level}: {found.status} ({len(found.checks)} checks){blocking}"
    return Envelope[VerificationReport](
        status="ok", summary=short(summary), result=found,
        diagnostics=[found.blocking] if found.blocking and found.status == "fail" else [])


def _pins_of(path: Path) -> list[str]:
    """The dependencies.repos texts of an exported package, a folder or a ZIP."""
    import zipfile

    if path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            return [archive.read(n).decode("utf-8", "replace") for n in archive.namelist()
                    if n.endswith("/dependencies.repos") or n == "dependencies.repos"]
    return [p.read_text(encoding="utf-8") for p in sorted(path.rglob("dependencies.repos"))
            if not p.is_symlink()]


def _offline_ready(context: Context, path: Path) -> Any:
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.offline import preflight

    found = preflight(context.offline, repos=_pins_of(path))  # type: ignore[arg-type]
    blocking = [i for i in found.missing if i.kind in ("manifest", "file", "source", "ros",
                                                        "tool", "permissions", "host")]
    if blocking:
        raise DiagnosticError([Diagnostic(
            code="OFFLINE_PREFLIGHT_FAILED", category="environment", entity=item.name,
            message=f"{item.kind} {item.name}: {item.reason}", expected=item.expected,
            observed=item.observed, next_action=item.supply) for item in blocking[:20]])
    return found


def artifact_of(context: Context, args: VerifyInput) -> Any:
    """The artifact a verification names: by its handle, or by path, expected_digest and
    target after a restart. Direct and queued verification share it (#448).

    With a handle, any of path, expected_digest, target and options that is given as well is
    an assertion about that artifact, and one that does not hold refuses the request before a
    verifier or job starts; omitted ones assert nothing. Without a handle all three of path,
    expected_digest and target are needed."""
    from rdsa.contracts.diagnostics import DiagnosticError

    given = args.model_fields_set
    if args.artifact:
        artifact = context.handles.resolve(args.artifact, "artifact", session=context.session,
                                           workspace=context.workspace)
        conflicts = _handle_conflicts(context, args, given, artifact)
        if conflicts:
            raise DiagnosticError(conflicts)
        return artifact
    missing = [name for name in ("path", "expected_digest", "target")
               if not getattr(args, name)]
    if not missing:
        return _retained(context, args)
    if len(missing) == 3:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="artifact",
            message="give an artifact handle, or path, expected_digest and target",
            next_action="Use the handle export_model gave; after a restart, the path and digest "
                        "it reported.")])
    raise DiagnosticError([Diagnostic(
        code="ARGUMENT_INVALID", path=name,
        message=f"without an artifact handle, {name} is needed with "
                f"{' and '.join(n for n in ('path', 'expected_digest', 'target') if n != name)}",
        next_action="Give the path, digest and target export_model reported, or the artifact "
                    "handle instead.") for name in missing])


def _handle_conflicts(context: Context, args: VerifyInput, given: set[str],
                      artifact: Any) -> list[Diagnostic]:
    """Each assertion beside a handle that the handle's artifact does not meet."""
    found = []

    def conflict(field_name: str, expected: Any, observed: Any) -> None:
        found.append(Diagnostic(
            code="ARGUMENT_CONFLICT", path=field_name, expected=expected, observed=observed,
            message=f"{field_name} does not match the artifact of this handle",
            next_action=f"Give the handle alone, or the {field_name} export_model reported "
                        "for it."))

    if "path" in given and args.path is not None and args.path != artifact.relative:
        conflict("path", artifact.relative, args.path)
    if "expected_digest" in given and args.expected_digest is not None and \
            args.expected_digest != artifact.identity.digest:
        conflict("expected_digest", artifact.identity.digest, args.expected_digest)
    if "target" in given and args.target is not None and args.target != artifact.target:
        conflict("target", artifact.target, args.target)
    if "options" in given:
        held = artifact.options.model_dump(mode="json")
        try:
            asked = context.service(catalog=False).targets.options(artifact.target,
                                                                   args.options)
            asked_json = asked.model_dump(mode="json")
        except Exception:  # options the target refuses are not this artifact's either
            asked_json = args.options
        if asked_json != held:
            conflict("options", held, args.options)
    return found


def _retained(context: Context, args: VerifyInput) -> Any:
    """An artifact of an earlier session, named by its path and the digest it had."""
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.contracts.evidence import identify, producer
    from rdsa.service.artifacts import Artifact
    from rdsa.workspace.roots import relative_parts

    workspace = context.folders()
    path = workspace.output_root.joinpath(*relative_parts(args.path or "", "artifact path"))
    if path.is_symlink() or not path.exists():
        raise DiagnosticError([Diagnostic(code="ARTIFACT_NOT_FOUND", entity=args.path,
                                          message="nothing is at this path in the output folder",
                                          next_action="Give the path export_model reported.")])
    registry = context.service(catalog=False).targets
    target = registry.get(args.target or "")
    options = registry.options(target.id, args.options)
    identity = identify(path)
    if identity.digest != args.expected_digest:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_CHANGED", entity=args.path, expected=args.expected_digest,
            observed=identity.digest, message="these bytes are not the ones you named; no "
            "earlier result applies to them", next_action="Export again.")])
    made_by = producer(target.id, getattr(options, "ros_distro", None) or target.target_version,
                       target.version, options.model_dump(mode="json"))
    return Artifact(path=path, relative=args.path or "", target=target.id, options=options,
                    made_by=made_by, identity=identity, model_revision=None,
                    recipe_sha256=None, assets_sha256=None, request="retained")


register(Tool(
    name="export_model", title="Export a resolved model",
    description="WRITES a new folder under the output folder, never over anything: the model "
    "of a resolve_assembly handle as a target (ros2_description, urdf, urdf_bundle, xacro). "
    "Checks first that meshes, sources and xacro output are still those resolved "
    "(REVISION_CONFLICT, HANDLE_STALE otherwise) and that the target holds every feature. "
    "Returns an artifact handle, digest, inventory, assumptions, losses and what is unresolved. "
    "The same request again returns the same artifact; expected_revision is checked first "
    "every time.",
    input=ExportInput, output=ArtifactOut, run=export_model, read_only=False, slow=True))
register(Tool(
    name="verify_artifact", title="Verify an exported artifact",
    description="Runs one level of the target's checks on the artifact's bytes as they are now "
    "and returns a new VerificationReport bound to their digest. Writes only in a temporary "
    "folder. generated and static read files; build and runtime fetch the pinned sources and "
    "run colcon and the launch file: they need a server started with --allow-build, and "
    "either allow_network on a server started with --allow-network (NETWORK_DISABLED "
    "otherwise), or a server with --offline-bundle, whose preflight must pass first "
    "(OFFLINE_PREFLIGHT_FAILED, never a download). Name the artifact by its handle alone, or "
    "after a restart by path, expected_digest and target; anything given beside a handle must "
    "match it (ARGUMENT_CONFLICT). A missing runtime gives not_run, changed bytes "
    "ARTIFACT_CHANGED.",
    input=VerifyInput, output=VerificationReport, run=verify_artifact, read_only=False,
    slow=True))


# inspect_description (#248) --------------------------------------------------------------------

class InspectInput(Model):
    path: str = Field(description="A URDF, a package folder or a package ZIP, relative to the "
                      "input folder")
    entry: str | None = Field(default=None, description="Which description, when the folder "
                              "holds several (from entry_points)")
    target: str | None = Field(default=None, description="Also list what this target needs, "
                               "such as mujoco")
    ros_lookup: bool = Field(default=False, description="Look for package:// meshes in the "
                             "installed ROS packages (existence only)")


def inspect_description(context: Context, args: InspectInput) -> Envelope:
    from rdsa.inspection import inspect_description as inspect

    found = inspect(context.folders(write=False), args.path, entry=args.entry,
                    target=args.target, ros_lookup=args.ros_lookup)
    if found.needs_choice:
        question = (f"{args.path} holds {len(found.entry_points)} descriptions; which one should "
                    "be inspected?")
        return Envelope[InspectionReport](
            status="needs_input", summary=short(question), result=found,
            needs=Needs(field="entry", question=question, options=list(found.entry_points)))
    failed = [d for c in found.checks if c.required and c.status == "fail"
              for d in c.diagnostics]
    first = f"; {failed[0].code}: {failed[0].message}" if failed else ""
    return Envelope[InspectionReport](
        status="ok", summary=short(f"{found.entry or args.path}: {found.status}{first}"),
        diagnostics=failed[:20], result=found)


register(Tool(
    name="inspect_description", title="Inspect a robot description",
    description="Reads a URDF, a ROS 2 package folder or ZIP under the input folder without "
    "running anything from it: XML, tree, joints, inertials, mesh references and package "
    "metadata. Returns an InspectionReport with each check, every file read with its digest, "
    "and what was not tested.",
    input=InspectInput, output=InspectionReport, run=inspect_description, slow=True))


# get_disclosure_policy and revoke_disclosure (#319) ---------------------------------------------

class PolicyInput(Model):
    pass


class DisclosureState(Model):
    levels: dict[str, str]
    choices: dict[str, list[str]]
    private_terms: int  # how many the operator named; never the terms themselves
    redactions: int
    grants: list[str]
    revoked: list[str]
    network: str
    execution: str
    runners: list[str]
    account_required: bool
    telemetry: bool
    external_endpoints: list[str]
    boundaries: dict[str, str]


def get_disclosure_policy(context: Context, _args: PolicyInput) -> Envelope:
    state = DisclosureState.model_validate(context.privacy.state())
    shown = ", ".join(f"{k} {v}" for k, v in state.levels.items())
    return Envelope[DisclosureState](status="ok", summary=short(
        f"replies hold: {shown}; network {state.network}; no account, no telemetry"),
        result=state)


class RevokeInput(Model):
    category: str | None = Field(default=None, description="Narrow this category for the rest "
                                 "of the session, such as label")
    level: str | None = Field(default=None, description="The narrower level, such as opaque "
                              "or withhold; get_disclosure_policy lists the choices")
    grant: str | None = Field(default=None, description="Or drop this grant, as "
                              "operation:category:destination")


def revoke_disclosure(context: Context, args: RevokeInput) -> Envelope:
    from rdsa.contracts.diagnostics import DiagnosticError

    if args.grant:
        try:
            dropped = context.privacy.revoke_grant(args.grant)
        except ValueError as error:
            raise DiagnosticError([Diagnostic(code="ARGUMENT_INVALID", path="grant",
                                              message=str(error)[:300])]) from None
        what = f"grant {args.grant} " + ("dropped" if dropped else "was not held")
    elif args.category and args.level:
        context.privacy.revoke(args.category, args.level)
        what = f"{args.category} is {args.level} until this server stops"
    else:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="category", message="give category and level, or "
            "grant", next_action="get_disclosure_policy lists both.")])
    state = DisclosureState.model_validate(context.privacy.state())
    return Envelope[DisclosureState](status="ok", summary=short(what), result=state)


register(Tool(
    name="get_disclosure_policy", title="What replies may hold",
    description="The data categories (path, label, source_text, render, diagnostic, log, "
    "artifact_body) and how much of each a reply holds, the grants for sending data anywhere "
    "else, the network and runner settings, and the data boundaries. RDSA needs no account and "
    "sends no telemetry. Only the user sets wider levels, when starting the server.",
    input=PolicyInput, output=DisclosureState, run=get_disclosure_policy))
register(Tool(
    name="revoke_disclosure", title="Narrow what replies hold",
    description="Narrow one category, such as label to opaque, or drop one grant, for the rest "
    "of this session. A wider level is refused (DISCLOSURE_WIDEN_REFUSED): only the user can "
    "widen it by restarting rdsa-mcp. Nothing is stored; a restart starts from the flags given.",
    input=RevokeInput, output=DisclosureState, run=revoke_disclosure))


# diagnose_description: Robot Doctor (#311) -----------------------------------------------------

def diagnose_description(context: Context, args: DoctorInput) -> Envelope:
    from rdsa.doctor import diagnose

    found = diagnose(context.folders(write=False), args)
    if found.needs_choice:
        question = (f"{args.path} holds {len(found.entry_points)} descriptions; which one should "
                    "Doctor diagnose?")
        return Envelope[DoctorReport](
            status="needs_input", summary=short(question), result=found,
            needs=Needs(field="entry", question=question, options=list(found.entry_points)))
    primary = {f.id for f in found.findings if f.id in found.primary}
    shown = [f for f in found.findings if f.id in primary]
    return Envelope[DoctorReport](
        status="ok", summary=short(found.summary),
        diagnostics=[Diagnostic(code=f.code, severity=f.severity, message=f.message,
                                path=f.path, entity=f.entity, role=f.role,
                                category=f.category, observed=f.observed, unit=f.unit,
                                evidence=f.evidence, next_action=f.next_action)
                     for f in shown[:20]],
        result=found)


register(Tool(
    name="diagnose_description", title="Robot Doctor: diagnose a robot description",
    description="Diagnoses a URDF, a ROS 2 package folder or ZIP under the input folder in one "
    "report: inspect_description's static checks grouped into structure, resources, "
    "kinematics, physical and target; probable primary faults and the findings they cause; "
    "stable finding ids (dx_...) that the CLI and web app share; and the plan_repair kind and "
    "inputs that can address a finding. Runs nothing of the package. profiles, such as "
    "mujoco, start a reviewed runtime on a staged copy only when named, and a missing runtime "
    "is not_run. compare_with lists what a staged repair resolved, kept and introduced.",
    input=DoctorInput, output=DoctorReport, run=diagnose_description, slow=True))


# preflight_offline (#322) ----------------------------------------------------------------------

class PreflightInput(Model):
    artifact: str | None = Field(default=None, description="Also check the pins of this "
                                 "export_model handle")


class PreflightItem(Model):
    kind: str
    name: str
    status: str
    expected: str | None = None
    observed: str | None = None
    reason: str | None = None
    supply: str | None = None


class PreflightOut(Model):
    bundle: str | None
    status: str  # PASS, FAIL, UNKNOWN or NOT_RUN
    items: list[PreflightItem]
    missing: list[PreflightItem]


def preflight_offline(context: Context, args: PreflightInput) -> Envelope:
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.offline import preflight

    if context.offline is None:
        raise DiagnosticError([Diagnostic(
            code="OFFLINE_BUNDLE_MISSING", category="environment",
            message="this server was started without an offline bundle",
            next_action="Restart rdsa-mcp with --offline-bundle <folder> (docs/offline.md).")])
    repos: list[str] = []
    if args.artifact:
        held = context.handles.resolve(args.artifact, "artifact", session=context.session,
                                       workspace=context.workspace)
        repos = _pins_of(held.path)
    from rdsa.offline.bundle import available_docker

    found = preflight(context.offline, repos=repos, docker=available_docker())
    result = PreflightOut.model_validate(found.to_json())
    first = f"; {result.missing[0].kind} {result.missing[0].name}: {result.missing[0].reason}" \
        if result.missing else ""
    return Envelope[PreflightOut](status="ok", summary=short(
        f"{result.bundle}: {result.status}, {len(result.items)} items{first}"), result=result)


register(Tool(
    name="preflight_offline", title="Check the offline bundle",
    description="Reads the offline bundle the server was started with and says what is "
    "missing for build and runtime verification without a network: each file's digest, the "
    "pinned sources (of an artifact, if given), ROS, colcon, rosdep, the Python and pinned "
    "images, with the approved way to supply each. Runs nothing and fetches nothing.",
    input=PreflightInput, output=PreflightOut, run=preflight_offline, slow=True))


# search_guidance and get_guidance (#325) -------------------------------------------------------

class GuidanceSearch(Model):
    query: str = Field(default="", max_length=200, description="Words or a sentence, such as "
                       "collision mesh, mimic or build a robot from a DH table; any word finds "
                       "an entry, those with more of them come first")
    kind: Literal["diagnostic", "question", "feature", "target", "profile", "frame",
                  "example"] | None = None
    available_only: bool = Field(default=False, description="Only what this installation can "
                                 "do now")
    cursor: str | None = Field(default=None, max_length=40,
                               description="next_cursor of the page before")
    limit: int = Field(default=20, ge=1, le=50)


class GuidanceGet(Model):
    id: str = Field(max_length=120, description="An entry id such as diagnostic:MESH_MISSING, "
                    "feature:joint.mimic or example:payload-meaning-question; a bare code "
                    "means its diagnostic")


def _guidance(context: Context) -> Any:
    from rdsa.guidance import build, default_installation

    return build(default_installation(context))


def search_guidance(context: Context, args: GuidanceSearch) -> Envelope:
    page = _guidance(context).search(args.query, args.kind, args.available_only, args.cursor,
                                     args.limit)
    more = f"; next_cursor {page.next_cursor}" if page.next_cursor else ""
    if not page.total:  # a hint instead of an empty page (#484)
        more = ("; search with other words, an empty query lists everything, and "
                "example:author-robot-from-dh-table is the route for a robot of your own")
    return Envelope[Page](status="ok", summary=short(
        f"{page.total} entries, {len(page.entries)} shown{more}"), result=page)


def get_guidance(context: Context, args: GuidanceGet) -> Envelope:
    index = _guidance(context)
    entry = index.get(args.id)
    if entry is None:
        near = index.near(args.id)
        return Envelope[Entry](status="error", summary=short(
            "no guidance has this id" + (f"; did you mean {', '.join(near)}?" if near else "")),
            diagnostics=[Diagnostic(
                code="GUIDANCE_NOT_FOUND", category="input", path="id", expected=near,
                message="no guidance entry has this id",
                next_action="Use one of expected, or search_guidance; a code RDSA reports but "
                            "has no curated text for yet is not invented here.")])
    state = entry.availability.status
    return Envelope[Entry](status="ok", summary=short(f"{entry.id} v{entry.version} "
                                                      f"({state}): {entry.title}"), result=entry)


register(Tool(
    name="search_guidance", title="Search RDSA's guidance",
    description="Lists reviewed guidance of this installation: what a diagnostic code means and "
    "how to recover, the questions RDSA asks, what each target does with a model feature, "
    "targets, execution profiles, named frames and reviewed example calls, such as "
    "example:author-robot-from-dh-table, the route from a DH table and meshes to a verified "
    "URDF bundle or ROS 2 package (create_draft to verify_artifact). Each entry says "
    "whether it is available here. Pages of at most 50, with a cursor. Offline; reads no files.",
    input=GuidanceSearch, output=Page, run=search_guidance))
register(Tool(
    name="get_guidance", title="Read one guidance entry",
    description="One entry by id (or a bare diagnostic code): meaning, units, recovery steps, "
    "next calls that fit the tools' schemas here, verification commands, related entries and "
    "examples, its version and source revision, and why it is unavailable here if it is. "
    "Curated text only; nothing from user files.",
    input=GuidanceGet, output=Entry, run=get_guidance))


# render_preview (#244) -------------------------------------------------------------------------

def render_preview(context: Context, args: Any) -> Envelope:
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.service.preview import PreviewOut, preview

    if (args.model is None) == (args.spec is None):
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="model", message="give either model (a handle) or "
            "spec", next_action="Pass the handle resolve_assembly gave.")])
    notes: list[Diagnostic] = []
    if args.model is not None:
        resolution = context.resolution(args.model)  # HANDLE_STALE if a mesh changed since
    else:
        resolution = context.service(catalog=_names_catalog(args.spec)).resolution(args.spec)
        notes += list(resolution.task.blocking) + _incomplete(resolution)
    held, found = preview(
        resolution, args, handle=args.model, workspace=context.workspace,
        session=context.session, cache=context.previews, renderer=context.renderer,
        locate=context.locate, stop=stop_requested().is_set,
        issue=lambda value: context.handles.issue("preview", value, session=context.session,
                                                  workspace=context.workspace))
    out = held.out
    envelope = Envelope[PreviewOut](status="ok", summary=short(out.description),
                                    diagnostics=[*notes, *found], result=out)
    envelope._png = held.png
    return envelope


def read_preview(context: Context, uri: str) -> bytes:
    """The PNG of a preview URI of this session and workspace, if the model it shows is still
    the one resolved: HANDLE_STALE, HANDLE_EXPIRED or REVISION_CONFLICT otherwise."""
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.service.preview import URI

    if not uri.startswith(URI):
        raise DiagnosticError([Diagnostic(code="HANDLE_UNKNOWN", entity=uri[:80],
                                          message="not a preview of this server")])
    held = context.handles.resolve(uri[len(URI):], "preview", session=context.session,
                                   workspace=context.workspace)
    if held.out.model_handle:
        now = context.resolution(held.out.model_handle)
        if now.model.identity != held.resolution.model.identity:
            raise DiagnosticError([Diagnostic(
                code="REVISION_CONFLICT", entity=uri, expected=held.out.model_revision,
                observed=now.model.identity.model_revision,
                message="this picture shows another revision than the handle has now",
                next_action="Render the preview again.")])
    else:
        changed = context.service(catalog=_names_catalog(held.resolution.spec)).recheck(
            held.resolution)
        if changed:
            context.handles.revoke(uri[len(URI):])
            raise DiagnosticError(changed)
    return held.png


def _preview_tool() -> Tool:
    from rdsa.service.preview import PreviewInput, PreviewOut

    return Tool(
        name="render_preview", title="Render a preview of a resolved model",
        description="Draw a PNG of the exact model behind a resolve_assembly handle (or of a spec "
        "as it resolves now) at neutral or given joint positions, with visual and collision "
        "layers, mount, flange and TCP frames (x red, y green, z blue) and a floor grid. "
        "Returns the image, the model revision it shows, camera, pose, layers, the TCP and "
        "frame poses at that pose, and a text description. Missing meshes are drawn as magenta "
        "boxes in a magenta border and make it partial. Without a renderer it answers in text "
        "and the handle stays good. Fetches nothing.",
        input=PreviewInput, output=PreviewOut, run=render_preview, slow=True)


register(_preview_tool())


# Calling a tool, for every adapter (the MCP server, rdsa.api, the CLI) ----------------------------

def failure(status: str, diagnostics: Sequence[Diagnostic]) -> Envelope:
    first = diagnostics[0] if diagnostics else None
    return Envelope(status=status,  # type: ignore[arg-type]
                    summary=short(f"{first.code}: {first.message}" if first else status),
                    diagnostics=list(diagnostics))


def call(context: Context, tool: Tool, arguments: dict[str, Any] | None) -> Envelope:
    """One call, without any transport: what every adapter answers for these arguments."""
    try:
        args = tool.input.model_validate(arguments or {})
    except ValidationError as error:
        return failure("error", [Diagnostic(
            code="ARGUMENT_INVALID", path=".".join(map(str, item["loc"])) or None,
            message=item["msg"], observed=item.get("input") if isinstance(
                item.get("input"), (str, int, float, bool)) else None,
            next_action="Correct the argument; tools/list has the schema.")
            for item in error.errors()])
    try:
        return tool.run(context, args)
    except DiagnosticError as error:
        blocked = any(d.category in ("input", "policy") for d in error.diagnostics)
        return failure("blocked" if blocked else "error", error.diagnostics)
    except Exception as error:
        log.exception("the tool %s broke", tool.name)
        return failure("error", [Diagnostic(
            code="INTERNAL_TOOL_ERROR", category="internal", entity=tool.name,
            message=f"{type(error).__name__}: {str(error)[:300]}",
            next_action="Report this; the server keeps running and other calls work.")])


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


# import_part, list_local_parts and dispose_local_part (#249) ----------------------------------

class FrameOut(Model):
    name: str = Field(description="mount, flange or tcp")
    link: str
    chosen_by: str = Field(description="the user, or why it was derived")


class LocalPartOut(Model):
    handle: str = Field(description="For a local source in an AssemblySpec: "
                        "{\"kind\": \"local\", \"handle\": ...}")
    id: str = Field(description="Names its links in an assembly")
    kind: str
    name: str
    input: str
    entry: str | None
    input_digest: str
    files: list[dict[str, Any]] = Field(description="Every file read, with its sha256 and the "
                                        "metres per unit of a COLLADA file")
    frames: list[FrameOut]
    links: int
    joints: int
    movable_joints: int
    mass_kg: float | None
    expanded_only: bool = Field(description="True: no xacro macro of the part is kept")


class ImportOut(Model):
    part: LocalPartOut | None
    candidates: dict[str, list[str]] = Field(description="Choices for each frame or field")
    inspection_status: str | None


def _part_out(handle: str, part: Any) -> LocalPartOut:
    import xml.etree.ElementTree as ET

    robot = ET.fromstring(part.urdf)
    joints = robot.findall("joint")
    return LocalPartOut(
        handle=handle, id=part.id, kind=part.kind, name=part.name, input=part.input,
        entry=part.entry, input_digest=part.input_digest,
        files=[{"path": f.path, "sha256": f.sha256, "size": f.size, "role": f.role,
                **({"unit_m": f.unit_m} if f.unit_m else {})} for f in part.files[:100]],
        frames=[FrameOut(name=name, link=link, chosen_by=part.frame_sources.get(name, "derived"))
                for name, link in part.frames().items()],
        links=len(robot.findall("link")) - 1, joints=len(joints),
        movable_joints=sum(j.get("type") != "fixed" for j in joints), mass_kg=part.mass_kg,
        expanded_only=part.expanded_only)


def import_part(context: Context, args: Any) -> Envelope:
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.local import import_part as run

    taken: set[str] = set()
    try:
        taken = {p.id for p in context.service().catalog.parts}
    except DiagnosticError:
        pass  # no catalog here: only the session's own ids are taken
    found = run(context.folders(write=False), args, context.local, taken)
    out = ImportOut(part=None, candidates=found.candidates,
                    inspection_status=found.report.status if found.report else None)
    if found.status == "needs_input":
        field_, question, options = found.needs  # type: ignore[misc]
        return Envelope[ImportOut](status="needs_input", summary=short(question),
                                   needs=Needs(field=field_, question=question, options=options),
                                   diagnostics=found.diagnostics, result=out)
    if found.status == "refused":
        first = found.diagnostics[0]
        return Envelope[ImportOut](status="blocked", summary=short(
            f"{first.code}: {first.message}"), diagnostics=found.diagnostics, result=out)
    part = found.part
    assert part is not None
    handle = context.handles.issue("local", part, session=context.session,
                                   workspace=context.workspace)
    try:
        context.local.add(handle, part)
    except DiagnosticError:
        context.handles.revoke(handle)
        import shutil

        shutil.rmtree(part.folder, ignore_errors=True)
        raise
    out = out.model_copy(update={"part": _part_out(handle, part)})
    frames = ", ".join(f"{f.name} {f.link}" for f in out.part.frames)  # type: ignore[union-attr]
    return Envelope[ImportOut](status="ok", summary=short(
        f"{part.id} ({part.kind}) from {part.input}: {frames}; handle {handle}"),
        diagnostics=list(part.notes), result=out)


class ListLocalInput(Model):
    pass


class LocalList(Model):
    parts: list[LocalPartOut]


def list_local_parts(context: Context, _args: ListLocalInput) -> Envelope:
    parts = [_part_out(h, p) for h, p in context.local.items()]
    return Envelope[LocalList](status="ok", summary=short(
        f"{len(parts)} parts of your own: " + ", ".join(p.id for p in parts) if parts else
        "no parts of your own in this session"), result=LocalList(parts=parts))


class DisposeInput(Model):
    handle: str = Field(description="From import_part")


class Disposed(Model):
    id: str
    removed_files: int


def dispose_local_part(context: Context, args: DisposeInput) -> Envelope:
    part = context.local_part(args.handle)
    context.local.dispose(args.handle)
    context.handles.revoke(args.handle)
    return Envelope[Disposed](status="ok", summary=short(
        f"{part.id} disposed of: its {len(part.copied)} copied files are removed; models that "
        "use it go stale"), result=Disposed(id=part.id, removed_files=len(part.copied)))


def _import_input() -> type[BaseModel]:
    from rdsa.local import Input

    return Input


register(Tool(
    name="import_part", title="Import a part of your own",
    description="Reads files the user named under the input folder: an expanded URDF, a "
    "package folder or ZIP for an arm, gripper or base, or one STL, OBJ or COLLADA mesh for a "
    "rigid tool, base or fixture. Inspects them first: a description with an error is refused. "
    "Meshes are found by their whole path, never by name alone. Asks for what it cannot know "
    "(the entry, the flange among several end links, the unit of an STL, a mesh's frame) and "
    "never guesses a tool point or mass. Copies the meshes for this session only; nothing is "
    "uploaded or added to the catalog. Returns a handle for a local source in an AssemblySpec.",
    input=_import_input(), output=ImportOut, run=import_part, read_only=False, slow=True))
register(Tool(
    name="list_local_parts", title="List your own parts",
    description="The parts imported in this session, with their handles, frames and the "
                "digests of the files they were read from.",
    input=ListLocalInput, output=LocalList, run=list_local_parts))
register(Tool(
    name="dispose_local_part", title="Dispose of a part of your own",
    description="Removes an imported part and its copied files from this session. Models that "
                "use it go stale; artifacts already exported stay.",
    input=DisposeInput, output=Disposed, run=dispose_local_part, read_only=False))


# plan_repair and apply_repair (#250) -------------------------------------------------------------

class PlanOut(Model):
    handle: str | None = Field(description="For apply_repair; None when there is nothing to "
                               "apply yet")
    plan: Any = Field(description="rdsa.repair-plan/1: edits, needs, diff, bindings")
    inspection_status: str


def plan_repair(context: Context, args: Any) -> Envelope:
    from rdsa.repair import plan as make

    found, report = make(context.folders(write=False), args)
    if found is None:
        options = list(report.entry_points)
        if report.needs_choice:
            question = f"{args.path} holds {len(options)} descriptions; which one?"
            return Envelope[PlanOut](status="needs_input", summary=short(question), needs=Needs(
                field="entry", question=question, options=options), result=PlanOut(
                handle=None, plan=None, inspection_status=report.status))
        return Envelope[PlanOut](status="blocked", summary="no expanded URDF to repair here",
                                 diagnostics=[Diagnostic(
                                     code="REPAIR_NO_URDF", entity=args.path,
                                     message="only an expanded URDF can be repaired",
                                     next_action="Expand the xacro yourself and plan again.")],
                                 result=PlanOut(handle=None, plan=None,
                                                inspection_status=report.status))
    handle = context.handles.issue("repair", found, session=context.session,
                                   workspace=context.workspace) if found.edits else None
    first = found.needs[0] if found.needs else None
    needs = Needs(field=first.field, question=first.question, options=list(first.options)) \
        if first else None
    summary = (f"{len(found.edits)} edits, {len(found.needs)} questions, "
               f"{len(found.unaddressed)} findings not addressed; nothing was written")
    status: Status = "needs_input" if not found.edits and found.needs else "ok"
    return Envelope[PlanOut](status=status, summary=short(summary), needs=needs,
                             result=PlanOut(handle=handle, plan=found.model_dump(mode="json"),
                                            inspection_status=report.status))


def apply_repair(context: Context, args: Any) -> Envelope:
    from rdsa.repair import apply

    found = context.handles.resolve(args.plan, "repair", session=context.session,
                                    workspace=context.workspace)
    if args.decision == "reject":
        context.handles.revoke(args.plan)
        result = apply(context.folders(write=False), found, args)
        return Envelope[Any](status="ok", summary="the plan was rejected; nothing was written",
                             result=result)
    workspace = context.folders()
    done = context.repairs.get(found.input, 0)
    result = apply(workspace, found, args, stop_requested(), done)
    context.repairs[found.input] = done + 1
    context.handles.revoke(args.plan)  # a plan is applied once; plan again for more
    residual = [f"{f.code}" for f in (*result.new, *result.remaining)][:3]
    summary = (f"{result.status}: wrote {result.path}; removed {len(result.removed)} findings"
               + (f", still {', '.join(residual)}" if residual else "")
               + ("; runtime checks not run" if result.verification == "incomplete" else ""))
    diagnostics = [Diagnostic(code="REPAIR_INEFFECTIVE", severity="warning",
                              observed=result.not_removed,
                              message="an applied edit did not remove the finding it planned to",
                              next_action="Read the new findings of the copy.")] \
        if result.not_removed else []
    return Envelope[Any](status="ok", summary=short(summary), diagnostics=diagnostics,
                         result=result)


def _repair_models() -> tuple[type[BaseModel], type[BaseModel], type[BaseModel]]:
    from rdsa.repair import ApplyInput, PlanInput, RepairResult

    return PlanInput, ApplyInput, RepairResult


_PLAN_IN, _APPLY_IN, _RESULT = _repair_models()
register(Tool(
    name="plan_repair", title="Plan repairs of a robot description",
    description="Inspects a URDF or package folder under the input folder and proposes exact "
    "edits for what can be repaired without guessing: a missing mesh mapped to the one file "
    "with the same folder and name, or to the file the user names in mappings; an inertial the "
    "user gives in inertials. Everything else is a question (needs) or stays unaddressed. "
    "Returns the plan with its diff, bound to the input digest. Writes nothing.",
    input=_PLAN_IN, output=PlanOut, run=plan_repair, slow=True))
register(Tool(
    name="apply_repair", title="Apply a repair plan to a copy",
    description="WRITES a new folder under the output folder, never the original: with "
    "decision apply, copies the input, makes the chosen edits, inspects the copy again and "
    "compares its links and joints with the original's. A plan whose files changed is stale; "
    "an unplanned difference publishes nothing. Returns removed, remaining and new findings. "
    "decision reject drops the plan.",
    input=_APPLY_IN, output=_RESULT, run=apply_repair, read_only=False, slow=True))


# Components and the lock of a workcell (#320) ---------------------------------------------------

class ComponentOut(Model):
    id: str = Field(description="namespace/name; catalog parts are catalog/<part id>")
    release: str
    revision: str
    type: str
    provider: str
    interfaces: list[str] = Field(default_factory=list)
    frames: dict[str, str] = Field(default_factory=dict)
    dependencies: dict[str, str] = Field(default_factory=dict)
    policy: str = Field(description="redistribution: allowed, blocked or unknown")
    description: str = ""


class ComponentSearch(Model):
    text: str = Field(default="", description="Part of the id or description")
    type: Literal["arm", "end_effector", "base", "adapter", "tool"] | None = None


class ComponentList(Model):
    components: list[ComponentOut]
    providers: list[str]


class WorkcellInput(Model):
    workcell: str = Field(description="Folder with rdsa-components.json, relative to the output "
                          "folder")


class LockInput(WorkcellInput):
    frozen: bool = Field(default=False, description="Check the lock as it is and never choose "
                         "another release (restore); otherwise resolve and write the lock")
    accept_review: bool = Field(default=False, description="Write although a locked release "
                                "changed content; only after the user reviewed it")


class ExplainInput(WorkcellInput):
    component: str


class UpdateInput(WorkcellInput):
    component: str
    constraint: str | None = Field(default=None, description="New constraint, for a component "
                                   "the workcell asks for itself")
    apply: bool = Field(default=False, description="Write the staged lock; otherwise only "
                        "show it")
    accept_review: bool = Field(default=False, description="Apply although an identity "
                                "changes; only after the user reviewed the changes")


class LockOut(Model):
    applied: bool
    digest: str
    packages: dict[str, str] = Field(description="id -> release")
    changes: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    affected_assemblies: list[str] = Field(default_factory=list)
    review_required: bool = False
    inventory: list[dict[str, Any]] = Field(default_factory=list)


class ExplainOut(Model):
    id: str
    release: str
    revision: str
    provider: str
    asked: list[dict[str, Any]]
    dependencies: dict[str, str]
    assemblies: list[str]
    releases_offered: list[str]


def _component_registry(context: Context) -> Any:
    from rdsa.components import CatalogProvider, DirectoryProvider, Registry
    from rdsa.contracts.diagnostics import DiagnosticError

    providers: list[Any] = []
    try:
        providers.append(CatalogProvider(context.service().catalog))
    except DiagnosticError:
        pass  # no catalog: directory registries still work
    providers += [DirectoryProvider(name, path) for name, path in sorted(
        context.components.items())]
    return Registry(providers)


def _workcell(context: Context, relative: str) -> Any:
    from rdsa.components import Workcell
    from rdsa.workspace.roots import WorkspaceError, relative_parts

    workspace = context.folders()
    parts = relative_parts(relative, "workcell")
    folder = workspace.output_root.joinpath(*parts)
    real = folder.resolve()
    if any(p.is_symlink() for p in [folder, *folder.parents] if workspace.output_root in
           p.parents) or (real != workspace.output_root
                          and workspace.output_root not in real.parents):
        raise WorkspaceError("WORKSPACE_LINK_ESCAPES", "the workcell path leaves the output "
                             "folder", entity=relative)
    if not real.is_dir():
        raise WorkspaceError("WORKSPACE_PATH_MISSING", "there is no workcell folder here",
                             entity=relative, next_action="Create it with an "
                             "rdsa-components.json in the output folder.")
    return Workcell(real, _component_registry(context))


def _lock_out(plan: Any, inventory: list[dict[str, Any]] | None = None) -> LockOut:
    return LockOut(applied=plan.applied, digest=plan.lock["digest"],
                   packages={p["id"]: p["release"] for p in plan.lock["packages"]},
                   changes=plan.changes, affected_assemblies=plan.affected_assemblies,
                   review_required=plan.review_required, inventory=inventory or [])


def search_components(context: Context, args: ComponentSearch) -> Envelope:
    from rdsa.components.providers import describe

    registry = _component_registry(context)
    found = [ComponentOut(**describe(c)) for c in registry.search(args.text, args.type)]
    return Envelope[ComponentList](
        status="ok", summary=short(f"{len(found)} components"),
        diagnostics=registry.problems()[:20],
        result=ComponentList(components=found[:200],
                             providers=[p.name for p in registry.providers]))


def lock_components(context: Context, args: LockInput) -> Envelope:
    cell = _workcell(context, args.workcell)
    if args.frozen:
        inventory = cell.restore()
        lock = cell.lock()
        from rdsa.components.workcell import Plan

        plan = Plan(lock, {"added": [], "removed": [], "changed": []}, [], False, False)
        return Envelope[LockOut](status="ok", summary=short(
            f"frozen: {len(inventory)} locked components checked"),
            result=_lock_out(plan, inventory))
    plan = cell.resolve(accept_review=args.accept_review)
    moved = sum(len(v) for v in plan.changes.values())
    return Envelope[LockOut](status="ok", summary=short(
        f"locked {len(plan.lock['packages'])} components; {moved} entries changed"),
        diagnostics=plan.notes[:20], result=_lock_out(plan))


def explain_component(context: Context, args: ExplainInput) -> Envelope:
    found = _workcell(context, args.workcell).explain(args.component)
    return Envelope[ExplainOut](status="ok", summary=short(
        f"{found['id']} {found['release']}: asked for by "
        f"{', '.join(a['requested_by'] for a in found['asked'])}"), result=ExplainOut(**found))


def update_component(context: Context, args: UpdateInput) -> Envelope:
    plan = _workcell(context, args.workcell).update(args.component, args.constraint,
                                                    args.apply, args.accept_review)
    moved = [f"{c['id']} {c['from']} -> {c['to']}" for c in plan.changes["changed"]]
    state = "applied" if plan.applied else "staged, not written"
    return Envelope[LockOut](status="ok", summary=short(
        f"{state}: {'; '.join(moved) or 'nothing changes'}"
        + ("; review required" if plan.review_required else "")),
        diagnostics=plan.notes[:20], result=_lock_out(plan))


register(Tool(
    name="search_components", title="Search components",
    description="Components from the catalog (catalog/<part id>, unversioned) and from the "
    "directory registries the server was started with: newest release of each, its revision, "
    "type, frames, dependencies and redistribution policy.",
    input=ComponentSearch, output=ComponentList, run=search_components))
register(Tool(
    name="lock_components", title="Lock or restore a workcell's components",
    description="Resolve the components a workcell asks for (rdsa-components.json under the "
    "output folder) and write rdsa-components.lock, keeping locked releases where they still "
    "fit; or, with frozen, check every locked release and refuse a missing or changed one "
    "instead of choosing another. Conflicts and cycles list every requester and chain.",
    input=LockInput, output=LockOut, run=lock_components, read_only=False))
register(Tool(
    name="explain_component", title="Explain a locked component",
    description="Why a component is in a workcell's lock: who asked for it with which "
    "constraint, the chain from the workcell, and which assemblies use it.",
    input=ExplainInput, output=ExplainOut, run=explain_component))
register(Tool(
    name="update_component", title="Update one component",
    description="Stage moving one locked component (and only what that needs): added, "
    "removed and changed entries and the assemblies affected. Writes only with apply; an "
    "identity change (same release, other content, or other type, frames or interfaces) "
    "also needs accept_review after the user reviewed it.",
    input=UpdateInput, output=LockOut, run=update_component, read_only=False))


# readiness_matrix (#331) -----------------------------------------------------------------------

class ReadinessInput(Model):
    target: str = Field(max_length=60, description="Such as ros2_description, mjcf, usd_stage "
                        "or isaac_sim")
    reports: list[str] = Field(default_factory=list, max_length=20, description="Report JSON "
                               "files relative to the input folder: VerificationReport, "
                               "DoctorReport, physical audit or runtime gate report")
    features: list[str] = Field(default_factory=list, max_length=10,
                                description="Features of the model, such as gripper")
    artifact: str | None = Field(default=None, description="The current export, relative to "
                                 "the output folder: evidence about other bytes is stale")
    subjects: list[str] = Field(default_factory=list, max_length=20,
                                description="Other current digests, such as an input_digest")
    options: dict[str, Any] | None = Field(default=None, description="The current export "
                                           "options of target")
    runtimes: dict[str, str] = Field(default_factory=dict, description="Runtime versions "
                                     "installed now")


def readiness_matrix(context: Context, args: ReadinessInput) -> Envelope:
    import json

    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.contracts.evidence import digest_of, identify
    from rdsa.readiness.matrix import Current, from_reports
    from rdsa.workspace.roots import relative_parts

    workspace = context.folders(write=False) if args.reports else None
    reports = []
    for name in args.reports:
        path = workspace.input_path(name)  # type: ignore[union-attr]
        try:
            reports.append((name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as error:
            raise DiagnosticError([Diagnostic(
                code="READINESS_REPORT_INVALID", category="input", entity=name,
                message=f"the report cannot be read as JSON: {type(error).__name__}",
                next_action="Give the JSON file a tool or CLI of RDSA wrote.")]) from error
    subjects = list(args.subjects)
    if args.artifact:
        path = context.folders().output_root.joinpath(*relative_parts(args.artifact,
                                                                      "artifact"))
        if path.is_symlink() or not path.exists():
            raise DiagnosticError([Diagnostic(
                code="ARTIFACT_NOT_FOUND", entity=args.artifact,
                message="nothing is at this path in the output folder",
                next_action="Give the path export_model reported.")])
        subjects.append(identify(path).digest)
    current = Current(subjects=tuple(subjects), runtimes=args.runtimes,
                      options_sha256={args.target: digest_of(args.options)}
                      if args.options is not None else {})
    matrix = from_reports(args.target, reports, args.features, current)
    counts: dict[str, int] = {}
    for row in matrix.rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    summary = f"{matrix.target}: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    return Envelope[Matrix](status="ok", summary=short(summary), result=matrix)


register(Tool(
    name="readiness_matrix", title="What the reports support, per capability",
    description="Projects stored reports (VerificationReport, DoctorReport, physical audit, "
    "runtime gate) for one target into a matrix: geometry, kinematics, planning inputs, "
    "passive and driven dynamics, runtime execution, paired runtimes and gripper motion, each "
    "pass, fail, unknown, not_run or inapplicable, with its scope, what it does not claim, the "
    "exact evidence and its freshness against the current artifact. Runs nothing.",
    input=ReadinessInput, output=Matrix, run=readiness_matrix))


# Tools of other modules, which register themselves with the tools above: the verification jobs
# outside this process (#269: list_runners and the job tools), the authoring tools (#298), the
# axis suggestions (#309), the Robot Designer change files (#304) and check_export (#470).

from . import authoring_tools as _authoring_tools  # noqa: E402,F401
from . import axis_tools as _axis_tools  # noqa: E402,F401
from . import build_tool as _build_tool  # noqa: E402,F401
from . import datasheet_tools as _datasheet_tools  # noqa: E402,F401
from . import exchange_tools as _exchange_tools  # noqa: E402,F401
from . import jobs as _jobs  # noqa: E402,F401
from . import proxy_tools as _proxy_tools  # noqa: E402,F401
from . import target_tools as _target_tools  # noqa: E402,F401
