"""URDF and xacro source of an approved component (#297, #299).

One writer for both: ``expanded_urdf`` writes a component with a concrete prefix, parent and
origin; ``xacro_macro`` writes the same elements as one reusable macro
``<id>(parent, *origin, prefix)``, and ``xacro_entry`` a robot that uses it. Numbers are
written with ``repr``, the shortest text that reads back as the same float, so nothing is
rounded: a tiny inertia stays itself.

The component hangs from its mount frame: ``parent`` -> origin -> link ``<prefix><mount>`` ->
fixed joint (the inverse of the mount frame on the root link) -> root link. Every other named
frame is a fixed link ``<prefix><frame id>`` on its link, so a TCP is a link, as ROS tools
expect.

Only ids (``^[a-z][a-z0-9_]*$``), numbers and checked mesh paths reach the output, so no input
can become a xacro expression: a path with ``$``, a space or ``..`` is refused.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass

from rdsa.contracts.definition import Component, Geometry, RobotDefinition
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.spec import Transform

from .frames import from_transform, inverse, to_transform

SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*$")
PREFIX = re.compile(r"^[a-z0-9_]*$")
SCALE = {"m": 1.0, "mm": 0.001, "cm": 0.01, "in": 0.0254}
XACRO_NS = "http://www.ros.org/wiki/xacro"
IDENTITY = Transform(translation_m=(0.0, 0.0, 0.0), rpy_rad=(0.0, 0.0, 0.0))
MeshUri = Callable[[RobotDefinition, str, Geometry], str]
MeshScale = Callable[[RobotDefinition, str, Geometry], float]


def unit_scale(_definition: RobotDefinition, _link: str, geometry: Geometry) -> float:
    """The scale of a mesh unit. A caller that has the files gives rdsa.geometry.ingest's
    export_scale instead, which is 1 for a COLLADA file that states its own <unit> (#422)."""
    assert geometry.mesh is not None and geometry.mesh.unit is not None
    return SCALE[geometry.mesh.unit]


def default_mesh_uri(package: str) -> MeshUri:
    """package://<package>/meshes/<component id>/<path as written>."""
    def uri(definition: RobotDefinition, _link: str, geometry: Geometry) -> str:
        assert geometry.mesh is not None and geometry.mesh.path is not None
        return f"package://{package}/meshes/{definition.id}/{geometry.mesh.path}"
    return uri


@dataclass(frozen=True)
class Names:
    """What each authoring id is called in the output, for a prefix."""

    links: dict[str, str]
    joints: dict[str, str]
    frames: dict[str, str]
    mount_joint: str


def _num(value: float) -> str:
    return repr(float(value))


def _vec(values) -> str:
    return " ".join(_num(v) for v in values)


def _origin(parent: ET.Element, transform: Transform) -> None:
    ET.SubElement(parent, "origin", xyz=_vec(transform.translation_m), rpy=_vec(transform.rpy()))


def names(definition: RobotDefinition, prefix: str, helper: str = "") -> Names:
    """``helper`` goes after the prefix in the names of the mount link and its two joints,
    which RDSA adds itself: with a prefix that is not the component's own, such as none (#581),
    they stay ``<component>_mount`` so that two components never share them."""
    mount = _mount(definition)
    links = {link.id: prefix + link.id for link in definition.links}
    frames = {frame.id: prefix + frame.id for frame in definition.frames}
    frames[mount] = prefix + helper + mount
    joints = {joint.id: prefix + joint.id for joint in definition.joints}
    for frame in definition.frames:
        if frame.id != mount:
            joints[f"frame:{frame.id}"] = f"{prefix}{frame.id}_joint"
    return Names(links, joints, frames, f"{prefix}{helper}{mount}_to_{definition.root}")


def prefixes(component_id: str, prefix: str | None) -> tuple[str, str]:
    """The prefix of every name of a component's URDF, and the one that goes after it in the
    names of its mount link and joints. By default every name is <component>_<id>; with
    another prefix, such as none for names fixed by a datasheet (#581), the mount keeps
    <component>_ so that two components never both have a link ``mount``."""
    own = f"{component_id}_"
    if prefix is None or prefix == own:
        return own, ""
    return prefix, own


def _mount(definition: RobotDefinition) -> str:
    return next(f.id for f in definition.frames if f.role == "mount")


def check(component: Component, prefix: str = "", helper: str = "") -> list[Diagnostic]:
    """What stops writing: an unsafe prefix or mesh path, two outputs of one name."""
    definition = component.definition
    found = []
    if not PREFIX.fullmatch(prefix) or not PREFIX.fullmatch(helper):
        found.append(Diagnostic(code="ARGUMENT_INVALID_PREFIX", path="prefix", observed=prefix,
                                message="a prefix is lower case letters, digits and _",
                                next_action="Give a prefix such as left_."))
    for i, link in enumerate(definition.links):
        for j, geometry in enumerate(link.geometry):
            path = geometry.mesh.path if geometry.mesh is not None else None
            if path is not None and (not SAFE_PATH.fullmatch(path) or ".." in path.split("/")):
                found.append(Diagnostic(
                    code="DEFINITION_UNSAFE_PATH", path=f"links[{i}].geometry[{j}].mesh.path",
                    observed=path, entity=f"{link.id}.{geometry.id}",
                    message="a mesh path is letters, digits, _ . - and / without ..",
                    next_action="Rename the file or its folder."))
    n = names(definition, prefix, helper)
    every = [*n.links.values(), *(v for k, v in n.frames.items())]
    joints = [*n.joints.values(), n.mount_joint]
    for kind, items in (("link", every), ("joint", joints)):
        seen: set[str] = set()
        for item in items:
            if item in seen:
                found.append(Diagnostic(
                    code="DEFINITION_NAME_COLLISION", entity=item,
                    message=f"two {kind}s of the output would be called {item}",
                    next_action="Rename the frame or joint id."))
            seen.add(item)
    return found


def _elements(component: Component, prefix: str, parent: str, origin: Transform | None,
              mesh_uri: MeshUri, notes: list[str],
              mesh_scale: MeshScale = unit_scale, helper: str = "") -> list[ET.Element]:
    """The links and joints, in order. ``origin`` None leaves the mount joint's origin out,
    for the macro's ``*origin`` block."""
    definition = component.definition
    n = names(definition, prefix, helper)
    mount = _mount(definition)
    mount_frame = next(f for f in definition.frames if f.id == mount)
    assert mount_frame.transform is not None and definition.root is not None
    out: list[ET.Element] = []
    attach = ET.Element("joint", name=f"{prefix}{helper}{mount}_attach", type="fixed")
    if origin is not None:
        _origin(attach, origin)
    else:
        ET.SubElement(attach, f"{{{XACRO_NS}}}insert_block", name="origin")
    ET.SubElement(attach, "parent", link=parent)
    ET.SubElement(attach, "child", link=n.frames[mount])
    out += [ET.Element("link", name=n.frames[mount]), attach]
    hang = ET.Element("joint", name=n.mount_joint, type="fixed")
    _origin(hang, to_transform(inverse(from_transform(mount_frame.transform)), digits=None))
    ET.SubElement(hang, "parent", link=n.frames[mount])
    ET.SubElement(hang, "child", link=n.links[definition.root])
    out.append(hang)
    for link in definition.links:
        node = ET.Element("link", name=n.links[link.id])
        inertial = link.inertial
        if inertial is not None and inertial.mass_kg is not None and inertial.inertia is not None \
                and inertial.center_of_mass is not None:
            block = ET.SubElement(node, "inertial")
            _origin(block, inertial.center_of_mass)
            ET.SubElement(block, "mass", value=_num(inertial.mass_kg))
            ET.SubElement(block, "inertia", {k: _num(getattr(inertial.inertia, k))
                                             for k in ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")})
        elif inertial is not None and inertial.mass_kg is not None:
            notes.append(f"{link.id}: a mass without centre of mass and inertia is not written")
        for geometry in link.geometry:
            roles = ("visual", "collision") if geometry.role == "both" else (geometry.role,)
            for role in roles:
                part = ET.SubElement(node, role, name=f"{prefix}{link.id}_{geometry.id}")
                assert geometry.origin is not None
                _origin(part, geometry.origin)
                shape = ET.SubElement(part, "geometry")
                if geometry.shape == "mesh":
                    assert geometry.mesh is not None and geometry.mesh.unit is not None
                    s = mesh_scale(definition, link.id, geometry)
                    ET.SubElement(shape, "mesh", {
                        "filename": mesh_uri(definition, link.id, geometry),
                        **({} if s == 1.0 else {"scale": _vec((s, s, s))})})
                elif geometry.shape == "box":
                    ET.SubElement(shape, "box", size=_vec(geometry.size_m))
                elif geometry.shape == "cylinder":
                    ET.SubElement(shape, "cylinder", radius=_num(geometry.radius_m),  # type: ignore
                                  length=_num(geometry.length_m))  # type: ignore[arg-type]
                else:
                    ET.SubElement(shape, "sphere", radius=_num(geometry.radius_m))  # type: ignore
                if geometry.material is not None:
                    notes.append(f"{link.id}.{geometry.id}: material {geometry.material} is "
                                 "kept in the definition, not written")
        out.append(node)
    for joint in definition.joints:
        node = ET.Element("joint", name=n.joints[joint.id], type=joint.type)
        assert joint.origin is not None
        _origin(node, joint.origin)
        ET.SubElement(node, "parent", link=n.links[joint.parent])
        ET.SubElement(node, "child", link=n.links[joint.child])
        if joint.axis is not None and joint.type != "fixed":
            ET.SubElement(node, "axis", xyz=_vec(joint.axis))
        limit = joint.limit
        if limit is not None and joint.type != "fixed":
            values = {k: _num(v) for k in ("lower", "upper", "effort", "velocity")
                      if (v := getattr(limit, k)) is not None}
            if values:
                ET.SubElement(node, "limit", values)
        if joint.coupling is not None:
            ET.SubElement(node, "mimic", joint=n.joints[joint.coupling.joint],
                          multiplier=_num(joint.coupling.multiplier),
                          offset=_num(joint.coupling.offset))
        out.append(node)
    for frame in definition.frames:
        if frame.id == mount:
            continue
        assert frame.transform is not None
        out.append(ET.Element("link", name=n.frames[frame.id]))
        node = ET.Element("joint", name=n.joints[f"frame:{frame.id}"], type="fixed")
        _origin(node, frame.transform)
        ET.SubElement(node, "parent", link=n.links[frame.link])
        ET.SubElement(node, "child", link=n.frames[frame.id])
        out.append(node)
    return out


def _text(root: ET.Element) -> str:
    ET.indent(root)
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _ready(component: Component, prefix: str, helper: str = "") -> None:
    if component.profile not in ("urdf", "planning", "dynamic"):
        raise DiagnosticError([Diagnostic(
            code="TARGET_PROFILE_NOT_MET", observed=component.profile, expected="urdf",
            message="a URDF needs a component approved for the urdf profile or more",
            next_action="approve(definition, 'urdf') and answer its questions.")])
    found = check(component, prefix, helper)
    if found:
        raise DiagnosticError(found)


def expanded_urdf(component: Component, *, prefix: str = "", parent: str = "world",
                  origin: Transform = IDENTITY, mesh_uri: MeshUri | None = None,
                  robot: str | None = None, notes: list[str] | None = None,
                  mesh_scale: MeshScale = unit_scale, helper: str = "") -> str:
    """A whole URDF with one link ``parent`` and the component hung from it."""
    _ready(component, prefix, helper)
    notes = notes if notes is not None else []
    root = ET.Element("robot", name=robot or component.definition.id)
    root.append(ET.Comment(f" rdsa RobotDefinition {component.definition.id} "
                           f"{component.identity} "))
    ET.SubElement(root, "link", name=parent)
    for element in _elements(component, prefix, parent, origin,
                             mesh_uri or default_mesh_uri("rdsa_custom"), notes, mesh_scale,
                             helper):
        root.append(element)
    return _text(root)


def xacro_macro(component: Component, *, mesh_uri: MeshUri | None = None,
                notes: list[str] | None = None, mesh_scale: MeshScale = unit_scale) -> str:
    """One macro ``<id>`` with params ``parent *origin prefix:='' mount_prefix:=''``:
    mount_prefix goes after prefix in the names of the mount link and its joints (#581)."""
    _ready(component, "")
    notes = notes if notes is not None else []
    ET.register_namespace("xacro", XACRO_NS)
    root = ET.Element("robot")
    root.append(ET.Comment(f" rdsa RobotDefinition {component.definition.id} "
                           f"{component.identity}: generated, edit the definition "))
    macro = ET.SubElement(root, f"{{{XACRO_NS}}}macro", name=component.definition.id,
                          params="parent *origin prefix:='' mount_prefix:=''")
    for element in _elements(component, "${prefix}", "${parent}", None,
                             mesh_uri or default_mesh_uri("rdsa_custom"), notes, mesh_scale,
                             "${mount_prefix}"):
        macro.append(element)
    return _text(root)


def xacro_entry(component: Component, macro_file: str, *, prefix: str = "",
                parent: str = "world", origin: Transform = IDENTITY,
                robot: str | None = None) -> str:
    """A robot that includes ``macro_file`` and uses the macro once."""
    if not PREFIX.fullmatch(prefix) or not SAFE_PATH.fullmatch(macro_file.replace(
            "$(find ", "").replace(")", "")):
        raise DiagnosticError(check(component, prefix) or [Diagnostic(
            code="DEFINITION_UNSAFE_PATH", observed=macro_file, message="unsafe macro path")])
    ET.register_namespace("xacro", XACRO_NS)
    root = ET.Element("robot", name=robot or component.definition.id)
    ET.SubElement(root, f"{{{XACRO_NS}}}include", filename=macro_file)
    ET.SubElement(root, "link", name=parent)
    use = ET.SubElement(root, f"{{{XACRO_NS}}}{component.definition.id}",
                        {"parent": parent, "prefix": prefix})
    _origin(use, origin)
    return _text(root)
