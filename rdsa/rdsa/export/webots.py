"""An experimental Webots PROTO of a fixed-base robot, from a ResolvedModel and its URDF bundle
(#262).

Layout, in a folder of its own that can be moved anywhere:

    protos/<Proto>.proto     the robot; every mesh URL is relative to this file
    protos/meshes/...        the meshes of the bundle, byte for byte, and scaled copies of
                             collision STLs (a Webots bounding object cannot be scaled)
    worlds/<name>.wbt        a minimal world that opens the PROTO: no floor, no controller
    webots.json              rdsa.webots/0: what each link, joint and frame became, the
                             support matrix applied, losses and assumptions
    physical.json            rdsa.physical-record (#251), written by the target
    reference/<name>.urdf    the URDF it was made from, for the check of poses

The PROTO is written directly from the model. The supported subset (docs/simulators.md):

- the root link is the Robot node, fixed to the world: it and every link joined to it by fixed
  joints only are static Solids, without Physics (Webots does not use the mass of a static
  solid; physical.json keeps it);
- a link without an inertial fixed inside a moving body is a Pose node in that body, and its
  collision geometry is in the body's bounding object: a Solid without Physics there would cut
  the bodies below it loose;
- a revolute or continuous joint is a HingeJoint, a prismatic one a SliderJoint, with the axis
  and anchor in the parent's frame and the child Solid at the joint origin; a fixed joint nests
  the child Solid in its parent;
- each moving joint has a RotationalMotor or LinearMotor and a PositionSensor named after the
  joint, with the URDF limits, effort and velocity: no controller, gains or control mode;
- a link that can move has the Physics of its URDF inertial (mass, centre of mass, inertia
  turned into the link's axes); a moving link without one is refused (INERTIAL_MISSING);
- TCP frames are Pose nodes on their link.

Refused: a floating root, planar and floating joints, and, in strict mode, mimic couplings
(Webots has none: the target's support matrix stops the export with
TARGET_FEATURE_UNSUPPORTED). In non-strict mode a mimic joint becomes an independent joint and
the loss says so.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Geometry, ResolvedModel
from rdsa.export.kinematics import quaternion, rpy_matrix

from .sdf import _Meshes
from .simtree import (
    MOVING,
    Transform,
    fmt,
    inertia_matrix,
    inverse,
    mul,
    of_origin,
    rotate_inertia,
    tree,
)

FORMAT = "rdsa.webots/0"  # experimental: the layout may change without a new major version
WEBOTS = "R2025a"
HEADER = f"#VRML_SIM {WEBOTS} utf8"
UNSAFE = re.compile(r"[^A-Za-z0-9_]")


@dataclass
class Result:
    files: list[str] = field(default_factory=list)
    links: dict[str, dict] = field(default_factory=dict)
    joints: dict[str, dict] = field(default_factory=dict)
    frames: dict[str, dict] = field(default_factory=dict)
    meshes: list[dict] = field(default_factory=list)
    losses: list[dict] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    entry: str = ""


def proto_name(name: str) -> str:
    """A PROTO name from a model name: letters and digits, starting with a capital."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name) if p]
    text = "".join(p[:1].upper() + p[1:] for p in parts) or "Robot"
    return text if text[0].isalpha() else "R" + text


def axis_angle(r) -> tuple[float, float, float, float]:
    """The rotation of a matrix as Webots writes it: a unit axis and an angle."""
    x, y, z, w = quaternion(r)
    norm = math.sqrt(x * x + y * y + z * z)
    if norm < 1e-12:
        return 0.0, 0.0, 1.0, 0.0
    return x / norm, y / norm, z / norm, 2.0 * math.atan2(norm, w)


