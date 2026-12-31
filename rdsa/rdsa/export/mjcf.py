"""MuJoCo MJCF from a ResolvedModel and the meshes of its URDF bundle (#253).

Layout, in a folder of its own that can be moved anywhere:

    <name>.xml       the model; meshdir="assets", so no path names a ROS package or this computer
    assets/...       STL files as they are; each part of a DAE or OBJ as a binary STL of its own
    mujoco.json      joint map, conversions, losses and assumptions
    reference/<name>.urdf   the URDF it was made from, for the check of poses

Every link is a body with the link's own name, so frames compare one to one with the URDF. A
link named world at the root is MuJoCo's world body. Joints keep their names: revolute and
continuous become hinges, prismatic slides, fixed nothing (the child body is nested). A mimic
joint becomes an equality constraint q = offset + multiplier * q_source, which MuJoCo holds
softly while simulating; the check of poses reads it back from the compiled model.

Inertials are written as they are, turned into the body's axes; nothing is computed from
geometry (inertiafromgeom false). A moving body without mass fails in MuJoCo's compiler, which
names it. Visual geometry has no contacts (contype 0) and is group 1; collision geometry is
group 3. The model is passive: no actuators are written, and none are made up.
"""
from __future__ import annotations

import json
import shutil
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Geometry, ResolvedModel

from . import meshload
from .simtree import MOVING, fmt, inertia_matrix, of_origin, rotate_inertia, tree, wxyz

FORMAT = "rdsa.mujoco/1"
VISUAL_GROUP, COLLISION_GROUP = 1, 3
Root = Literal["fixed", "floating"]


@dataclass
class Result:
    files: list[str] = field(default_factory=list)
    joints: dict[str, dict] = field(default_factory=dict)
    bodies: dict[str, str] = field(default_factory=dict)  # link -> body
    conversions: list[dict] = field(default_factory=list)
    losses: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)


def _stl(part: meshload.Part) -> bytes:
    """Binary STL: float32 points, a twentieth of a millimetre at 1 km, so exact enough."""
    out = [b"rdsa mesh part".ljust(80, b" "), struct.pack("<I", len(part.faces))]
    for face in part.faces:
        out.append(struct.pack("<3f", 0.0, 0.0, 0.0))
        for index in face:
            out.append(struct.pack("<3f", *part.points[index]))
        out.append(b"\0\0")
    return b"".join(out)


class _Assets:
    def __init__(self, bundle: Path, out: Path, result: Result, asset: ET.Element):
        self.bundle, self.out, self.result, self.asset = bundle, out, result, asset
        self.meshes: dict[tuple[str, tuple[float, ...]], list[tuple[str, tuple | None]]] = {}
        self.read: dict[str, meshload.Mesh] = {}
        self.names: set[str] = set()

    def _name(self, wanted: str) -> str:
        name, n = wanted, 1
        while name in self.names:
            n += 1
            name = f"{wanted}_{n}"
        self.names.add(name)
        return name

    def mesh(self, uri: str, scale: tuple[float, ...]) -> list[tuple[str, tuple | None]]:
        """The <mesh> names of one file at one scale, each with its colour."""
        key = (uri, scale)
        if key in self.meshes:
            return self.meshes[key]
        relative = uri.removeprefix("file://")
        if "://" in relative or relative.startswith("/"):
            raise DiagnosticError([Diagnostic(
                code="MESH_NOT_RELATIVE", entity=uri, category="artifact",
                message=f"{uri} is not a path in the bundle",
                next_action="Export a complete URDF bundle first (allow_incomplete off).")])
        stem = Path(relative).with_suffix("").as_posix().replace("/", "_")
        made: list[tuple[str, tuple | None]] = []
        if Path(relative).suffix.lower() == ".stl":
            target = self.out / "assets" / relative
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                source = self.bundle / relative
                if not source.is_file():
                    raise DiagnosticError([Diagnostic(
                        code="MESH_MISSING", entity=relative, category="artifact",
                        message=f"the mesh {relative} is not in the bundle",
                        next_action="Export the bundle again, or supply the file.")])
                shutil.copyfile(source, target)
                self.result.files.append(f"assets/{relative}")
            name = self._name(stem)
            ET.SubElement(self.asset, "mesh", name=name, file=relative, scale=fmt(scale))
            made.append((name, None))
        else:
            mesh = self.read.get(relative) or meshload.load(self.bundle, relative)
            self.read[relative] = mesh
            for index, part in enumerate(mesh.parts):
                file = f"{relative}.{index}.stl"
                target = self.out / "assets" / file
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(_stl(part))
                    self.result.files.append(f"assets/{file}")
                    self.result.conversions.append({
                        "source": relative, "part": index, "to": f"assets/{file}",
                        "unit_m": mesh.unit_m, "triangles": len(part.faces),
                        "rgba": list(part.rgba) if part.rgba else None})
                name = self._name(f"{stem}_{index}")
                ET.SubElement(self.asset, "mesh", name=name, file=file, scale=fmt(scale))
                made.append((name, part.rgba))
            if mesh.textured:
                self.result.losses.append({
                    "kind": "approximated", "feature": "material.texture",
                    "source_entity": relative,
                    "detail": "textures are not carried; each part keeps its base colour"})
        self.meshes[key] = made
        return made


