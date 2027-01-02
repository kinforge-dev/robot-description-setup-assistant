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

import math
import os
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from rdsa.operations import OPERATIONS as TOOLS
from rdsa.operations import Envelope, Model, call, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.authoring import IDENTITY, EditIn, FrameOut, Placement
from rdsa.operations.session import Context

# The cheapest verification level a target offers, in this order; build and runtime start
# programs and stay with verify_artifact.
LEVELS = ("static", "generated")


class Parent(Model):
    component: str = Field(description="The id of another component of this call")
    frame: str = Field(default="flange", description="Its named frame, such as flange")


class ComponentIn(Model):
    id: str = Field(description="Component id: lower case letters, digits and _")
    generator: Literal["dh_table", "parallel_jaws", "fixed_body"] = Field(description=(
        "fixed_body: one link named as the component and no joint, such as a pedestal: give "
        "top and no file; the arm then has it as parent"))
    file: str | None = Field(default=None, description="Input-relative CSV (dh_table) or "
                             "YAML/JSON parameters (parallel_jaws); None for fixed_body")
    folder: str = Field(description="Input-relative folder its mesh paths start in")
    base: Placement | None = Field(default=None, description="dh_table, required: where DH "
                                   "frame 0 is in the component's own frame (its mount). "
                                   "Give it even when it is zero: RDSA never assumes it")
    tool: Placement | None = Field(default=None, description="dh_table: flange to tool point")
    flange: Placement | None = Field(default=None, description="dh_table: where the flange is "
                                     "in the last DH frame, such as a datasheet's flange turned "
                                     "about z; None: the flange is the last DH frame")
    top: Placement | None = Field(default=None, description="fixed_body, required: where the "
                                  "next component mounts in the body's frame (its frame top), "
                                  "such as [0, 0, 0.75] on a pedestal 0.75 m high")
    prefix: str | None = Field(default=None, pattern=r"^[a-z0-9_]*$", max_length=64,
                               description=(
        "Of every link, joint and frame name of this component in the exports (#581): empty "
        "gives the generator's own names, such as j1, link_1, flange, palm and tcp, when a "
        "datasheet or existing code fixes them. None: <id>_, such as arm_j1. The mount link "
        "and its joints keep <id>_mount, so two components never share them"))
    parent: Parent | None = Field(default=None, description="None: placed in world")
    transform: Placement = Field(description="Its mount in the parent's frame (in world "
                                 "without a parent). Required, even when it is zero. A "
                                 "parallel_jaws file's adapter is already inside the "
                                 "component, between this mount and the palm: do not add it "
                                 "here too")


class BodyIn(Model):
    link: str = Field(description="<component>/<link>, such as demo_arm/link_3")
    mesh: str | None = Field(default=None, description="Mesh file, relative to the "
                             "component's folder; None for a mass without a mesh")
    unit: str | None = Field(default=None, description="The mesh file's length unit: mm, cm, "
                             "m or in. Required for STL and OBJ, which carry none; "
                             "None for COLLADA and glTF takes the unit the file states")
    collision_mesh: str | None = Field(default=None, description="A separate mesh for "
                                       "<collision>, such as a simpler or larger hull, in the "
                                       "same frame as mesh. None: the visual mesh is also the "
                                       "collision, and the reply says so (#583)")
    collision_unit: str | None = Field(default=None, description="collision_mesh's length "
                                       "unit: mm, cm, m or in. None: the unit the file "
                                       "states (COLLADA, glTF), else unit")
    in_frame: str | None = Field(default=None, description="The named frame or link the mesh "
                                 "and its mass are drawn in, such as dh_0 (DH frame 0), dh_3, "
                                 "flange or pad_left; None: the link frame. One on another "
                                 "link, such as the palm for a finger, needs at_zero. From a "
                                 "DH table, data drawn in DH frame k is in_frame dh_k; from "
                                 "parallel_jaws, pieces drawn closed in the palm frame are "
                                 "in_frame palm (with at_zero on the fingers)")
    at_zero: bool = Field(default=False, description="The data was drawn with every joint of "
                          "the component at zero, such as jaws drawn closed: an in_frame on "
                          "another link is then taken where it was at zero")
    origin: Placement | None = Field(default=None, description="Where the piece's drawing "
                                     "frame is in that frame, for data drawn elsewhere; the "
                                     "mesh and its mass are both in the drawing frame. None: "
                                     "the same frame")


class Deliver(Model):
    package: str | None = Field(default=None, description="Output-relative folder to copy "
                                "the ros2_description package to, such as package")
    urdf: str | None = Field(default=None, description="Output-relative file to write one "
                             "expanded URDF to, such as robot.urdf. Its meshes are those of the "
                             "package when it is delivered too, else a meshes folder beside it")


class BuildInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    id: str = Field(description="Project and assembly id: lower case letters, digits and _")
    components: list[ComponentIn] = Field(min_length=1, max_length=8)
    bodies: list[BodyIn] = Field(
        default_factory=list, max_length=64, description="Each link's mesh, and the frame it "
        "and its mass are drawn in: written as geometry (visual and collision) and, with "
        "masses_file, as the inertial. Shorter than the same edits")
    masses_file: str | None = Field(
        default=None, description="Input-relative YAML or JSON mapping <component>/<link> to "
        "{mass_kg, center_of_mass: {translation_m, rpy_rad}, inertia: {ixx, ixy, ixz, iyy, iyz, "
        "izz}}, read by RDSA so that nothing is copied by hand. Each is in the frame its body "
        "names (in_frame), else in the link frame")
    edits: list[EditIn] = Field(
        default_factory=list, max_length=200, description="More edit_draft edits, after those "
        "of bodies and masses_file, in the same batch. Paths <component>/links/<link>/...")
    deliver: Deliver | None = Field(default=None, description="Also copy the exports to the "
                                    "paths the user asked for, under the output folder. The "
                                    "exports themselves then go in <project>/outputs/, so the "
                                    "output folder holds the draft and what was asked for")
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


