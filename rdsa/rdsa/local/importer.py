"""Import a part of the user's own from files they chose (#249).

Accepted inputs, all under the input root of the workspace and named explicitly:

- an expanded URDF, a package folder or a package ZIP (also a bundle that RDSA exported), for an
  arm, a gripper or a base. An arm needs a joint that moves.
- one mesh (STL, OBJ or COLLADA) for a rigid gripper, tool, base or fixture. One mesh is never an
  arm. STL and OBJ need their unit; a COLLADA file names its own.

Every file is first inspected (rdsa.inspection): a description with an error never becomes a part.
Mesh addresses are resolved by their whole path, as inspection does: package://<package>/<path>
in a package of the input, a relative path from the URDF's folder. A file with the same name in
another folder is never taken instead (#158). A xacro file is refused: running it would run code
of the package, and its macros could not be kept; the user expands it.

Frames are offered, not guessed: the flange of an arm or base is the one leaf link of its tree,
or the user picks one of several. A tool point is only what the user names. The frame for the
next part of a single mesh is only what the user gives; the box around the mesh suggests one.
"""
from __future__ import annotations

import hashlib
import math
import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.evidence import InventoryEntry, inventory_digest
from rdsa.contracts.spec import ID_PATTERN
from rdsa.workspace.roots import Workspace

from . import meshes
from .parts import PREFIX, LocalPart, LocalStore, SourceFile, finite, mesh_part_urdf, num

MOVABLE = ("revolute", "continuous", "prismatic", "planar", "floating")
SHOWN = 20  # candidate links in a question at most
Vec3 = tuple[float, float, float]
ZERO: Vec3 = (0.0, 0.0, 0.0)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    path: str = Field(description="A URDF, a package folder or ZIP, or one STL, OBJ or DAE mesh, "
                      "relative to the input folder")
    kind: Literal["arm", "end_effector", "base"] = Field(
        description="arm needs a URDF with a joint that moves; a gripper, tool, base or fixture "
        "can be one mesh")
    id: str | None = Field(default=None, pattern=ID_PATTERN, max_length=40,
                           description="Names its links in an assembly. Default custom_<name>")
    name: str | None = Field(default=None, max_length=80)
    entry: str | None = Field(default=None, description="Which URDF, when the folder holds "
                              "several")
    flange: str | None = Field(default=None, description="Link the next part goes on (arm, base)")
    tcp: str | None = Field(default=None, description="Link of the tool point, if the URDF has one")
    unit: Literal["m", "mm", "cm", "in"] | None = Field(
        default=None, description="Unit of an STL or OBJ mesh. Required: those files have none")
    mesh_xyz_m: Vec3 = Field(default=ZERO, description="Where the mesh sits in its link")
    mesh_rpy_rad: Vec3 = Field(default=ZERO)
    frame_xyz_m: Vec3 | None = Field(
        default=None, description="Of one mesh: the frame for the next part (top of a base) or "
        "the tool point (gripper), in the link")
    frame_rpy_rad: Vec3 = Field(default=ZERO)
    mass_kg: float | None = Field(default=None, gt=0, description="Of one mesh: its mass, if "
                                  "known; the inertia is then estimated from its box")


@dataclass
class Outcome:
    status: Literal["ok", "needs_input", "refused"]
    part: LocalPart | None = None
    diagnostics: list[Diagnostic] = field(default_factory=list)
    needs: tuple[str, str, list[str]] | None = None  # field, question, options
    candidates: dict[str, list[str]] = field(default_factory=dict)
    report: Any = None  # the InspectionReport of a URDF


def _refused(code: str, message: str, **extra: Any) -> Outcome:
    return Outcome(status="refused", diagnostics=[Diagnostic(code=code, message=message,
                                                             **extra)])


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:30]
    return slug or "part"


def part_id(args: Input, taken: set[str]) -> str:
    if args.id:
        return args.id
    stem = Path(args.path.rstrip("/")).name.split(".")[0]
    base = f"custom_{_slug(args.name or stem)}"
    found, n = base, 2
    while found in taken:
        found, n = f"{base}_{n}", n + 1
    return found


