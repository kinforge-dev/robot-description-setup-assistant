"""Join single-part URDFs into one robot by an AssemblySpec, for assemblies with parts of the
user's own (#249).

It does what frontend/src/custom.ts joinWithFrames does, so the browser and the service give the
same robot from the same parts: each part comes from ``world`` up; the joints that hang from its
``world`` hang from the frame of its parent instead, through a link ``<part>_turn`` when the
instance's transform is not zero, and a flange with a ``flange_rpy`` gets a link ``<part>_flange``
of that turn before the next part. The spec's transforms are written at full precision.

A catalog part comes from its own xacro (rdsa.assembly.Assembly.of(part)), a part of the user's
own from its import. No link, joint or material is renamed: two parts with one name are refused,
with each name, so that nothing is silently joined to the wrong link.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Trace
from rdsa.contracts.spec import FLANGE, MOUNT, TCP, AssemblySpec, Instance

ROOT = "world"


@dataclass(frozen=True)
class Piece:
    """One instance's part: its id names its links, its URDF stands on world."""

    instance: str
    part: str
    urdf: str
    frames: dict[str, str]  # flange, tcp: the links that carry them
    flange_rpy: str = "0 0 0"
    source: str = ""  # for traces


@dataclass
class Joined:
    urdf: str
    named: list[tuple[str, str | None, str, Trace]] = field(default_factory=list)
    owners: dict[str, str] = field(default_factory=dict)  # link or joint -> instance
    placements: dict[str, str] = field(default_factory=dict)  # placement joint -> instance


def _text(value: float) -> str:
    return repr(float(value) + 0.0)


def _zero(instance: Instance) -> bool:
    t = instance.transform
    return not any(t.translation_m) and not any(t.rpy())


def _order(spec: AssemblySpec) -> list[Instance]:
    """Parents before children, otherwise as written."""
    done: list[Instance] = []
    left = list(spec.instances)
    while left:
        ready = [i for i in left if i.parent is None or i.parent.instance in
                 {d.id for d in done}]
        if not ready:
            raise DiagnosticError([Diagnostic(code="SPEC_CYCLE", message="the parents form a "
                                              "loop", observed=[i.id for i in left])])
        done += ready
        left = [i for i in left if i not in ready]
    return done


