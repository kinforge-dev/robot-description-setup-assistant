"""A ROS 2 package of xacro source for an assembly of authored components (#299).

Each component is one reusable macro, ``urdf/<id>.xacro``, written by ``emit.xacro_macro``. The
entry ``urdf/<assembly>.urdf.xacro`` uses each macro once per instance, with an explicit parent
link, origin and prefix. ``urdf/<assembly>.urdf`` is the same robot expanded by RDSA, for
reference: ``check_expansion`` compares the two at full precision.

The package holds only what this module writes: the definition's own meshes, from the copies the
store took when the component was added, and no catalog or imported part. Those are refused
before anything is written (``TARGET_SOURCE_UNSUPPORTED``); urdf_bundle carries them.
"""
from __future__ import annotations

import json
import math
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from typing import Any
from xml.sax.saxutils import escape

from rdsa.authoring import emit
from rdsa.contracts.definition import Component
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.spec import AssemblySpec, Transform

IDENTITY = emit.IDENTITY
PACKAGE = emit.PREFIX  # lower case letters, digits and _

CMAKE = """cmake_minimum_required(VERSION 3.8)
project({name})

find_package(ament_cmake REQUIRED)

install(DIRECTORY config launch meshes rviz urdf DESTINATION share/${{PROJECT_NAME}})

ament_package()
"""

README = """# {title}

Written by the [Robot Description Setup Assistant][rdsa] from robot definitions, with no
catalog part.

| File | What it is |
|---|---|
| `urdf/{robot}.urdf.xacro` | The whole robot, from the link `world` up: one macro use per part |
{macros}
| `urdf/{robot}.urdf` | The same expanded by the assistant, for reference |
| `meshes/<component>/` | The meshes of each definition, as they were approved |
| `provenance.json` | Each component's identity and where its files came from |

The macro files are generated: edit the definition and write the package again.

## Build it

Put this package in the folder `src` of a ROS 2 workspace, then in the workspace:

```bash
rosdep update
rosdep install -r -y --ignore-src --from-paths $(colcon list --packages-up-to {name} --paths-only)
colcon build --packages-up-to {name} --parallel-workers 1
source install/setup.bash
```

```bash
ros2 launch {name} view.launch.py
```

With `prefix:=left_`, every link and joint gets this prefix, apart from `world`.

[rdsa]: https://github.com/sshaizkhan/robot-description-setup-assistant
"""


def _problem(code: str, message: str, next_action: str, **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, next_action=next_action, **more)


def _vec(values: Sequence[float]) -> str:
    return " ".join(repr(float(v) + 0.0) for v in values)


def _rpy(transform: Transform) -> tuple[float, float, float]:
    return transform.rpy()


def plan(spec: AssemblySpec, parts: Mapping[str, Any]) -> list[Diagnostic]:
    """Why no source package can be written, before anything is: every instance has to be an
    authored component, and an instance's own extra frames are not written yet."""
    found = []
    seen: dict[str, str] = {}
    for index, instance in enumerate(spec.instances):
        part = parts.get(instance.id)
        authored = getattr(part, "authored", None)
        if authored is None:
            what = "a catalog part" if instance.source.kind == "catalog" else "an imported part"
            found.append(_problem(
                "TARGET_SOURCE_UNSUPPORTED", f"{instance.id} is {what}: a source package is "
                "written only from robot definitions yet", "Export to urdf_bundle, which copies "
                "every part's meshes beside one URDF.", path=f"instances[{index}].source",
                entity=instance.id))
            continue
        component: Component = authored.component
        other = seen.setdefault(component.definition.id, component.identity)
        if other != component.identity:
            found.append(_problem(
                "DEFINITION_NAME_COLLISION", f"two different components are called "
                f"{component.definition.id}: their macros would have one name",
                "Give one of the definitions another id.", path=f"instances[{index}]",
                entity=component.definition.id))
        if instance.frames:
            found.append(_problem(
                "TARGET_SOURCE_UNSUPPORTED", "frames added to an instance in the spec are not "
                "written to a source package yet", "Add the frame to the definition instead.",
                path=f"instances[{index}].frames", entity=instance.id))
    return found


def _derived(definition: Any, cid: str) -> list[dict[str, Any]]:
    """The geometry RDSA derived (#268), such as a collision proxy, with its provenance."""
    found = []
    for link in definition.links:
        for geometry in link.geometry:
            trace = definition.provenance.get(f"links.{link.id}.geometry.{geometry.id}")
            if trace is None or trace.provenance != "derived" or geometry.mesh is None:
                continue
            found.append({"link": link.id, "geometry": geometry.id, "role": geometry.role,
                          "path": f"meshes/{cid}/{geometry.mesh.path}",
                          "sha256": geometry.mesh.sha256, "source": trace.source,
                          "formula": trace.formula, "note": trace.note})
    return found


def _parent_link(spec: AssemblySpec, parts: Mapping[str, Any], instance: Any) -> str:
    if instance.parent is None:
        return "world"
    frames = parts[instance.parent.instance].frames()
    return frames[instance.parent.frame]


