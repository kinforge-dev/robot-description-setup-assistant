"""build_robot: the authoring route of example:author-robot-from-dh-table in one call (#500).

An agent that took the route one tool at a time needed about eleven calls in a row, each one a
model turn that reads the whole conversation again; the same robot written by hand took three
(benchmark #437). This tool runs the same tools in the same order, with the same checks, and
stops at the first answer that is not ok: that answer goes back as it is, with the step that
gave it and what was done before it, so nothing is assumed and nothing is hidden.

Calling it again with the same arguments, plus the edits that answer a question, continues: a
draft that exists is opened, a component it has is not generated again, finalize_draft of an
unchanged component gives the same handle (#499), and every export gets a new folder.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.operations import OPERATIONS as TOOLS
from rdsa.operations import Envelope, Model, call, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.authoring import EditIn, FrameOut, Placement
from rdsa.operations.session import Context

# The cheapest verification level a target offers, in this order; build and runtime start
# programs and stay with verify_artifact.
LEVELS = ("static", "generated")


class Parent(Model):
    component: str = Field(description="The id of another component of this call")
    frame: str = Field(default="flange", description="Its named frame, such as flange")


class ComponentIn(Model):
    id: str = Field(description="Component id: lower case letters, digits and _")
    generator: Literal["dh_table", "parallel_jaws"]
    file: str = Field(description="Input-relative CSV (dh_table) or YAML/JSON parameters "
                      "(parallel_jaws)")
    folder: str = Field(description="Input-relative folder its mesh paths start in")
    base: Placement | None = Field(default=None, description="dh_table: mount to joint 1")
    tool: Placement | None = Field(default=None, description="dh_table: flange to tool point")
    parent: Parent | None = Field(default=None, description="None: placed in world")
    transform: Placement = Field(description="Its mount in the parent's frame (in world "
                                 "without a parent). Required, even when it is zero")


class BuildInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    id: str = Field(description="Project and assembly id: lower case letters, digits and _")
    components: list[ComponentIn] = Field(min_length=1, max_length=8)
    edits: list[EditIn] = Field(
        default_factory=list, max_length=200, description="One edit_draft batch after the "
        "components exist: bind each mesh (path relative to the component's folder, with its "
        "unit) and set the mass properties the user gave. Paths <component>/links/<link>/...")
    targets: list[str] = Field(
        default=["urdf_bundle"], min_length=1, max_length=4,
        description="Target ids from get_capabilities, such as urdf_bundle and "
        "ros2_description")
    profile: Literal["urdf", "planning", "dynamic"] = "urdf"
    verify: bool = Field(default=True, description="verify_artifact of each export at the "
                         "cheapest level its target has (static, else generated)")


class Step(Model):
    tool: str
    status: str
    summary: str


class Exported(Model):
    target: str
    artifact: str = Field(description="Handle for verify_artifact")
    path: str = Field(description="Relative to the output folder")
    digest: str
    verified: str | None = Field(description="<level>: <status>, or None if not verified")


class BuildOut(Model):
    project: str
    revision: int | None = Field(description="Of the draft, after the last edit")
    stopped_at: str | None = Field(description="The tool whose answer this is, if not ok")
    handles: dict[str, str] = Field(default_factory=dict, description="Component -> local "
                                    "handle from finalize_draft")
    model: str | None = Field(default=None, description="Handle from resolve_assembly")
    model_revision: str | None = None
    tcp_xyz_m: tuple[float, float, float] | None = None
    exports: list[Exported] = Field(default_factory=list)
    frames: dict[str, list[FrameOut]] = Field(default_factory=dict, description=(
        "Component -> its link and named frames, from draft_generate in this call: where to "
        "put mesh and inertial origins. Call without edits first to read them."))
    steps: list[Step] = Field(default_factory=list)


def _level(context: Context, target: str) -> str | None:
    if context.registry is None:
        return None
    for found in context.registry.capabilities():
        if found["id"] == target:
            levels = found.get("verify") or {}
            return next((name for name in LEVELS
                         if (levels.get(name) or {}).get("available")), None)
    return None


def build_robot(context: Context, args: BuildInput) -> Envelope:
    out = BuildOut(project=args.project, revision=None, stopped_at=None)

    def step(tool: str, arguments: dict[str, Any]) -> Envelope:
        answer = call(context, TOOLS[tool], arguments)
        out.steps.append(Step(tool=tool, status=answer.status, summary=answer.summary))
        if answer.status != "ok":
            out.stopped_at = tool
        return answer

    def stop(answer: Envelope) -> Envelope:
        return Envelope[BuildOut](status=answer.status, summary=short(
            f"stopped at {out.stopped_at}: {answer.summary}"), diagnostics=answer.diagnostics,
            needs=answer.needs, result=out)

    ids = [c.id for c in args.components]
    for component in args.components:
        if component.parent is not None and component.parent.component not in ids:
            from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

            raise DiagnosticError([Diagnostic(
                code="SPEC_UNKNOWN_PARENT", path=f"components.{component.id}.parent",
                observed=component.parent.component, expected=ids,
                message=f"{component.parent.component} is not a component of this call",
                next_action="Name another component of this call as the parent.")])

    opened = call(context, TOOLS["open_draft"], {"project": args.project})
    if opened.status == "ok":
        out.steps.append(Step(tool="open_draft", status="ok", summary=opened.summary))
        have = set(opened.result.components)  # type: ignore[union-attr]
        revision = opened.result.revision  # type: ignore[union-attr]
    else:
        created = step("create_draft", {"project": args.project, "id": args.id})
        if created.status != "ok":
            return stop(created)
        have, revision = set(), created.result.revision  # type: ignore[union-attr]
    for component in args.components:
        if component.id in have:
            continue  # generated by an earlier call; edits change it, not a new generation
        made = step("draft_generate", {
            "project": args.project, "expected_revision": revision, "id": component.id,
            "generator": component.generator, "file": component.file,
            **({"base": component.base.model_dump()} if component.base else {}),
            **({"tool": component.tool.model_dump()} if component.tool else {})})
        if made.status != "ok":
            out.revision = revision
            return stop(made)
        revision = made.result.revision  # type: ignore[union-attr]
        out.frames[component.id] = list(made.result.frames)  # type: ignore[union-attr]
    if args.edits:
        edited = step("edit_draft", {"project": args.project, "expected_revision": revision,
                                     "edits": [e.model_dump() for e in args.edits]})
        if edited.status != "ok":
            out.revision = revision
            return stop(edited)
        revision = edited.result.revision  # type: ignore[union-attr]
    out.revision = revision
    for component in args.components:
        asked = step("draft_questions", {"project": args.project, "component": component.id,
                                         "profile": args.profile,
                                         "expected_revision": revision})
        if asked.status != "ok":
            return stop(asked)
    for component in args.components:
        final = step("finalize_draft", {"project": args.project, "component": component.id,
                                        "profile": args.profile, "folder": component.folder,
                                        "expected_revision": revision})
        if final.status != "ok":
            return stop(final)
        out.handles[component.id] = final.result.handle  # type: ignore[union-attr]
    spec = {"id": args.id, "instances": [{
        "id": c.id, "source": {"kind": "local", "handle": out.handles[c.id]},
        "transform": c.transform.model_dump(),
        **({"parent": {"instance": c.parent.component, "frame": c.parent.frame}}
           if c.parent else {})} for c in args.components]}
    resolved = step("resolve_assembly", {"spec": spec})
    if resolved.status != "ok" or resolved.result.handle is None:  # type: ignore[union-attr]
        out.stopped_at = "resolve_assembly"
        return stop(resolved)
    summary: Any = resolved.result
    out.model, out.model_revision = summary.handle, summary.model_revision
    tcp = next((f for f in summary.frames if f.name.endswith(".tcp")), None)
    out.tcp_xyz_m = tuple(tcp.xyz_m) if tcp else None  # type: ignore[assignment]
    for target in args.targets:
        exported = step("export_model", {"model": out.model, "target": target,
                                         "expected_revision": out.model_revision})
        if exported.status != "ok":
            return stop(exported)
        artifact: Any = exported.result
        verified = None
        level = _level(context, target) if args.verify else None
        if level is not None:
            report = step("verify_artifact", {"artifact": artifact.artifact, "level": level})
            if report.status != "ok":
                return stop(report)
            verified = f"{level}: {report.result.status}"  # type: ignore[union-attr]
        out.exports.append(Exported(target=target, artifact=artifact.artifact,
                                    path=artifact.path, digest=artifact.digest,
                                    verified=verified))
    done = "; ".join(f"{e.target} at {e.path}" + (f" ({e.verified})" if e.verified else
                                                    " (not verified)") for e in out.exports)
    return Envelope[BuildOut](status="ok", summary=short(
        f"{args.id}: {len(out.handles)} components, {len(out.steps)} steps; {done}"),
        result=out)


register(Tool(
    name="build_robot", title="Build a robot from a DH table and meshes in one call",
    description="WRITES a draft, approved parts and exports under the output folder: "
    "create_draft (or open_draft when it exists), draft_generate of each component not in the "
    "draft yet, one edit_draft batch, draft_questions, finalize_draft, resolve_assembly, "
    "export_model of each target and verify_artifact, with the same checks as each of those. "
    "Stops at the first answer that is not ok and returns it, with the step and what was done "
    "before it: answer it by calling again with the same arguments and the answering edits "
    "added. Guesses nothing: every mesh unit, mass and transform comes from the arguments.",
    input=BuildInput, output=BuildOut, run=build_robot, read_only=False, slow=True))
