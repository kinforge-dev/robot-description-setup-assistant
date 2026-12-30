"""Pictures of a resolved model, drawn headless (#244).

``draw`` turns a ResolvedModel, a joint vector and a camera into a PNG. It places every link
with rdsa.export.kinematics, the forward kinematics the export checks use, so that the picture
shows the transforms that are exported. Each mesh is read from the file the model was resolved
from, and only if its bytes still have the digest of the model: otherwise, or where a file
cannot be found or read, the geometry is drawn as a magenta box and listed as missing, and the
whole image gets a magenta border. Nothing is fetched from the network.

The drawing needs numpy. Without it ``available()`` says why, and callers answer in text.
"""
from __future__ import annotations

import hashlib
import importlib.util
import math
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.model import Geometry, ResolvedModel
from rdsa.export import kinematics as fk  # no numpy: named_poses works without it

# Of the drawing: a change that can change the pixels for the same request gets a new one, so
# that no cache gives an older picture for it.
RENDER_VERSION = "preview-1"
LAYERS = ("visual", "collision", "frames", "grid")
MISSING_COLOUR = (0.85, 0.0, 0.75)
COLLISION_COLOUR = (1.0, 0.55, 0.1)
COLLISION_ALPHA = 0.55
INSTANCE_COLOURS = ((0.62, 0.66, 0.72), (0.36, 0.55, 0.78), (0.82, 0.70, 0.45),
                    (0.55, 0.72, 0.52), (0.72, 0.52, 0.66))
AXIS_COLOURS = ((0.86, 0.1, 0.1), (0.1, 0.65, 0.15), (0.1, 0.3, 0.9))  # x, y, z


def available() -> str | None:
    """None if pictures can be drawn here, otherwise why not."""
    if importlib.util.find_spec("numpy") is None:
        return "numpy is not installed (pip install -r rdsa/requirements-mcp.txt, or python3-numpy)"
    return None


Matrix4 = tuple[tuple[float, ...], ...]


def _pose_matrix(xyz: Sequence[float], rotation: Sequence[Sequence[float]]) -> Any:
    import numpy as np

    m = np.eye(4)
    m[:3, :3] = np.asarray(rotation, dtype=float)
    m[:3, 3] = xyz
    return m


def _quat_matrix(q: Sequence[float]) -> tuple[tuple[float, float, float], ...]:
    x, y, z, w = q
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def kinematic_joints(model: ResolvedModel) -> dict[str, fk.Joint]:
    """The model's joints as rdsa.export.kinematics reads them, at full precision."""
    return {j.child: fk.Joint(
        name=j.name, type=j.type, parent=j.parent, child=j.child, xyz=j.origin.xyz,
        rpy=j.origin.rpy, axis=j.axis or (1.0, 0.0, 0.0),
        mimic=(j.mimic.joint, j.mimic.multiplier, j.mimic.offset) if j.mimic else None)
        for j in model.joints}


def link_poses(model: ResolvedModel, values: Mapping[str, float]) -> dict[str, fk.Pose]:
    """Every link's pose in the root at this joint vector."""
    joints = kinematic_joints(model)
    return {link.name: fk.link_pose(joints, link.name, dict(values)) for link in model.links
            if link.name in joints or link.name == model.root}


@dataclass(frozen=True)
class Missing:
    link: str
    role: str
    uri: str | None
    reason: str


@dataclass
class Picture:
    png: bytes
    width: int
    height: int
    camera: dict[str, Any]
    triangles: dict[str, int]
    missing: list[Missing]
    drawn_layers: list[str]


# Meshes, by the digest of their bytes: the same file is read once for many pictures.
_meshes: OrderedDict[str, Any] = OrderedDict()
MESH_CACHE = 64


def _mesh(data: bytes, name: str) -> Any:
    from .meshes import read

    key = hashlib.sha256(data).hexdigest() + name.rsplit(".", 1)[-1].lower()
    if key in _meshes:
        _meshes.move_to_end(key)
        return _meshes[key]
    found = read(data, name)
    _meshes[key] = found
    while len(_meshes) > MESH_CACHE:
        _meshes.popitem(last=False)
    return found


