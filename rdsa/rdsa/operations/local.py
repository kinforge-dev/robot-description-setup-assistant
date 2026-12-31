"""import_part, list_local_parts, dispose_local_part (#249), plan_repair and apply_repair (#250).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from rdsa.cancel import stop_requested
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    Envelope,
    Model,
    Needs,
    Operation,
    Status,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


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