def _geom(parent: ET.Element, geometry: Geometry, link: str, assets: _Assets,
          colors: dict[str, tuple[float, ...]], result: Result) -> None:
    r, p = of_origin(geometry.origin)
    common = {"pos": fmt(p), "quat": fmt(wxyz(r))}
    if geometry.role == "visual":
        common |= {"group": str(VISUAL_GROUP), "contype": "0", "conaffinity": "0"}
    else:
        common |= {"group": str(COLLISION_GROUP)}
    color = colors.get(geometry.material or "")
    if color is not None and geometry.role == "visual":
        common["rgba"] = fmt(color)
    size = geometry.size
    if geometry.shape == "mesh":
        for name, rgba in assets.mesh(geometry.uri or "", tuple(geometry.scale or (1, 1, 1))):
            attributes = dict(common, type="mesh", mesh=name)
            if rgba is not None and geometry.role == "visual" and color is None:
                attributes["rgba"] = fmt(rgba)
            ET.SubElement(parent, "geom", attributes)
    elif geometry.shape == "box":
        ET.SubElement(parent, "geom", dict(common, type="box",
                                            size=fmt(v / 2 for v in size["size"])))
    elif geometry.shape == "cylinder":
        ET.SubElement(parent, "geom", dict(common, type="cylinder", size=fmt(
            (size["radius"][0], size["length"][0] / 2))))
    elif geometry.shape == "sphere":
        ET.SubElement(parent, "geom", dict(common, type="sphere", size=fmt(size["radius"])))
    elif geometry.shape == "capsule":
        ET.SubElement(parent, "geom", dict(common, type="capsule", size=fmt(
            (size["radius"][0], size["length"][0] / 2))))
    else:
        result.losses.append({"kind": "unsupported", "feature": f"geometry.{geometry.shape}",
                              "source_entity": link, "detail": "no geometry written"})


