"""What a decoded mesh is: its box, triangles and bodies, observed and never repaired.

Each finding is an observation of the file as written. A repair (weld, remove, close) is only
suggested in ``next_action``; nothing here writes a mesh.

Points that are equal number for number are one point (an STL file repeats them per triangle).
On those, a body is a set of triangles joined by shared points, and the mesh is watertight if
every edge belongs to exactly two triangles with opposite directions. Tolerant welding would be
a guess about the author's intent, so it is not done.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Literal

from pydantic import Field

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic
from rdsa.geometry.decode import Decoded, Point

Vector3 = tuple[float, float, float]
# A triangle whose area is below this share of the square of the mesh's size is degenerate.
DEGENERATE_SHARE = 1e-12


class Bounds(Contract):
    min: Vector3
    max: Vector3

    @property
    def size(self) -> Vector3:
        return tuple(b - a for a, b in zip(self.min, self.max, strict=True))  # type: ignore


class Measurement(Contract):
    """In the file's own numbers, after its node transforms and before any unit."""

    triangles: int
    points: int  # distinct
    bounds: Bounds | None = Field(default=None, description="None if a point is not finite")
    non_finite: int = 0  # coordinates that are NaN or infinite
    degenerate: int = 0  # triangles without area
    bodies: int | None = None
    watertight: CheckStatus = "not_run"
    open_edges: int | None = None  # edges of only one triangle
    winding: Literal["consistent", "inconsistent", "unknown"] = "unknown"
    primitive: Literal["triangles", "points"] = "triangles"  # points: a cloud without faces
    mirrored: int = 0  # placements that mirror the mesh; their winding was reversed on reading
    dropped: tuple[str, ...] = ()  # what the file has and was not read


def bounds(points: list[Point]) -> Bounds | None:
    if not points or not all(math.isfinite(v) for p in points for v in p):
        return None
    return Bounds(min=tuple(min(p[i] for p in points) for i in range(3)),  # type: ignore[arg-type]
                  max=tuple(max(p[i] for p in points) for i in range(3)))  # type: ignore[arg-type]


def _find(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def measure(mesh: Decoded) -> Measurement:
    index: dict[Point, int] = {}
    weld = [index.setdefault(p, len(index)) for p in mesh.points]
    non_finite = sum(1 for p in mesh.points for v in p if not math.isfinite(v))
    box = bounds(mesh.points)
    triangles = [(weld[a], weld[b], weld[c]) for a, b, c in mesh.triangles]
    distinct = list(index)
    span = max(box.size) if box else 0.0
    degenerate = 0
    for a, b, c in triangles:
        if a == b or b == c or a == c:
            degenerate += 1
            continue
        pa, pb, pc = distinct[a], distinct[b], distinct[c]
        u = [pb[i] - pa[i] for i in range(3)]
        v = [pc[i] - pa[i] for i in range(3)]
        cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        area = 0.5 * math.sqrt(sum(x * x for x in cross))
        if not math.isfinite(area) or area <= DEGENERATE_SHARE * span * span:
            degenerate += 1
    parent = list(range(len(distinct)))
    used: set[int] = set()
    for a, b, c in triangles:
        used.update((a, b, c))
        for x, y in ((a, b), (b, c)):
            rx, ry = _find(parent, x), _find(parent, y)
            if rx != ry:
                parent[rx] = ry
    bodies = len({_find(parent, i) for i in used})
    # Edges as one integer each (x * size + y), which holds a large mesh in a fraction of the
    # memory of tuples.
    size = len(distinct) or 1
    directed: Counter[int] = Counter()
    for a, b, c in triangles:
        if a != b and b != c and a != c:
            directed.update((a * size + b, b * size + c, c * size + a))
    undirected: Counter[int] = Counter()
    for edge, n in directed.items():
        x, y = divmod(edge, size)
        undirected[min(x, y) * size + max(x, y)] += n
    open_edges = sum(1 for n in undirected.values() if n == 1)
    manifold = all(n == 2 for n in undirected.values())
    consistent = all(n == 1 and directed.get((edge % size) * size + edge // size) == 1
                     for edge, n in directed.items())
    cloud = mesh.primitive == "points"
    return Measurement(
        triangles=len(triangles), points=len(distinct), bounds=box, non_finite=non_finite,
        degenerate=degenerate, bodies=None if cloud else bodies,
        watertight="not_run" if cloud else
        ("pass" if manifold and consistent and triangles else "fail"),
        open_edges=None if cloud else open_edges,
        winding="unknown" if cloud else
        ("consistent" if consistent else ("inconsistent" if manifold else "unknown")),
        primitive=mesh.primitive, mirrored=mesh.mirrored, dropped=tuple(mesh.dropped))


def observations(m: Measurement, entity: str) -> list[Diagnostic]:
    """What a measurement means for the robot, as diagnostics with a suggested repair."""
    found = []
    if m.non_finite:
        found.append(Diagnostic(
            code="MESH_NON_FINITE", message="the mesh has coordinates that are not numbers",
            entity=entity, observed=m.non_finite, evidence="NaN or infinite coordinates",
            next_action="Export the mesh again; RDSA does not drop points."))
    if m.degenerate:
        found.append(Diagnostic(
            code="MESH_DEGENERATE_TRIANGLES", severity="warning",
            message="the mesh has triangles without area", entity=entity,
            observed=m.degenerate, expected=0,
            next_action="Suggested repair: remove them in the CAD or mesh tool."))
    if m.primitive == "points":
        found.append(Diagnostic(
            code="MESH_POINTS_ONLY", severity="info",
            message="the file holds points and no faces: it can be shown as points, but it has "
                    "no surface, volume or inertia", entity=entity, observed=m.points,
            evidence="vertices without faces",
            next_action="Use it as a reference only, or rebuild a surface in a mesh tool and "
                        "check it before using it as a link's mesh."))
    if m.mirrored:
        found.append(Diagnostic(
            code="MESH_MIRRORED_PLACEMENT", severity="info",
            message="a placement mirrors the mesh; its triangles were reversed so that their "
                    "normals still point out", entity=entity, observed=m.mirrored,
            evidence="node transform with a negative determinant",
            next_action="Check that the mirrored copy is meant (a left and a right part)."))
    if m.dropped:
        found.append(Diagnostic(
            code="MESH_FEATURES_DROPPED", severity="info",
            message="parts of the file were not read: " + ", ".join(m.dropped), entity=entity,
            observed=list(m.dropped),
            next_action="Only the geometry was read. Keep the source file for the rest."))
    if m.watertight == "fail":
        found.append(Diagnostic(
            code="MESH_NOT_WATERTIGHT", severity="info",
            message="the mesh is not closed, so its volume and inertia cannot be computed "
                    "from it", entity=entity, observed=m.open_edges, expected=0,
                    evidence=f"open edges: {m.open_edges}, winding: {m.winding}",
                    next_action="Fine for a visual mesh. For a collision or inertia source, "
                                "close it in the mesh tool or give the inertia."))
    if m.bodies and m.bodies > 1:
        found.append(Diagnostic(
            code="MESH_DISCONNECTED_BODIES", severity="info",
            message="the mesh has several separate bodies", entity=entity,
            observed=m.bodies, evidence="triangles joined by shared points",
            next_action="Check that each body belongs to this link."))
    return found