def _primitive(geometry: Geometry) -> Any:
    """Triangles of a box, cylinder, sphere or capsule, in metres, about its own origin."""
    import numpy as np

    size = geometry.size
    if geometry.shape == "box":
        hx, hy, hz = (v / 2 for v in size.get("size", (0.0, 0.0, 0.0)))
        return _box(np.array([-hx, -hy, -hz]), np.array([hx, hy, hz]))
    radius = (size.get("radius") or (0.0,))[0]
    length = (size.get("length") or (0.0,))[0]
    n = 24
    if geometry.shape == "sphere":
        length = 0.0
    if geometry.shape in ("cylinder",):
        a = np.linspace(0, 2 * math.pi, n + 1)
        ring = np.stack([radius * np.cos(a), radius * np.sin(a)], axis=1)
        tris = []
        for i in range(n):
            p, q = ring[i], ring[i + 1]
            lo, hi = -length / 2, length / 2
            tris += [[[*p, lo], [*q, lo], [*q, hi]], [[*p, lo], [*q, hi], [*p, hi]],
                     [[0, 0, lo], [*q, lo], [*p, lo]], [[0, 0, hi], [*p, hi], [*q, hi]]]
        return np.asarray(tris, dtype=float)
    # sphere, capsule: a UV sphere, its halves pulled apart by the length
    lat, lon = np.linspace(0, math.pi, n // 2 + 1), np.linspace(0, 2 * math.pi, n + 1)
    tris = []
    for i in range(len(lat) - 1):
        for j in range(n):
            pts = []
            for a, b in ((lat[i], lon[j]), (lat[i + 1], lon[j]), (lat[i + 1], lon[j + 1]),
                         (lat[i], lon[j + 1])):
                z = radius * math.cos(a)
                z += length / 2 if z > 0 or (z == 0 and i < len(lat) // 2) else -length / 2
                pts.append([radius * math.sin(a) * math.cos(b),
                            radius * math.sin(a) * math.sin(b), z])
            tris += [[pts[0], pts[1], pts[2]], [pts[0], pts[2], pts[3]]]
    return np.asarray(tris, dtype=float)


def _box(lo: Any, hi: Any) -> Any:
    import numpy as np

    c = np.array([[lo[0], lo[1], lo[2]], [hi[0], lo[1], lo[2]], [hi[0], hi[1], lo[2]],
                  [lo[0], hi[1], lo[2]], [lo[0], lo[1], hi[2]], [hi[0], lo[1], hi[2]],
                  [hi[0], hi[1], hi[2]], [lo[0], hi[1], hi[2]]])
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    return c[np.asarray(faces)]


BOX_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4),
             (0, 4), (1, 5), (2, 6), (3, 7))


@dataclass
class Request:
    """What to draw. Angles in rad, lengths in m."""

    values: dict[str, float]
    layers: tuple[str, ...]
    frames: tuple[str, ...]  # named frames to draw as axes; the first is the TCP
    width: int = 640
    height: int = 480
    view: str = "iso"
    azimuth_deg: float | None = None
    elevation_deg: float | None = None
    target_m: tuple[float, float, float] | None = None
    distance_m: float | None = None
    fov_deg: float = 30.0
    locate: Callable[[str], Path | None] | None = None
    stop: Callable[[], bool] = field(default=lambda: False)


VIEWS = {"iso": (45.0, 25.0), "front": (0.0, 0.0), "back": (180.0, 0.0), "left": (90.0, 0.0),
         "right": (-90.0, 0.0), "top": (0.0, 90.0)}


def _locate(uri: str) -> Path | None:
    from rdsa.assembly.meshes import _local_file

    try:
        return _local_file(uri)
    except ImportError:  # no ament_index_python: package:// cannot be found here
        return None