class Checked(Model):
    id: str
    status: str = Field(description="pass, fail, unknown or not_run")
    summary: str


class Placed(Model):
    link: str = Field(description="<component>/<link>")
    mesh_xyz_m: tuple[float, float, float] | None = Field(description="The mesh origin in "
                                                          "world, every joint at zero")
    com_xyz_m: tuple[float, float, float] | None = Field(description="The centre of mass in "
                                                         "world, every joint at zero")


class Box(Model):
    link: str = Field(description="URDF link")
    min_m: tuple[float, float, float] = Field(description="World, every joint at zero")
    max_m: tuple[float, float, float]
    watertight: str = Field(description="pass when every one of its meshes is closed, fail "
                            "when one is open, else unknown")


class Neighbours(Model):
    a: str
    b: str
    relation: Literal["joint", "siblings"] = Field(description="joint: a is the nearest "
                                                   "link above b that has meshes; siblings: "
                                                   "both hang from the same such link")
    overlap_m: float | None = Field(description="How far the two boxes reach into each other, "
                                    "along the axis where that is least; None if they do not")
    gap_m: float | None = Field(description="The shortest distance between the two boxes; "
                                "None if they overlap")


class BuildOut(Model):
    project: str
    status: Literal["pass", "fail", "unknown", "not_run"] = Field(default="not_run", description=(
        "All the checks together, and the verification of each export: fail if one failed, "
        "else unknown if one could not decide, else pass if one passed; not_run when nothing "
        "was checked or the build stopped first. A report was made either way: fail means the "
        "files written are wrong (#536)"))
    revision: int | None = Field(description="Of the draft, after the last edit")
    stopped_at: str | None = Field(description="The tool whose answer this is, if not ok")
    handles: dict[str, str] = Field(default_factory=dict, description="Component -> local "
                                    "handle from finalize_draft")
    model: str | None = Field(default=None, description="Handle from resolve_assembly")
    model_revision: str | None = None
    tcp_xyz_m: tuple[float, float, float] | None = None
    exports: list[Exported] = Field(default_factory=list)
    frames: dict[str, list[FrameOut]] = Field(default_factory=dict, description=(
        "Component -> its link and named frames, from draft_generate in this call. Data drawn "
        "in one of them needs no reading first: name it as a body's in_frame"))
    delivered: dict[str, str] = Field(default_factory=dict, description="package, urdf -> "
                                      "the output-relative path written")
    steps: list[Step] = Field(default_factory=list)
    checks: list[Checked] = Field(default_factory=list, description=(
        "Checks of what was written against the inputs, such as each DH table against the "
        "URDF's frames at many joint values"))
    collision_from_visual: list[str] = Field(default_factory=list, description=(
        "<component>/<link> of each body with a mesh and no collision_mesh: its visual mesh is "
        "also its collision geometry"))
    bodies: list[Placed] = Field(default_factory=list, description=(
        "Where each body's mesh and centre of mass are in world with every joint at zero, read "
        "back from the URDF that was written"))
    boxes: list[Box] = Field(default_factory=list, description=(
        "Each link's visual meshes as an axis-aligned box in world, every joint at zero, read "
        "from the mesh files the written URDF names"))
    neighbours: list[Neighbours] = Field(default_factory=list, description=(
        "For each link and the nearest link with meshes above it, and each pair of links "
        "hanging from the same one, whether their boxes "
        "overlap or how far apart they are. Boxes, not meshes: a gap is a real gap, an "
        "overlap may not be a collision"))


def _prefix(args: BuildInput, component: str) -> str:
    """What the names of a component's links and joints start with in the exports (#581)."""
    from rdsa.authoring.emit import prefixes

    given = next((c.prefix for c in args.components if c.id == component), None)
    return prefixes(component, given)[0]


def _level(context: Context, target: str) -> str | None:
    if context.registry is None:
        return None
    for found in context.registry.capabilities():
        if found["id"] == target:
            levels = found.get("verify") or {}
            return next((name for name in LEVELS
                         if (levels.get(name) or {}).get("available")), None)
    return None


def _refused(code: str, path: str, message: str, next_action: str, **more: Any) -> Exception:
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

    return DiagnosticError([Diagnostic(code=code, path=path, message=message,
                                       next_action=next_action, **more)])


def _masses(context: Context, file: str) -> dict[str, Any]:
    import json

    import yaml

    text = context.folders(write=False).input_path(file).read_text(encoding="utf-8")
    try:
        found = json.loads(text) if file.endswith(".json") else yaml.safe_load(text)
    except (ValueError, yaml.YAMLError) as error:
        raise _refused("ARGUMENT_INVALID", "masses_file", f"{file} is not YAML or JSON: "
                       f"{str(error)[:200]}", "Give a file that maps <component>/<link> to "
                       "its mass properties.") from error
    if not isinstance(found, dict) or not all(isinstance(v, dict) for v in found.values()):
        raise _refused("ARGUMENT_INVALID", "masses_file", f"{file} does not map "
                       "<component>/<link> to mass properties", "Write one entry per link: "
                       "demo_arm/link_1: {mass_kg: ..., center_of_mass: ..., inertia: ...}.")
    return found


def _stated_unit(context: Context, args: BuildInput, component: str, mesh: str) -> str | None:
    """The unit a mesh file states itself, where it states one: a COLLADA file's <asset><unit
    meter>, when that is one of the units RDSA writes, and glTF's metres. None otherwise, so
    that draft_questions asks. In pairs 16-20 every MCP agent left the unit of the two COLLADA
    meshes out, since they state it, and every first call stopped at that question (#548)."""
    from rdsa.contracts.definition import MESH_UNITS
    from rdsa.geometry.decode import dae_unit

    suffix = mesh.lower().rsplit(".", 1)[-1]
    if suffix in ("gltf", "glb"):
        return "m"
    if suffix != "dae":
        return None
    folder = next(c.folder for c in args.components if c.id == component)
    try:
        path = context.folders(write=False).input_path(f"{folder}/{mesh}")
        metres = dae_unit(path.read_bytes(), mesh)
    except Exception:  # a file RDSA cannot read is reported by the steps that need it
        return None
    if metres is None:
        return None
    return next((name for name, value in MESH_UNITS.items()
                 if math.isclose(value, metres, rel_tol=1e-9)), None)


