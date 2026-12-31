"""search_components, lock_components, explain_component and update_component (#320).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.operations import (
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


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
