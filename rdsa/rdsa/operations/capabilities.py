"""get_capabilities (#240): what this installation offers and what works here.

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

import importlib.util
import os
import shutil
from typing import Any

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    OPERATIONS,
    VERSION,
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

SERVER = "rdsa"
Tool = Operation
TOOLS = OPERATIONS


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


class SourceState(Model):
    """One kind of instance source of an AssemblySpec and what it needs here (#469)."""
    kind: str  # local or catalog
    available: bool
    needs: str
    reason: str | None = None  # why it is not available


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
    sources: list[SourceState] = []  # each instance source and whether it works here (#469)
    adapters: list[dict[str, Any]] = []  # installed target adapters: enabled, disabled or
    # refused, and why (#478)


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

    missing: list[Diagnostic] = []
    try:
        service = context.service()
        parts = list(service.catalog.parts)
        catalog = CatalogState(available=True, parts=len(parts),
                               revision=service.catalog_revision,
                               source=getattr(service.catalog, "source", "installed packages"))
        unavailable = None
    except DiagnosticError as error:
        # Not an error here: only catalog parts need it, the authoring route does not (#483).
        missing += [d.model_copy(update={"severity": "warning"}) for d in error.diagnostics]
        catalog = CatalogState(available=False, source="none")
        unavailable = error.diagnostics[0].message if error.diagnostics else "not loaded"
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
        workspace=workspace, tools=sorted(set(TOOLS) - context.hidden), execution=execution,
        privacy=privacy,
        geometry=[r.model_dump(mode="json") if args.detail else
                  {k: v for k, v in r.model_dump(mode="json").items() if k != "operations"}
                  for r in geometry_readers()],
        adapters=[a.summary() for a in getattr(context.registry, "adapters", ())],
        sources=[SourceState(
            kind="local", available=context.inputs is not None or context.outputs is not None,
            needs="an output folder for drafts, or an input folder for import_part; no ROS "
                  "and no catalog", reason=None if context.inputs or context.outputs else
            "this server has neither an input nor an output folder"),
            SourceState(kind="catalog", available=catalog.available,
                        needs="a catalog file (--catalog-file) or a sourced ROS 2 workspace "
                              "with the robot packages, and xacro", reason=unavailable)])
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


register(Tool(
    name="get_capabilities", title="What RDSA can do here",
    description="List the catalog, the sourced ROS 2 distribution, the formats RDSA reads, the "
                "targets it can write and verify, the workspace folders, what works here (works) "
                "and what is missing. Optional runtimes one target needs are warnings on that "
                "target. Starts no simulator and scans no folders. Call it first.",
    input=CapabilitiesInput, output=Capabilities, run=get_capabilities))
