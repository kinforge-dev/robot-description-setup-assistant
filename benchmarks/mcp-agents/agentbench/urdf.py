"""A small URDF reader and forward kinematics, written for the benchmark alone (#267).

It imports only the Python standard library: not rdsa, not xacro, not ROS. So a mistake in
RDSA's own exporters cannot also be in the scorer that judges what an agent delivered with or
without RDSA. It reads one expanded URDF file; xacro is the agent's job.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

Matrix = list[list[float]]
MOVING = {"revolute", "continuous", "prismatic"}
KNOWN = MOVING | {"fixed", "floating", "planar"}


class UrdfError(ValueError):
    """The file is not a URDF this reader can follow: the reason is the message."""


@dataclass
class Joint:
    name: str
    type: str
    parent: str
    child: str
    origin: Matrix
    axis: tuple[float, float, float] = (1.0, 0.0, 0.0)
    mimic: tuple[str, float, float] | None = None  # joint, multiplier, offset


@dataclass
class Robot:
    name: str
    links: dict[str, ET.Element]
    joints: dict[str, Joint]
    root: str
    by_child: dict[str, Joint] = field(default_factory=dict)


def identity() -> Matrix:
    return [[1.0 if i == j else 0.0 for j in range(4)] for i in range(4)]


def mul(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def inverse(m: Matrix) -> Matrix:
    """Of a rigid transform: the rotation transposed, the translation turned back."""
    r = [[m[j][i] for j in range(3)] for i in range(3)]
    t = [-sum(r[i][k] * m[k][3] for k in range(3)) for i in range(3)]
    return [r[0] + [t[0]], r[1] + [t[1]], r[2] + [t[2]], [0.0, 0.0, 0.0, 1.0]]


def transform(xyz: tuple[float, ...], rpy: tuple[float, ...]) -> Matrix:
    """URDF's origin: rotation Rz(yaw) Ry(pitch) Rx(roll), then the translation."""
    roll, pitch, yaw = rpy
    cr, sr, cp, sp, cy, sy = (math.cos(roll), math.sin(roll), math.cos(pitch),
                              math.sin(pitch), math.cos(yaw), math.sin(yaw))
    return [[cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr, xyz[0]],
            [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr, xyz[1]],
            [-sp, cp * sr, cp * cr, xyz[2]],
            [0.0, 0.0, 0.0, 1.0]]


def rotation(axis: tuple[float, float, float], angle: float) -> Matrix:
    x, y, z = axis
    c, s, v = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return [[c + x * x * v, x * y * v - z * s, x * z * v + y * s, 0.0],
            [y * x * v + z * s, c + y * y * v, y * z * v - x * s, 0.0],
            [z * x * v - y * s, z * y * v + x * s, c + z * z * v, 0.0],
            [0.0, 0.0, 0.0, 1.0]]


def numbers(text: str | None, count: int, what: str) -> tuple[float, ...]:
    if text is None:
        return (0.0,) * count
    try:
        values = tuple(float(v) for v in text.split())
    except ValueError as error:
        raise UrdfError(f"{what}: {text!r} is not {count} numbers") from error
    if len(values) != count or not all(math.isfinite(v) for v in values):
        raise UrdfError(f"{what}: {text!r} is not {count} finite numbers")
    return values


def _strip(element: ET.Element) -> None:
    for item in element.iter():
        if isinstance(item.tag, str) and "}" in item.tag:
            item.tag = item.tag.split("}", 1)[1]


