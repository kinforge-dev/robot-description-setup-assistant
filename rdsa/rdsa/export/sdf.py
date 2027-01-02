"""A relocatable Gazebo model directory (SDFormat 1.11) from a ResolvedModel and its URDF
bundle (#254).

Layout, in a folder of its own that can be moved anywhere:

    model.config     name, SDFormat version and the file to open; the source revision
    model.sdf        the model; every mesh URI is relative to this file
    meshes/...       the meshes of the bundle, byte for byte (Gazebo reads STL, DAE and OBJ),
                     and for collisions a <stem>.collision.obj beside each OBJ or DAE that
                     has no normals (see below)
    gazebo.json      rdsa.gazebo/1: what each link and joint became, losses, assumptions
    physical.json    rdsa.physical-record: where each inertial came from (#251), written by
                     the target (rdsa.targets.simulators) beside every simulator export
    reference/<name>.urdf   the URDF it was made from, for the check of poses

The SDF is written directly from the model, not converted by Gazebo's URDF parser, so that
nothing is dropped without a record:

- a link whose parent joint moves, or that has an inertial, is an SDF ``<link>`` (``retained``);
- a link without an inertial reached by a fixed joint from a body is an SDF ``<frame>``
  attached to that body (``reduced``), and its visual and collision geometry go on the body with
  poses relative to the frame, so the geometry and the frame name both survive. Gazebo's own URDF
  conversion merges such links without keeping the frame;
- a link fixed to the world (the root option ``fixed``, or a URDF ``world`` link) is joined to
  ``world`` by a fixed joint: the mount. A floating root has no such joint.

Moving joints keep their names, axes (in the child frame, as URDF) and limits. A mimic joint is
written as the ``<mimic>`` of SDFormat 1.11; the DART engine of Gazebo Harmonic does not hold it,
so it is reported as approximated. A moving link without an inertial is refused
(``INERTIAL_MISSING``): Gazebo would give it a mass of 1 kg that nobody chose. No plugin, sensor,
controller, damping or friction is written.

Collision meshes need normals in Gazebo Harmonic: its own OBJ and COLLADA readers give none for
an OBJ without ``vn`` lines or a DAE without a NORMAL input (its STL reader makes them), and the
DART engine then drops that mesh ("does not have a normal count that matches its vertex
count"); two such links that touch abort the simulator in ODE's trimesh collider (#568). So a
collision geometry with such a mesh points at a copy written beside it,
``<stem>.collision.obj``: the same points and triangles with one normal per triangle, in the
same unit (a DAE's in metres, its ``<unit>`` applied as Gazebo applies it, read with the
optional mesh reader). Without the mesh reader such a DAE is copied as it is and an assumption
says so. Visual geometry keeps the file byte for byte. The copy is listed in gazebo.json's
meshes with ``derived_from`` and ``role: collision``.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Geometry, ResolvedModel
from rdsa.contracts.spec import rpy as _rpy_of_quaternion
from rdsa.export.kinematics import quaternion

from .simtree import MOVING, Transform, fmt, inverse, mul, tree

FORMAT = "rdsa.gazebo/1"
SDF_VERSION = "1.11"
Root = Literal["fixed", "floating"]


@dataclass
class Result:
    files: list[str] = field(default_factory=list)
    links: dict[str, dict] = field(default_factory=dict)  # URDF link -> what it became
    joints: dict[str, dict] = field(default_factory=dict)
    frames: dict[str, dict] = field(default_factory=dict)  # TCP and other named frames
    meshes: list[dict] = field(default_factory=list)
    losses: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


def rpy_of(r) -> tuple[float, float, float]:
    """Fixed-axis X, Y, Z angles of a rotation matrix, as SDF and URDF poses take them."""
    return _rpy_of_quaternion(quaternion(r))


def pose_text(transform: Transform) -> str:
    r, p = transform
    return fmt(tuple(p) + tuple(rpy_of(r)))


def _el(parent: ET.Element, tag: str, text: str | None = None, **attributes) -> ET.Element:
    node = ET.SubElement(parent, tag, {k: v for k, v in attributes.items() if v is not None})
    if text is not None:
        node.text = text
    return node


class _Meshes:
    def __init__(self, bundle: Path, out: Path, result: Result):
        self.bundle, self.out, self.result = bundle, out, result
        self.copied: dict[str, str] = {}

    def uri(self, uri: str) -> str:
        if uri in self.copied:
            return self.copied[uri]
        relative = uri.removeprefix("file://")
        if "://" in relative or relative.startswith("/") or ".." in Path(relative).parts:
            raise DiagnosticError([Diagnostic(
                code="MESH_NOT_RELATIVE", entity=uri, category="artifact",
                message=f"{uri} is not a path in the bundle",
                next_action="Export a complete URDF bundle first (allow_incomplete off).")])
        source = self.bundle / relative
        if not source.is_file():
            raise DiagnosticError([Diagnostic(
                code="MESH_MISSING", entity=relative, category="artifact",
                message=f"the mesh {relative} is not in the bundle",
                next_action="Export the bundle again, or supply the file.")])
        target = relative if Path(relative).parts[0] == "meshes" else f"meshes/{relative}"
        (self.out / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, self.out / target)
        self.result.files.append(target)
        self.result.meshes.append({"source": relative, "file": target,
                                   "format": source.suffix.lower().lstrip(".")})
        self.copied[uri] = target
        return target

    def collision_uri(self, uri: str) -> str:
        """The file a collision geometry points at: the copy, or one with normals (#568)."""
        target = self.uri(uri)
        key = "collision:" + uri
        if key in self.copied:
            return self.copied[key]
        triangles = _triangles_without_normals(self.out / target)
        if triangles is None:
            self.copied[key] = target
            if target.lower().endswith(".dae") and b'semantic="NORMAL"' not in (
                    self.out / target).read_bytes():
                self.result.assumptions.append(
                    f"{target} has no normals and the mesh reader (trimesh) is not installed: "
                    "Gazebo may drop it as a collision mesh")
            return target
        derived = str(Path(target).with_suffix("")) + ".collision.obj"
        (self.out / derived).write_text(_obj_with_normals(triangles, target), encoding="utf-8")
        self.result.files.append(derived)
        self.result.meshes.append({"source": uri.removeprefix("file://"), "file": derived,
                                   "format": "obj", "role": "collision",
                                   "derived_from": target,
                                   "reason": "Gazebo drops collision meshes without normals"})
        self.copied[key] = derived
        return derived


Triangle = tuple[tuple[float, float, float], tuple[float, float, float],
                 tuple[float, float, float]]
OBJ_FACE_INDEX = re.compile(r"^-?\d+")


def _triangles_without_normals(path: Path) -> list[Triangle] | None:
    """The triangles of an OBJ with no vn line or a DAE with no NORMAL input; None when
    Gazebo has normals for the file (STL, glTF, OBJ or DAE with normals), or the file is not
    understood here."""
    suffix = path.suffix.lower()
    data = path.read_bytes()
    if suffix == ".obj":
        text = data.decode("utf-8", errors="replace")
        if re.search(r"^\s*vn\s", text, re.M):
            return None
        try:
            return _obj_triangles(text)
        except (IndexError, ValueError):  # not an OBJ Gazebo reads either: leave it as it is
            return None
    if suffix == ".dae" and b'semantic="NORMAL"' not in data:
        return _dae_triangles(path)
    return None


def _dae_triangles(path: Path) -> list[Triangle] | None:
    """A DAE's triangles in metres (its <unit> applied, as Gazebo applies it), read with the
    optional mesh reader; None without it."""
    try:
        from rdsa.export import meshload

        mesh = meshload.load(path.parent, path.name)
    except (ImportError, DiagnosticError):
        return None
    return [(part.points[a], part.points[b], part.points[c])
            for part in mesh.parts for a, b, c in part.faces]


def _obj_triangles(text: str) -> list[Triangle] | None:
    points: list[tuple[float, float, float]] = []
    out: list[Triangle] = []
    for line in text.splitlines():
        words = line.split()
        if not words:
            continue
        if words[0] == "v" and len(words) >= 4:
            points.append((float(words[1]), float(words[2]), float(words[3])))
        elif words[0] == "f":
            corners = []
            for word in words[1:]:
                found = OBJ_FACE_INDEX.match(word)
                if found is None:
                    return None
                index = int(found.group())
                corners.append(points[index - 1 if index > 0 else len(points) + index])
            out.extend((corners[0], corners[i], corners[i + 1])
                       for i in range(1, len(corners) - 1))
    return out or None


def _obj_with_normals(triangles: list[Triangle], source: str) -> str:
    lines = [f"# {source} with one normal per triangle, for Gazebo's collision (rdsa, #568)"]
    for a, b, c in triangles:
        lines.extend(f"v {p[0]:.9g} {p[1]:.9g} {p[2]:.9g}" for p in (a, b, c))
    for a, b, c in triangles:
        u = [b[i] - a[i] for i in range(3)]
        w = [c[i] - a[i] for i in range(3)]
        cross = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2],
                 u[0] * w[1] - u[1] * w[0]]
        length = math.sqrt(sum(x * x for x in cross))
        n = [x / length for x in cross] if length > 0 else [0.0, 0.0, 1.0]
        lines.append(f"vn {n[0]:.9g} {n[1]:.9g} {n[2]:.9g}")
    for i in range(len(triangles)):
        k = 3 * i
        lines.append(f"f {k + 1}//{i + 1} {k + 2}//{i + 1} {k + 3}//{i + 1}")
    return "\n".join(lines) + "\n"


