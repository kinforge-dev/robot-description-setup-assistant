"""Operations on drafts of robot definitions (#298): inspect geometry, create, open and edit a
draft, ask what it lacks, finalize it into a local part. See rdsa.authoring.drafts.

Results carry ids, revisions, paths and questions, never model contents or file bytes.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import Envelope, Model, Needs, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.session import Context

MEMORY_RETRIES = 8  # meshes left out before the inspection itself is refused (#333)
PROFILE = Literal["kinematic", "geometry", "urdf", "planning", "dynamic"]


def _store(context: Context, write: bool) -> Any:
    from rdsa.project.store import ProjectStore

    return ProjectStore(context.folders(write=True) if write else _read_only(context))


def _read_only(context: Context) -> Any:
    """A workspace that reads the output folder's projects, and writes nothing."""
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.workspace.roots import Workspace

    if context.outputs is None:
        raise DiagnosticError([Diagnostic(
            code="WORKSPACE_READ_ONLY", message="this server has no output folder, so it keeps "
            "no drafts", next_action="Restart rdsa-mcp with --output <folder>.")])
    return Workspace(context.inputs or context.outputs, context.outputs)


# inspect_geometry ------------------------------------------------------------------------------

class GeometryInput(Model):
    folder: str = Field(default=".", description="Input-relative folder of the mesh files")


class MeshOut(Model):
    """What inventory measured (#503), in the file's own numbers, before any unit."""
    bounds_min: tuple[float, float, float] | None = None
    bounds_max: tuple[float, float, float] | None = None
    triangles: int
    bodies: int | None = None
    watertight: str = Field(description="pass, fail or not_run")


class AssetOut(Model):
    path: str
    size: int
    sha256: str
    kind: str
    metres_per_unit: float | None = Field(description="From the file (COLLADA); else ask")
    mesh: MeshOut | None = Field(default=None, description="Bounds in the file's numbers (times "
                                 "the unit for metres), triangles, bodies and watertight")


class GeometryOut(Model):
    folder: str
    digest: str
    assets: list[AssetOut]


def _mesh(found: Any) -> MeshOut | None:
    if found is None:
        return None
    box = found.bounds
    return MeshOut(bounds_min=box.min if box else None, bounds_max=box.max if box else None,
                   triangles=found.triangles, bodies=found.bodies, watertight=found.watertight)


def inspect_geometry(context: Context, args: GeometryInput) -> Envelope:
    from rdsa import memory_guard
    from rdsa.geometry.ingest import inventory

    workspace = context.folders(write=False)
    # In a watched worker (#333): a mesh that does not fit in memory is left out with
    # MEMORY_LIMIT_REACHED and the rest is read again without it, so the answer lists every
    # file and the service and its open drafts carry on.
    skipped: list[Diagnostic] = []
    while True:
        left_out = [d.entity or "" for d in skipped]

        def work(progress: Callable[[str], None], skip: list[str] = left_out) -> Any:
            return inventory(workspace, args.folder, progress=progress, skip=skip)

        try:
            found = memory_guard.run(work, what=f"inspecting {args.folder}")
            break
        except DiagnosticError as error:
            first = error.diagnostics[0]
            if first.code != "MEMORY_LIMIT_REACHED" or first.entity in left_out or \
                    len(skipped) >= MEMORY_RETRIES or first.entity == f"inspecting {args.folder}":
                raise
            skipped.append(first.model_copy(update={
                "severity": "warning", "message": f"{first.entity} was left out: reading it "
                f"needed more than the memory RDSA may use here "
                f"({(first.expected or 0) / 2**20:.0f} MB). The other files were read."}))
    out = GeometryOut(folder=found.folder, digest=found.digest, assets=[
        AssetOut(path=a.path, size=a.size, sha256=a.sha256, kind=a.kind,
                 metres_per_unit=a.file_metres_per_unit, mesh=_mesh(a.measurement))
        for a in found.assets])
    meshes = [a for a in found.assets if a.kind == "mesh"]
    return Envelope[GeometryOut](status="ok", summary=short(
        f"{len(meshes)} meshes in {found.folder}: " + ", ".join(a.path for a in meshes[:8])),
        diagnostics=[*skipped, *found.diagnostics], result=out)


register(Tool(
    name="inspect_geometry", title="List the mesh files of a folder",
    description="READS ONLY: every file under an input folder with its size and SHA-256, and "
    "for each mesh its bounds in the file's own numbers, triangles, bodies and whether it is "
    "watertight. STL and OBJ have no unit: a definition must say mm, m, cm or in for each.",
    input=GeometryInput, output=GeometryOut, run=inspect_geometry, slow=True))


