"""Resolve an AssemblySpec, or read a URDF, into a ResolvedModel (#235).

The catalog path wraps what the app already does: rdsa.contracts.manifest_v1.catalog_chain gives
the inputs of rdsa.assembly.Assembly.of, xacro expands it, and the URDF is read here at full
precision. Then each link and joint is given to its instance, the named frames are placed, and
every value gets its trace. The placement joints of the spec are taken from the spec itself, not
from the xacro text, which prints six digits.

``read_urdf`` needs no ROS: it reads any URDF text, so the browser fixtures, user files and the
tests use it too.
"""
from __future__ import annotations

import hashlib
import json
import math
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import (
    Dynamics,
    Extension,
    Frame,
    Geometry,
    Identity,
    InstanceRecord,
    Joint,
    Limit,
    Link,
    Mimic,
    Origin,
    Quantity,
    Relation,
    ResolvedModel,
    Trace,
)
from rdsa.contracts.model import Inertial as InertialOut
from rdsa.contracts.spec import AssemblySpec
from rdsa.workspace.limits import Limits

RESOLVER = "rdsa.resolve/1"
ROOT = "world"
KINDS = ("fixed", "revolute", "continuous", "prismatic", "floating", "planar")
# Kept as they are: they mean something to one runtime, which an exporter may map.
EXTENSIONS = ("gazebo", "transmission", "ros2_control", "material", "sensor")

# Values in the files of parts that are placeholders, by (package, link without prefix). Reviewed
# by hand: test_resolve.py checks that each "Nominal:" comment of rdsa_parts/urdf is here. The
# presence of an <inertial> says nothing about how it was found, so every other one is
# "unqualified", never measured.
NOMINAL = {
    ("rdsa_parts", "pedestal_large"): "the macro says: a pedestal of 120 kg; set your own",
    ("rdsa_parts", "pedestal_small"): "the macro says: a pedestal of 40 kg; set your own",
    ("rdsa_parts", "floor_plate"): "the macro says: a steel plate of 20 kg; set your own",
    ("rdsa_parts", "table_mount"): "the macro says: a bench of 40 kg as a solid block",
    ("rdsa_parts", "mobile_base"): "the macro says: a platform of 150 kg as a solid block",
    ("rdsa_parts", "adapter_plate"): "the macro says: 0.2 kg of aluminium; set your own",
    ("rdsa_parts", "vacuum_cup"): "the macro says: 0.35 kg; set your own",
}

Matrix = list[list[float]]


# Reading at full precision ------------------------------------------------------------------


def _floats(text: str | None, count: int, default: float, where: str) -> tuple[float, ...]:
    if text is None or not text.strip():
        return (default,) * count
    try:
        values = tuple(float(word) for word in text.split())
    except ValueError as error:
        raise DiagnosticError([Diagnostic(code="URDF_NOT_A_NUMBER", entity=where,
                                          observed=text, message=f"{where}: {text!r} is not "
                                          f"{count} numbers")]) from error
    if len(values) != count or not all(map(math.isfinite, values)):
        raise DiagnosticError([Diagnostic(code="URDF_NOT_A_NUMBER", entity=where, observed=text,
                                          message=f"{where}: {text!r} is not {count} finite "
                                          "numbers")])
    return values


def _origin(node: ET.Element | None, where: str) -> Origin:
    origin = node.find("origin") if node is not None else None
    if origin is None:
        return Origin()
    return Origin(xyz=_floats(origin.get("xyz"), 3, 0.0, where),  # type: ignore[arg-type]
                  rpy=_floats(origin.get("rpy"), 3, 0.0, where))  # type: ignore[arg-type]


