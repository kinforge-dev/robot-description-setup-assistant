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
import os
import shutil
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from rdsa.cancel import run_with_stop, stop_requested  # noqa: F401  (re-exported)
from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.evidence import VerificationReport
from rdsa.inspection.report import InspectionReport
from rdsa.service.artifacts import ArtifactOut, ExportInput, VerifyInput
from rdsa.service.parts import DescribeQuery, Description, PartQuery, SearchResult
from rdsa.service.resolved import ResolveInput, Summary
from rdsa.service.resolved import summary as summarize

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
    privacy: Any = None  # rdsa.privacy.DisclosurePolicy: what a reply may hold (#319)
    offline: Path | None = None  # a bundle of rdsa.offline for build and runtime (#322)
    _service: Any = None
    _catalog_error: Diagnostic | None = None

    def __post_init__(self) -> None:
        if self.handles is None:
            from rdsa.workspace.handles import HandleRegistry

            self.handles = HandleRegistry(ttl_s=HANDLE_TTL_S)
        if self.privacy is None:
            from rdsa.privacy import DisclosurePolicy, local_roots

            self.privacy = DisclosurePolicy(roots=local_roots(self.inputs, self.outputs),
                                            salt=self.session)

    @property
    def workspace(self) -> str:
        return str(self.outputs) if self.outputs else "read-only"

    def folders(self, write: bool = True) -> Any:
        """rdsa.workspace.Workspace of the input and output folders; exports need one."""
        import tempfile

        from rdsa.contracts.diagnostics import DiagnosticError
        from rdsa.workspace.roots import Workspace

        if not write:
            if self.inputs is None:
                raise DiagnosticError([Diagnostic(
                    code="WORKSPACE_NO_INPUT", message="this server was started without an "
                    "input folder, so it reads no files of yours",
                    next_action="Restart rdsa-mcp with --input <folder> holding the files.")])
            return Workspace(self.inputs, self.outputs or Path(
                tempfile.mkdtemp(prefix="rdsa-mcp-scratch-")))
        if self.outputs is None:
            raise DiagnosticError([Diagnostic(
                code="WORKSPACE_READ_ONLY", message="this server was started without an output "
                "folder, so it writes nothing",
                next_action="Restart rdsa-mcp with --output <folder>.")])
        if self.inputs is None:  # nothing to read: an empty folder of its own
            self.inputs = Path(tempfile.mkdtemp(prefix="rdsa-mcp-input-"))
        return Workspace(self.inputs, self.outputs)

    def resolution(self, handle: str) -> Any:
        """The resolution behind a handle of this session, checked again: a mesh or source
        commit that changed since gives HANDLE_STALE, and the handle is dropped."""
        from rdsa.contracts.diagnostics import DiagnosticError

        found = self.handles.resolve(handle, "model", session=self.session,
                                     workspace=self.workspace)
        changed = self.service().recheck(found)
        if changed:
            self.handles.revoke(handle)
            raise DiagnosticError(changed)
        return found

    def service(self) -> Any:
        """rdsa.service.Service, or a DiagnosticError that says why there is no catalog."""
        from rdsa.contracts.diagnostics import DiagnosticError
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
                                "rdsa-mcp with --catalog-file; inspection works without it.")
            else:
                self._service = Service(catalog, targets=self.registry,
                                        sources=_quiet("source_of"),
                                        licenses=_quiet("license_of"))
                if self.expand:
                    self._service.expand = self.expand
        if self._service is None:
            assert self._catalog_error is not None
            raise DiagnosticError([self._catalog_error])
        return self._service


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
    pass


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
    readable: list[str]
    targets: list[dict[str, Any]]
    workspace: WorkspaceState
    tools: list[str]
    execution: ExecutionState | None = None  # (#319)
    privacy: dict[str, Any] | None = None  # levels, grants, account and telemetry (#319)