# Drafts ----------------------------------------------------------------------------------------

class DraftOut(Model):
    project: str
    revision: int
    components: list[str]
    changed: list[str] = Field(default_factory=list, description="Entity paths written")
    reused: bool = Field(default=False, description="An identical retry: nothing new was saved")


class FrameOut(Model):
    id: str = Field(description="A link id, or the id of a named frame such as tcp or pad_left")
    kind: Literal["link", "frame"]
    link: str = Field(description="The link the frame is on; for a link, itself")
    translation_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float]


class GenerateOut(DraftOut):
    frames: list[FrameOut] = Field(default_factory=list, description=(
        "Where each link frame and named frame of the new component is, in its root link's "
        "frame with every joint at zero. Mesh and inertial origins are given in the link "
        "frame, so this is where a mesh drawn in the root frame needs its origin."))


def _frames(definition: Any) -> list[FrameOut]:
    """Read from the definition itself (#502), so nothing is guessed."""
    from rdsa.authoring import frames as F
    from rdsa.contracts.diagnostics import DiagnosticError

    try:
        poses = F.link_poses(definition)
    except DiagnosticError:
        return []
    def frame(id: str, kind: Any, link: str, pose: Any) -> FrameOut:
        found = F.to_transform(pose, digits=12)
        return FrameOut(id=id, kind=kind, link=link, translation_m=found.translation_m,
                        rpy_rad=found.rpy_rad or (0.0, 0.0, 0.0))

    out = [frame(link.id, "link", link.id, poses[link.id]) for link in definition.links]
    out += [frame(item.id, "frame", item.link, F.frame_pose(definition, item.id, poses=poses))
            for item in definition.frames if item.transform is not None and item.link in poses]
    return out


class CreateInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    id: str = Field(description="Project id: lower case letters, digits and _")
    title: str = ""


def create_draft(context: Context, args: CreateInput) -> Envelope:
    store = _store(context, write=True)
    opened = store.create(args.project, args.id, args.title, message="new draft")
    return Envelope[DraftOut](status="ok", summary=short(
        f"draft {args.project} at revision {opened.revision}"),
        result=DraftOut(project=args.project, revision=opened.revision, components=[]))


class OpenInput(Model):
    project: str


def open_draft(context: Context, args: OpenInput) -> Envelope:
    opened = _store(context, write=False).open(args.project)
    components = sorted(opened.head.components)
    return Envelope[DraftOut](status="ok", summary=short(
        f"{args.project} revision {opened.revision}: {', '.join(components) or 'empty'}"),
        diagnostics=list(opened.diagnostics),
        result=DraftOut(project=args.project, revision=opened.revision, components=components))


# The shapes of the values agents set most, from rdsa.contracts.definition (#503).
VALUE_SHAPES = (
    "The new value. <component>/links/<link>/geometry takes a list of {id, role: visual | "
    "collision | both, shape: mesh, mesh: {path from the folder finalize_draft is given, "
    "unit: m | mm | cm | in}, origin: {translation_m: [x, y, z], rpy_rad: [r, p, y]}}; box, "
    "cylinder and sphere take size_m, radius_m and length_m instead of mesh. "
    "<component>/links/<link>/inertial takes {mass_kg, center_of_mass: {translation_m, "
    "rpy_rad}, inertia: {ixx, ixy, ixz, iyy, iyz, izz} in kg m^2 about the centre of mass}. "
    "Origins are in the link frame that draft_generate's frames give. To give one in another "
    "frame of the same link, such as dh_3, add in_frame: \"dh_3\" to the geometry entry or "
    "the inertial; RDSA writes it in the link frame. A frame or link on another link of the "
    "component, such as the palm for a finger, also needs at_zero: true, which says the data "
    "was drawn with every joint at zero. See question:mesh_frame.")


class EditIn(Model):
    op: Literal["create", "set", "add", "remove"]
    path: str = Field(description="<component>/<collection>/<id>/<field>..., ids not positions")
    value: Any = Field(default=None, description=VALUE_SHAPES)
    unit: str | None = Field(default=None, description="Of a number value: mm, deg, ...")


class EditInput(Model):
    project: str
    expected_revision: int = Field(description="The revision these edits start from")
    edits: list[EditIn] = Field(min_length=1, max_length=200)
    idempotency_key: str | None = Field(default=None, description="Same key and request: the "
                                        "first answer again; same key, other request: refused")