def _geometry(node: ET.Element, link: str, digests: dict[str, str | None]) -> Geometry:
    where = f"link {link} {node.tag}"
    geometry = node.find("geometry")
    shape = geometry[0] if geometry is not None and len(geometry) else None
    material = node.find("material")
    common: dict[str, Any] = {"role": node.tag, "name": node.get("name"),
                              "origin": _origin(node, where),
                              "material": material.get("name") if material is not None else None}
    if shape is None:
        return Geometry(shape="none", **common)
    if shape.tag == "mesh":
        uri = shape.get("filename") or ""
        return Geometry(shape="mesh", uri=uri, asset_sha256=digests.get(uri),
                        scale=_floats(shape.get("scale"), 3, 1.0, where),  # type: ignore
                        **common)
    sizes = {key: _floats(value, len(value.split()) or 1, 0.0, where)
             for key, value in sorted(shape.attrib.items())}
    kind = shape.tag if shape.tag in ("box", "cylinder", "sphere", "capsule") else "none"
    return Geometry(shape=kind, size=sizes, **common)  # type: ignore[arg-type]


def _limit(node: ET.Element | None, kind: str, where: str) -> Limit | None:
    if node is None or kind not in ("revolute", "prismatic", "continuous"):
        return None

    def value(key: str) -> float | None:
        text = node.get(key)
        return None if text is None else _floats(text, 1, 0.0, f"{where} limit {key}")[0]

    # A continuous joint has no bounds; a given 0 stays 0, a missing one stays None.
    lower, upper = (None, None) if kind == "continuous" else (value("lower"), value("upper"))
    return Limit(lower=lower, upper=upper, effort=value("effort"), velocity=value("velocity"))


def _dynamics(node: ET.Element | None, where: str) -> Dynamics | None:
    if node is None:
        return None
    return Dynamics(**{key: None if node.get(key) is None else
                       _floats(node.get(key), 1, 0.0, f"{where} dynamics {key}")[0]
                       for key in ("damping", "friction")})


def _pose(origin: Origin) -> Matrix:
    r, p, y = origin.rpy
    cr, sr, cp, sp, cy, sy = (math.cos(r), math.sin(r), math.cos(p), math.sin(p), math.cos(y),
                              math.sin(y))
    x = origin.xyz
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, x[0]],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, x[1]],
            [-sp, cp * sr, cp * cr, x[2]], [0.0, 0.0, 0.0, 1.0]]