def _body_edits(context: Context, args: BuildInput) -> list[dict[str, Any]]:
    """The edits that bodies and masses_file stand for: a mesh (role both) per body, and the
    inertial of each link in the masses file, in the frame its body names."""
    ids = {c.id for c in args.components}
    frame_of: dict[str, BodyIn] = {}
    edits: list[dict[str, Any]] = []
    for i, body in enumerate(args.bodies):
        component, _, link = body.link.partition("/")
        if component not in ids or not link or "/" in link:
            raise _refused("ARGUMENT_INVALID", f"bodies.{i}.link", f"{body.link} is not "
                           "<component>/<link> of a component of this call",
                           "Write the link as <component>/<link>, such as demo_arm/link_3.")
        frame_of[body.link] = body
        if body.mesh is None and body.collision_mesh:
            raise _refused("ARGUMENT_INVALID", f"bodies.{i}.collision_mesh", f"{body.link} has "
                           "a collision_mesh and no mesh", "Give the visual mesh as mesh too.")
        if body.mesh is None:
            continue
        unit = body.unit or _stated_unit(context, args, component, body.mesh)
        pieces = [("body", "visual" if body.collision_mesh else "both", body.mesh, unit)]
        if body.collision_mesh:
            pieces.append(("collision", "collision", body.collision_mesh, body.collision_unit
                           or _stated_unit(context, args, component, body.collision_mesh)
                           or body.unit))
        value = []
        for id_, role, path, given in pieces:
            mesh: dict[str, Any] = {"path": path, **({"unit": given} if given else {})}
            entry: dict[str, Any] = {"id": id_, "role": role, "shape": "mesh", "mesh": mesh,
                                     "origin": (body.origin.model_dump() if body.origin
                                                else dict(IDENTITY))}
            if body.in_frame:
                entry["in_frame"] = body.in_frame
                if body.at_zero:
                    entry["at_zero"] = True
            value.append(entry)
        edits.append({"op": "set", "path": f"{component}/links/{link}/geometry",
                      "value": value})
    for key, value in (_masses(context, args.masses_file) if args.masses_file else {}).items():
        component, _, link = str(key).partition("/")
        if component not in ids or not link or "/" in link:
            raise _refused("ARGUMENT_INVALID", "masses_file", f"{key} in {args.masses_file} is "
                           "not <component>/<link> of a component of this call",
                           "Name each entry <component>/<link>, with the ids of this call.",
                           entity=str(key))
        inertial = dict(value)
        drawn = frame_of.get(str(key))
        if drawn is not None and "in_frame" not in inertial:
            inertial = _in_drawing_frame(inertial, drawn)
        edits.append({"op": "set", "path": f"{component}/links/{link}/inertial",
                      "value": inertial})
    return edits


def _in_drawing_frame(inertial: dict[str, Any], body: BodyIn) -> dict[str, Any]:
    """An inertial given in the body's drawing frame, moved into its in_frame."""
    from rdsa.authoring import frames as F
    from rdsa.contracts.spec import Transform

    if body.origin is not None:
        com = Transform(**(inertial.get("center_of_mass") or IDENTITY))
        inertial["center_of_mass"] = F.to_transform(F.times(
            F.from_transform(Transform(**body.origin.model_dump())),
            F.from_transform(com))).model_dump(exclude_none=True)
    if body.in_frame:
        inertial["in_frame"] = body.in_frame
        if body.at_zero:
            inertial["at_zero"] = True
    return inertial


GENERATORS = ("dh_table", "parallel_jaws", "fixed_body")


def _as_generated(context: Context, project: str, component: str) -> tuple[str, Any] | None:
    """The message and the definition of the revision that last created ``component`` in the
    draft, if draft_generate made it (its message is "<generator> <file>"): what the generator
    gave, before any edit. None for a component created by hand or whose revision is gone."""
    from rdsa.operations.authoring import _store

    store = _store(context, write=False)
    made = None
    present = False
    for number in store.open(project).history:
        revision = store.revision(project, number)
        now = component in revision.components
        if now and not present:
            made = revision
        present = now
    if made is None or made.message.split(" ", 1)[0] not in GENERATORS:
        return None
    return made.message, made.components[component]


def _drift(context: Context, args: BuildInput, existing: dict[str, Any]) -> list[Any]:
    """A component the draft has already, whose generator, file, file contents, base or tool
    differ from this call's (#535). build_robot does not generate a component twice, so it
    would export the old one: it refuses instead, before writing anything. The edits made since
    are not compared, so they stay the caller's; the same inputs again continue as before."""
    from rdsa.contracts import definition as D
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
    from rdsa.operations.authoring import generated

    found: list[Any] = []
    for i, c in enumerate(args.components):
        if c.id not in existing:
            continue
        made = _as_generated(context, args.project, c.id)
        where = f"components.{i}"
        if made is None:
            found.append(Diagnostic(
                code="DRAFT_INPUTS_UNCHECKED", severity="warning", path=where, entity=c.id,
                message=f"{c.id} in the draft was not made by draft_generate, or the revision "
                        "that made it is gone, so it is used as it is, without comparing it "
                        f"with {c.generator} {c.file}",
                next_action="Build into a new project to generate it from this call's inputs."))
            continue
        message, before = made
        try:
            definition, _ = generated(context, c.generator, c.file, c.id, c.base, c.tool,
                                       c.top, c.flange)
            now, _ = D.validate(definition.dump())
        except DiagnosticError:
            now = None  # the preflight of this call reports what is wrong with the inputs
        if now is not None and now.dump() == before.dump():
            continue
        found.append(Diagnostic(
            code="DRAFT_INPUTS_CHANGED", path=where, entity=c.id,
            expected=message, observed=f"{c.generator} {c.file}",
            message=f"{c.id} in draft {args.project} was generated from other inputs than "
                    f"this call's ({message}): the generator, its file, the file's contents, "
                    "base or tool changed. Its old geometry would be exported",
            next_action=f"Build into a new project to generate {c.id} from these inputs, or "
                        "call again with the inputs the draft was made from."))
    return found