def parse(text: str) -> Robot:
    try:
        top = ET.fromstring(text)
    except ET.ParseError as error:
        raise UrdfError(f"not XML: {error}") from error
    if any(isinstance(item.tag, str) and item.tag.startswith("{") and "xacro" in item.tag
           for item in top.iter()) or "${" in text:
        raise UrdfError("holds xacro: deliver the expanded URDF")
    _strip(top)
    if top.tag != "robot":
        raise UrdfError(f"the top element is <{top.tag}>, not <robot>")
    links: dict[str, ET.Element] = {}
    for link in top.findall("link"):
        name = link.get("name") or ""
        if not name or name in links:
            raise UrdfError(f"link name {name!r} is empty or repeated")
        links[name] = link
    joints: dict[str, Joint] = {}
    by_child: dict[str, Joint] = {}
    for element in top.findall("joint"):
        name, kind = element.get("name") or "", element.get("type") or ""
        if not name or name in joints:
            raise UrdfError(f"joint name {name!r} is empty or repeated")
        if kind not in KNOWN:
            raise UrdfError(f"joint {name}: unknown type {kind!r}")
        parent = (element.find("parent") if element.find("parent") is not None
                  else ET.Element("parent")).get("link", "")
        child = (element.find("child") if element.find("child") is not None
                 else ET.Element("child")).get("link", "")
        for end in (parent, child):
            if end not in links:
                raise UrdfError(f"joint {name}: link {end!r} does not exist")
        if child in by_child:
            raise UrdfError(f"link {child} has two parent joints")
        origin = element.find("origin")
        xyz = numbers(origin.get("xyz") if origin is not None else None, 3, f"{name} xyz")
        rpy = numbers(origin.get("rpy") if origin is not None else None, 3, f"{name} rpy")
        axis_element = element.find("axis")
        axis = numbers(axis_element.get("xyz"), 3, f"{name} axis") \
            if axis_element is not None else (1.0, 0.0, 0.0)
        norm = math.sqrt(sum(v * v for v in axis))
        if kind in MOVING and norm < 1e-9:
            raise UrdfError(f"joint {name}: zero axis")
        unit = (axis[0] / norm, axis[1] / norm, axis[2] / norm) if norm else (1.0, 0.0, 0.0)
        mimic = element.find("mimic")
        copy = None
        if mimic is not None:
            copy = (mimic.get("joint", ""), float(mimic.get("multiplier", "1")),
                    float(mimic.get("offset", "0")))
        joint = Joint(name, kind, parent, child, transform(xyz, rpy), unit, copy)
        joints[name] = joint
        by_child[child] = joint
    roots = [link for link in links if link not in by_child]
    if len(roots) != 1:
        raise UrdfError(f"the tree has {len(roots)} roots: {sorted(roots)[:5]}")
    for joint in joints.values():
        if joint.mimic and joint.mimic[0] not in joints:
            raise UrdfError(f"joint {joint.name} mimics unknown joint {joint.mimic[0]!r}")
    robot = Robot(top.get("name", ""), links, joints, roots[0], by_child)
    for link in links:  # every link reaches the root, so the tree has no cycle
        seen = set()
        while link in by_child:
            if link in seen:
                raise UrdfError(f"the joints around {link} form a cycle")
            seen.add(link)
            link = by_child[link].parent
    return robot


def position(robot: Robot, joint: Joint, values: dict[str, float], depth: int = 0) -> float:
    if joint.mimic:
        if depth > len(robot.joints):
            raise UrdfError(f"mimic joints around {joint.name} form a cycle")
        master, multiplier, offset = joint.mimic
        return multiplier * position(robot, robot.joints[master], values, depth + 1) + offset
    return float(values.get(joint.name, 0.0))


def pose(robot: Robot, link: str, values: dict[str, float]) -> Matrix:
    """Where ``link`` is in the root frame, with each joint at ``values`` (rad or m; 0 if
    missing)."""
    if link not in robot.links:
        raise KeyError(link)
    chain = []
    while link in robot.by_child:
        joint = robot.by_child[link]
        chain.append(joint)
        link = joint.parent
    m = identity()
    for joint in reversed(chain):
        m = mul(m, joint.origin)
        q = position(robot, joint, values) if joint.type in MOVING else 0.0
        if joint.type in {"revolute", "continuous"}:
            m = mul(m, rotation(joint.axis, q))
        elif joint.type == "prismatic":
            a = joint.axis
            m = mul(m, [[1, 0, 0, a[0] * q], [0, 1, 0, a[1] * q], [0, 0, 1, a[2] * q],
                        [0, 0, 0, 1]])
    return m


def quaternion(m: Matrix) -> tuple[float, float, float, float]:
    """x y z w with w >= 0."""
    trace = m[0][0] + m[1][1] + m[2][2]
    if trace > 0:
        s = 2 * math.sqrt(trace + 1)
        q = [(m[2][1] - m[1][2]) / s, (m[0][2] - m[2][0]) / s, (m[1][0] - m[0][1]) / s, s / 4]
    else:
        i = max(range(3), key=lambda k: m[k][k])
        j, k = (i + 1) % 3, (i + 2) % 3
        s = 2 * math.sqrt(max(1e-300, 1 + m[i][i] - m[j][j] - m[k][k]))
        q = [0.0] * 4
        q[i], q[j], q[k], q[3] = s / 4, (m[j][i] + m[i][j]) / s, (m[k][i] + m[i][k]) / s, \
            (m[k][j] - m[j][k]) / s
    if q[3] < 0:
        q = [-v for v in q]
    return (q[0], q[1], q[2], q[3])


def angle_between(a: tuple[float, ...], b: tuple[float, ...]) -> float:
    dot = abs(sum(x * y for x, y in zip(a, b, strict=True)))
    return 2 * math.acos(min(1.0, dot))


@dataclass
class Geometry:
    link: str
    kind: str
    problem: str | None  # None when the geometry is usable
    unresolved: bool = False  # a package:// file this machine does not have


def _package_dirs(roots: list[Path]) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for manifest in sorted(root.rglob("package.xml")):
            try:
                name = ET.parse(manifest).getroot().findtext("name")
            except ET.ParseError:
                continue
            if name and name.strip() not in found:
                found[name.strip()] = manifest.parent
    return found