def _geometry(parent: ET.Element, geometry: Geometry, meshes: _Meshes, result: Result,
              link: str) -> bool:
    shape, size = geometry.shape, geometry.size
    node = ET.SubElement(parent, "geometry")
    if shape == "mesh":
        mesh = _el(node, "mesh")
        uri = geometry.uri or ""
        _el(mesh, "uri", meshes.collision_uri(uri) if geometry.role == "collision"
            else meshes.uri(uri))
        if geometry.scale is not None:
            _el(mesh, "scale", fmt(geometry.scale))
    elif shape == "box":
        _el(_el(node, "box"), "size", fmt(size["size"]))
    elif shape in ("cylinder", "capsule"):
        shaped = _el(node, shape)
        _el(shaped, "radius", fmt(size["radius"]))
        _el(shaped, "length", fmt(size["length"]))
    elif shape == "sphere":
        _el(_el(node, "sphere"), "radius", fmt(size["radius"]))
    else:
        parent.remove(node)
        result.losses.append({"kind": "unsupported", "feature": f"geometry.{shape}",
                              "source_entity": link, "detail": "no geometry written"})
        return False
    return True


def write(model: ResolvedModel, bundle: Path, out: Path, name: str, *, root: Root = "fixed",
          colors: dict[str, tuple[float, ...]] | None = None,
          reference: str | None = None) -> Result:
    """Write the model directory into out, an empty folder."""
    colors = colors or {}
    result = Result()
    shape = tree(model)
    problems = [Diagnostic(code="JOINT_TYPE_UNSUPPORTED", entity=joint.name, category="input",
                           observed=joint.type, message=f"{joint.type} joints are not exported "
                           "to SDF here", next_action="Use revolute, prismatic or fixed.")
                for joint in model.joints if joint.type in ("planar", "floating")]

    # What each link becomes: a body (an SDF link), a frame on a body, or the world.
    body_of: dict[str, str] = {}
    welded: set[str] = set()  # joined to the world by fixed joints only
    for link_name in shape.order():
        link = shape.links[link_name]
        joint = shape.parent_joint.get(link_name)
        if link_name == "world" and joint is None:
            body_of[link_name] = "world"
            result.links[link_name] = {"kind": "world", "detail": "the world of Gazebo"}
            if link.geometry:
                result.losses.append({"kind": "unsupported", "feature": "geometry.world",
                                      "source_entity": link_name,
                                      "detail": "geometry of the world link is not written"})
            continue
        parent_body = body_of.get(joint.parent) if joint is not None else None
        if joint is not None and joint.type == "fixed" and link.inertial is None \
                and parent_body not in (None, "world"):
            body_of[link_name] = parent_body
            result.links[link_name] = {"kind": "frame", "attached_to": parent_body,
                                       "status": "reduced", "joint": joint.name}
            continue
        body_of[link_name] = link_name
        moving = joint is not None and joint.type in MOVING
        if root == "fixed" and (joint is None or parent_body == "world"
                                and joint.type == "fixed"):
            welded.add(link_name)
        if link.inertial is None and link_name not in welded:
            problems.append(Diagnostic(
                code="INERTIAL_MISSING", entity=link_name, category="input",
                message=f"{link_name} can move but has no inertial; Gazebo would give it 1 kg",
                next_action="Add the mass, centre of mass and inertia of the link (sourced or "
                            "estimated, with its trace), or join it by a fixed joint."))
        elif link.inertial is not None and link.inertial.mass_kg <= 0:
            problems.append(Diagnostic(
                code="INERTIAL_INVALID", entity=link_name, category="input",
                observed=link.inertial.mass_kg, unit="kg",
                message=f"{link_name} has a mass of {link.inertial.mass_kg} kg",
                next_action="Give the link a positive mass."))
        result.links[link_name] = {"kind": "link", "status": "retained",
                                   "joint": joint.name if joint else None,
                                   "welded": link_name in welded, "moving": moving}
    if problems:
        raise DiagnosticError(problems)

    out.mkdir(parents=True, exist_ok=True)
    meshes = _Meshes(bundle, out, result)
    sdf = ET.Element("sdf", version=SDF_VERSION)
    sdf_model = _el(sdf, "model", name=name)
    _el(sdf_model, "static", "false")
    elements: dict[str, ET.Element] = {}
    counts: dict[str, int] = {}

    def frame_name(link_name: str) -> str | None:
        return None if body_of[link_name] == "world" else link_name

    for link_name in shape.order():
        kind = result.links[link_name]["kind"]
        if kind == "world":
            continue
        joint = shape.parent_joint.get(link_name)
        relative = frame_name(joint.parent) if joint is not None else None
        if kind == "frame":
            assert joint is not None  # a frame hangs from its fixed joint
            frame = _el(sdf_model, "frame", name=link_name, attached_to=body_of[link_name])
            _el(frame, "pose", pose_text(_origin(joint.origin)), relative_to=relative)
            elements[link_name] = frame
        else:
            element = _el(sdf_model, "link", name=link_name)
            elements[link_name] = element
            if joint is not None:
                _el(element, "pose", pose_text(_origin(joint.origin)), relative_to=relative)
            inertial = shape.links[link_name].inertial
            if inertial is not None:
                node = _el(element, "inertial")
                _el(node, "pose", pose_text(_origin(inertial.origin)))
                _el(node, "mass", fmt((inertial.mass_kg,)))
                tensor = _el(node, "inertia")
                for key, value in zip(("ixx", "ixy", "ixz", "iyy", "iyz", "izz"),
                                      inertial.inertia, strict=True):
                    _el(tensor, key, fmt((value,)))
        # Geometry goes on the body, posed relative to the frame of its own link.
        body = elements[body_of[link_name]]
        for geometry in shape.links[link_name].geometry:
            if geometry.shape == "none":
                continue
            index = counts.get(link_name + geometry.role, 0)
            counts[link_name + geometry.role] = index + 1
            node = ET.Element(geometry.role, name=f"{link_name}_{geometry.role}_{index}")
            _el(node, "pose", pose_text(_origin(geometry.origin)),
                relative_to=link_name if kind == "frame" else None)
            if not _geometry(node, geometry, meshes, result, link_name):
                continue
            color = colors.get(geometry.material or "")
            if geometry.role == "visual" and color is not None:
                material = _el(node, "material")
                _el(material, "ambient", fmt(color))
                _el(material, "diffuse", fmt(color))
            _insert(body, node)

    # Joints, after every link and frame they name.
    for link_name in shape.order():
        joint = shape.parent_joint.get(link_name)
        kind = result.links[link_name]["kind"]
        if joint is None:
            if kind == "link" and root == "fixed":
                mount_joint = f"{link_name}_world"
                node = _el(sdf_model, "joint", name=mount_joint, type="fixed")
                _el(node, "parent", "world")
                _el(node, "child", link_name)
                result.joints[mount_joint] = {"type": "fixed", "sdf": mount_joint,
                                              "parent": "world", "child": link_name,
                                              "mount": True,
                                              "detail": "the requested fixed root"}
            continue
        if kind == "frame":
            result.joints[joint.name] = {"type": "fixed", "sdf": None, "parent": joint.parent,
                                         "child": link_name,
                                         "detail": f"{link_name} is a frame on "
                                                   f"{body_of[link_name]}"}
            continue
        parent = body_of[joint.parent]
        mount = parent == "world"
        if mount and root == "floating":
            result.joints[joint.name] = {"type": "free", "sdf": None, "parent": "world",
                                         "child": link_name, "mount": False,
                                         "detail": "the requested floating root replaces it"}
            result.links[link_name]["welded"] = False
            continue
        sdf_type = joint.type if joint.type in MOVING else "fixed"
        node = _el(sdf_model, "joint", name=joint.name, type=sdf_type)
        _el(node, "parent", parent)
        _el(node, "child", link_name)
        entry: dict[str, Any] = {"type": sdf_type, "sdf": joint.name, "parent": parent,
                                 "child": link_name,
                 "mount": mount and sdf_type == "fixed"}
        if sdf_type in MOVING:
            axis_value = joint.axis or (1.0, 0.0, 0.0)
            axis = _el(node, "axis")
            _el(axis, "xyz", fmt(axis_value))
            limit = joint.limit
            limits = _el(axis, "limit")
            if sdf_type != "continuous" and limit is not None and limit.lower is not None \
                    and limit.upper is not None:
                _el(limits, "lower", fmt((limit.lower,)))
                _el(limits, "upper", fmt((limit.upper,)))
            if limit is not None and limit.effort is not None:
                _el(limits, "effort", fmt((limit.effort,)))
            if limit is not None and limit.velocity is not None:
                _el(limits, "velocity", fmt((limit.velocity,)))
            if not len(limits):
                axis.remove(limits)
            entry |= {"axis": list(axis_value),
                      "lower": limit.lower if limit and sdf_type != "continuous" else None,
                      "upper": limit.upper if limit and sdf_type != "continuous" else None}
            if joint.mimic is not None:
                mimic = _el(axis, "mimic", joint=joint.mimic.joint)
                _el(mimic, "multiplier", fmt((joint.mimic.multiplier,)))
                _el(mimic, "offset", fmt((joint.mimic.offset,)))
                _el(mimic, "reference", "0")
                entry["mimic"] = {"joint": joint.mimic.joint,
                                  "multiplier": joint.mimic.multiplier,
                                  "offset": joint.mimic.offset}
        result.joints[joint.name] = entry

    # The TCP and other named frames of the model, on the body of their link.
    world = shape.world_at()
    for named in model.frames:
        if not named.name.endswith(".tcp") or result.links.get(named.link, {}).get(
                "kind") in (None, "world"):
            continue
        values = named.pose_at_zero
        pose = ((tuple(values[3:6]), tuple(values[6:9]), tuple(values[9:12])),
                tuple(values[:3]))
        local = mul(inverse(world[named.link]), pose)  # type: ignore[arg-type]
        node = _el(sdf_model, "frame", name=named.name, attached_to=body_of[named.link])
        _el(node, "pose", pose_text(local), relative_to=named.link)
        result.frames[named.name] = {"link": named.link, "attached_to": body_of[named.link],
                                     "pose_in_link": list(local[1]) + list(rpy_of(local[0]))}

    ET.indent(sdf)
    (out / "model.sdf").write_text('<?xml version="1.0"?>\n' + ET.tostring(
        sdf, encoding="unicode") + "\n", encoding="utf-8")
    result.files.append("model.sdf")
    _config(out, name, model)
    result.files.append("model.config")

    mimics = [j.name for j in model.joints if j.mimic is not None]
    if mimics:
        result.losses.append({
            "kind": "approximated", "feature": "joint.mimic", "source_entity": mimics[0],
            "detail": "written as SDFormat <mimic>; the DART engine of Gazebo Harmonic does not "
                      "hold it, so the coupled joints move apart in simulation"})
    reduced = [n for n, v in result.links.items() if v["kind"] == "frame"]
    result.assumptions += [
        "Passive model: no plugins, sensors, controllers, damping or friction are written.",
        "Inertials are those of the URDF; none is computed from geometry.",
        f"Root: {root}." + (" The mount is a fixed joint to world." if root == "fixed" else ""),
        f"{len(reduced)} links without an inertial on fixed joints are SDF frames on their "
        "body; their geometry is on the body, posed from the frame.",
    ]
    lumped = [n for n in welded if shape.links[n].inertial is None]
    if lumped:
        result.assumptions.append(
            f"{', '.join(sorted(lumped))} is welded to the world without an inertial; Gazebo "
            "gives it its default of 1 kg, which a welded link never uses.")
    if reference is not None:
        (out / "reference").mkdir(exist_ok=True)
        (out / "reference" / f"{name}.urdf").write_text(reference, encoding="utf-8")
        result.files.append(f"reference/{name}.urdf")
    manifest = {"format": FORMAT, "sdf_version": SDF_VERSION, "model": "model.sdf",
                "config": "model.config", "name": name, "root": root,
                "reference": f"reference/{name}.urdf" if reference is not None else None,
                "identity": model.identity.model_dump(mode="json"),
                "links": result.links, "joints": result.joints, "frames": result.frames,
                "meshes": result.meshes, "losses": result.losses,
                "assumptions": result.assumptions}
    (out / "gazebo.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    result.files.append("gazebo.json")
    result.files.sort()
    return result


def _origin(origin) -> Transform:
    from .simtree import of_origin

    return of_origin(origin)


def _insert(body: ET.Element, node: ET.Element) -> None:
    """Visuals and collisions after the pose and inertial of a link, as SDF orders them."""
    body.append(node)


def _config(out: Path, name: str, model: ResolvedModel) -> None:
    config = ET.Element("model")
    _el(config, "name", name)
    _el(config, "version", "1.0")
    _el(config, "sdf", "model.sdf", version=SDF_VERSION)
    identity = model.identity
    revision = getattr(identity, "model_revision", None)
    _el(config, "description",
        f"Written by RDSA ({FORMAT}) from {model.name}"
        + (f", model revision {revision}" if revision else "")
        + ". Passive: no plugins, sensors or controllers. See gazebo.json.")
    ET.indent(config)
    (out / "model.config").write_text('<?xml version="1.0"?>\n' + ET.tostring(
        config, encoding="unicode") + "\n", encoding="utf-8")