IDENTITY = {"translation_m": [0.0, 0.0, 0.0], "rpy_rad": [0.0, 0.0, 0.0]}


def _framed(value: Any) -> bool:
    items = value if isinstance(value, list) else [value]
    return any(isinstance(item, dict) and "in_frame" in item for item in items)


def _placed(definition: Any, link: str, key: str, item: Any) -> Any:
    from rdsa.authoring import frames as F
    from rdsa.contracts.spec import Transform

    if not isinstance(item, dict) or "in_frame" not in item:
        return item
    item = dict(item)
    frame = item.pop("in_frame")
    at_zero = bool(item.pop("at_zero", False))
    given = Transform(**(item.get(key) or IDENTITY))
    item[key] = F.in_link_frame(definition, link, frame, given, at_zero).model_dump(
        exclude_none=True)
    return item


def _in_link_frames(components: Any, edits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Origins given in a named frame of their link, written in the link frame (#505). Every
    problem of the batch is reported at once (#530), so one call answers them all."""
    import re
    from functools import partial

    from rdsa.contracts.diagnostics import DiagnosticError

    out, problems = [], []
    for i, edit in enumerate(edits):
        value = edit.get("value")
        if not _framed(value):
            out.append(edit)
            continue
        found = re.fullmatch(r"([^/]+)/links/([^/]+)/(geometry|inertial)", edit["path"])
        if found is None or found.group(1) not in components:
            problems.append(Diagnostic(
                code="ARGUMENT_INVALID", path=f"edits.{i}.value.in_frame",
                message="in_frame is read in a value set at <component>/links/<link>/geometry "
                "or /inertial of a component the draft has",
                next_action="Move in_frame there, or give the origin in the link frame."))
            continue
        component, link, field = found.groups()
        key = "origin" if field == "geometry" else "center_of_mass"
        place = partial(_placed, components[component], link, key)
        try:
            out.append({**edit, "value": [place(v) for v in value] if isinstance(value, list)
                        else place(value)})
        except DiagnosticError as error:
            problems += [d.model_copy(update={"path": f"{edit['path']}.{d.path or 'in_frame'}"})
                         for d in error.diagnostics]
    if problems:
        raise DiagnosticError(problems)
    return out


def edit_draft(context: Context, args: EditInput) -> Envelope:
    from rdsa.authoring import drafts

    store = _store(context, write=True)
    edits = [e.model_dump() for e in args.edits]
    if any(_framed(e.get("value")) for e in edits):
        edits = _in_link_frames(store.open(args.project).head.components, edits)
    applied = drafts.edit(store, args.project, args.expected_revision,
                          [drafts.Edit(**e) for e in edits], key=args.idempotency_key)
    return Envelope[DraftOut](status="ok", summary=short(
        f"revision {applied.revision}: {len(applied.changed)} paths"
        + (" (an identical retry)" if applied.reused else "")),
        diagnostics=list(applied.warnings), result=DraftOut(
            project=args.project, revision=applied.revision,
            components=list(applied.components), changed=list(applied.changed),
            reused=applied.reused))


class QuestionsInput(Model):
    project: str
    component: str
    profile: PROFILE = "urdf"
    expected_revision: int | None = Field(default=None, ge=1, description="The revision you "
                                          "reviewed; another one is PROJECT_REVISION_CONFLICT")


class QuestionsOut(Model):
    project: str
    component: str
    profile: str
    revision: int
    open: int = Field(description="How many questions are open; the first is in needs")


def draft_questions(context: Context, args: QuestionsInput) -> Envelope:
    from rdsa.authoring import drafts

    store = _store(context, write=False)
    opened = drafts.snapshot(store, args.project, args.expected_revision)  # one revision (#449)
    found = drafts.questions(store, args.project, args.component, args.profile, opened)
    out = QuestionsOut(project=args.project, component=args.component, profile=args.profile,
                       revision=opened.revision, open=len(found))
    if not found:
        return Envelope[QuestionsOut](status="ok", summary=short(
            f"{args.component} has every fact {args.profile} needs"), result=out)
    first = found[0]
    return Envelope[QuestionsOut](
        status="needs_input", summary=short(f"{len(found)} open: {first.message}"),
        needs=Needs(field=first.path or args.component, question=first.message,
                    options=[str(o) for o in first.expected] if isinstance(
                        first.expected, list) else []),
        diagnostics=found, result=out)


class FinalizeInput(Model):
    project: str
    component: str
    profile: Literal["urdf", "planning", "dynamic"] = "urdf"
    folder: str = Field(default=".", description="Input-relative folder the mesh paths start in")
    expected_revision: int | None = Field(
        default=None, ge=1, description="The revision you reviewed. Another one is "
        "PROJECT_REVISION_CONFLICT and nothing is approved; omitted, the newest is approved "
        "and the answer names it")
    approval: str | None = Field(
        default=None, description="The id of an approval stored earlier (finalize_draft's or "
        "list_approvals' answer): the part of exactly that approved revision again, for "
        "example after a restart. Its revision and files are checked first; component and "
        "profile must match it")


class FinalizeOut(Model):
    handle: str = Field(description="For a local source in an AssemblySpec")
    identity: str
    profile: str
    revision: int
    approval: str | None = Field(default=None, description="The stored approval's id: the "
                                 "snapshot of the revision, component, profile and asset bytes "
                                 "approved. The same content gives the same id anywhere")
    current: bool | None = Field(default=None, description="False when the approval named was "
                                 "made at an older revision than the newest")


def _approved_already(context: Context, component: Any, folder: str) -> str | None:
    """The handle of a part this session added from the same component, folder and unchanged
    files, if its handle still works. Another component of that id stays a name conflict."""
    from rdsa.local.authored import recheck
    from rdsa.workspace.errors import WorkspaceError

    for handle, part in context.local.items():
        authored = getattr(part, "authored", None)
        if authored is None or part.input != folder \
                or authored.component.identity != component.identity:
            continue
        try:
            context.handles.resolve(handle, "local", session=context.session,
                                    workspace=context.workspace)
        except WorkspaceError:
            continue
        if not recheck(part, context.folders(write=True)):
            return handle
    return None


def finalize_draft(context: Context, args: FinalizeInput) -> Envelope:
    from rdsa.authoring import drafts
    from rdsa.local.authored import add_component
    from rdsa.project import approval as approvals

    store = _store(context, write=True)
    opened = drafts.snapshot(store, args.project, args.expected_revision)  # one revision (#449)
    newest, head = opened.revision, opened.head
    snap = None
    if args.approval is not None:  # the approved revision again, as stored (#466)
        snap = approvals.find(store, args.project, args.approval)
        if (snap.component, snap.profile) != (args.component, args.profile):
            from rdsa.contracts.diagnostics import DiagnosticError

            raise DiagnosticError([Diagnostic(
                code="APPROVAL_SNAPSHOT_MISMATCH", path="approval", entity=args.approval,
                expected=f"{snap.component} for {snap.profile}",
                observed=f"{args.component} for {args.profile}",
                message="the approval is of another component or profile",
                next_action="Give the component and profile the approval names.")])
        opened = approvals.reopen(store, args.project, snap, opened)
    revision = opened.revision
    component = drafts.finalize(store, args.project, args.component, args.profile, opened)
    # Still current: the newest revision holds the same component and asset bytes.
    current = snap is None or approvals.state(snap, head)[0]

    def stored(handle: str) -> str:  # after the part was added: a failed add approves nothing
        part = context.local.get(handle)
        inputs = {f.path: f.sha256 for f in part.files if f.role == "mesh"} if part else {}
        if snap is not None:
            changed = approvals.changed_inputs(snap, inputs)
            if changed:
                from rdsa.contracts.diagnostics import DiagnosticError

                raise DiagnosticError(changed)
            return snap.id
        return approvals.record(store, args.project, opened, args.component,
                                component.identity, args.profile, inputs)[0].id

    same = _approved_already(context, component, args.folder)
    if same is not None:  # asked again: the same part, not a name conflict (#499)
        return Envelope[FinalizeOut](status="ok", summary=short(
            f"{args.component} was approved already for {args.profile} at revision "
            f"{revision}; handle {same}"),
            result=FinalizeOut(handle=same, identity=component.identity, profile=args.profile,
                               revision=revision, approval=stored(same), current=current))
    handle = context.handles.issue("local", component.identity, session=context.session,
                                   workspace=context.workspace)
    try:
        add_component(context.folders(write=True), component, args.folder, context.local,
                      handle, derived=lambda path: store.blob(args.project, path))
        approved = stored(handle)
    except BaseException:
        context.handles.revoke(handle)
        context.local.dispose(handle)
        raise
    return Envelope[FinalizeOut](status="ok", summary=short(
        f"{args.component} approved for {args.profile} at revision {revision}; handle {handle}"
        + ("" if revision == newest else f" (the newest revision is {newest}"
           + ("" if current else ", which changed it") + ")")),
        result=FinalizeOut(handle=handle, identity=component.identity, profile=args.profile,
                           revision=revision, approval=approved, current=current))


class ApprovalsInput(Model):
    project: str
    component: str | None = Field(default=None, description="Only this component's approvals")


class ApprovalOut(Model):
    id: str
    component: str
    profile: str
    revision: int
    current: bool = Field(description="The newest revision still holds this component and "
                          "these asset bytes")
    reason: Literal["component_changed", "component_removed", "asset_changed"] | None = None
    approved_at: str


class ApprovalsOut(Model):
    project: str
    revision: int = Field(description="The newest revision, which current is judged against")
    approvals: list[ApprovalOut]


def list_approvals(context: Context, args: ApprovalsInput) -> Envelope:
    from rdsa.project import approval as approvals

    store = _store(context, write=False)
    opened = store.open(args.project)
    found, problems = approvals.approvals(store, args.project, opened)
    out = [ApprovalOut(id=a.id, component=a.snapshot.component, profile=a.snapshot.profile,
                       revision=a.snapshot.revision, current=a.current, reason=a.reason,
                       approved_at=a.approved_at)
           for a in found if args.component in (None, a.snapshot.component)]
    current = sum(a.current for a in out)
    return Envelope[ApprovalsOut](status="ok", summary=short(
        f"{len(out)} approvals of {args.project}, {current} current at revision "
        f"{opened.revision}"), diagnostics=problems,
        result=ApprovalsOut(project=args.project, revision=opened.revision, approvals=out))


register(Tool(
    name="create_draft", title="Start a draft robot", description="WRITES a new project "
    "folder under the output folder, with no component yet.", input=CreateInput,
    output=DraftOut, run=create_draft, read_only=False))
register(Tool(
    name="open_draft", title="Open a saved draft", description="READS ONLY: the newest valid "
    "revision of a draft and its component ids. Opens only the project named.",
    input=OpenInput, output=DraftOut, run=open_draft))
register(Tool(
    name="edit_draft", title="Edit a draft in one checked batch", description="WRITES one new "
    "revision: create, set, add or remove by entity path. All edits or none; a newer revision "
    "than expected_revision is a conflict. Returns the changed paths, not the model.",
    input=EditInput, output=DraftOut, run=edit_draft, read_only=False))
register(Tool(
    name="draft_questions", title="Ask what a draft still lacks", description="READS ONLY: the "
    "facts a profile still needs, as needs_input with the first question and the path to set.",
    input=QuestionsInput, output=QuestionsOut, run=draft_questions))
register(Tool(
    name="finalize_draft", title="Approve a draft component", description="Approves a "
    "component that has every fact the profile needs, at one revision (give expected_revision "
    "to pin the one you reviewed), and adds it as a part of your own: the "
    "handle goes in an AssemblySpec as {\"kind\": \"local\", \"handle\": ...}. WRITES an "
    "approval record to the project (list_approvals); approving the same content again "
    "writes none.",
    input=FinalizeInput, output=FinalizeOut, run=finalize_draft, read_only=False, slow=True))
register(Tool(
    name="list_approvals", title="List a draft's approvals", description="READS ONLY: every "
    "approval stored in the project, with the revision, component and profile it covers and "
    "whether the newest revision still holds the same component and asset bytes (current). "
    "Give an id to finalize_draft's approval to get the part of that approved revision again "
    "after a restart.", input=ApprovalsInput, output=ApprovalsOut, run=list_approvals))


# draft_generate (#300): a component from a DH table or gripper parameters -----------------------

class Placement(Model):
    translation_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float]


class GenerateInput(Model):
    project: str
    expected_revision: int
    id: str = Field(description="Component id")
    generator: Literal["dh_table", "parallel_jaws", "fixed_body"] = Field(description=(
        "fixed_body: one link named as the component, with no joint, such as a pedestal under "
        "the arm; it needs top and no file"))
    file: str | None = Field(default=None, description="Input-relative CSV (dh_table) or "
                             "YAML/JSON parameters (parallel_jaws: closed_gap_m, open_gap_m, "
                             "pad_height_m, palm_to_tcp, ...); None for fixed_body")
    base: Placement | None = Field(default=None, description="dh_table: mount to joint 1's frame")
    tool: Placement | None = Field(default=None, description="dh_table: flange to tool point")
    flange: Placement | None = Field(default=None, description="dh_table: where the flange is "
                                     "in the last DH frame, such as turned about z; None: the "
                                     "flange is the last DH frame")
    top: Placement | None = Field(default=None, description="fixed_body: where the next "
                                  "component mounts (its frame top, role flange), in the body's "
                                  "frame, such as [0, 0, height] for a pedestal's top face")
    idempotency_key: str | None = None


def generated(context: Context, generator: str, file: str | None, id: str,
              base: Placement | None = None, tool: Placement | None = None,
              top: Placement | None = None, flange: Placement | None = None
              ) -> tuple[Any, list[Diagnostic]]:
    """The definition draft_generate writes, made in memory only: build_robot checks every
    argument against it before anything is written (#530). Raises DiagnosticError."""
    import yaml

    from rdsa.authoring import dh as dh_
    from rdsa.authoring import gripper
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.contracts.spec import Transform

    if generator == "fixed_body":
        from rdsa.authoring.fixed import fixed_body

        if file is not None:
            raise DiagnosticError([Diagnostic(
                code="ARGUMENT_CONFLICT", path="file", observed=file,
                message="a fixed body is read from no file",
                next_action="Leave file out; give top, and its mesh and mass as for any link.")])
        definition, found = fixed_body(id, top=Transform(**top.model_dump()) if top else None)
        if definition is None:
            raise DiagnosticError(found)
        return definition, found
    if file is None:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_MISSING", path="file", message=f"{generator} reads a file",
            next_action="Give the input-relative file: a DH table CSV for dh_table, the "
                        "parameters for parallel_jaws.")])
    text = context.folders(write=False).input_path(file).read_text(encoding="utf-8")
    if generator == "dh_table":
        table, found = dh_.read_csv(text)
        if table is None:
            raise DiagnosticError(found)
        table = table.model_copy(update={
            "base": Transform(**base.model_dump()) if base else None,
            "tool": Transform(**tool.model_dump()) if tool else None,
            "flange": Transform(**flange.model_dump()) if flange else None,
            "source": file})
        definition, found = dh_.build(table, id=id)
    else:
        params = yaml.safe_load(text) or {}  # data only: no tags, no code
        if not isinstance(params, dict):
            raise DiagnosticError([Diagnostic(
                code="ARGUMENT_INVALID", path="file", message="the parameters are a mapping",
                next_action="Write closed_gap_m, open_gap_m, pad_height_m and palm_to_tcp.")])
        for key in ("palm_to_tcp", "adapter"):
            if isinstance(params.get(key), dict):
                params[key] = Transform(**params[key])
        try:
            definition, found = gripper.parallel_jaws(id, **params)
        except TypeError as error:
            raise DiagnosticError([Diagnostic(
                code="ARGUMENT_INVALID", path="file", message=str(error),
                next_action="Use only the parameters of parallel_jaws.")]) from error
    if definition is None:
        raise DiagnosticError(found)
    return definition, found