def join(spec: AssemblySpec, pieces: dict[str, Piece], name: str) -> Joined:
    robot = ET.Element("robot", {"name": name})
    seen: dict[str, dict[str, str]] = {"link": {}, "joint": {}}
    colours: dict[str, str] = {}
    conflicts: list[Diagnostic] = []
    joined = Joined(urdf="")
    user = {i.id: Trace(provenance="user", source=f"instances[{i.id}].transform")
            for i in spec.instances}
    derived = Trace(provenance="derived", source="the assembly")
    joined.named.append((ROOT, None, ROOT, derived))
    by_id = {i.id: i for i in spec.instances}

    def add(element: ET.Element, owner: str) -> None:
        tag, key = element.tag, element.get("name") or ""
        if tag == "material":
            if key in colours:
                return
            colours[key] = _inner(element)
        elif tag in seen:
            if key in seen[tag]:
                conflicts.append(Diagnostic(
                    code="PART_NAME_CONFLICT", entity=key, role=tag,
                    observed=[seen[tag][key], owner],
                    message=f"{seen[tag][key]} and {owner} both have a {tag} {key}",
                    next_action="Rename it in the file of your own part and import it again; "
                                "two of one catalog part cannot be joined."))
                return
            seen[tag][key] = owner
            joined.owners[key] = owner
        robot.append(element)

    def fixed(child: str, parent: str, owner: str, xyz: str, rpy: str) -> None:
        add(ET.Element("link", {"name": child}), owner)
        joint = ET.Element("joint", {"name": f"{child}_joint", "type": "fixed"})
        ET.SubElement(joint, "parent", {"link": parent})
        ET.SubElement(joint, "child", {"link": child})
        ET.SubElement(joint, "origin", {"xyz": xyz, "rpy": rpy})
        add(joint, owner)

    add(ET.Element("link", {"name": ROOT}), "the assembly")
    mounts: dict[str, str] = {}
    attached: dict[tuple[str, str], str] = {}

    def frame_link(parent: Instance, frame: str) -> str | None:
        if (parent.id, frame) in attached:
            return attached[(parent.id, frame)]
        piece = pieces[parent.id]
        link: str | None
        if frame == MOUNT:
            link = mounts.get(parent.id)
        elif frame in (FLANGE, TCP) and frame not in parent.frames:
            link = piece.frames.get(frame)
            if link is not None and frame == FLANGE and _turned(piece.flange_rpy):
                turned = f"{piece.part}_flange"  # as rdsa.assembly and joinWithFrames
                fixed(turned, link, parent.id, "0 0 0", piece.flange_rpy)
                link = turned
        elif frame in parent.frames:
            declared = parent.frames[frame]
            carrier = declared.link or mounts.get(parent.id)
            if carrier is None or carrier not in seen["link"]:
                return None
            link = f"{piece.part}_{frame}"
            t = declared.transform
            fixed(link, carrier, parent.id, " ".join(map(_text, t.translation_m)),
                  " ".join(map(_text, t.rpy())))
        else:
            link = None
        if link is not None:
            attached[(parent.id, frame)] = link
        return link

    for instance in _order(spec):
        piece = pieces[instance.id]
        if instance.parent is None:
            parent_link = ROOT
        else:
            parent = by_id[instance.parent.instance]
            found = frame_link(parent, instance.parent.frame)
            if found is None:
                known = sorted({MOUNT, *pieces[parent.id].frames, *parent.frames})
                raise DiagnosticError([*conflicts, Diagnostic(
                    code="SPEC_MISSING_FRAME", entity=parent.id, observed=instance.parent.frame,
                    expected=known, path=f"instances[{instance.id}].parent.frame",
                    message=f"{parent.id} has no frame {instance.parent.frame}",
                    next_action=f"Attach to one of {', '.join(known)}.")])
            parent_link = found
        if not _zero(instance):
            turned = f"{piece.part}_turn"
            t = instance.transform
            fixed(turned, parent_link, instance.id, " ".join(map(_text, t.translation_m)),
                  " ".join(map(_text, t.rpy())))
            joined.placements[f"{turned}_joint"] = instance.id
            parent_link = turned
        mounts[instance.id] = parent_link
        part = ET.fromstring(piece.urdf)
        _own_colours(part, piece.part, colours)
        for element in list(part):
            if element.tag == "link" and element.get("name") == ROOT:
                continue
            if element.tag == "joint":
                above = element.find("parent")
                if above is not None and above.get("link") == ROOT:
                    above.set("link", parent_link)
            add(element, instance.id)
        joined.named.append((f"{instance.id}.mount", instance.id, parent_link, user[instance.id]))
    if conflicts:
        raise DiagnosticError(conflicts)
    for instance in spec.instances:  # every frame, also those nothing is attached to
        piece = pieces[instance.id]
        trace = Trace(provenance="sourced", confidence="unqualified", source=piece.source)
        for frame in (FLANGE, TCP):
            link = attached.get((instance.id, frame))
            if link is None and not (frame == FLANGE and _turned(piece.flange_rpy)):
                link = piece.frames.get(frame)  # a turned flange is named once it is used
            if link is not None and link in seen["link"]:
                joined.named.append((f"{instance.id}.{frame}", instance.id, link, trace))
        for frame in instance.frames:
            link = frame_link(instance, frame)
            if link is not None:
                joined.named.append((f"{instance.id}.{frame}", instance.id, link,
                                     Trace(provenance="user",
                                           source=f"instances[{instance.id}].frames")))
    ET.indent(robot, space="  ")
    joined.urdf = '<?xml version="1.0"?>\n' + ET.tostring(robot, encoding="unicode") + "\n"
    return joined


def _turned(rpy: str) -> bool:
    try:
        return any(float(v) != 0 for v in rpy.split())
    except ValueError:
        return True


def _inner(element: ET.Element) -> str:
    return "".join(ET.tostring(child, encoding="unicode").strip() for child in element)


def _own_colours(part: ET.Element, part_id: str, colours: dict[str, str]) -> None:
    """A material with the name of another colour gets a name of its own (#178)."""
    for material in [e for e in part if e.tag == "material"]:
        name = material.get("name") or ""
        known = colours.get(name)
        if known is None or known == _inner(material):
            continue
        renamed, n = f"{part_id}_{name}", 2
        while renamed in colours:
            renamed, n = f"{part_id}_{name}_{n}", n + 1
        material.set("name", renamed)
        for use in part.iter("material"):
            if use is not material and use.get("name") == name:
                use.set("name", renamed)


def finite_pose(values: tuple[float, ...]) -> bool:
    return all(math.isfinite(v) for v in values)