def _times(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _flat(m: Matrix) -> tuple[float, ...]:
    return (m[0][3], m[1][3], m[2][3], *m[0][:3], *m[1][:3], *m[2][:3])


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def read_urdf(urdf: str, *, name: str | None = None,
              digests: dict[str, str | None] | None = None,
              joint_trace: Callable[[str], Trace] | None = None,
              inertial_trace: Callable[[str], Trace] | None = None,
              recipe: str | None = None, model_revision: str | None = None) -> ResolvedModel:
    """A URDF as a ResolvedModel without instances. Refuses what is not one tree from its root,
    and keeps, without converting, what it does not interpret."""
    from rdsa.workspace.safe_xml import parse_xml

    # No document type, so no entity can expand: the text may come from anyone (#313).
    try:
        robot = parse_xml(urdf.encode("utf-8"), Limits(max_xml_bytes=1 << 30))
    except DiagnosticError as error:
        if error.diagnostics[0].code != "XML_MALFORMED":
            raise
        found = error.diagnostics[0]
        raise DiagnosticError([Diagnostic(code="URDF_MALFORMED", evidence=found.evidence,
                                          message=found.message)]) from error
    if robot.tag != "robot":
        raise DiagnosticError([Diagnostic(code="URDF_MALFORMED", observed=robot.tag,
                                          expected="robot", message="the root is not <robot>")])
    digests = digests or {}
    sourced = Trace(provenance="sourced", confidence="unqualified", source=name or "the URDF")
    joint_trace = joint_trace or (lambda _name: sourced)
    inertial_trace = inertial_trace or (lambda _name: sourced)
    links: list[Link] = []
    unknowns: list[Diagnostic] = []
    for node in robot.findall("link"):
        link = node.get("name") or ""
        inertial = node.find("inertial")
        out = None
        if inertial is not None:
            where = f"link {link} inertial"
            mass = inertial.find("mass")
            inertia = inertial.find("inertia")
            keys = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
            # A number that is not there is unknown, not a measured zero (#471).
            missing = (["mass_kg"] if mass is None or not (mass.get("value") or "").strip()
                       else []) + [f"inertia.{k}" for k in keys
                                   if inertia is None or not (inertia.get(k) or "").strip()]
            out = InertialOut(
                mass_kg=_floats(mass.get("value") if mass is not None else None, 1, 0.0,
                                where)[0],
                origin=_origin(inertial, where),
                inertia=tuple(_floats(inertia.get(k) if inertia is not None else None, 1, 0.0,
                                      where)[0] for k in keys),  # type: ignore[arg-type]
                trace=inertial_trace(link), unknown=tuple(missing))
            if missing:
                unknowns.append(Diagnostic(
                    code="INERTIAL_INCOMPLETE", severity="warning", entity=link, role="inertial",
                    observed=missing, path=f"links.{link}.inertial",
                    message=f"link {link} has an <inertial> without {', '.join(missing)}: "
                            "each is unknown, and its 0 is only a placeholder",
                    next_action="Give the missing values; a physics target needs them."))
        geometry = tuple(_geometry(part, link, digests) for part in node
                         if part.tag in ("visual", "collision"))
        if out is None and geometry:
            unknowns.append(Diagnostic(
                code="INERTIAL_UNKNOWN", severity="warning", entity=link, role="inertial",
                message=f"link {link} has a shape but no mass or inertia",
                next_action="Give its mass and inertia; a physics target needs them."))
        links.append(Link(name=link, inertial=out, geometry=geometry))
    joints: list[Joint] = []
    unsupported: list[Diagnostic] = []
    for node in robot.findall("joint"):
        joint = node.get("name") or ""
        kind = node.get("type") or ""
        where = f"joint {joint}"
        parent, child = node.find("parent"), node.find("child")
        if kind not in KINDS:
            unsupported.append(Diagnostic(code="JOINT_TYPE_UNSUPPORTED", entity=joint,
                                          observed=kind, expected=list(KINDS),
                                          message=f"{where} is of the unknown type {kind}"))
            continue
        axis = None
        defaults = []
        if kind not in ("fixed", "floating"):
            axis_node = node.find("axis")
            axis = _floats(axis_node.get("xyz") if axis_node is not None else None, 3, 0.0,
                           where) if axis_node is not None else (1.0, 0.0, 0.0)
            if axis_node is None:
                defaults.append("axis")
        mimic = node.find("mimic")
        if mimic is not None:
            defaults += [f"mimic.{key}" for key in ("multiplier", "offset")
                         if mimic.get(key) is None]
        joints.append(Joint(
            name=joint, type=kind,  # type: ignore[arg-type]
            parent=parent.get("link", "") if parent is not None else "",
            child=child.get("link", "") if child is not None else "",
            origin=_origin(node, where), axis=axis,  # type: ignore[arg-type]
            limit=_limit(node.find("limit"), kind, where),
            mimic=Mimic(joint=mimic.get("joint", ""),
                        multiplier=_floats(mimic.get("multiplier"), 1, 1.0, where)[0],
                        offset=_floats(mimic.get("offset"), 1, 0.0, where)[0])
            if mimic is not None else None,
            trace=joint_trace(joint), defaults=tuple(defaults),
            dynamics=_dynamics(node.find("dynamics"), where)))
    unsupported += _tree_problems(links, joints)
    relations = _closures(joints, name or "the URDF")
    extensions = tuple(Extension(tag=node.tag, name=node.get("name") or node.get("reference"),
                                 xml=ET.tostring(node, encoding="unicode").strip())
                       for node in robot if node.tag in EXTENSIONS)
    unsupported += [Diagnostic(code="URDF_ELEMENT_UNKNOWN", severity="warning", entity=node.tag,
                               message=f"<{node.tag}> is kept as it is, not interpreted")
                    for node in robot if node.tag not in ("link", "joint", *EXTENSIONS)]
    root = _root(links, joints)
    mesh_digests = [digests.get(g.uri or "") for link in links for g in link.geometry
                    if g.shape == "mesh"]
    assets = None
    if all(d is not None for d in mesh_digests):
        assets = sha256(canonical_json(sorted({g.uri or "": digests[g.uri or ""]
                                               for link in links for g in link.geometry
                                               if g.shape == "mesh"}.items())))
    return ResolvedModel(
        name=robot.get("name") or name or "robot", root=root,
        identity=Identity(model_revision=model_revision, recipe_sha256=recipe,
                          urdf_sha256=sha256(urdf), assets_sha256=assets, resolver=RESOLVER),
        links=tuple(links), joints=tuple(joints),
        frames=(), relations=relations,
        extensions=extensions, unsupported=tuple(unsupported), unknowns=tuple(unknowns),
        snapshot={uri: digest for uri, digest in sorted(digests.items())})


def _closures(joints: list[Joint], source: str) -> tuple[Relation, ...]:
    """Each joint that gives a link a second parent, as a loop closure (#471). The first joint
    to a link, in the order of the file, is the tree's; every later one closes a loop, as
    rdsa.authoring.explicit.retain_closed_chain decides for a definition."""
    first: dict[str, str] = {}
    found = []
    for joint in joints:
        if joint.child in first:
            found.append(Relation(
                id=f"loop_closure:{joint.name}", kind="loop_closure", joint=joint.name,
                parent=joint.parent, child=joint.child, tree_joint=first[joint.child],
                trace=Trace(provenance="derived", source=source,
                            formula="a later joint to a link that has a parent already")))
        else:
            first[joint.child] = joint.name
    return tuple(found)


def _root(links: list[Link], joints: list[Joint]) -> str:
    children = {joint.child for joint in joints}
    roots = [link.name for link in links if link.name not in children]
    return roots[0] if len(roots) == 1 else ROOT


def _tree_problems(links: list[Link], joints: list[Joint]) -> list[Diagnostic]:
    """A closed loop, a link with two parents or a joint to nowhere is kept in the input and
    reported: it is never made into a tree by dropping a joint."""
    names = {link.name for link in links}
    found = []
    parents: dict[str, list[str]] = {}
    for joint in joints:
        for end in (joint.parent, joint.child):
            if end not in names:
                found.append(Diagnostic(code="URDF_LINK_MISSING", entity=joint.name,
                                        observed=end, message=f"joint {joint.name} names the "
                                        f"link {end}, which the URDF does not have"))
        parents.setdefault(joint.child, []).append(joint.name)
    for child, by in parents.items():
        if len(by) > 1:
            found.append(Diagnostic(
                code="KINEMATIC_LOOP_UNSUPPORTED", entity=child, observed=by,
                message=f"link {child} has the parents {', '.join(by)}: a closed chain, which "
                        "URDF cannot hold and no target of RDSA converts",
                next_action="Keep the loop in the source and model it in a target that "
                            "supports closed chains, or cut it there by hand."))
    roots = [link.name for link in links if link.name not in parents]
    if len(roots) != 1 and not any(d.code == "KINEMATIC_LOOP_UNSUPPORTED" for d in found):
        found.append(Diagnostic(code="URDF_NOT_ONE_TREE", observed=sorted(roots),
                                message=f"the URDF has {len(roots)} roots, not one",
                                next_action="Join every link to one root."))
    return found


def place_frames(model: ResolvedModel, named: Iterable[tuple[str, str | None, str, Trace]]
                 ) -> tuple[Frame, ...]:
    """Each named frame (name, instance, link, trace) with its pose in the root frame, every joint
    at zero."""
    below: dict[str, list[Joint]] = {}
    for joint in model.tree_joints():  # a joint that closes a loop places nothing
        below.setdefault(joint.parent, []).append(joint)
    where: dict[str, Matrix] = {model.root: _pose(Origin())}
    todo = [model.root]
    while todo:
        top = todo.pop()
        for joint in below.get(top, []):
            if joint.child not in where:
                where[joint.child] = _times(where[top], _pose(joint.origin))
                todo.append(joint.child)
    return tuple(Frame(name=name, instance=instance, link=link, pose_at_zero=_flat(where[link]),
                       trace=trace)
                 for name, instance, link, trace in named if link in where)


def link_poses(model: ResolvedModel) -> dict[str, tuple[float, ...]]:
    """Every link's pose at zero, as place_frames gives it."""
    return {f.link: f.pose_at_zero for f in place_frames(
        model, ((link.name, None, link.name, Trace(provenance="derived"))
                for link in model.links))}


# The catalog path -------------------------------------------------------------------------


def fresh_digests(urdf: str, own: Callable[[str], bool] | None = None
                  ) -> dict[str, str | None]:
    """sha256 of each mesh, read now: not from the cache of rdsa.assembly.meshes, which keeps a
    digest while size and time stay the same. Addresses for which own is true are left None
    without looking for their package: the caller reads them (#452)."""
    from rdsa.assembly.meshes import _local_file

    found: dict[str, str | None] = {}
    for mesh in ET.fromstring(urdf).iter("mesh"):
        uri = mesh.get("filename") or ""
        if uri in found:
            continue
        if own is not None and own(uri):
            found[uri] = None
            continue
        if uri not in found:
            file = _local_file(uri)
            found[uri] = sha256(Path(file).read_bytes()) if file else None
    return found


def model_revision(urdf: str, digests: dict[str, str | None]) -> str | None:
    """rdsa.assembly.revision, from these digests: the same for the same files, and None if a
    mesh was not read, as assembly.json has it."""
    if any(value is None for value in digests.values()):
        return None
    digest = hashlib.sha256(ET.canonicalize(urdf, strip_text=True).encode())
    for address, content in sorted(digests.items()):
        digest.update(f"\0{address}\0{content}".encode())
    return digest.hexdigest()[:16]


def spec_digest(spec: AssemblySpec) -> str:
    return sha256(canonical_json(spec.dump()))


def resolve(spec: AssemblySpec, catalog: Any, *, urdf: str | None = None,
            sources: Callable[[str], Any] | None = None,
            licenses: Callable[[str], str | None] | None = None,
            digests: dict[str, str | None] | None = None) -> ResolvedModel:
    """The model of a catalog spec. ``urdf`` is the expanded description if it is already known
    (then xacro does not run); ``sources`` gives the rdsa.sources.Source of a package."""
    from rdsa.assembly import Assembly
    from rdsa.contracts.manifest_v1 import catalog_chain

    parts, turns, offsets, found = catalog_chain(spec, catalog)
    if found:
        raise DiagnosticError(found)
    assembly = Assembly.of(*parts, turns=turns, offsets=offsets)
    if urdf is None:
        urdf = assembly.urdf()
    if digests is None:
        digests = fresh_digests(urdf)
    by_part = {inst.source.part: inst for inst in spec.instances  # type: ignore[union-attr]
               if inst.source.kind == "catalog"}
    ordered = [by_part[part.id] for part in parts]
    source_of = sources or (lambda _package: None)
    records = []
    for part, instance in zip(parts, ordered, strict=True):
        source = source_of(part.package)
        specs = part.specifications
        sheet = Trace(provenance="sourced", confidence="datasheet",
                      source=f"catalog.yaml of {part.package}")
        records.append(InstanceRecord(
            id=instance.id, part=part.id, kind=part.type, package=part.package,
            repository=getattr(source, "repository", None) or None,
            commit=getattr(source, "commit", None) or None,
            license=(licenses or (lambda _p: None))(part.package),
            pinned=instance.source.revision,
            specifications={key: Quantity(value=value or None, unit=unit, trace=sheet if value
                                          else Trace(provenance="unknown", note="not in the "
                                                     "catalog"))
                            for key, value, unit in (
                                ("rated_payload", specs.payload_kg, "kg"),
                                ("reach", specs.reach_mm / 1000, "m"),
                                ("mass", specs.weight_kg, "kg"))}))
    record = {r.id: r for r in records}
    owner: dict[str, str] = {}

    def where(instance_id: str | None) -> str:
        r = record.get(instance_id or "")
        if r is None:
            return "the assembly"
        return f"{r.package}@{r.commit[:12] if r.commit else 'unknown commit'}"

    placed = {f"{p.id}_turn_joint": inst for p, inst in zip(parts, ordered, strict=True)
              if p.id in turns or p.id in offsets}

    def joint_trace(name: str) -> Trace:
        if name in placed:
            return Trace(provenance="user", source=f"instances[{placed[name].id}].transform")
        if name.endswith(("_tcp_joint", "_flange_joint", "_mount")):
            return Trace(provenance="derived", source="catalog.yaml tcp, flange_rpy or root")
        return Trace(provenance="sourced", confidence="unqualified", source=where(owner.get(
            name)))

    def inertial_trace(link: str) -> Trace:
        r = record.get(owner.get(link) or "")
        if r is not None and (r.package, link) in NOMINAL:
            return Trace(provenance="sourced", confidence="nominal", source=where(r.id),
                         note=NOMINAL[(r.package or "", link)])
        return Trace(provenance="sourced", confidence="unqualified", source=where(owner.get(link)))

    model = read_urdf(urdf, name=assembly.id, digests=digests, joint_trace=joint_trace,
                      inertial_trace=inertial_trace, recipe=spec_digest(spec),
                      model_revision=model_revision(urdf, digests))
    owner.update(_owners(model, parts, ordered))
    model = read_urdf(urdf, name=assembly.id, digests=digests, joint_trace=joint_trace,
                      inertial_trace=inertial_trace, recipe=spec_digest(spec),
                      model_revision=model.identity.model_revision)
    # The placements at full precision, from the spec, not from the six digits of the xacro.
    joints = tuple(
        joint.model_copy(update={"origin": Origin(
            xyz=placed[joint.name].transform.translation_m,
            rpy=placed[joint.name].transform.rpy())}) if joint.name in placed else joint
        for joint in model.joints)
    links = tuple(link.model_copy(update={"instance": owner.get(link.name)})
                  for link in model.links)
    joints = tuple(joint.model_copy(update={"instance": owner.get(joint.name)})
                   for joint in joints)
    model = model.model_copy(update={"links": links, "joints": joints,
                                     "instances": tuple(records), "name": spec.id or model.name})
    return model.model_copy(update={"frames": place_frames(model, _named(parts, ordered, turns,
                                                                          offsets))})


def _named(parts: list[Any], instances: list[Any], turns: dict, offsets: dict
           ) -> list[tuple[str, str | None, str, Trace]]:
    derived = Trace(provenance="derived", source="the assembly")
    named: list[tuple[str, str | None, str, Trace]] = [(ROOT, None, ROOT, derived)]
    below = ROOT
    for part, instance in zip(parts, instances, strict=True):
        mount = f"{part.id}_turn" if part.id in turns or part.id in offsets else below
        named.append((f"{instance.id}.mount", instance.id, mount,
                      Trace(provenance="user", source=f"instances[{instance.id}].transform")))
        if part.tcp:
            named.append((f"{instance.id}.tcp", instance.id, f"{part.id}_tcp",
                          Trace(provenance="sourced", confidence="unqualified",
                                source=f"catalog.yaml tcp of {part.id}: {part.tcp} m")))
        if part.flange:
            flange = f"{part.id}_flange" if part.flange_rpy != "0 0 0" else part.flange
            named.append((f"{instance.id}.flange", instance.id, flange, derived))
            below = flange
    return named


def _owners(model: ResolvedModel, parts: list[Any], instances: list[Any]) -> dict[str, str]:
    """The instance of each link and joint: what lies below where a part is held and not below
    where the next part is held. A gripper's tool point hangs on the flange below it, and so is
    the gripper's."""
    below: dict[str, list[Joint]] = {}
    for joint in model.tree_joints():  # a joint that closes a loop places nothing
        below.setdefault(joint.parent, []).append(joint)

    def descendants(link: str) -> set[str]:
        found: set[str] = set()
        todo = [link]
        while todo:
            for joint in below.get(todo.pop(), []):
                if joint.child not in found:
                    found.add(joint.child)
                    todo.append(joint.child)
        return found

    starts = [ROOT]
    for part in parts[:-1]:
        starts.append(f"{part.id}_flange" if part.flange_rpy != "0 0 0" else part.flange)
    owners: dict[str, str] = {}
    for i, instance in enumerate(instances):
        mine = descendants(starts[i]) - (descendants(starts[i + 1]) if i + 1 < len(starts)
                                         else set())
        for link in mine:
            owners[link] = instance.id
    for joint in model.joints:
        if joint.child in owners:
            owners[joint.name] = owners[joint.child]
    return owners


# Comparison with the semantics of #233 ---------------------------------------------------------


def to_semantics(model: ResolvedModel) -> dict[str, Any]:
    """The model in the form of rdsa.assembly.semantics.semantics(), so the comparator of #233
    and its browser twin check a resolved model against any URDF. Rounded only here."""
    from rdsa.assembly.semantics import DIGITS, _round

    poses = link_poses(model)

    def origin(o: Origin) -> list[float]:
        return _round([*o.xyz, *o.rpy])

    def geometry(g: Geometry) -> dict[str, Any]:
        if g.shape == "mesh":
            return {"use": g.role, "shape": "mesh", "file": g.uri,
                    "scale": _round(list(g.scale or (1.0, 1.0, 1.0))), "origin": origin(g.origin)}
        if g.shape == "none":
            return {"use": g.role, "shape": None, "origin": origin(g.origin)}
        return {"use": g.role, "shape": g.shape,
                "size": {k: _round(list(v)) for k, v in sorted(g.size.items())},
                "origin": origin(g.origin)}

    links = {}
    for link in model.links:
        shapes = [geometry(g) for g in link.geometry]
        inertial = link.inertial
        links[link.name] = {
            "frame": _round(list(poses[link.name])) if link.name in poses else None,
            "inertial": None if inertial is None else {
                "mass": inertial.mass_kg, "origin": origin(inertial.origin),
                "inertia": list(inertial.inertia)},
            "geometry": sorted(shapes, key=lambda s: (s["use"], s["shape"] or "",
                                                      s.get("file") or "", s["origin"])),
        }
    joints = {}
    for joint in model.joints:
        limit = joint.limit
        joints[joint.name] = {
            "type": joint.type, "parent": joint.parent, "child": joint.child,
            "axis": _round(list(joint.axis)) if joint.axis is not None
            and joint.type not in ("planar",) else None,
            "limit": {key: round(getattr(limit, key) or 0.0, DIGITS)
                      for key in ("lower", "upper", "effort", "velocity")}
            if limit is not None and joint.type in ("revolute", "prismatic") else None,
            "mimic": {"joint": joint.mimic.joint,
                      "multiplier": round(joint.mimic.multiplier, DIGITS),
                      "offset": round(joint.mimic.offset, DIGITS)} if joint.mimic else None,
        }
    return {"links": dict(sorted(links.items())), "joints": dict(sorted(joints.items()))}


def override_inertial(model: ResolvedModel, link: str, *, mass_kg: float,
                      inertia: tuple[float, float, float, float, float, float],
                      origin: Origin | None = None, measured: bool = False,
                      by: str = "the user") -> ResolvedModel:
    """A user's mass and inertia for a link, kept beside the sourced one, which stays as it was.
    Only the user can call their own value measured."""
    found = model.link(link)
    if found is None:
        raise DiagnosticError([Diagnostic(code="LINK_NOT_FOUND", entity=link,
                                          message=f"the model has no link {link}")])
    if not (math.isfinite(mass_kg) and mass_kg > 0 and all(map(math.isfinite, inertia))):
        raise DiagnosticError([Diagnostic(code="INERTIAL_INVALID", entity=link, role="inertial",
                                          observed=mass_kg, unit="kg",
                                          message="a mass is a positive finite number")])
    value = InertialOut(mass_kg=mass_kg, inertia=inertia,
                        origin=origin or (found.inertial.origin if found.inertial else Origin()),
                        trace=Trace(provenance="user", source=by,
                                    confidence="measured" if measured else None))
    if found.inertial is None:
        new = found.model_copy(update={"inertial": InertialOut(
            mass_kg=0.0, inertia=(0.0,) * 6, origin=Origin(),  # type: ignore[arg-type]
            trace=Trace(provenance="unknown", note="the source has none"), override=value)})
    else:
        new = found.model_copy(update={"inertial": found.inertial.model_copy(
            update={"override": value})})
    return model.model_copy(update={"links": tuple(new if x.name == link else x
                                                   for x in model.links)})