def _destinations(context: Context, args: BuildInput) -> list[Any]:
    """Why the delivery asked for cannot be written, found before the draft is (#537): a path
    that is taken, a URDF inside the package or the package inside it, or a target missing."""
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

    deliver = args.deliver
    if deliver is None:
        return []
    found: list[Any] = []
    if deliver.package and "ros2_description" not in args.targets:
        found.append(Diagnostic(code="ARGUMENT_CONFLICT", path="deliver.package",
                                message="a package is delivered from the ros2_description "
                                        "export", next_action="Add ros2_description to "
                                        "targets, or leave deliver.package out."))
    if deliver.urdf and not {"ros2_description", "urdf_bundle"} & set(args.targets):
        found.append(Diagnostic(code="ARGUMENT_CONFLICT", path="deliver.urdf",
                                message="a URDF is delivered from the ros2_description or "
                                        "urdf_bundle export", next_action="Add one of them to "
                                        "targets, or leave deliver.urdf out."))
    workspace = context.folders(write=False)
    paths = {}
    for field in ("package", "urdf"):
        name = getattr(deliver, field)
        if not name:
            continue
        try:
            paths[field] = workspace.output_path(name)
        except DiagnosticError as error:
            found += [d.model_copy(update={"path": f"deliver.{field}"})
                      for d in error.diagnostics]
    if len(paths) == 2 and (paths["urdf"] == paths["package"]
                            or paths["package"] in paths["urdf"].parents
                            or paths["urdf"] in paths["package"].parents):
        found.append(Diagnostic(code="ARGUMENT_CONFLICT", path="deliver.urdf",
                                observed=deliver.urdf, expected=f"outside {deliver.package}",
                                message="the URDF would be written inside the package, or the "
                                        "package inside the URDF's path",
                                next_action="Give the URDF a path beside the package, such as "
                                            "robot.urdf."))
    return found


def _preflight(context: Context, args: BuildInput, existing: dict[str, Any]
               ) -> tuple[dict[str, Any], list[Any]]:
    """Every component this call would generate, made in memory, and every body placed in it,
    before anything is written (#530): all the problems of the arguments come back in one
    answer, where answering them one call at a time cost three round trips (#437, pair 8).
    Also a component of the draft made from other inputs (#535) and a delivery that cannot be
    written (#537)."""
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.operations.authoring import _in_link_frames, generated

    definitions = {c.id: existing[c.id] for c in args.components if c.id in existing}
    problems: list[Any] = _drift(context, args, existing) + _destinations(context, args)
    for c in args.components:
        if c.id in definitions:
            continue
        try:
            definitions[c.id], _ = generated(context, c.generator, c.file, c.id, c.base, c.tool,
                                       c.top, c.flange)
        except DiagnosticError as error:
            problems += [d.model_copy(update={"path": f"components.{c.id}"
                                              + (f".{d.path}" if d.path else "")})
                         for d in error.diagnostics]
    try:
        edits = _body_edits(context, args)
    except DiagnosticError as error:
        problems += error.diagnostics
        edits = []
    try:
        _in_link_frames(definitions, [e for e in edits
                                      if e["path"].split("/", 1)[0] in definitions])
    except DiagnosticError as error:
        problems += error.diagnostics
    return definitions, problems


def _deliver(context: Context, deliver: Deliver, exports: list[Exported],
             done: dict[str, str]) -> None:
    """Copies of the exports where the user asked for them; never over anything."""
    import shutil

    workspace = context.folders()
    root = workspace.output_root
    by_target = {e.target: root / e.path for e in exports}
    writes: list[tuple[str, str, Any]] = []  # (key in delivered, output name, how to write it)
    package_dir = None
    if deliver.package:
        if "ros2_description" not in by_target:
            raise _refused("ARGUMENT_CONFLICT", "deliver.package", "a package is delivered "
                           "from the ros2_description export", "Add ros2_description to "
                           "targets, or leave deliver.package out.")
        package_dir = next(p.parent for p in sorted(by_target["ros2_description"].rglob(
            "package.xml")))
        writes.append(("package", deliver.package, lambda folder, d=package_dir:
                       shutil.copytree(d, folder)))
    if deliver.urdf:
        target = root / deliver.urdf
        if package_dir is not None:
            import xml.etree.ElementTree as ET

            name = (ET.parse(package_dir / "package.xml").getroot().findtext("name") or "")
            flat = sorted((package_dir / "urdf").glob("*.urdf"))
            if not flat:
                raise _refused("EXPORT_NO_URDF", "deliver.urdf", "the package has no expanded "
                               "URDF to copy", "Deliver urdf from the urdf_bundle target.")
            relative = os.path.relpath(root / deliver.package, target.parent)  # type: ignore[operator]
            text = flat[0].read_text(encoding="utf-8").replace(
                f"package://{name.strip()}/", relative.replace(os.sep, "/") + "/")
        elif "urdf_bundle" in by_target:
            found = sorted(by_target["urdf_bundle"].rglob("*.urdf"))
            source = found[0]
            text = source.read_text(encoding="utf-8")
            for folder in sorted(p for p in source.parent.iterdir() if p.is_dir()):
                beside = os.path.relpath(target.parent / folder.name, root).replace(os.sep, "/")
                writes.append((f"urdf {folder.name}", beside,
                               lambda into, f=folder: shutil.copytree(f, into)))
        else:
            raise _refused("ARGUMENT_CONFLICT", "deliver.urdf", "a URDF is delivered from the "
                           "ros2_description or urdf_bundle export", "Add one of them to "
                           "targets, or leave deliver.urdf out.")
        writes.append(("urdf", deliver.urdf, text.encode("utf-8")))
    _publish_all(workspace, writes, done)