def draft_generate(context: Context, args: GenerateInput) -> Envelope:
    from rdsa.authoring import drafts

    definition, found = generated(context, args.generator, args.file, args.id, args.base,
                                  args.tool, args.top, args.flange)
    store = _store(context, write=True)
    applied = drafts.edit(store, args.project, args.expected_revision, [
        drafts.Edit("create", args.id, definition.dump())], key=args.idempotency_key,
        message=f"{args.generator} {args.file or ''}".strip())
    frames = _frames(definition)
    return Envelope[GenerateOut](status="ok", summary=short(
        f"{args.id} from {args.file or args.generator}: revision {applied.revision}; "
        f"{sum(f.kind == 'link' for f in frames)} link frames in result.frames; set meshes at "
        f"{args.id}/links/<link>/geometry and masses at {args.id}/links/<link>/inertial "
        "with edit_draft. Which frame is your data in: question:mesh_frame"),
        diagnostics=[d for d in found if d.severity != "error"] + list(applied.warnings),
        result=GenerateOut(project=args.project, revision=applied.revision,
                           components=list(applied.components), changed=list(applied.changed),
                           reused=applied.reused, frames=frames))


register(Tool(
    name="draft_generate", title="Start a component from a DH table or gripper parameters",
    description="WRITES one new revision with a component built from an input file: a DH "
    "table (CSV that declares convention, length_unit and angle_unit) or the parameters of "
    "two parallel jaws. Geometry and mass are added afterwards with edit_draft. Returns where "
    "each link frame and named frame is, in the root link's frame at zero joint values.",
    input=GenerateInput, output=GenerateOut, run=draft_generate, read_only=False))