def draw(model: ResolvedModel, request: Request) -> Picture:
    import numpy as np

    from .meshes import MeshError
    from .raster import Canvas, fit_distance, look_at, png

    poses = link_poses(model, request.values)
    world = {name: _pose_matrix(p.xyz, _quat_matrix(p.quat)) for name, p in poses.items()}
    locate = request.locate or _locate
    owners = sorted({link.instance or "" for link in model.links})
    tint = {owner: INSTANCE_COLOURS[i % len(INSTANCE_COLOURS)] for i, owner in enumerate(owners)}
    layers: dict[str, list[Any]] = {"visual": [], "collision": []}
    colours: dict[str, list[Any]] = {"visual": [], "collision": []}
    missing: list[Missing] = []
    placeholders: list[Any] = []  # 8 corners in world of each missing geometry's box

    for link in model.links:
        if link.name not in world:
            continue
        for geometry in link.geometry:
            if geometry.role not in request.layers or geometry.shape == "none":
                continue
            if request.stop():
                raise InterruptedError("stopped")
            place = world[link.name] @ _pose_matrix(
                geometry.origin.xyz, fk.rpy_matrix(*geometry.origin.rpy))
            tris, tints, reason = None, None, None
            if geometry.shape == "mesh":
                uri = geometry.uri or ""
                file = locate(uri) if "://" in uri and uri.split("://")[0] in (
                    "package", "file") else None
                if file is None:
                    reason = "not found here" if uri.split("://")[0] in ("package", "file") \
                        else "not a package:// or file:// address; nothing is fetched"
                else:
                    data = Path(file).read_bytes()
                    digest = hashlib.sha256(data).hexdigest()
                    if geometry.asset_sha256 and digest != geometry.asset_sha256:
                        reason = "changed since the model was resolved"
                    else:
                        try:
                            tris, tints = _mesh(data, str(file))
                        except MeshError as error:
                            reason = f"cannot be read: {error}"[:200]
                if tris is not None:
                    tris = tris * np.asarray(geometry.scale or (1.0, 1.0, 1.0))
            else:
                tris = _primitive(geometry)
            if tris is None:
                missing.append(Missing(link.name, geometry.role, geometry.uri, reason or ""))
                size = 0.04
                corners = np.array([[x, y, z] for z in (-size, size) for x, y in
                                    ((-size, -size), (size, -size), (size, size), (-size, size))])
                placeholders.append(corners @ place[:3, :3].T + place[:3, 3])
                continue
            flat = tris.reshape(-1, 3) @ place[:3, :3].T + place[:3, 3]
            layers[geometry.role].append(flat.reshape(-1, 3, 3))
            base = COLLISION_COLOUR if geometry.role == "collision" else tint[link.instance or ""]
            if geometry.role == "visual" and tints is not None:
                colours["visual"].append(0.5 * tints + 0.5 * np.asarray(base))
            else:
                colours[geometry.role].append(np.tile(base, (len(tris), 1)))

    def stack(role: str) -> tuple[Any, Any]:
        if not layers[role]:
            return np.zeros((0, 3, 3)), np.zeros((0, 3))
        return np.concatenate(layers[role]), np.concatenate(colours[role])

    visual, visual_rgb = stack("visual")
    collision, collision_rgb = stack("collision")

    frame_poses = frame_poses_at(model, request.values)
    shown_frames = [frame_poses[name] for name in request.frames if name in frame_poses]
    points = [visual.reshape(-1, 3), collision.reshape(-1, 3), *placeholders,
              np.array([p[:3, 3] for p in world.values()])]
    if "frames" in request.layers:
        points += [np.array([f[:3, 3] for f in shown_frames]).reshape(-1, 3)]
    cloud = np.concatenate([p for p in points if len(p)]) if any(len(p) for p in points) \
        else np.zeros((1, 3))
    lo, hi = cloud.min(axis=0), cloud.max(axis=0)
    target = np.asarray(request.target_m) if request.target_m is not None else (lo + hi) / 2
    azimuth, elevation = VIEWS.get(request.view, VIEWS["iso"])
    azimuth = request.azimuth_deg if request.azimuth_deg is not None else azimuth
    elevation = request.elevation_deg if request.elevation_deg is not None else elevation
    distance = request.distance_m or fit_distance(cloud, target, request.fov_deg,
                                                  request.width, request.height)
    camera = look_at(target, azimuth, elevation, distance, request.fov_deg, request.width,
                     request.height)
    canvas = Canvas(camera)

    if "grid" in request.layers:  # the floor, z = 0, 0.1 m squares, 1 m lines darker
        reach = float(max(np.abs(cloud[:, :2]).max(), 0.5)) + 0.2
        steps = np.arange(-math.ceil(reach * 10), math.ceil(reach * 10) + 1) / 10
        for s in steps:
            shade = (0.78, 0.79, 0.82) if abs(s - round(s)) < 1e-9 else (0.89, 0.9, 0.92)
            canvas.line((s, -reach, 0), (s, reach, 0), shade, 1.0)
            canvas.line((-reach, s, 0), (reach, s, 0), shade, 1.0)
    depth, index = canvas.triangles(visual)
    canvas.shade(visual, visual_rgb, index)
    if "collision" in request.layers:
        _, over = canvas.triangles(collision)
        canvas.shade(collision, collision_rgb, over, alpha=COLLISION_ALPHA)
    for corners in placeholders:
        for a, b in BOX_EDGES:
            canvas.line(corners[a], corners[b], MISSING_COLOUR, 2.5)
    if "frames" in request.layers:
        span = float(np.linalg.norm(hi - lo)) or 1.0
        for i, pose in enumerate(shown_frames):
            length = span * (0.09 if i == 0 else 0.05)
            for axis in range(3):
                canvas.line(pose[:3, 3], pose[:3, 3] + pose[:3, axis] * length,
                            AXIS_COLOURS[axis], 3.0 if i == 0 else 2.0)
    if missing:
        canvas.border(MISSING_COLOUR)
    rgb = canvas.image()
    right, up, forward = canvas.right, canvas.up, canvas.forward
    return Picture(
        png=png(rgb), width=request.width, height=request.height,
        camera={"eye_m": [round(v, 6) for v in camera.eye],
                "target_m": [round(float(v), 6) for v in camera.target],
                "up": [round(float(v), 6) for v in up], "fov_deg": camera.fov_deg,
                "azimuth_deg": azimuth, "elevation_deg": elevation,
                "distance_m": round(float(distance), 6), "projection": "perspective",
                "right": [round(float(v), 6) for v in right],
                "forward": [round(float(v), 6) for v in forward]},
        triangles={"visual": int(len(visual)), "collision": int(len(collision))},
        missing=missing,
        drawn_layers=[layer for layer in LAYERS if layer in request.layers])


def named_poses(model: ResolvedModel, values: Mapping[str, float]) -> dict[str, fk.Pose]:
    """Each named frame's pose in the root at this joint vector, without numpy. A named frame
    is its link's frame (rdsa.resolve.place_frames), so it moves with that link."""
    joints = kinematic_joints(model)
    return {frame.name: fk.link_pose(joints, frame.link, dict(values))
            for frame in model.frames if frame.link == model.root or frame.link in joints}


def frame_poses_at(model: ResolvedModel, values: Mapping[str, float]) -> dict[str, Any]:
    """named_poses as 4x4 matrices."""
    return {name: _pose_matrix(p.xyz, _quat_matrix(p.quat))
            for name, p in named_poses(model, values).items()}