def text(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class _Names:
    """DEF names: unique identifiers, by kind."""

    def __init__(self) -> None:
        self.used: set[str] = set()

    def __call__(self, prefix: str, name: str) -> str:
        base = f"{prefix}_{UNSAFE.sub('_', name)}"
        found, index = base, 1
        while found in self.used:
            index += 1
            found = f"{base}_{index}"
        self.used.add(found)
        return found


def _pose_fields(transform: Transform, indent: str) -> list[str]:
    r, p = transform
    lines = []
    if any(abs(v) > 0 for v in p):
        lines.append(f"{indent}translation {fmt(p)}")
    ax, ay, az, angle = axis_angle(r)
    if abs(angle) > 0:
        lines.append(f"{indent}rotation {fmt((ax, ay, az, angle))}")
    return lines


def read_stl(data: bytes) -> list[tuple[tuple[float, float, float], ...]]:
    """The triangles of an STL file, binary or ASCII."""
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            return [tuple(struct.unpack_from("<3f", data, 84 + 50 * i + 12 + 12 * k)
                          for k in range(3)) for i in range(count)]  # type: ignore[misc]
    points = [tuple(float(v) for v in line.split()[1:4])
              for line in data.decode("ascii", errors="replace").splitlines()
              if line.strip().startswith("vertex")]
    return [tuple(points[i:i + 3]) for i in range(0, len(points) - 2, 3)]  # type: ignore


def scaled_stl(data: bytes, scale) -> bytes:
    triangles = read_stl(data)
    out = [b"rdsa scaled copy".ljust(80, b" "), struct.pack("<I", len(triangles))]
    flip = scale[0] * scale[1] * scale[2] < 0  # a mirror turns the faces inside out
    for triangle in triangles:
        corners = [tuple(c[i] * scale[i] for i in range(3)) for c in triangle]
        if flip:
            corners = [corners[0], corners[2], corners[1]]
        out.append(struct.pack("<3f", 0, 0, 0))
        for corner in corners:
            out.append(struct.pack("<3f", *corner))
        out.append(b"\0\0")
    return b"".join(out)


class _Writer:
    def __init__(self, model: ResolvedModel, bundle: Path, out: Path, name: str,
                 colors: dict[str, tuple[float, ...]], strict: bool, result: Result):
        self.model, self.out, self.name, self.colors = model, out, name, colors
        self.strict, self.result = strict, result
        self.shape = tree(model)
        self.protos = out / "protos"
        self.meshes = _Meshes(bundle, self.protos, result)  # type: ignore[arg-type]
        self.names = _Names()
        self.static: set[str] = set()
        self.body_of: dict[str, str] = {}  # the link whose Solid holds each link
        self.in_body: dict[str, Transform] = {}  # each link in the frame of that Solid
        self.scaled: dict[tuple, str] = {}
        self.lines: list[str] = []

    # Geometry --------------------------------------------------------------------------------

    def geometry_node(self, geometry: Geometry, link: str, collision: bool) -> str | None:
        shape, size = geometry.shape, geometry.size
        if shape == "box":
            return f"Box {{ size {fmt(size['size'])} }}"
        if shape == "cylinder":
            return (f"Cylinder {{ radius {fmt(size['radius'])} height {fmt(size['length'])} }}")
        if shape == "capsule":
            return (f"Capsule {{ radius {fmt(size['radius'])} height {fmt(size['length'])} }}")
        if shape == "sphere":
            return f"Sphere {{ radius {fmt(size['radius'])} }}"
        if shape != "mesh":
            self.result.losses.append({"kind": "unsupported", "feature": f"geometry.{shape}",
                                       "source_entity": link, "detail": "no geometry written"})
            return None
        target = self.meshes.uri(geometry.uri or "")
        scale = tuple(geometry.scale or (1.0, 1.0, 1.0))
        if collision and scale != (1.0, 1.0, 1.0):
            target = self.scaled_copy(target, scale, link)
        return f"Mesh {{ url [ {text(target)} ] }}"

    def scaled_copy(self, target: str, scale: tuple, link: str) -> str:
        """A bounding object cannot be scaled in Webots: a scaled STL is written instead."""
        key = (target, scale)
        if key in self.scaled:
            return self.scaled[key]
        if not target.lower().endswith(".stl"):
            raise DiagnosticError([Diagnostic(
                code="COLLISION_SCALE_UNSUPPORTED", entity=link, category="input",
                observed=list(scale),
                message=f"the collision mesh {target} of {link} is scaled, and only STL "
                        "collision meshes are rescaled for Webots",
                next_action="Give the link an STL collision mesh, or one in metres.")])
        data = (self.protos / target).read_bytes()
        digest = hashlib.sha256(repr(scale).encode()).hexdigest()[:8]
        copy = f"meshes/scaled/{Path(target).stem}-{digest}.stl"
        (self.protos / copy).parent.mkdir(parents=True, exist_ok=True)
        (self.protos / copy).write_bytes(scaled_stl(data, scale))
        self.result.files.append(copy)
        self.result.meshes.append({"source": target, "file": copy, "format": "stl",
                                   "scale": list(scale), "detail": "scaled copy for a "
                                   "bounding object"})
        self.scaled[key] = copy
        return copy

    def visuals(self, link: str, indent: str) -> list[str]:
        lines = []
        for geometry in self.shape.links[link].geometry:
            if geometry.role != "visual" or geometry.shape == "none":
                continue
            node = self.geometry_node(geometry, link, collision=False)
            if node is None:
                continue
            color = self.colors.get(geometry.material or "")
            scale = tuple(geometry.scale or (1.0, 1.0, 1.0))
            mesh = geometry.shape == "mesh"
            if mesh and color is None and Path(geometry.uri or "").suffix.lower() in (
                    ".dae", ".obj"):
                url = node[node.index("["):node.rindex("]") + 1]
                shape = f"CadShape {{ url {url} }}"  # keeps the colours of the file
            else:
                appearance = ""
                if color is not None:
                    appearance = (f"appearance PBRAppearance {{ baseColor {fmt(color[:3])} "
                                  f"transparency {fmt((1 - color[3],))} roughness 1 "
                                  "metalness 0 } ")
                shape = f"Shape {{ {appearance}geometry {node} }}"
            if mesh and scale != (1.0, 1.0, 1.0):
                shape = f"Transform {{ scale {fmt(scale)} children [ {shape} ] }}"
            pose = _pose_fields(of_origin(geometry.origin), "")
            lines.append(f"{indent}Pose {{ {' '.join(pose)} children [ {shape} ] }}"
                         if pose else f"{indent}{shape}")
        return lines

    def bounding(self, link: str, indent: str) -> list[str]:
        """The bounding object of a body: its own collision geometry and that of the links
        merged into it as Pose nodes, placed from the body."""
        nodes = []
        for member in self.shape.order():
            if self.body_of.get(member) != link:
                continue
            for geometry in self.shape.links[member].geometry:
                if geometry.role != "collision" or geometry.shape == "none":
                    continue
                node = self.geometry_node(geometry, member, collision=True)
                if node is None:
                    continue
                pose = _pose_fields(mul(self.in_body[member], of_origin(geometry.origin)), "")
                nodes.append(f"Pose {{ {' '.join(pose)} children [ {node} ] }}" if pose
                             else node)
        if not nodes:
            return []
        if len(nodes) == 1:
            return [f"{indent}boundingObject {nodes[0]}"]
        inner = "\n".join(f"{indent}    {n}" for n in nodes)
        return [f"{indent}boundingObject Group {{", f"{indent}  children [", inner,
                f"{indent}  ]", f"{indent}}}"]

    def physics(self, link: str, indent: str) -> list[str]:
        inertial = self.shape.links[link].inertial
        if inertial is None:
            return []
        r = rpy_matrix(*inertial.origin.rpy)
        tensor = rotate_inertia(r, inertia_matrix(inertial.inertia))
        return [f"{indent}physics Physics {{",
                f"{indent}  density -1",
                f"{indent}  mass {fmt((inertial.mass_kg,))}",
                f"{indent}  centerOfMass [ {fmt(inertial.origin.xyz)} ]",
                f"{indent}  inertiaMatrix [ {fmt((tensor[0][0], tensor[1][1], tensor[2][2]))}, "
                f"{fmt((tensor[0][1], tensor[0][2], tensor[1][2]))} ]",
                f"{indent}}}"]

    # Links and joints ------------------------------------------------------------------------

    def frames_of(self, link: str, indent: str) -> list[str]:
        lines = []
        world = self.world
        for named in self.model.frames:
            if named.link != link or not named.name.endswith(".tcp"):
                continue
            v = named.pose_at_zero
            pose = ((tuple(v[3:6]), tuple(v[6:9]), tuple(v[9:12])), tuple(v[:3]))
            local = mul(inverse(world[link]), pose)  # type: ignore[arg-type]
            define = self.names("F", named.name)
            fields = " ".join(_pose_fields(local, ""))
            lines.append(f"{indent}DEF {define} Pose {{ {fields} }}")
            self.result.frames[named.name] = {"def": define, "link": link,
                                              "pose_in_link": list(local[1])
                                              + list(axis_angle(local[0]))}
        return lines

    def children(self, link: str, indent: str) -> list[str]:
        """The children field of a link's Solid: its shapes, frames and child links."""
        lines = self.visuals(link, indent + "  ") + self.frames_of(link, indent + "  ")
        for joint in self.shape.children.get(link, ()):
            lines += self.joint(joint, indent + "  ")
        return [f"{indent}children [", *lines, f"{indent}]"] if lines else []

    def solid(self, link: str, indent: str, transform: Transform | None, head: str) -> list[str]:
        define = self.names("L", link)
        self.result.links[link]["def"] = define
        inner = indent + "  "
        lines = [f"{indent}{head}DEF {define} Solid {{"]
        if transform is not None:
            lines += _pose_fields(transform, inner)
        lines.append(f"{inner}name {text(link)}")
        lines += self.children(link, inner)
        lines += self.bounding(link, inner)
        if link not in self.static:
            lines += self.physics(link, inner)
        lines.append(f"{indent}}}")
        return lines

    def pose(self, link: str, indent: str, transform: Transform) -> list[str]:
        """A link without an inertial fixed inside a moving body: a Pose, not a Solid. A Solid
        without Physics between two bodies would cut them apart: Webots makes a Solid with
        Physics whose parent Solid has none a body of its own, which falls."""
        define = self.names("L", link)
        self.result.links[link]["def"] = define
        inner = indent + "  "
        return [f"{indent}DEF {define} Pose {{", *_pose_fields(transform, inner),
                *self.children(link, inner), f"{indent}}}"]

    def joint(self, joint, indent: str) -> list[str]:
        origin = of_origin(joint.origin)
        child = joint.child
        entry: dict = {"type": joint.type, "parent": joint.parent, "child": child}
        self.result.joints[joint.name] = entry
        if joint.type == "fixed" and self.result.links[child]["kind"] == "pose":
            entry |= {"webots": None, "detail": f"{child} is a Pose in the body "
                                                f"{self.body_of[child]}"}
            return self.pose(child, indent, origin)
        if joint.type == "fixed":
            entry |= {"webots": None, "detail": f"{child} is a Solid nested in {joint.parent}"}
            return self.solid(child, indent, origin, "")
        r, p = origin
        axis = joint.axis or (1.0, 0.0, 0.0)
        norm = math.sqrt(sum(v * v for v in axis))
        unit = tuple(v / norm for v in axis)
        in_parent = tuple(sum(r[i][k] * unit[k] for k in range(3)) for i in range(3))
        define = self.names("J", joint.name)
        limit = joint.limit
        hinge = joint.type in ("revolute", "continuous")
        motor = "RotationalMotor" if hinge else "LinearMotor"
        inner = indent + "  "
        if hinge:
            lines = [f"{indent}DEF {define} HingeJoint {{",
                     f"{inner}jointParameters HingeJointParameters {{ axis {fmt(in_parent)} "
                     f"anchor {fmt(p)} }}"]
        else:
            lines = [f"{indent}DEF {define} SliderJoint {{",
                     f"{inner}jointParameters JointParameters {{ axis {fmt(in_parent)} }}"]
        motor_fields = [f"name {text(joint.name)}"]
        lower = upper = None
        if joint.type != "continuous" and limit is not None and limit.lower is not None \
                and limit.upper is not None:
            lower, upper = limit.lower, limit.upper
            motor_fields += [f"minPosition {fmt((lower,))}", f"maxPosition {fmt((upper,))}"]
        if limit is not None and limit.velocity is not None and limit.velocity > 0:
            motor_fields.append(f"maxVelocity {fmt((limit.velocity,))}")
        if limit is not None and limit.effort is not None and limit.effort > 0:
            motor_fields.append(f"{'maxTorque' if hinge else 'maxForce'} "
                                f"{fmt((limit.effort,))}")
        sensor = f"{joint.name}_sensor"
        lines += [f"{inner}device [",
                  f"{inner}  {motor} {{ {' '.join(motor_fields)} }}",
                  f"{inner}  PositionSensor {{ name {text(sensor)} }}",
                  f"{inner}]"]
        lines += self.solid(child, inner, origin, "endPoint ")
        lines.append(f"{indent}}}")
        entry |= {"webots": "HingeJoint" if hinge else "SliderJoint", "def": define,
                  "motor": joint.name, "sensor": sensor, "axis": list(unit),
                  "axis_in_parent": list(in_parent), "anchor": list(p), "lower": lower,
                  "upper": upper,
                  "velocity": limit.velocity if limit else None,
                  "effort": limit.effort if limit else None}
        if joint.mimic is not None:
            entry["mimic_dropped"] = {"joint": joint.mimic.joint,
                                      "multiplier": joint.mimic.multiplier,
                                      "offset": joint.mimic.offset}
        return lines

    # The whole -------------------------------------------------------------------------------

    def write(self) -> list[str]:
        shape, problems = self.shape, []
        for model_joint in self.model.joints:
            if model_joint.type in ("planar", "floating"):
                problems.append(Diagnostic(
                    code="JOINT_TYPE_UNSUPPORTED", entity=model_joint.name, category="input",
                    observed=model_joint.type,
                    message=f"{model_joint.type} joints are not exported to Webots here",
                    next_action="Use revolute, continuous, prismatic or fixed."))
            if model_joint.mimic is not None and self.strict:
                problems.append(Diagnostic(
                    code="MIMIC_UNSUPPORTED", entity=model_joint.name, category="input",
                    observed=model_joint.mimic.joint,
                    message=f"{model_joint.name} follows {model_joint.mimic.joint}; Webots has "
                            "no joint coupling, so the PROTO would not hold it",
                    next_action="Export in non-strict mode to get independent joints with a "
                                "loss report, or choose a target that holds mimic joints."))
        for link_name in shape.order():
            joint = shape.parent_joint.get(link_name)
            parent_static = joint is None or joint.parent in self.static
            static = joint is None or parent_static and joint.type == "fixed"
            if static:
                self.static.add(link_name)
            link = shape.links[link_name]
            moving = joint is not None and joint.type in MOVING
            if moving and link.inertial is None:
                problems.append(Diagnostic(
                    code="INERTIAL_MISSING", entity=link_name, category="input",
                    message=f"{link_name} can move but has no inertial; Webots needs the "
                            "Physics of every moving Solid",
                    next_action="Add the mass, centre of mass and inertia of the link (sourced "
                                "or estimated, with its trace), or join it by a fixed joint."))
            elif link.inertial is not None and link.inertial.mass_kg <= 0:
                problems.append(Diagnostic(
                    code="INERTIAL_INVALID", entity=link_name, category="input",
                    observed=link.inertial.mass_kg, unit="kg",
                    message=f"{link_name} has a mass of {link.inertial.mass_kg} kg",
                    next_action="Give the link a positive mass."))
            reduced = not static and joint is not None and joint.type == "fixed" \
                and link.inertial is None
            if reduced:
                assert joint is not None
                self.body_of[link_name] = self.body_of[joint.parent]
                self.in_body[link_name] = mul(self.in_body[joint.parent],
                                              of_origin(joint.origin))
            else:
                self.body_of[link_name] = link_name
                self.in_body[link_name] = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), \
                    (0.0, 0.0, 0.0)
            self.result.links[link_name] = {
                "kind": "robot" if joint is None else "pose" if reduced else "solid",
                "static": static, "joint": joint.name if joint else None,
                "body": self.body_of[link_name],
                "physics": not static and link.inertial is not None}
        if problems:
            raise DiagnosticError(problems)
        self.world = shape.world_at()
        root = shape.root
        robot = self.names("R", self.name)
        lines = [HEADER,
                 f"# {FORMAT} (experimental), written by RDSA from {self.model.name}",
                 f"# model revision: {self.model.identity.model_revision or 'not recorded'}",
                 "# A passive, fixed-base robot: no controller, sensor or gain is chosen here.",
                 "# See webots.json beside the protos folder for what each link became.",
                 f"PROTO {proto_name(self.name)} [",
                 "  field SFVec3f    translation 0 0 0",
                 "  field SFRotation rotation    0 0 1 0",
                 f"  field SFString   name        {text(self.name)}",
                 '  field SFString   controller  "<none>"',
                 "  field MFString   controllerArgs []",
                 "  field SFBool     supervisor  FALSE",
                 "  field SFBool     selfCollision FALSE",
                 "]",
                 "{",
                 f"  DEF {robot} Robot {{",
                 "    translation IS translation",
                 "    rotation IS rotation",
                 "    name IS name",
                 "    controller IS controller",
                 "    controllerArgs IS controllerArgs",
                 "    supervisor IS supervisor",
                 "    selfCollision IS selfCollision"]
        # The root link is the Robot itself: its shapes, frames and child links.
        body = self.children(root, "    ") + self.bounding(root, "    ")
        lines += body + ["  }", "}"]
        # The Robot, not a Solid of its own, stands for the root link.
        self.result.links[root] |= {"def": robot, "robot_def": robot}
        return lines