def _publish_all(workspace: Any, writes: list[tuple[str, str, Any]], done: dict[str, str]
                 ) -> None:
    """Every destination is checked before the first is written (#537), so a taken path leaves
    nothing behind. A path taken between that check and its write (another program) stops the
    delivery; what was written by then stays, since it replaces nothing, and the refusal names
    it, so that a retry can use other paths or remove it."""
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
    from rdsa.workspace import publish_directory, publish_file

    found = []
    for key, name, _ in writes:
        try:
            workspace.output_path(name)
        except DiagnosticError as error:
            found += [d.model_copy(update={"path": f"deliver.{key.split(' ')[0]}"})
                      for d in error.diagnostics]
    if found:
        raise DiagnosticError(found)
    for key, name, write in writes:
        try:
            if isinstance(write, bytes):
                publish_file(workspace, name, write)
            else:
                publish_directory(workspace, name, write)
        except DiagnosticError as error:
            raise DiagnosticError([*error.diagnostics, Diagnostic(
                code="OUTPUT_PARTIAL", path="deliver", entity=name, observed=done,
                message="the delivery stopped at " + name + "; written before it: " + (
                    ", ".join(done.values()) or "nothing"),
                next_action="Deliver to other paths, or remove those written and call again: "
                            "the draft and its exports are kept.")]) from error
        done[key] = name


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
    existing: dict[str, Any] = {}
    if opened.status == "ok":
        from rdsa.operations.authoring import _store

        existing = dict(_store(context, write=False).open(args.project).head.components)
    definitions, problems = _preflight(context, args, existing)
    if problems:
        from rdsa.operations.authoring import _frames

        out.stopped_at = "build_robot"
        out.frames = {id: _frames(d) for id, d in definitions.items()}
        blocked = any(d.category in ("input", "policy") for d in problems)
        return Envelope[BuildOut](status="blocked" if blocked else "error", summary=short(
            f"{len(problems)} problems in the arguments, nothing written: "
            + "; ".join(f"{d.code}: {d.message}" for d in problems)),
            diagnostics=problems, result=out)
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
            **({"tool": component.tool.model_dump()} if component.tool else {}),
            **({"top": component.top.model_dump()} if component.top else {}),
            **({"flange": component.flange.model_dump()} if component.flange else {})})
        if made.status != "ok":
            out.revision = revision
            return stop(made)
        revision = made.result.revision  # type: ignore[union-attr]
        out.frames[component.id] = list(made.result.frames)  # type: ignore[union-attr]
    edits = [*_body_edits(context, args), *(e.model_dump() for e in args.edits)]
    if edits:
        edited = step("edit_draft", {"project": args.project, "expected_revision": revision,
                                     "edits": edits})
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
        **({"prefix": c.prefix} if c.prefix is not None else {}),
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
        named = {"output_name": f"{args.project}/outputs/{args.id}-{target}-"
                                f"{(out.model_revision or 'unpinned')[:8]}"} if args.deliver else {}
        exported = step("export_model", {"model": out.model, "target": target,
                                         "expected_revision": out.model_revision, **named})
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
    if args.deliver is not None:
        from rdsa.contracts.diagnostics import DiagnosticError

        try:
            _deliver(context, args.deliver, out.exports, out.delivered)
        except DiagnosticError as error:
            out.stopped_at = "deliver"
            return Envelope[BuildOut](status="blocked", summary=short(
                "stopped at deliver: " + "; ".join(f"{d.code}: {d.message}"
                                                   for d in error.diagnostics)
                + "; the exports are at " + ", ".join(e.path for e in out.exports)),
                diagnostics=list(error.diagnostics), result=out)
    found = _check_tables(context, args, out) + _repeated_adapters(context, args)
    out.bodies = _placed(context, args, out)
    out.collision_from_visual = [b.link for b in args.bodies if b.mesh and not b.collision_mesh]
    out.checks += _delivery(context, out)
    out.boxes, out.neighbours = _boxes(context, out)
    out.status = _verdict(out)
    done = "; ".join(f"{e.target} at {e.path}" + (f" ({e.verified})" if e.verified else
                                                    " (not verified)") for e in out.exports)
    failed = [c.id for c in out.checks if c.status in ("fail", "unknown")] + [
        f"verify {e.target}" for e in out.exports
        if e.verified and e.verified.split(": ")[-1] in ("fail", "unknown")]
    lead = (f"CHECKS {out.status.upper()}: {', '.join(failed)}; the files were written but do "
            "not match the inputs. " if out.status in ("fail", "unknown") else "")
    return Envelope[BuildOut](status="ok", summary=short(
        f"{lead}{args.id}: {len(out.handles)} components, {len(out.steps)} steps; {done}"
        + "".join(f"; {k} at {v}" for k, v in out.delivered.items())
        + "".join(f"; {c.id} {c.status}" for c in out.checks)
        + (f"; {len(out.collision_from_visual)} links collide by their visual mesh "
           "(no collision_mesh)" if out.collision_from_visual else "")),
        diagnostics=found, result=out)


def _verdict(out: BuildOut) -> Literal["pass", "fail", "unknown", "not_run"]:
    """result.status (#536): what rdsa.api.outcome and a caller read without going through
    every check. A check not run does not make it fail, and is still listed in checks."""
    found = [c.status for c in out.checks] + [e.verified.split(": ")[-1]
                                             for e in out.exports if e.verified]
    for status in ("fail", "unknown", "pass"):
        if status in found:
            return status  # type: ignore[return-value]
    return "not_run"