def _sha(file: Path) -> tuple[str, int]:
    data = file.read_bytes()
    return hashlib.sha256(data).hexdigest(), len(data)


def import_part(workspace: Workspace, args: Input, store: LocalStore,
                taken: set[str] | None = None) -> Outcome:
    """Inspect, normalize and copy one part. ``taken``: ids that are in use (catalog and
    session), which the part's id may not have."""
    taken = set(taken or ()) | store.ids()
    identifier = part_id(args, taken)
    if identifier in taken:
        return _refused("LOCAL_PART_NAME_CONFLICT", f"the id {identifier} is in use already",
                        entity=identifier, path="id",
                        next_action="Choose another id; a catalog id is never reused.")
    source = workspace.input_path(args.path)
    if source.is_file() and source.suffix.lower() in meshes.FORMATS:
        return _mesh(workspace, args, store, identifier, source)
    if source.is_file() and source.suffix.lower() == ".zip":
        from rdsa.workspace.archives import extract_zip

        with tempfile.TemporaryDirectory(prefix="rdsa-import-") as scratch:
            unpacked = Path(scratch, "in")
            extract_zip(source, unpacked, workspace.limits)
            Path(scratch, "out").mkdir()
            inner = Workspace(unpacked, Path(scratch, "out"), workspace.limits)
            found = _urdf(inner, args.model_copy(update={"path": "."}), store, identifier,
                          f"{args.path}!/")
            if found.part is not None:  # the source is the archive, as the caller named it
                digest, size = _sha(source)
                files = (SourceFile(args.path, digest, size, "zip"), *found.part.files)
                found.part = _with(found.part, input=args.path, files=files)
            return found
    if args.unit is not None:
        return _refused("LOCAL_PART_UNIT_CONFLICT", "a unit is given for a URDF; its meshes "
                        "are scaled by the URDF itself", path="unit",
                        next_action="Leave unit out, or import one mesh file.")
    return _urdf(workspace, args, store, identifier, "")


def _with(part: LocalPart, **changes: Any) -> LocalPart:
    from dataclasses import replace

    return replace(part, **changes)


# One URDF ------------------------------------------------------------------------------------

def _urdf(workspace: Workspace, args: Input, store: LocalStore, identifier: str,
          shown: str) -> Outcome:
    from rdsa.inspection import inspect_description

    report = inspect_description(workspace, args.path, entry=args.entry)
    if report.needs_choice:
        options = list(report.entry_points)
        return Outcome(status="needs_input", report=report, candidates={"entry": options},
                       needs=("entry", f"{args.path} holds {len(options)} descriptions; which "
                              "one is the part?", options))
    if report.entry is None:
        return Outcome(status="refused", report=report, diagnostics=[Diagnostic(
            code="LOCAL_PART_NOT_FOUND", entity=args.path, message="no URDF was found here",
            next_action="Give a URDF file, a package folder or one mesh.")])
    if report.entry.endswith(".xacro"):
        return Outcome(status="refused", report=report, diagnostics=[Diagnostic(
            code="LOCAL_PART_XACRO", entity=shown + report.entry, role="description",
            message="only an expanded URDF can be imported: expanding xacro runs code of the "
                    "package, and its macros could not be kept",
            next_action="Run `xacro <file> > robot.urdf` yourself and import robot.urdf.")])
    errors = [d for d in report.diagnostics if d.severity == "error"]
    outside = [d for d in report.diagnostics if d.code in (
        "PACKAGE_NOT_IN_WORKSPACE", "MESH_REMOTE_NOT_FETCHED", "MESH_URI_ABSOLUTE")]
    if errors or outside:
        found = [*errors, *(d.model_copy(update={
            "code": "LOCAL_PART_MESH_OUTSIDE", "severity": "error",
            "message": f"{d.observed} is not in the imported files: {d.message}",
            "next_action": "Put the package or the mesh into the folder you import."})
            for d in outside)]
        return Outcome(status="refused", report=report, diagnostics=found)
    if report.diagnostics_dropped:
        return Outcome(status="refused", report=report, diagnostics=[Diagnostic(
            code="LOCAL_PART_TOO_MANY_FINDINGS", entity=args.path,
            message=f"{report.diagnostics_dropped} findings were not shown, so this part cannot "
                    "be checked whole", next_action="Fix the findings shown and import again.")])
    file = workspace.input_root.joinpath(*report.entry.split("/"))
    from rdsa.workspace.safe_xml import parse_xml

    robot = parse_xml(file.read_bytes(), workspace.limits, entity=report.entry)
    packages = {p.name: workspace.input_root.joinpath(*p.path.split("/"))
                for p in report.packages if p.path not in ("", ".")} | {
        p.name: workspace.input_root for p in report.packages if p.path in ("", ".")}
    joints = robot.findall("joint")
    if args.kind == "arm" and not any(j.get("type") in MOVABLE for j in joints):
        return Outcome(status="refused", report=report, diagnostics=[Diagnostic(
            code="LOCAL_PART_NOT_JOINTED", entity=shown + report.entry, observed=len(joints),
            message="an arm needs a joint that moves, and this URDF has none",
            next_action="Import the arm's jointed URDF, or import this as a base or tool.")])
    folder = store.folder()
    try:
        return _normalize(workspace, args, identifier, shown, report, file, robot, packages,
                          folder)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _contained(root: Path, folder: Path, relative: str) -> Path | None:
    path = Path(folder, unquote(relative))
    try:
        real = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    return real if real.is_file() and root in real.parents else None