def get_capabilities(context: Context, _args: CapabilitiesInput) -> Envelope:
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
        missing += error.diagnostics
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
    for target in targets:
        for problem in target["export"]["missing"]:
            missing.append(Diagnostic.model_validate(problem))
    workspace = WorkspaceState(
        inputs=str(context.inputs) if context.inputs else None,
        outputs=str(context.outputs) if context.outputs else None,
        writable=context.outputs is not None)
    if context.outputs is None:
        missing.append(Diagnostic(
            code="WORKSPACE_READ_ONLY", severity="info", category="policy",
            message="no output folder was given, so nothing can be exported",
            next_action="Start rdsa-mcp with --output <folder> to allow exports there."))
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
    result = Capabilities(
        server={"name": SERVER, "version": VERSION, "session": context.session},
        catalog=catalog, ros=ros,
        readable=["assembly-spec 1.x", "assembly.json 1", "URDF", "ROS 2 package folder"],
        targets=targets, workspace=workspace, tools=sorted(TOOLS), execution=execution,
        privacy=privacy)
    summary = (f"{catalog.parts} catalog parts" if catalog.available else "no catalog") + \
        f", ROS {ros.distro or 'not sourced'}, {len(targets)} targets, " + \
        ("exports allowed" if workspace.writable else "read-only")
    return Envelope[Capabilities](status="ok", summary=short(summary), diagnostics=missing,
                                  result=result)


TOOLS: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    if tool.name in TOOLS:
        raise ValueError(f"the tool {tool.name} is registered already")
    TOOLS[tool.name] = tool
    return tool


register(Tool(
    name="get_capabilities", title="What RDSA can do here",
    description="List the catalog, the sourced ROS 2 distribution, the formats RDSA reads, the "
                "targets it can write and verify, the workspace folders and what is missing. "
                "Starts no simulator and scans no folders. Call it first.",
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


# resolve_assembly (#243) -----------------------------------------------------------------------



def resolve_assembly(context: Context, args: ResolveInput) -> Envelope:
    from rdsa.contracts.diagnostics import Check, DiagnosticError
    from rdsa.rules.payload import Question, meaning_of

    spec = dict(args.spec)
    if args.payload_kg is not None:
        meant = meaning_of(args.payload_kg, args.payload_meaning)
        if isinstance(meant, Question):
            return Envelope[Summary](
                status="needs_input", summary=short(meant.question),
                needs=Needs(field=meant.field, question=meant.question,
                            options=list(meant.options)))
        task = dict(spec.get("task") or {})
        for key, value in meant.items():
            if task.get(key) not in (None, value):
                raise DiagnosticError([Diagnostic(
                    code="TASK_CONFLICT", path=f"task.{key}", observed=value,
                    expected=task[key], message=f"payload_kg says {key} {value:g}, the spec's "
                    f"task says {task[key]}", next_action="Keep one of them.")])
            task[key] = value
        spec["task"] = task
    service = context.service()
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
    from rdsa.service.artifacts import answer, export, request_key

    workspace = context.folders()
    resolution = context.resolution(args.model)
    name_hint = args.output_name
    service = context.service()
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
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.service.artifacts import NETWORK_LEVELS, verify

    offline = False
    if args.level in NETWORK_LEVELS:  # the operator's permissions, not the model's (#319, #322)
        operation = f"verify_artifact {args.level}"
        if args.allow_network:
            context.privacy.authorize_network(operation)
        context.privacy.authorize_execution(operation)
        offline = context.offline is not None
    if args.artifact:
        artifact = context.handles.resolve(args.artifact, "artifact", session=context.session,
                                           workspace=context.workspace)
    elif args.path and args.expected_digest and args.target:
        artifact = _retained(context, args)
    else:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="artifact",
            message="give an artifact handle, or path, expected_digest and target",
            next_action="Use the handle export_model gave; after a restart, the path and digest "
                        "it reported.")])
    if offline:  # every pin must be in the bundle first: there is no network fallback
        _offline_ready(context, artifact.path)
    found = verify(context.service().targets, artifact, args.level, args.allow_network,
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
    registry = context.service().targets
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
    "The same request again returns the same artifact.",
    input=ExportInput, output=ArtifactOut, run=export_model, read_only=False, slow=True))
register(Tool(
    name="verify_artifact", title="Verify an exported artifact",
    description="Runs one level of the target's checks on the artifact's bytes as they are now "
    "and returns a new VerificationReport bound to their digest. Writes only in a temporary "
    "folder. generated and static read files; build and runtime fetch the pinned sources and "
    "run colcon and the launch file: they need a server started with --allow-build, and "
    "either allow_network on a server started with --allow-network (NETWORK_DISABLED "
    "otherwise), or a server with --offline-bundle, whose preflight must pass first "
    "(OFFLINE_PREFLIGHT_FAILED, never a download). A missing runtime gives not_run, "
    "changed bytes ARTIFACT_CHANGED.",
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