def files(spec: AssemblySpec, parts: Mapping[str, Any], *, name: str | None = None,
          title: str | None = None) -> dict[str, str | bytes]:
    """Path in the package -> content. ``parts`` maps instance id to its LocalPart."""
    from rdsa.export import LAUNCH, PACKAGE_XML, POSE, RVIZ

    found = plan(spec, parts)
    if found:
        raise DiagnosticError(found)
    name = name or f"{spec.id}_description"
    if not PACKAGE.fullmatch(name) or not name[:1].isalpha():
        raise DiagnosticError([_problem(
            "ARGUMENT_INVALID_PACKAGE", "a package name is lower case letters, digits and _, "
            "starting with a letter", "Give a name such as my_cell_description.",
            path="name", observed=name)])
    title = title or str(spec.id)
    uri = emit.default_mesh_uri(name)
    out: dict[str, str | bytes] = {}
    components: dict[str, Component] = {}
    notes: list[str] = []
    provenance: dict[str, Any] = {}
    for instance in spec.instances:
        part = parts[instance.id]
        component = part.authored.component
        cid = component.definition.id
        if cid in components:
            continue
        components[cid] = component
        out[f"urdf/{cid}.xacro"] = emit.xacro_macro(component, mesh_uri=uri, notes=notes,
                                                     mesh_scale=part.authored.scale)
        for path, _digest in part.copied:
            copy = part.folder / path
            if copy.is_file():  # gone: MESH_MISSING below, before anything is written
                out[f"meshes/{cid}/{path}"] = copy.read_bytes()
        provenance[cid] = {
            "identity": component.identity, "profile": component.profile,
            "sources": [{"path": p, "sha256": d} for p, d in part.authored.sources],
            "derived": _derived(component.definition, cid)}
    missing = [_problem("MESH_MISSING", f"{cid} has no file for {g.mesh.path}",
                        "Add the component again with its meshes.", entity=f"{link.id}.{g.id}")
               for cid, component in components.items()
               for link in component.definition.links for g in link.geometry
               if g.mesh is not None and g.mesh.path is not None
               and f"meshes/{cid}/{g.mesh.path}" not in out]
    if missing:
        raise DiagnosticError(missing)
    out[f"urdf/{spec.id}.urdf.xacro"] = _entry(spec, parts, name, components)
    out[f"urdf/{spec.id}.urdf"] = expanded(spec, parts, uri)
    values = {"name": name, "robot": spec.id, "title": title}
    out["package.xml"] = PACKAGE_XML.format(**{**values, "title": escape(title)}, depends="")
    out["CMakeLists.txt"] = CMAKE.format(**values)
    out["launch/view.launch.py"] = LAUNCH.format(**values)
    out["config/pose.yaml"] = POSE.format("{}")
    out["rviz/view.rviz"] = RVIZ.format(distance=2.0, height=0.5)
    out["README.md"] = README.format(**values, macros="\n".join(
        f"| `urdf/{cid}.xacro` | The macro `{cid}` of the definition {cid} |"
        for cid in components))
    out["provenance.json"] = json.dumps({
        "version": 1, "assembly": spec.id, "components": provenance,
        "instances": {i.id: parts[i.id].authored.component.definition.id
                      for i in spec.instances},
        "notes": notes}, indent=2) + "\n"
    return out


def _entry(spec: AssemblySpec, parts: Mapping[str, Any], package: str,
           components: Mapping[str, Component]) -> str:
    ET.register_namespace("xacro", emit.XACRO_NS)
    x = f"{{{emit.XACRO_NS}}}"
    root = ET.Element("robot", name=str(spec.id))
    root.append(ET.Comment(" rdsa: generated from robot definitions "))
    ET.SubElement(root, f"{x}arg", name="prefix", default="")
    for cid in components:
        ET.SubElement(root, f"{x}include", filename=f"$(find {package})/urdf/{cid}.xacro")
    ET.SubElement(root, "link", name="world")
    for instance in spec.instances:
        part = parts[instance.id]
        definition = part.authored.component.definition
        parent = _parent_link(spec, parts, instance)
        own, helper = emit.prefixes(definition.id, instance.prefix)
        use = ET.SubElement(root, f"{x}{definition.id}", {
            "parent": parent if parent == "world" else f"$(arg prefix){parent}",
            "prefix": f"$(arg prefix){own}", **({"mount_prefix": helper} if helper else {})})
        ET.SubElement(use, "origin", xyz=_vec(instance.transform.translation_m),
                      rpy=_vec(_rpy(instance.transform)))
    return emit._text(root)