def _repeated_adapters(context: Context, args: BuildInput) -> list[Any]:
    """A warning for each parallel_jaws component mounted with its own file's adapter again,
    which places the palm twice the adapter out. Both may be meant, so it only warns. In
    benchmark #437 pairs 21-25, two agents did this and rebuilt, 12 s each (#561)."""
    import yaml

    from rdsa.contracts.diagnostics import Diagnostic

    found: list[Any] = []
    for i, component in enumerate(args.components):
        if component.generator != "parallel_jaws" or component.parent is None:
            continue
        try:
            params = yaml.safe_load(context.folders(write=False).input_path(
                component.file).read_text(encoding="utf-8")) or {}
            adapter: Any = params.get("adapter") if isinstance(params, dict) else None
            given = [*component.transform.translation_m, *component.transform.rpy_rad]
            wanted = [*adapter["translation_m"], *adapter["rpy_rad"]]
        except Exception:  # no adapter, or a file the generator already reported
            continue
        if any(abs(v) > 0 for v in wanted) and all(
                math.isclose(a, b, abs_tol=1e-9) for a, b in zip(given, wanted, strict=True)):
            found.append(Diagnostic(
                code="MOUNT_REPEATS_ADAPTER", severity="warning", path=f"components.{i}."
                "transform", entity=component.id, expected=[0, 0, 0, 0, 0, 0], observed=given,
                message=f"the mount of {component.id} is its file's adapter again, so the "
                        "palm sits twice the adapter from the parent frame",
                next_action="If the adapter is the only spacer, build again with a zero "
                            "transform: the component already holds it."))
    return found


def _urdf_text(context: Context, out: BuildOut) -> tuple[str, str] | None:
    """The URDF to check, with its output-relative path: the delivered one, else an export's."""
    root = context.folders().output_root
    if "urdf" in out.delivered:
        return out.delivered["urdf"], (root / out.delivered["urdf"]).read_text(encoding="utf-8")
    for wanted, pattern in (("urdf_bundle", "*.urdf"), ("ros2_description", "urdf/*.urdf")):
        for export in out.exports:
            if export.target == wanted:
                found = sorted((root / export.path).rglob(pattern))
                if found:
                    return (os.path.relpath(found[0], root).replace(os.sep, "/"),
                            found[0].read_text(encoding="utf-8"))
    return None


def _placed(context: Context, args: BuildInput, out: BuildOut) -> list[Placed]:
    """Each body's mesh origin and centre of mass in world at zero, from the written URDF, so a
    caller need not compute them to check the drawing frames (#437, pair 8: 7 s)."""
    import xml.etree.ElementTree as ET

    from rdsa.export import kinematics as K

    written = _urdf_text(context, out) if args.bodies else None
    if written is None:
        return []
    root = ET.fromstring(written[1])
    joints = K.joints_of(written[1])
    placed = []
    for body in args.bodies:
        component, _, link = body.link.partition("/")
        name = _prefix(args, component) + link
        element = root.find(f"link[@name='{name}']")
        if element is None:
            continue
        pose = K.link_pose(joints, name)
        rotation = _matrix(pose.quat)

        def world(tag: str, element: Any = element, pose: Any = pose, rotation: Any = rotation
                  ) -> tuple[float, float, float] | None:
            origin = element.find(f"{tag}/origin")
            if element.find(tag) is None:
                return None
            xyz = [float(v) for v in ((origin.get("xyz") if origin is not None else None)
                                      or "0 0 0").split()]
            return tuple(round(pose.xyz[i] + sum(rotation[i][k] * xyz[k] for k in range(3)), 9)
                         for i in range(3))  # type: ignore[return-value]

        placed.append(Placed(link=body.link, mesh_xyz_m=world("visual") if body.mesh else None,
                             com_xyz_m=world("inertial")))
    return placed


def _delivery(context: Context, out: BuildOut) -> list[Checked]:
    """delivery.urdf (#533): the delivered URDF's links and joints, and whether every mesh file
    it names is there, in the delivered package for package:// paths or beside the file. The
    check a caller would otherwise write for itself (#437, pair 9)."""
    import xml.etree.ElementTree as ET

    if "urdf" not in out.delivered:
        return []
    root = context.folders(write=False).output_root
    urdf = root / out.delivered["urdf"]
    robot = ET.parse(urdf).getroot()
    package = root / out.delivered["package"] if "package" in out.delivered else None
    name = None
    if package is not None and (package / "package.xml").is_file():
        name = (ET.parse(package / "package.xml").getroot().findtext("name") or "").strip()
    missing = []
    for mesh in robot.iter("mesh"):
        file = mesh.get("filename") or ""
        if file.startswith("package://"):
            owner, _, rest = file[len("package://"):].partition("/")
            found = package is not None and owner == name and (package / rest).is_file()
        else:
            found = (urdf.parent / file).is_file()
        if not found:
            missing.append(file)
    links = [link.get("name") or "" for link in robot.findall("link")]
    joints = [f"{j.get('name')} ({j.get('type')})" for j in robot.findall("joint")]
    meshes = len(list(robot.iter("mesh")))
    summary = (f"{out.delivered['urdf']}: {len(links)} links: {', '.join(links)}; "
               f"{len(joints)} joints: {', '.join(joints)}; ")
    if missing:
        return [Checked(id="delivery.urdf", status="fail", summary=summary + f"{len(missing)} "
                        f"of {meshes} mesh files missing: {', '.join(missing[:10])}")]
    return [Checked(id="delivery.urdf", status="pass", summary=summary + f"all {meshes} mesh "
                    "files it names are there")]


def _mesh_path(context: Context, out: BuildOut, urdf: str, filename: str) -> Path | None:
    """The file a URDF mesh names: package:// in a delivered or exported package whose
    package.xml has that name, anything else beside the URDF."""
    import xml.etree.ElementTree as ET

    root = context.folders(write=False).output_root
    if not filename.startswith("package://"):
        path = (root / urdf).parent / filename.removeprefix("file://")
        return path if path.is_file() else None
    owner, _, rest = filename[len("package://"):].partition("/")
    folders = ([root / out.delivered["package"]] if "package" in out.delivered else []) + [
        root / e.path for e in out.exports if e.target == "ros2_description"]
    for folder in folders:
        xml = folder / "package.xml"
        if xml.is_file() and (ET.parse(xml).getroot().findtext("name") or "").strip() == owner:
            path = folder / rest
            return path if path.is_file() else None
    return None