def collisions(robot: Robot, urdf: Path, artifact: Path,
               search: list[Path] | None = None) -> list[Geometry]:
    """Every <collision> geometry, and what is wrong with it: a size that is not positive, or
    a mesh file that is missing, empty or outside the artifact. A package:// file found
    neither in the artifact nor in ``search`` is unresolved, not wrong."""
    packages = _package_dirs([artifact, *(search or [])])
    out = []
    for name, link in robot.links.items():
        for collision in link.findall("collision"):
            geometry = collision.find("geometry")
            shape = geometry[0] if geometry is not None and len(geometry) else None
            if shape is None:
                out.append(Geometry(name, "none", "collision without geometry"))
                continue
            out.append(_check(name, shape, urdf, artifact, packages))
    return out


def _check(link: str, shape: ET.Element, urdf: Path, artifact: Path,
           packages: dict[str, Path]) -> Geometry:
    try:
        if shape.tag == "box":
            size = numbers(shape.get("size"), 3, "box size")
            bad = min(size) <= 0
        elif shape.tag == "cylinder":
            bad = float(shape.get("radius", "0")) <= 0 or float(shape.get("length", "0")) <= 0
        elif shape.tag == "sphere":
            bad = float(shape.get("radius", "0")) <= 0
        elif shape.tag == "mesh":
            return _mesh(link, shape, urdf, artifact, packages)
        else:
            return Geometry(link, shape.tag, f"unknown geometry <{shape.tag}>")
    except (UrdfError, ValueError) as error:
        return Geometry(link, shape.tag, str(error))
    return Geometry(link, shape.tag, "a size is not positive" if bad else None)


def _mesh(link: str, shape: ET.Element, urdf: Path, artifact: Path,
          packages: dict[str, Path]) -> Geometry:
    name = shape.get("filename", "")
    scale = shape.get("scale")
    if scale is not None:
        try:
            if min(numbers(scale, 3, "mesh scale")) <= 0:
                return Geometry(link, "mesh", f"{name}: scale is not positive")
        except UrdfError as error:
            return Geometry(link, "mesh", str(error))
    if name.startswith("package://"):
        package, _, rest = name[len("package://"):].partition("/")
        if package not in packages:
            return Geometry(link, "mesh", None, unresolved=True)
        path = packages[package] / rest
    elif name.startswith("file://"):
        path = Path(name[len("file://"):])
    else:
        path = urdf.parent / name
    path = path.resolve()
    inside = [artifact.resolve(), *(p.resolve() for p in packages.values())]
    if not any(path == root or root in path.parents for root in inside):
        return Geometry(link, "mesh", f"{name}: outside the delivered files")
    if not path.is_file():
        return Geometry(link, "mesh", f"{name}: missing")
    if path.stat().st_size == 0:
        return Geometry(link, "mesh", f"{name}: empty")
    return Geometry(link, "mesh", None)


def _origin(element: ET.Element | None, what: str) -> Matrix:
    origin = element.find("origin") if element is not None else None
    if origin is None:
        return identity()
    return transform(numbers(origin.get("xyz"), 3, f"{what} xyz"),
                     numbers(origin.get("rpy"), 3, f"{what} rpy"))


def mesh_name(filename: str) -> str:
    """The file name of a mesh reference, whatever folder or package it is in."""
    return filename.replace("\\", "/").rsplit("/", 1)[-1]


@dataclass
class Visual:
    link: str
    mesh: str  # file name only
    origin: Matrix  # in the link frame
    scale: tuple[float, ...]


def visual_meshes(robot: Robot) -> list[Visual]:
    """Every <visual> mesh: its link, its file name, its origin and its scale."""
    out = []
    for name, link in robot.links.items():
        for visual in link.findall("visual"):
            shape = visual.find("geometry/mesh")
            if shape is None:
                continue
            out.append(Visual(name, mesh_name(shape.get("filename", "")),
                              _origin(visual, f"{name} visual"),
                              numbers(shape.get("scale") or "1 1 1", 3, f"{name} mesh scale")))
    return out


@dataclass
class Inertial:
    link: str
    mass_kg: float
    origin: Matrix  # the centre of mass frame in the link frame
    inertia: list[list[float]]  # about the centre of mass, in the origin's axes


def inertial(robot: Robot, link: str) -> Inertial | None:
    element = robot.links[link].find("inertial")
    if element is None:
        return None
    mass = element.find("mass")
    tensor = element.find("inertia")
    value = numbers(mass.get("value") if mass is not None else None, 1, f"{link} mass")[0]
    names = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    xx, xy, xz, yy, yz, zz = (numbers(tensor.get(n) if tensor is not None else None, 1,
                                      f"{link} {n}")[0] for n in names)
    return Inertial(link, value, _origin(element, f"{link} inertial"),
                    [[xx, xy, xz], [xy, yy, yz], [xz, yz, zz]])


def turned(rotation: Matrix, tensor: list[list[float]]) -> list[list[float]]:
    """R I R^T: a tensor given in a frame's axes, written in the axes that R maps into."""
    r = [row[:3] for row in rotation[:3]]
    ri = [[sum(r[i][k] * tensor[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    return [[sum(ri[i][k] * r[j][k] for k in range(3)) for j in range(3)] for i in range(3)]