def expanded(spec: AssemblySpec, parts: Mapping[str, Any], mesh_uri: emit.MeshUri,
             prefix: str = "") -> str:
    """The entry as xacro expands it, written by RDSA from the definitions."""
    root = ET.Element("robot", name=str(spec.id))
    root.append(ET.Comment(" rdsa: generated from robot definitions "))
    ET.SubElement(root, "link", name="world")
    for instance in spec.instances:
        part = parts[instance.id]
        component = part.authored.component
        parent = _parent_link(spec, parts, instance)
        own, helper = emit.prefixes(component.definition.id, instance.prefix)
        for element in emit._elements(
                component, f"{prefix}{own}",
                parent if parent == "world" else prefix + parent,
                instance.transform, mesh_uri, [], part.authored.scale, helper):
            root.append(element)
    return emit._text(root)


def _pose(xyz: Sequence[float], rpy: Sequence[float]) -> list[list[float]]:
    r, p, y = rpy
    cr, sr, cp, sp, cy, sy = (math.cos(r), math.sin(r), math.cos(p), math.sin(p),
                              math.cos(y), math.sin(y))
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, xyz[0]],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, xyz[1]],
            [-sp, cp * sr, cp * cr, xyz[2]], [0.0, 0.0, 0.0, 1.0]]


def _times(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def poses(urdf: str) -> dict[str, list[list[float]]]:
    """Every link's pose in the root link at zero joint values, from the URDF text."""
    robot = ET.fromstring(urdf)
    children: dict[str, list[tuple[str, list[list[float]]]]] = {}
    child_links = set()
    for joint in robot.iter("joint"):
        origin = joint.find("origin")
        xyz = [float(v) for v in (origin.get("xyz", "0 0 0") if origin is not None
                                  else "0 0 0").split()]
        rpy = [float(v) for v in (origin.get("rpy", "0 0 0") if origin is not None
                                  else "0 0 0").split()]
        parent = joint.find("parent").get("link")  # type: ignore[union-attr]
        child = joint.find("child").get("link")  # type: ignore[union-attr]
        children.setdefault(parent, []).append((child, _pose(xyz, rpy)))  # type: ignore[arg-type]
        child_links.add(child)
    roots = [link.get("name") for link in robot.iter("link") if link.get("name") not in child_links]
    found: dict[str, list[list[float]]] = {}
    stack = [(r, _pose((0, 0, 0), (0, 0, 0))) for r in roots]
    while stack:
        link, pose = stack.pop()
        found[link] = pose  # type: ignore[index]
        stack += [(c, _times(pose, t)) for c, t in children.get(link, [])]  # type: ignore[arg-type]
    return found


def check_expansion(expected: str, actual: str, tolerance: float = 1e-12) -> list[Diagnostic]:
    """KINEMATIC_POSE_MISMATCH for each link whose pose differs, and the links or joints that
    one URDF has and the other lacks. Joint limits, axes, mimics and inertials are compared as
    written, at full precision."""
    a, b = ET.fromstring(expected), ET.fromstring(actual)
    found = []
    for kind in ("link", "joint"):
        one = {e.get("name") for e in a.iter(kind)}
        two = {e.get("name") for e in b.iter(kind)}
        for missing in sorted(one ^ two):  # type: ignore[type-var]
            found.append(_problem("KINEMATIC_ENTITY_MISMATCH", f"only one URDF has the {kind} "
                                  f"{missing}", "Write the package again.", entity=missing))
    pa, pb = poses(expected), poses(actual)
    for link in sorted(set(pa) & set(pb)):
        worst = max(abs(pa[link][i][j] - pb[link][i][j]) for i in range(3) for j in range(4))
        if worst > tolerance:
            found.append(_problem("KINEMATIC_POSE_MISMATCH", f"{link} is {worst!r} away",
                                  "Write the package again.", entity=link, observed=worst,
                                  expected=tolerance))
    detail = {e.get("name"): e for e in a.iter("joint")}
    for joint in b.iter("joint"):
        other = detail.get(joint.get("name"))
        if other is None:
            continue
        for tag in ("axis", "limit", "mimic"):
            x, y = other.find(tag), joint.find(tag)
            if (x is None) != (y is None) or (x is not None and y is not None
                                              and _numbers(x.attrib) != _numbers(y.attrib)):
                found.append(_problem("KINEMATIC_ENTITY_MISMATCH", f"{tag} of "
                                      f"{joint.get('name')} differs", "Write the package again.",
                                      entity=joint.get("name")))
    inertia = {e.get("name"): e.find("inertial") for e in a.iter("link")}
    for element in b.iter("link"):
        mine, theirs = inertia.get(element.get("name")), element.find("inertial")
        if mine is None and theirs is None:
            continue
        first = [_numbers(e.attrib) for e in (mine.iter() if mine is not None else [])]
        second = [_numbers(e.attrib) for e in (theirs.iter() if theirs is not None else [])]
        if first != second:
            found.append(_problem("KINEMATIC_ENTITY_MISMATCH", f"inertial of {element.get('name')} "
                                  "differs", "Write the package again.",
                                  entity=element.get("name")))
    return found


def _numbers(attributes: Mapping[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in attributes.items():
        try:
            out[key] = tuple(float(v) for v in value.split())
        except ValueError:
            out[key] = value
    return out