def write(model: ResolvedModel, bundle: Path, out: Path, name: str, *, root: Root = "fixed",
          colors: dict[str, tuple[float, ...]] | None = None,
          reference: str | None = None) -> Result:
    """Write <name>.xml, assets/ and mujoco.json into out, an empty folder. reference, the
    URDF the model was read from, goes beside it: the pose check compares with it."""
    colors = colors or {}
    result = Result()
    shape = tree(model)
    problems = [Diagnostic(code="JOINT_TYPE_UNSUPPORTED", entity=joint.name, category="input",
                           observed=joint.type, message=f"{joint.type} joints have no MJCF "
                           "equivalent here", next_action="Use revolute, prismatic or fixed.")
                for joint in model.joints if joint.type in ("planar", "floating")]
    if problems:
        raise DiagnosticError(problems)
    out.mkdir(parents=True, exist_ok=True)
    mujoco = ET.Element("mujoco", model=name)
    ET.SubElement(mujoco, "compiler", angle="radian", meshdir="assets",
                  inertiafromgeom="false", autolimits="true")
    ET.SubElement(mujoco, "option", timestep="0.002", gravity="0 0 -9.81")
    asset = ET.SubElement(mujoco, "asset")
    world = ET.SubElement(mujoco, "worldbody")
    equality = ET.Element("equality")
    assets = _Assets(bundle, out, result, asset)

    world_root = shape.root == "world"
    bodies: dict[str, ET.Element] = {}
    if world_root:
        bodies["world"] = world
        result.bodies["world"] = "world"
        for geometry in shape.links["world"].geometry:
            _geom(world, geometry, "world", assets, colors, result)
    for link_name in shape.order():
        if link_name in bodies:
            continue
        link = shape.links[link_name]
        joint = shape.parent_joint.get(link_name)
        parent = bodies[joint.parent] if joint is not None else world
        attributes = {"name": link_name}
        if joint is not None:
            r, p = of_origin(joint.origin)
            attributes |= {"pos": fmt(p), "quat": fmt(wxyz(r))}
        body = ET.SubElement(parent, "body", attributes)
        bodies[link_name] = body
        result.bodies[link_name] = link_name
        floating_here = root == "floating" and (
            joint is None or (world_root and joint.parent == "world"))
        if floating_here:
            ET.SubElement(body, "freejoint", name=f"{link_name}_free")
            result.joints[joint.name if joint else f"{link_name}_free"] = {
                "mjcf": f"{link_name}_free", "type": "free",
                "detail": "the requested floating root"
                          + (f" replaces the fixed joint {joint.name}" if joint else "")}
        elif joint is not None and joint.type in MOVING:
            kind = "slide" if joint.type == "prismatic" else "hinge"
            attributes = {"name": joint.name, "type": kind,
                          "axis": fmt(joint.axis or (1.0, 0.0, 0.0))}
            limit = joint.limit
            if joint.type != "continuous" and limit is not None and limit.lower is not None \
                    and limit.upper is not None:
                attributes["range"] = fmt((limit.lower, limit.upper))
            ET.SubElement(body, "joint", attributes)
            result.joints[joint.name] = {"mjcf": joint.name, "type": kind,
                                         "axis": list(joint.axis or (1.0, 0.0, 0.0)),
                                         "range": attributes.get("range")}
            if joint.mimic is not None:
                ET.SubElement(equality, "joint", name=f"{joint.name}_mimic",
                              joint1=joint.name, joint2=joint.mimic.joint,
                              polycoef=fmt((joint.mimic.offset, joint.mimic.multiplier, 0, 0,
                                            0)))
                result.joints[joint.name]["mimic"] = {
                    "joint": joint.mimic.joint, "multiplier": joint.mimic.multiplier,
                    "offset": joint.mimic.offset, "mjcf": f"{joint.name}_mimic"}
        elif joint is not None:
            result.joints[joint.name] = {"mjcf": None, "type": "fixed",
                                         "detail": f"{link_name} is nested in {joint.parent}"}
        if link.inertial is not None:
            r, p = of_origin(link.inertial.origin)
            tensor = rotate_inertia(r, inertia_matrix(link.inertial.inertia))
            ET.SubElement(body, "inertial", pos=fmt(p), mass=fmt((link.inertial.mass_kg,)),
                          fullinertia=fmt((tensor[0][0], tensor[1][1], tensor[2][2],
                                           tensor[0][1], tensor[0][2], tensor[1][2])))
        for geometry in link.geometry:
            _geom(body, geometry, link_name, assets, colors, result)
    for frame in model.frames:
        if not frame.name.endswith(".tcp") or frame.link not in bodies:
            continue
        # pose_at_zero is in world; the site is in its link.
        from .simtree import inverse, mul

        world_link = shape.world_at()[frame.link]
        values = frame.pose_at_zero
        pose = ((tuple(values[3:6]), tuple(values[6:9]), tuple(values[9:12])),
                tuple(values[:3]))
        r, p = mul(inverse(world_link), pose)  # type: ignore[arg-type]
        ET.SubElement(bodies[frame.link], "site", name=frame.name, pos=fmt(p),
                      quat=fmt(wxyz(r)), size="0.005", group="2")
    if len(equality):
        mujoco.append(equality)
    ET.indent(mujoco)
    (out / f"{name}.xml").write_text(ET.tostring(mujoco, encoding="unicode") + "\n",
                                     encoding="utf-8")
    result.files.append(f"{name}.xml")
    result.assumptions += [
        "Passive model: no actuators, gains, damping or friction are written.",
        "Inertials are those of the URDF, turned into the axes of each body; none is computed "
        "from geometry.",
        f"Root: {root}." + (" The world link of the URDF is MuJoCo's world body."
                            if world_root else ""),
        "Mimic joints are equality constraints, which MuJoCo holds softly while simulating.",
        "Timestep 0.002 s and gravity -9.81 m/s^2 in z are defaults to change, not tuned.",
    ]
    if reference is not None:
        (out / "reference").mkdir(exist_ok=True)
        (out / "reference" / f"{name}.urdf").write_text(reference, encoding="utf-8")
        result.files.append(f"reference/{name}.urdf")
    manifest = {"format": FORMAT, "model": f"{name}.xml", "root": root,
                "reference": f"reference/{name}.urdf" if reference is not None else None,
                "identity": model.identity.model_dump(mode="json"),
                "bodies": result.bodies, "joints": result.joints,
                "conversions": result.conversions, "losses": result.losses,
                "assumptions": result.assumptions}
    (out / "mujoco.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    result.files.append("mujoco.json")
    result.files.sort()
    return result