def _resolve(workspace: Workspace, uri: str, urdf: Path, packages: dict[str, Path]
             ) -> Path | None:
    """The file of a mesh address by its whole path, as inspection resolves it."""
    root = workspace.input_root
    scheme, colon, rest = uri.partition("://")
    if scheme == "package" and colon:
        package, _, relative = rest.partition("/")
        return _contained(root, packages[package], relative) if package in packages else None
    if scheme == "file" and colon:
        real = Path(unquote(urlsplit(uri).path)).resolve()
        return real if real.is_file() and root in real.parents else None
    if colon:
        return None
    return _contained(root, urdf.parent, uri)


def _normalize(workspace: Workspace, args: Input, identifier: str, shown: str, report: Any,
               file: Path, robot: ET.Element, packages: dict[str, Path],
               folder: Path) -> Outcome:
    root = workspace.input_root
    copied: dict[str, str] = {}
    files: dict[str, SourceFile] = {}
    notes: list[Diagnostic] = []

    def copy(real: Path, role: str) -> str:
        relative = real.relative_to(root).as_posix()
        if relative not in copied:
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(real, target)
            digest, size = _sha(target)
            unit = meshes.dae_unit(target.read_bytes()) if real.suffix.lower() == ".dae" \
                else None
            copied[relative] = digest
            files[relative] = SourceFile(shown + relative, digest, size, role, unit)
        return relative

    for mesh in robot.iter("mesh"):
        uri = mesh.get("filename") or ""
        real = _resolve(workspace, uri, file, packages)
        if real is None:  # inspection found it; anything else is a refusal, not a guess
            raise DiagnosticError([Diagnostic(
                code="LOCAL_PART_MESH_OUTSIDE", entity=uri, role="mesh",
                message=f"{uri} is not a file of the imported folder",
                next_action="Put the mesh into the folder you import.")])
        relative = copy(real, "mesh")
        mesh.set("filename", f"{PREFIX}{identifier}/{relative}")
        if real.suffix.lower() == ".dae":
            for match in meshes.TEXTURE.finditer(real.read_bytes()):
                picture = unquote(match[1].decode("utf-8", "replace"))
                found = None if re.match(r"^[a-z][a-z0-9+.-]*:|^/", picture, re.I) \
                    else _contained(root, real.parent, picture)
                if found is None:
                    notes.append(Diagnostic(
                        code="LOCAL_PART_TEXTURE_MISSING", severity="warning", entity=picture,
                        role="texture", message=f"{picture} of {uri} is not beside it, so it "
                        "is not copied", next_action="Add the picture beside the mesh, or "
                        "accept the mesh without it."))
                elif found.relative_to(root).as_posix() != posixpath_join(
                        real.relative_to(root).as_posix(), picture):
                    notes.append(Diagnostic(
                        code="LOCAL_PART_TEXTURE_MISSING", severity="warning", entity=picture,
                        role="texture", message=f"{picture} of {uri} is reached through a "
                        "link, so it is not copied", next_action="Copy the picture instead."))
                else:
                    copy(found, "texture")
    for item in report.inputs:  # what inspection read: the URDF and package.xml too
        if item.role in ("urdf", "package.xml") and item.path not in files:
            files[item.path] = SourceFile(shown + item.path, item.sha256, item.size, item.role)
    # The part stands on "world", as a catalog part does.
    links = [link.get("name") or "" for link in robot.findall("link")]
    children: dict[str, list[str]] = {}
    for joint in robot.findall("joint"):
        parent, child = joint.find("parent"), joint.find("child")
        if parent is not None and child is not None:
            children.setdefault(parent.get("link") or "", []).append(child.get("link") or "")
    has_parent = {c for cs in children.values() for c in cs}
    tops = [name for name in links if name not in has_parent]
    top = tops[0]
    if top != "world":
        world = ET.Element("link", {"name": "world"})
        joint = ET.Element("joint", {"name": f"{identifier}_mount", "type": "fixed"})
        ET.SubElement(joint, "parent", {"link": "world"})
        ET.SubElement(joint, "child", {"link": top})
        ET.SubElement(joint, "origin", {"xyz": "0 0 0", "rpy": "0 0 0"})
        robot.insert(0, joint)
        robot.insert(0, world)
        start = top
    else:
        below = children.get("world", [])
        if len(below) != 1:
            return Outcome(status="refused", report=report, diagnostics=[Diagnostic(
                code="LOCAL_PART_NOT_ONE_TREE", entity="world", observed=below,
                message=f"world holds {len(below)} links; a part stands on one",
                next_action="Join the links under one root link.")])
        start = below[0]
    own = [name for name in links if name != "world"]
    leaves = sorted(name for name in own if not children.get(name))
    candidates = {"flange": leaves[:SHOWN], "tcp": leaves[:SHOWN]}
    sources: dict[str, str] = {"mount": "the root link of the URDF"}
    for wanted, value in (("flange", args.flange), ("tcp", args.tcp)):
        if value is not None and value not in own:
            return Outcome(status="refused", report=report, candidates=candidates,
                           diagnostics=[Diagnostic(
                               code="LOCAL_PART_FRAME_UNKNOWN", path=wanted, observed=value,
                               expected=leaves[:SHOWN], message=f"the URDF has no link {value}",
                               next_action=f"Give one of its links as {wanted}.")])
    flange = args.flange
    if flange is not None:
        sources["flange"] = "the user"
    elif args.kind in ("arm", "base"):
        if len(leaves) == 1:
            flange = leaves[0]
            sources["flange"] = "derived: the only link at the end of the tree"
        else:
            return Outcome(status="needs_input", report=report, candidates=candidates,
                           needs=("flange", f"which link does the next part go on? The URDF "
                                  f"ends in {len(leaves)} links", leaves[:SHOWN]))
    tcp = args.tcp
    if tcp is not None:
        sources["tcp"] = "the user"
    elif args.kind == "end_effector":
        notes.append(Diagnostic(
            code="LOCAL_PART_TCP_UNKNOWN", severity="warning", path="tcp",
            message="no tool point was named, so this tool has none; it is never guessed",
            expected=leaves[:SHOWN], next_action="Import again with tcp set to a link."))
    notes += _carried(robot)
    masses = [_mass(link) for link in robot.findall("link")
              if link.find("visual") is not None or link.find("collision") is not None
              or link.find("inertial") is not None]
    mass = sum(m for m in masses if m is not None) if masses and None not in masses else None
    urdf = '<?xml version="1.0"?>\n' + ET.tostring(robot, encoding="unicode") + "\n"
    entries = [InventoryEntry(path=f.path, size=f.size, sha256=f.sha256)
               for f in files.values()]
    part = LocalPart(
        id=identifier, kind=args.kind, name=args.name or robot.get("name") or identifier,
        urdf=urdf, root=start, flange=flange, tcp=tcp, mass_kg=mass, input=shown + args.path
        if args.path != "." else shown.rstrip("!/"), entry=shown + report.entry,
        input_digest=inventory_digest(entries), files=tuple(sorted(
            files.values(), key=lambda f: f.path)),
        copied=tuple(sorted(copied.items())), folder=folder, notes=tuple(notes),
        frame_sources=sources)
    return Outcome(status="ok", part=part, diagnostics=list(notes), candidates=candidates,
                   report=report)