def _boxes(context: Context, out: BuildOut) -> tuple[list[Box], list[Neighbours]]:
    """Each link's box in world at zero and how neighbouring boxes meet (#437, pair 10: the
    agent spent 24 s computing them itself to ask about a link 350 mm to one side)."""
    import xml.etree.ElementTree as ET

    from rdsa.export import kinematics as K
    from rdsa.geometry.decode import decode
    from rdsa.geometry.measure import measure
    from rdsa.workspace.limits import Limits

    written = _urdf_text(context, out)
    if written is None:
        return [], []
    robot = ET.fromstring(written[1])
    joints = K.joints_of(written[1])
    boxes: dict[str, Box] = {}
    for link in robot.findall("link"):
        name = link.get("name") or ""
        points: list[list[float]] = []
        closed: list[str] = []
        for visual in link.findall("visual"):
            mesh = visual.find("geometry/mesh")
            path = _mesh_path(context, out, written[0], mesh.get("filename") or "") \
                if mesh is not None else None
            if mesh is None or path is None:
                continue
            try:
                decoded = decode(path, path.name, Limits())
            except Exception:  # a mesh RDSA cannot read has no box; the URDF still stands
                continue
            closed.append(measure(decoded).watertight)
            scale = [float(v) for v in (mesh.get("scale") or "1 1 1").split()]
            unit = decoded.metres_per_unit or 1.0
            origin = visual.find("origin")
            xyz = [float(v) for v in ((origin.get("xyz") if origin is not None else None)
                                      or "0 0 0").split()]
            rpy = [float(v) for v in ((origin.get("rpy") if origin is not None else None)
                                      or "0 0 0").split()]
            inner = K.rpy_matrix(*rpy)
            pose = K.link_pose(joints, name)
            outer = _matrix(pose.quat)
            for p in decoded.points:
                local = [p[i] * scale[i] * unit for i in range(3)]
                in_link = [xyz[i] + sum(inner[i][k] * local[k] for k in range(3))
                           for i in range(3)]
                points.append([pose.xyz[i] + sum(outer[i][k] * in_link[k] for k in range(3))
                               for i in range(3)])
        if points:
            boxes[name] = Box(link=name, min_m=tuple(round(min(p[i] for p in points), 6)
                                                     for i in range(3)),  # type: ignore[arg-type]
                              max_m=tuple(round(max(p[i] for p in points), 6)
                                          for i in range(3)),  # type: ignore[arg-type]
                              watertight="fail" if "fail" in closed else "pass"
                              if set(closed) == {"pass"} else "unknown")
    parent_of: dict[str, str] = {}
    for joint in robot.findall("joint"):
        parent, child = joint.find("parent"), joint.find("child")
        if parent is not None and child is not None:
            parent_of[child.get("link") or ""] = parent.get("link") or ""

    def above(link: str) -> str | None:  # the nearest link above that has a box
        seen = {link}
        while link in parent_of and parent_of[link] not in seen:
            link = parent_of[link]
            if link in boxes:
                return link
            seen.add(link)
        return None

    pairs: list[tuple[str, str, Literal["joint", "siblings"]]] = []
    children: dict[str, list[str]] = {}
    for boxed in boxes:
        up = above(boxed)
        if up is not None:
            pairs.append((up, boxed, "joint"))
            children.setdefault(up, []).append(boxed)
    for kids in children.values():
        pairs += [(x, y, "siblings") for i, x in enumerate(kids) for y in kids[i + 1:]]
    met = []
    for a, b, relation in pairs:
        if a not in boxes or b not in boxes:
            continue
        first, second = boxes[a], boxes[b]
        apart = [max(first.min_m[i] - second.max_m[i], second.min_m[i] - first.max_m[i])
                 for i in range(3)]
        if all(d < 0 for d in apart):
            met.append(Neighbours(a=a, b=b, relation=relation,
                                  overlap_m=round(-max(apart), 6), gap_m=None))
        else:
            met.append(Neighbours(a=a, b=b, relation=relation, overlap_m=None, gap_m=round(
                sum(max(d, 0.0) ** 2 for d in apart) ** 0.5, 6)))
    return list(boxes.values()), met


def _matrix(q: tuple[float, float, float, float]) -> list[list[float]]:
    x, y, z, w = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def _check_tables(context: Context, args: BuildInput, out: BuildOut) -> list[Any]:
    """Each dh_table component's DH frames in the written URDF, against the table file itself
    (rdsa.verify.dh_urdf): the evidence a caller would otherwise compute on its own."""
    from rdsa.authoring.dh import read_csv
    from rdsa.contracts.spec import Transform
    from rdsa.verify import dh_urdf

    tables = [c for c in args.components if c.generator == "dh_table"]
    written = _urdf_text(context, out) if tables else None
    found: list[Any] = []
    for component in tables:
        assert component.file is not None  # a dh_table reads one: checked before writing
        if written is None:
            out.checks.append(Checked(id=dh_urdf.CHECK, status="not_run",
                                      summary="no URDF was written to check"))
            continue
        text = context.folders(write=False).input_path(component.file).read_text(
            encoding="utf-8")
        table, problems = read_csv(text)
        if table is None:
            out.checks.append(Checked(id=dh_urdf.CHECK, status="unknown", summary=(
                f"{component.file} cannot be read again: {problems[0].message}")))
            continue
        table = table.model_copy(update={"base": Transform(**component.base.model_dump())
                                         if component.base else None,
                                         "flange": Transform(**component.flange.model_dump())
                                         if component.flange else None})
        report = dh_urdf.check(written[1], table, _prefix(args, component.id), component.file)
        out.checks.append(Checked(id=report.id, status=report.status,
                                  summary=f"{written[0]}: {report.summary}"))
        found += report.diagnostics
    return found


