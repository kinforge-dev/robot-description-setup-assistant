"""Geometry ingestion (#293): a read-only inventory of a robot's mesh files, and their units.

``inventory`` reads a folder under a workspace's input root and writes nothing anywhere. It
records each file by its full relative path and content, measures each mesh, follows each
material library and texture it names to a file in the workspace or reports it, and checks the
mesh bindings of a RobotDefinition (#292) by exact path: two files that share a name, such as
visual/tip.stl and collision/tip.stl, are never taken for each other.

``normalize`` turns a mesh's numbers into metres in its own frame exactly once:

- STL and OBJ do not say their unit. The caller does (``Mesh.unit``); without it the answer is a
  question, MESH_UNIT_MISSING, never a default.
- COLLADA says its unit in ``<unit meter>``, which RViz and the browser already apply. RDSA
  applies it once, and ``export_scale`` (what a URDF ``<mesh scale>`` must say) is 1 for it. A
  unit the caller also gives must agree with the file (MESH_UNIT_CONFLICT otherwise). A file
  without ``<unit>`` needs the caller's unit.
- COLLADA also says its up axis. Z_UP is the robot convention and is used as it is. Another axis,
  or none (the format then means Y_UP), needs the caller to choose ``as_authored`` or ``z_up``.

``world_origin`` maps a mesh exported in common CAD (world) coordinates into its link: the
geometry origin becomes the inverse of the link's placement at the reference pose, so the mesh
bytes stay as they are.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field

from rdsa.contracts.definition import MESH_UNITS, RobotDefinition
from rdsa.contracts.diagnostics import Category, Contract, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import InventoryEntry, inventory_digest
from rdsa.contracts.spec import Transform
from rdsa.geometry.decode import (
    FORMATS,
    Decoded,
    Point,
    Reference,
    dae_unit,
    decode,
    mtl_textures,
)
from rdsa.geometry.formats import format_of, probe
from rdsa.geometry.measure import Bounds, Measurement, bounds, measure, observations
from rdsa.geometry.transform import (
    IDENTITY,
    Matrix4,
    apply,
    from_transform,
    invert,
    multiply,
    to_transform,
)
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.roots import Workspace, relative_parts

SCHEMA = "rdsa.asset-inventory"
VERSION = "1.0"
UpAxis = Literal["as_authored", "z_up"]
Role = Literal["visual", "collision", "both"]
MEDIA = {**FORMATS, ".mtl": "model/mtl", ".png": "image/png", ".jpg": "image/jpeg",
         ".jpeg": "image/jpeg", ".tga": "image/x-tga", ".bmp": "image/bmp",
         ".tif": "image/tiff", ".tiff": "image/tiff", ".gif": "image/gif"}
# Turns that bring a file's up axis to +z, as roll, pitch, yaw.
TO_Z_UP = {"Z_UP": (0.0, 0.0, 0.0), "Y_UP": (math.pi / 2, 0.0, 0.0),
           "X_UP": (0.0, -math.pi / 2, 0.0)}


def _diag(code: str, message: str, category: Category | None = None, **fields: object
          ) -> Diagnostic:
    return Diagnostic(code=code, message=message, category=category, **fields)  # type: ignore


# Contracts -----------------------------------------------------------------------------------


class ReferenceState(Contract):
    kind: Literal["material", "texture", "geometry"]
    target: str = Field(description="As the file writes it")
    path: str | None = Field(default=None, description="The file it names, under the input root")
    status: Literal["present", "missing", "external"]


class Asset(Contract):
    path: str = Field(description="Relative to the input root, with /")
    size: int
    sha256: str
    media_type: str
    kind: Literal["mesh", "material", "texture", "other"]
    uses: tuple[str, ...] = Field(default=(), description="link.geometry ids that bind it")
    roles: tuple[Role, ...] = ()
    references: tuple[ReferenceState, ...] = ()
    measurement: Measurement | None = None
    file_metres_per_unit: float | None = Field(default=None, description="COLLADA <unit meter>")
    file_up_axis: str | None = None
    authored_transform: bool = False


class Normalization(Contract):
    unit: str | None = Field(default=None, description="m, mm, cm or in, as the caller gave it")
    metres_per_unit: float | None = None
    unit_source: Literal["caller", "file", "caller_and_file"] | None = None
    up_axis: str | None = Field(default=None, description="What the file says; None for STL/OBJ")
    up_axis_turn_rpy: tuple[float, float, float] = (0.0, 0.0, 0.0)
    export_scale: float | None = Field(default=None, description="For a URDF <mesh scale>, "
                                       "given that viewers apply a COLLADA <unit> themselves")
    bounds_m: Bounds | None = Field(default=None, description="In the mesh frame, in metres")


class Binding(Contract):
    link: str
    geometry: str
    role: Role
    path: str | None = Field(default=None, description="As the definition writes it")
    resolved: str | None = Field(default=None, description="Under the input root")
    normalization: Normalization | None = None
    link_bounds_m: Bounds | None = Field(default=None, description="After the geometry origin")


class AssetInventory(Contract):
    schema_: Literal["rdsa.asset-inventory"] = Field(default="rdsa.asset-inventory",
                                                     alias="schema")
    version: str = VERSION
    folder: str
    digest: str = Field(description="sha256 of the sorted path, size, sha256 of every asset")
    assets: tuple[Asset, ...] = ()
    bindings: tuple[Binding, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = ()

    def asset(self, path: str) -> Asset | None:
        return next((a for a in self.assets if a.path == path), None)

    def binding(self, link: str, geometry: str) -> Binding | None:
        return next((b for b in self.bindings if (b.link, b.geometry) == (link, geometry)), None)


# Units and axes ------------------------------------------------------------------------------


# Formats that state their own unit and up axis. glTF is metres and +Y up by its specification.
FILE_UNIT_EVIDENCE = {"dae": "COLLADA <asset><unit meter>", "gltf": "the glTF specification "
                      "(metres)", "glb": "the glTF specification (metres)"}
FILE_UP_AXIS = {"dae": ("COLLADA", "COLLADA <asset><up_axis>"),
                "gltf": ("glTF", "the glTF specification (+Y up, front +Z)"),
                "glb": ("glTF", "the glTF specification (+Y up, front +Z)")}


def export_scale(data: bytes, path: str, unit: str, entity: str) -> float:
    """The URDF ``<mesh scale>`` of a mesh file given with ``unit`` (#422), by normalize's rule:
    a COLLADA file that states its ``<unit>`` is scaled by the viewer (assimp in RViz, the
    three.js ColladaLoader in the browser), so it gets 1. Any other file gets its unit. A unit
    that disagrees with the file's is refused: RDSA never applies both."""
    given = MESH_UNITS[unit]
    if not path.lower().endswith(".dae"):
        return given
    file = dae_unit(data, entity)
    if file is None:
        return given
    if not math.isclose(given, file, rel_tol=1e-9):
        raise DiagnosticError([_diag(
            "MESH_UNIT_CONFLICT", f"the file says 1 unit is {file:g} m, but the unit given is "
            f"{unit} ({given:g} m)", "input", entity=entity, expected=file, observed=given,
            unit="m", evidence=FILE_UNIT_EVIDENCE["dae"],
            next_action="Give the unit the file states, or correct the file. RDSA never applies "
                        "both.")])
    return 1.0


def normalize(mesh: Decoded, entity: str, unit: str | None, up_axis: UpAxis | None = None
              ) -> tuple[Normalization, list[Diagnostic], list[Point]]:
    """The unit and turn of one mesh, its points in metres in its own frame, and questions.

    Points are returned empty when a question stands, so that no size is ever guessed.
    """
    problems: list[Diagnostic] = []
    if unit is not None and unit not in MESH_UNITS:
        problems.append(_diag("MESH_UNIT_UNKNOWN", f"{unit!r} is not a length unit of a mesh",
                              "input", entity=entity, observed=unit, expected=sorted(MESH_UNITS),
                              next_action="Say whether the file's numbers are m, mm, cm or in."))
        unit = None
    given = MESH_UNITS[unit] if unit is not None else None
    file = mesh.metres_per_unit
    scale: float | None = None
    source: Literal["caller", "file", "caller_and_file"] | None = None
    if file is not None:
        if given is not None and not math.isclose(given, file, rel_tol=1e-9):
            problems.append(_diag(
                "MESH_UNIT_CONFLICT", f"the file says 1 unit is {file:g} m, but the unit given "
                f"is {unit} ({given:g} m)", "input", entity=entity,
                expected=file, observed=given, unit="m",
                evidence=FILE_UNIT_EVIDENCE.get(mesh.format, "the file"),
                next_action="Drop the unit to use the file's, or correct the file. RDSA never "
                            "applies both."))
        else:
            scale, source = file, "caller_and_file" if given is not None else "file"
    elif given is not None:
        scale, source = given, "caller"
    elif not problems:
        problems.append(_diag(
            "MESH_UNIT_MISSING", "the length unit of the mesh is unknown"
            + (": the COLLADA file has no <unit>" if mesh.format == "dae" else
               f": {mesh.format.upper()} files do not say it"), "input", entity=entity,
            expected=sorted(MESH_UNITS),
            next_action="Say whether the file's numbers are m, mm, cm or in."))
    turn = (0.0, 0.0, 0.0)
    if mesh.format in FILE_UP_AXIS:
        axis = mesh.up_axis
        if axis == "Z_UP":
            pass
        elif up_axis == "z_up" and (axis in TO_Z_UP or axis is None):
            turn = TO_Z_UP[axis or "Y_UP"]
        elif up_axis != "as_authored":
            problems.append(_diag(
                "MESH_UP_AXIS_UNCONFIRMED",
                f"the {FILE_UP_AXIS[mesh.format][0]} file's up axis is {axis}" if axis else
                "the COLLADA file names no up axis, which the format reads as Y_UP", "input",
                entity=entity, observed=axis, expected="Z_UP",
                evidence=FILE_UP_AXIS[mesh.format][1],
                next_action="Choose as_authored (keep the file's x, y, z) or z_up (turn its up "
                            "axis to +z)."))
    exported = None if scale is None else (1.0 if file is not None else scale)
    result = Normalization(unit=unit, metres_per_unit=scale, unit_source=source,
                           up_axis=mesh.up_axis, up_axis_turn_rpy=turn, export_scale=exported)
    if problems or scale is None:
        return result, problems, []
    rotation = from_transform(Transform(translation_m=(0, 0, 0), rpy_rad=turn))
    points = [apply(rotation, (x * scale, y * scale, z * scale)) for x, y, z in mesh.points]
    return result.model_copy(update={"bounds_m": bounds(points)}), [], points


# Placements ----------------------------------------------------------------------------------


def placements(definition: RobotDefinition) -> tuple[dict[str, Matrix4], list[Diagnostic]]:
    """Each link's pose in the root link at the reference pose (every joint at zero)."""
    found: dict[str, Matrix4] = {}
    problems: list[Diagnostic] = []
    root = definition.root or (definition.links[0].id if definition.links else None)
    if root is None:
        return found, problems
    found[root] = IDENTITY
    children: dict[str, list] = {}
    for joint in definition.joints:
        children.setdefault(joint.parent, []).append(joint)
    todo = [root]
    while todo:
        parent = todo.pop()
        for joint in children.get(parent, []):
            if joint.child in found:
                continue
            if joint.origin is None:
                problems.append(_diag(
                    "DEFINITION_MISSING_ORIGIN", f"where joint {joint.id} sits is unknown, so "
                    f"link {joint.child} has no placement", entity=joint.id,
                    next_action="Give the joint origin."))
                continue
            found[joint.child] = multiply(found[parent], from_transform(joint.origin))
            todo.append(joint.child)
    return found, problems


def world_origin(definition: RobotDefinition, link: str,
                 mesh_in_world: Transform | None = None) -> Transform:
    """The geometry origin that puts a mesh drawn in world (root link) coordinates into link.

    mesh_in_world is the pose of the mesh's own frame in the root link (the identity for a CAD
    export of the whole robot in one frame). Raises DEFINITION_MISSING_ORIGIN if the chain from
    the root has an unknown origin.
    """
    found, problems = placements(definition)
    if link not in found:
        raise DiagnosticError(problems or [_diag(
            "DEFINITION_LINK_UNPLACED", f"link {link} is not connected to the root", "input",
            entity=link, next_action="Connect the link with a joint.")])
    world = from_transform(mesh_in_world) if mesh_in_world is not None else IDENTITY
    return to_transform(multiply(invert(found[link]), world))


# The inventory -------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _kind(suffix: str) -> Literal["mesh", "material", "texture", "other"]:
    if suffix in FORMATS:
        return "mesh"
    if suffix == ".mtl":
        return "material"
    return "texture" if suffix in MEDIA else "other"


Status = Literal["present", "missing", "external"]


def _resolve(workspace: Workspace, base: str, target: str, kind: str = "mesh"
             ) -> tuple[str | None, Status]:
    """A referenced file under the input root, and present, missing or external."""
    if not target:
        return None, "missing"
    split = urlsplit(target)
    if (split.scheme and len(split.scheme) > 1) or target.startswith(("/", "\\")):
        return None, "external"  # http, https, file, ftp, an absolute path or another drive
    name = unquote(split.path if kind == "geometry" else target).replace("\\", "/")
    joined = PurePosixPath(base, name).as_posix()
    try:
        parts = relative_parts(joined, "reference")
    except WorkspaceError:
        return None, "external"
    shown = "/".join(parts)
    try:
        real = workspace.input_path(shown)
    except WorkspaceError as error:
        return shown, "external" if error.code == "WORKSPACE_LINK_ESCAPES" else "missing"
    return shown, "present" if real.is_file() else "missing"


def _role_hint(path: str) -> str | None:
    folders = {p.lower() for p in PurePosixPath(path).parts[:-1]}
    hints = folders & {"visual", "collision"}
    return next(iter(hints)) if len(hints) == 1 else None


def inventory(workspace: Workspace, folder: str = ".",
              definition: RobotDefinition | None = None, definition_path: str | None = None,
              up_axis: Mapping[str, UpAxis] | None = None,
              max_triangles: int | None = None, *, low_memory: bool = False,
              progress: Callable[[str], None] | None = None,
              skip: Collection[str] = ()) -> AssetInventory:
    """Read every file under folder and the definition's mesh bindings. Writes nothing.

    Mesh paths of the definition are relative to definition_path's folder (or to folder).
    up_axis answers MESH_UP_AXIS_UNCONFIRMED per mesh path under the input root.

    Memory (#333): files with the same bytes are decoded once. A mesh's points and triangles
    are dropped once it is measured, unless a definition will bind it; with low_memory they
    are dropped too and a bound mesh is decoded again when it is bound, one at a time. The
    answer is the same either way. progress, if given, is called with each file's path before
    it is decoded. Meshes in skip are listed with their size and SHA-256 but not decoded (the
    caller says why: MEMORY_LIMIT_REACHED).
    """
    limits = workspace.limits
    files, escaping = workspace.files(folder)
    problems: list[Diagnostic] = [
        _diag("WORKSPACE_LINK_ESCAPES", "a symlink leads out of the input root; it is not read",
              entity=shown, next_action="Copy the file into the workspace instead of linking "
                                        "to it.") for shown in escaping]
    total = 0
    entries: dict[str, tuple[Path, int, str]] = {}
    for file in files:
        size = file.stat().st_size
        total += size
        if total > limits.max_total_bytes:
            raise WorkspaceError("INPUT_TOO_LARGE", "the folder is larger than allowed",
                                 entity=folder, expected=limits.max_total_bytes, unit="byte",
                                 next_action="Inspect a smaller folder.")
        shown = workspace.relative(file) if not file.is_symlink() else workspace._shown(file)
        entries[shown] = (file, size, _sha256(file))

    decoded: dict[str, Decoded] = {}
    references: dict[str, list[ReferenceState]] = {}
    measured: dict[str, Measurement] = {}
    same_bytes: dict[str, tuple[Decoded, Measurement]] = {}  # by SHA-256
    keep_points = definition is not None and not low_memory
    left_out = {entries[p][2]: p for p in sorted(skip, reverse=True) if p in entries}
    for shown, (file, _size, _digest) in entries.items():
        suffix = file.suffix.lower()
        base = PurePosixPath(shown).parent.as_posix()
        refs: list[Reference] = []
        if suffix in FORMATS:
            with file.open("rb") as stream:
                head = stream.read(65536)
            shown_as, claimed = probe(head, _size), format_of(file)
            if shown_as is not None and shown_as != claimed:
                problems.append(_diag(
                    "MESH_FORMAT_MISMATCH", f"the file is named {suffix} but its content is "
                    f"{shown_as.upper()}", "artifact", entity=shown, expected=claimed,
                    observed=shown_as, evidence="the file's first bytes",
                    next_action="Rename the file to its real format, or export it again."))
                continue
            known = same_bytes.get(_digest)
            if shown in skip:
                continue
            twin = left_out.get(_digest)
            if twin is not None:
                problems.append(_diag(
                    "MESH_NOT_READ", f"this file has the same bytes as {twin}, which was left "
                    "out", "environment", severity="warning", entity=shown, observed=twin,
                    next_action=f"See the diagnostic of {twin}."))
                continue
            if known is not None:
                decoded[shown], measured[shown] = known
                mesh = known[0]
            else:
                if progress is not None:
                    progress(shown)
                try:
                    mesh = decode(file, shown, limits, root=workspace.input_root, **(
                        {"max_triangles": max_triangles} if max_triangles else {}))
                except WorkspaceError as error:
                    if error.code == "JOB_CANCELLED":
                        raise
                    problems += error.diagnostics
                    continue
                found = measure(mesh)
                if not keep_points:
                    mesh = replace(mesh, points=[], triangles=[])
                decoded[shown], measured[shown] = mesh, found
                same_bytes[_digest] = (mesh, found)
            problems += observations(measured[shown], shown)
            refs = mesh.references
        elif suffix == ".mtl":
            refs = mtl_textures(file.read_bytes()) if file.stat().st_size <= limits.max_file_bytes \
                else []
        states = []
        for ref in refs:
            path, status = _resolve(workspace, base, ref.target, ref.kind)
            states.append(ReferenceState(kind=ref.kind, target=ref.target, path=path,
                                         status=status))
            where = f"line {ref.line}" if ref.line else None
            if status == "external":
                problems.append(_diag(
                    "MESH_EXTERNAL_REFERENCE", f"the {ref.kind} {ref.target!r} is outside the "
                    "workspace; RDSA does not fetch or follow it", "policy", entity=shown,
                    path=ref.target, role=ref.kind, evidence=where,
                    next_action=f"Copy the {ref.kind} next to the mesh and name it by a "
                                "relative path."))
            elif status == "missing":
                problems.append(_diag(
                    "MESH_REFERENCE_MISSING", f"the {ref.kind} {ref.target!r} that this file "
                    "names is not in the workspace", "artifact", entity=shown, path=ref.target,
                    role=ref.kind, severity="warning", evidence=where,
                    next_action=f"Add the {ref.kind} file, or remove the reference. The mesh "
                                "is shown without it."))
        references[shown] = states

    def load(shown: str) -> Decoded | None:
        """A bound mesh with its points: kept, or decoded again (low_memory)."""
        mesh = decoded.get(shown)
        if mesh is None or keep_points:
            return mesh
        if progress is not None:
            progress(shown)
        return decode(entries[shown][0], shown, limits, root=workspace.input_root, **(
            {"max_triangles": max_triangles} if max_triangles else {}))

    bindings, uses = _bind(workspace, definition, definition_path, folder, load, entries,
                           up_axis or {}, problems)

    by_content: dict[str, list[str]] = {}
    for shown, (_file, _size, digest) in entries.items():
        by_content.setdefault(digest, []).append(shown)
    for same in by_content.values():
        if len(same) > 1:
            problems.append(_diag(
                "MESH_DUPLICATE_CONTENT", "these files have the same bytes", "artifact",
                severity="info", entity=same[0], observed=same,
                next_action="Nothing to do if both are meant; each keeps its own path."))
    for shown, (file, _size, _digest) in entries.items():
        if definition is not None and file.suffix.lower() in FORMATS and shown in decoded \
                and not uses.get(shown):
            hint = _role_hint(shown)
            problems.append(_diag(
                "MESH_UNBOUND", "no geometry of the definition uses this mesh", "input",
                severity="info", entity=shown, expected=hint,
                next_action=f"Bind it to a link (its folder suggests {hint})." if hint and
                definition is not None else "Bind it to a link's geometry and give its role."))

    assets = []
    for shown, (file, size, digest) in sorted(entries.items()):
        suffix = file.suffix.lower()
        shape = decoded.get(shown)
        assets.append(Asset(
            path=shown, size=size, sha256=digest, media_type=MEDIA.get(
                suffix, "application/octet-stream"), kind=_kind(suffix),
            uses=tuple(sorted(f"{link}.{geometry}" for link, geometry, _role in
                              uses.get(shown, []))),
            roles=tuple(sorted({role for _l, _g, role in uses.get(shown, [])})),
            references=tuple(references.get(shown, [])), measurement=measured.get(shown),
            file_metres_per_unit=shape.metres_per_unit if shape else None,
            file_up_axis=shape.up_axis if shape else None,
            authored_transform=shape.authored if shape else False))
    digest = inventory_digest([InventoryEntry(path=a.path, size=a.size, sha256=a.sha256)
                               for a in assets])
    return AssetInventory(folder=folder, digest=digest, assets=tuple(assets),
                          bindings=tuple(bindings), diagnostics=tuple(problems))


def _bind(workspace: Workspace, definition: RobotDefinition | None, definition_path: str | None,
          folder: str, load: Callable[[str], Decoded | None], entries: Mapping[str, object],
          up_axis: Mapping[str, UpAxis], problems: list[Diagnostic]
          ) -> tuple[list[Binding], dict[str, list[tuple[str, str, Role]]]]:
    bindings: list[Binding] = []
    uses: dict[str, list[tuple[str, str, Role]]] = {}
    if definition is None:
        return bindings, uses
    base = PurePosixPath(definition_path).parent.as_posix() if definition_path else folder
    by_name: dict[str, list[str]] = {}
    for shown in entries:
        by_name.setdefault(PurePosixPath(shown).name.lower(), []).append(shown)
    for i, link in enumerate(definition.links):
        for j, geometry in enumerate(link.geometry):
            if geometry.shape != "mesh":
                continue
            where = f"links[{i}].geometry[{j}].mesh"
            entity = f"{link.id}.{geometry.id}"
            mesh = geometry.mesh
            if mesh is None or mesh.path is None:
                bindings.append(Binding(link=link.id, geometry=geometry.id, role=geometry.role))
                continue  # readiness asks DEFINITION_MISSING_MESH
            resolved, status = _resolve(workspace, base, mesh.path)
            binding = Binding(link=link.id, geometry=geometry.id, role=geometry.role,
                              path=mesh.path)
            if status != "present" or resolved is None or resolved not in entries:
                candidates = sorted(by_name.get(PurePosixPath(mesh.path).name.lower(), []))
                problems.append(_diag(
                    "MESH_EXTERNAL_REFERENCE" if status == "external" else "MESH_FILE_MISSING",
                    f"the {geometry.role} mesh of {entity} is "
                    + ("outside the workspace" if status == "external" else
                       ("not in the inventoried folder" if status == "present" else
                        "not in the workspace")),
                    "policy" if status == "external" else "input", path=f"{where}.path",
                    entity=entity, role=f"{geometry.role} mesh", observed=mesh.path,
                    expected=candidates or None,
                    next_action="Give the full relative path of the file. Files with the same "
                                "name are listed but never used in its place."
                    if candidates else "Add the file or correct the path."))
                bindings.append(binding)
                continue
            binding = binding.model_copy(update={"resolved": resolved})
            uses.setdefault(resolved, []).append((link.id, geometry.id, geometry.role))
            hint = _role_hint(resolved)
            if hint and geometry.role != "both" and hint != geometry.role:
                problems.append(_diag(
                    "MESH_ROLE_FOLDER_MISMATCH", f"the {geometry.role} mesh of {entity} is in "
                    f"a {hint} folder", "input", severity="warning", path=f"{where}.path",
                    entity=entity, observed=resolved, expected=geometry.role,
                    next_action="Check that this is the file you meant."))
            found = load(resolved)
            if found is None:  # unreadable: its diagnostic is already listed
                bindings.append(binding)
                continue
            norm, questions, points = normalize(found, resolved, mesh.unit, up_axis.get(resolved))
            for question in questions:
                problems.append(question.model_copy(update={
                    "path": f"{where}.unit" if "UNIT" in question.code else where,
                    "role": f"{geometry.role} mesh", "entity": entity,
                    "evidence": resolved + (f", {question.evidence}" if question.evidence
                                            else "")}))
            link_box = None
            if points and geometry.origin is not None:
                placed = from_transform(geometry.origin)
                link_box = bounds([apply(placed, p) for p in points])
            bindings.append(binding.model_copy(update={"normalization": norm,
                                                       "link_bounds_m": link_box}))
    return bindings, uses


def link_points(workspace: Workspace, definition: RobotDefinition, link: str, geometry: str,
                definition_path: str | None = None, up_axis: UpAxis | None = None,
                frame: Literal["link", "root"] = "link") -> list[Point]:
    """The points of one bound mesh in metres, in its link or in the root link at the reference
    pose. Raises a DiagnosticError with the questions that block it."""
    target = definition.link(link)
    shape = next((g for g in target.geometry if g.id == geometry), None) if target else None
    if shape is None or shape.mesh is None or shape.mesh.path is None:
        raise DiagnosticError([_diag("DEFINITION_MISSING_MESH", f"{link}.{geometry} names no "
                                     "mesh file", "input", entity=f"{link}.{geometry}")])
    base = PurePosixPath(definition_path).parent.as_posix() if definition_path else "."
    resolved, status = _resolve(workspace, base, shape.mesh.path)
    if status != "present" or resolved is None:
        raise DiagnosticError([_diag("MESH_FILE_MISSING", "the mesh is not in the workspace",
                                     "input", entity=f"{link}.{geometry}",
                                     observed=shape.mesh.path)])
    mesh = decode(workspace.input_path(resolved), resolved, workspace.limits,
                  root=workspace.input_root)
    _norm, questions, points = normalize(mesh, resolved, shape.mesh.unit, up_axis)
    if questions:
        raise DiagnosticError(questions)
    if shape.origin is None:
        raise DiagnosticError([_diag("DEFINITION_MISSING_ORIGIN", f"where {link}.{geometry} "
                                     "sits is unknown", entity=f"{link}.{geometry}")])
    placed = from_transform(shape.origin)
    if frame == "root":
        found, missing = placements(definition)
        if link not in found:
            raise DiagnosticError(missing or [_diag("DEFINITION_LINK_UNPLACED", f"link {link} "
                                                    "is not connected to the root", "input")])
        placed = multiply(found[link], placed)
    return [apply(placed, p) for p in points]


__all__ = ["Asset", "AssetInventory", "Binding", "Normalization", "ReferenceState",
           "inventory", "link_points", "normalize", "placements", "world_origin"]