def write(model: ResolvedModel, bundle: Path, out: Path, name: str, *,
          colors: dict[str, tuple[float, ...]] | None = None, reference: str | None = None,
          strict: bool = True) -> Result:
    """Write the PROTO, its meshes and a minimal world into out, an empty folder."""
    result = Result()
    out.mkdir(parents=True, exist_ok=True)
    writer = _Writer(model, bundle, out, name, colors or {}, strict, result)
    lines = writer.write()
    proto = proto_name(name)
    (out / "protos").mkdir(exist_ok=True)
    (out / "protos" / f"{proto}.proto").write_text("\n".join(lines) + "\n", encoding="utf-8")
    result.files = [f"protos/{f}" for f in result.files] + [f"protos/{proto}.proto"]
    for mesh in result.meshes:
        mesh["file"] = f"protos/{mesh['file']}"
    (out / "worlds").mkdir(exist_ok=True)
    world = f"worlds/{name}.wbt"
    (out / world).write_text("\n".join([
        HEADER,
        f"# A minimal world for {proto} ({FORMAT}, experimental): no floor, no controller.",
        f'EXTERNPROTO "../protos/{proto}.proto"',
        f"WorldInfo {{ info [ {text('RDSA export of ' + model.name)} ] basicTimeStep 4 }}",
        "Viewpoint { position -3 0 1.2 }",
        "DirectionalLight { direction 1 1 -2 }",
        f"{proto} {{ }}",
    ]) + "\n", encoding="utf-8")
    result.files.append(world)
    result.entry = world

    mimics = [n for n, j in result.joints.items() if "mimic_dropped" in j]
    if mimics:
        result.losses.append({
            "kind": "unsupported", "feature": "joint.mimic", "source_entity": mimics[0],
            "detail": f"Webots has no joint coupling: {', '.join(mimics)} are independent "
                      "joints with motors of their own"})
    static = sorted(n for n, v in result.links.items() if v["static"])
    dropped = [n for n in static if writer.shape.links[n].inertial is not None]
    result.assumptions += [
        "Passive model: no controller, sensor beyond one PositionSensor per joint, gain, "
        "damping or friction is written.",
        "Inertials are those of the URDF; none is computed from geometry.",
        f"Root: fixed. {', '.join(static)} are static Solids (no Physics), fixed to the "
        "world with the Robot node.",
        "Joint limits are the motors' minPosition and maxPosition; no physical stop is "
        "written. Velocity and effort are the motors' maxVelocity and maxTorque or maxForce; "
        "where the URDF gives none, Webots keeps its default of 10.",
        "Visual meshes in DAE or OBJ without a URDF colour are CadShapes, which keep the "
        "colours of the file.",
    ]
    if dropped:
        result.assumptions.append(
            f"The masses of the static links {', '.join(dropped)} are not written: Webots "
            "does not use them. physical.json keeps them.")
    if reference is not None:
        (out / "reference").mkdir(exist_ok=True)
        (out / "reference" / f"{name}.urdf").write_text(reference, encoding="utf-8")
        result.files.append(f"reference/{name}.urdf")
    manifest = {"format": FORMAT, "experimental": True, "webots": WEBOTS, "name": name,
                "proto": f"protos/{proto}.proto", "proto_name": proto, "world": world,
                "root": "fixed", "robot_def": result.links[writer.shape.root]["robot_def"],
                "reference": f"reference/{name}.urdf" if reference is not None else None,
                "identity": model.identity.model_dump(mode="json"),
                "links": result.links, "joints": result.joints, "frames": result.frames,
                "meshes": result.meshes, "losses": result.losses,
                "assumptions": result.assumptions}
    (out / "webots.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    result.files.append("webots.json")
    result.files.sort()
    return result