register(Tool(
    name="build_robot", title="Build a robot from a DH table and meshes in one call",
    description="WRITES a draft, approved parts and exports under the output folder: "
    "create_draft (or open_draft when it exists), draft_generate of each component not in the "
    "draft yet, one edit_draft batch, draft_questions, finalize_draft, resolve_assembly, "
    "export_model of each target and verify_artifact, with the same checks as each of those; "
    "then, with deliver, copies the package and one URDF to the paths asked for. bodies and "
    "masses_file bind every mesh and mass in one short call: RDSA reads the masses itself. "
    "Data drawn in DH frame k of a table is in_frame dh_k (dh_0 at the table's base); jaws "
    "drawn closed in their palm frame are in_frame palm, with at_zero on the fingers. "
    "A parallel_jaws component already holds its file's adapter: mount it with a zero "
    "transform unless there is another spacer. "
    "The answer checks the DH frames and the delivered files, and gives each link's box in "
    "world at zero with the overlaps and gaps between neighbours. "
    "Checks every argument first and returns all the problems it finds at once, before "
    "writing anything. Then stops at the first answer that is not ok and returns it, with "
    "the step and what was done before it: answer it by calling again with the same "
    "arguments and the answering edits added. Guesses nothing: every mesh unit, mass and "
    "transform comes from the arguments.",
    input=BuildInput, output=BuildOut, run=build_robot, read_only=False, slow=True))


# As a workflow plan (#571) ----------------------------------------------------------------

def build_plan(context: Context, name: str, args: BuildInput) -> Any:
    """The route build_robot runs, as a workflow plan of the same granular operations: draft,
    generate, edit, questions, finalize, then resolve, check, export and verify per target
    (rdsa.workflow.exports). Written nothing: the arguments are checked as build_robot checks
    them before it writes, and the masses are read now, so the plan holds every value it
    writes. deliver has no operation of its own (build_robot copies after the exports), so it
    is refused with where the plan writes instead: <name>-<target> under the output folder."""
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
    from rdsa.workflow import WorkflowStep
    from rdsa.workflow.exports import exports_plan

    if args.deliver is not None:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_UNSUPPORTED", path="build.deliver",
            observed=args.deliver.model_dump(exclude_none=True),
            message="a workflow has no step that copies its exports to other paths",
            next_action=f"Leave deliver out: each target is exported to {name}-<target> under "
                        "the output folder, and the export step's result names the path. "
                        "build_robot delivers to the paths asked.")])
    ids = [c.id for c in args.components]
    problems: list[Any] = []
    for component in args.components:
        if component.parent is not None and component.parent.component not in ids:
            problems.append(Diagnostic(
                code="SPEC_UNKNOWN_PARENT", path=f"components.{component.id}.parent",
                observed=component.parent.component, expected=ids,
                message=f"{component.parent.component} is not a component of this call",
                next_action="Name another component of this call as the parent."))
    opened = call(context, TOOLS["open_draft"], {"project": args.project})
    existing: dict[str, Any] = {}
    if opened.status == "ok":
        from rdsa.operations.authoring import _store

        existing = dict(_store(context, write=False).open(args.project).head.components)
    _, found = _preflight(context, args, existing)
    problems += found
    if problems:
        raise DiagnosticError([d.model_copy(update={"path": f"build.{d.path}" if d.path
                                                    else "build"}) for d in problems])
    steps: list[WorkflowStep] = []

    def add(ident: str, operation: str, arguments: dict[str, Any], **more: Any) -> str:
        steps.append(WorkflowStep(id=ident, operation=operation, arguments=arguments, **more))
        return ident

    if opened.status == "ok":
        last = add("open_draft", "open_draft", {"project": args.project})
    else:
        last = add("create_draft", "create_draft", {"project": args.project, "id": args.id})
    for component in args.components:
        if component.id in existing:
            continue  # as build_robot: edits change it, not a new generation
        last = add(f"generate_{component.id}", "draft_generate", {
            "project": args.project, "expected_revision": {"$from": f"{last}.revision"},
            "id": component.id, "generator": component.generator, "file": component.file,
            **({"base": component.base.model_dump()} if component.base else {}),
            **({"tool": component.tool.model_dump()} if component.tool else {}),
            **({"top": component.top.model_dump()} if component.top else {}),
            **({"flange": component.flange.model_dump()} if component.flange else {})})
    edits = [*_body_edits(context, args), *(e.model_dump() for e in args.edits)]
    if edits:
        last = add("edit_bodies", "edit_draft", {
            "project": args.project, "expected_revision": {"$from": f"{last}.revision"},
            "edits": edits})
    revision = {"$from": f"{last}.revision"}
    for component in args.components:
        add(f"questions_{component.id}", "draft_questions", {
            "project": args.project, "component": component.id, "profile": args.profile,
            "expected_revision": revision})
    for component in args.components:
        add(f"finalize_{component.id}", "finalize_draft", {
            "project": args.project, "component": component.id, "profile": args.profile,
            "folder": component.folder, "expected_revision": revision},
            after=[f"questions_{c.id}" for c in args.components])
    spec = {"id": args.id, "instances": [{
        "id": c.id, "source": {"kind": "local", "handle": {"$from": f"finalize_{c.id}.handle"}},
        "transform": c.transform.model_dump(),
        **({"prefix": c.prefix} if c.prefix is not None else {}),
        **({"parent": {"instance": c.parent.component, "frame": c.parent.frame}}
           if c.parent else {})} for c in args.components]}
    targets = []
    for target in args.targets:
        level = _level(context, target) if args.verify else None
        targets.append({"target": target, "verify": [level] if level else []})
    return exports_plan(name, {"spec": spec}, targets, "all", steps)