def posixpath_join(mesh: str, picture: str) -> str:
    import posixpath

    return posixpath.normpath(posixpath.join(posixpath.dirname(mesh), picture))


def _mass(link: ET.Element) -> float | None:
    mass = link.find("inertial/mass")
    try:
        value = float(mass.get("value", "")) if mass is not None else None
    except ValueError:
        return None
    return value if value is not None and math.isfinite(value) else None


def _carried(robot: ET.Element) -> list[Diagnostic]:
    """Elements that are kept as they are but mean something only to one runtime."""
    from rdsa.resolve import EXTENSIONS

    found = []
    for node in robot:
        if node.tag in ("link", "joint", "material"):
            continue
        known = node.tag in EXTENSIONS
        found.append(Diagnostic(
            code="LOCAL_PART_EXTENSION_KEPT", severity="info" if known else "warning",
            entity=node.get("name") or node.get("reference") or node.tag, role=node.tag,
            message=f"<{node.tag}> is kept as it is" + ("" if known else
                                                          ", and RDSA does not interpret it"),
            next_action="Check that the target you export to understands it."))
    return found


# One mesh -----------------------------------------------------------------------------------

def _mesh(workspace: Workspace, args: Input, store: LocalStore, identifier: str,
          source: Path) -> Outcome:
    shown = workspace.relative(source)
    if args.kind == "arm":
        return _refused("LOCAL_PART_NOT_JOINTED", "one mesh has no joints, so it cannot be an "
                        "arm", entity=shown, role="mesh",
                        next_action="Import the arm's URDF with its meshes.")
    if args.entry or args.flange or args.tcp:
        return _refused("ARGUMENT_INVALID", "entry, flange and tcp name parts of a URDF; one "
                        "mesh has one link", path="flange" if args.flange else
                        "tcp" if args.tcp else "entry",
                        next_action="Give frame_xyz_m and frame_rpy_rad for the frame instead.")
    suffix = source.suffix.lower()
    data = source.read_bytes()
    notes: list[Diagnostic] = []
    if suffix == ".dae":
        unit = meshes.dae_unit(data)
        if args.unit is not None and abs(meshes.UNITS[args.unit] - (unit or 1.0)) > 1e-12:
            return _refused("LOCAL_PART_UNIT_CONFLICT", f"the COLLADA file says its unit is "
                            f"{unit or 1.0} m, not {args.unit}", path="unit", entity=shown,
                            observed=args.unit, expected=unit or 1.0, unit="m",
                            next_action="Leave unit out: the file's own unit is used.")
        scale = 1.0  # RViz and the browser apply the file's unit themselves
        unit_m = unit or 1.0
        if unit is None:
            notes.append(Diagnostic(
                code="LOCAL_PART_UNIT_DEFAULT", severity="info", entity=shown, unit="m",
                message="the COLLADA file names no unit, which means metres"))
    else:
        if args.unit is None:
            return Outcome(status="needs_input", needs=(
                "unit", f"in which unit is {shown} drawn? {suffix.upper()[1:]} files do not say",
                list(meshes.UNITS)), candidates={"unit": list(meshes.UNITS)})
        scale = unit_m = meshes.UNITS[args.unit]
    if not (finite(args.mesh_xyz_m) and finite(args.mesh_rpy_rad) and finite(args.frame_rpy_rad)):
        return _refused("ARGUMENT_INVALID", "a placement is not finite", path="mesh_xyz_m")
    raw = meshes.raw_box(source)
    box = meshes.placed_box(raw, scale, args.mesh_xyz_m, args.mesh_rpy_rad) if raw else None
    if box is None:
        notes.append(Diagnostic(
            code="LOCAL_PART_SIZE_UNKNOWN", severity="warning", entity=shown,
            message="the points of this file are not read here, so its size is not known",
            next_action="Give its mass, inertia and frames yourself; none is estimated."))
    candidates: dict[str, list[str]] = {}
    if box is not None:
        (x0, y0, z0), (x1, y1, z1) = box
        middle = ((x0 + x1) / 2, (y0 + y1) / 2)
        candidates["frame_xyz_m"] = [f"{num(middle[0])} {num(middle[1])} {num(z1)}",
                                     f"{num(middle[0])} {num(middle[1])} {num(z0)}"]
    if args.frame_xyz_m is None:
        what = "the top, where the arm goes" if args.kind == "base" else "the tool point"
        return Outcome(status="needs_input", candidates=candidates, diagnostics=notes, needs=(
            "frame_xyz_m", f"where is {what} of {shown}, in metres in its link? The box around "
            "the mesh suggests the middle of its top or bottom face", candidates.get(
                "frame_xyz_m", [])))
    if not finite(args.frame_xyz_m):
        return _refused("ARGUMENT_INVALID", "frame_xyz_m is not finite", path="frame_xyz_m")
    mass = args.mass_kg or 0.0
    size = center = ZERO
    if mass and box is not None:
        size = tuple(box[1][i] - box[0][i] for i in range(3))  # type: ignore[assignment]
        center = tuple((box[1][i] + box[0][i]) / 2 for i in range(3))  # type: ignore[assignment]
        notes.append(Diagnostic(
            code="INERTIAL_ESTIMATED", severity="info", entity=f"{identifier}_link",
            role="inertial", message="the inertia is that of a solid box around the mesh, of the "
            "mass you gave", evidence="estimated", next_action="Give a measured inertia if the "
            "simulation needs it."))
    elif mass:
        return _refused("LOCAL_PART_SIZE_UNKNOWN", "a mass without a size gives no inertia, and "
                        "none is guessed", path="mass_kg", entity=shown,
                        next_action="Import it as STL or OBJ, or leave the mass out.")
    else:
        notes.append(Diagnostic(
            code="INERTIAL_UNKNOWN", severity="warning", entity=f"{identifier}_link",
            role="inertial", message="no mass was given, so the part has no inertial",
            next_action="Give mass_kg; a physics target needs it."))
    folder = store.folder()
    relative = source.name
    shutil.copyfile(source, folder / relative)
    digest, size_bytes = _sha(folder / relative)
    urdf = mesh_part_urdf(identifier, relative, scale, args.mesh_xyz_m, args.mesh_rpy_rad,
                          args.frame_xyz_m, args.frame_rpy_rad, mass, size, center)
    frame = "flange" if args.kind == "base" else "tcp"
    part = LocalPart(
        id=identifier, kind=args.kind, name=args.name or source.stem, urdf=urdf,
        root=f"{identifier}_link", flange=f"{identifier}_flange",
        tcp=f"{identifier}_flange" if args.kind == "end_effector" else None,
        mass_kg=args.mass_kg, input=shown, entry=None,
        input_digest=inventory_digest([InventoryEntry(path=shown, size=size_bytes,
                                                      sha256=digest)]),
        files=(SourceFile(shown, digest, size_bytes, "mesh", unit_m),),
        copied=((relative, digest),), folder=folder, notes=tuple(notes),
        frame_sources={"mount": "the origin of the mesh's link", frame: "the user"})
    return Outcome(status="ok", part=part, diagnostics=notes, candidates=candidates)
