"""Collision proxies derived from a mesh, with the geometry change measured (#268).

Opt in only: nothing here runs during an export, and a missing collision file still fails one.
``derive`` takes the triangles of a staged copy of a mesh and gives a candidate and what it
changed; rdsa.authoring.proxies turns that into a proposal a person reviews and applies to a new
revision, or discards.

Methods, each deterministic for the same input bytes and settings:

- ``convex_hull``: the convex hull of the mesh's points (quickhull, in the file's own numbers,
  so the hull's corners are points of the source). The usual collision shape of MuJoCo and
  PhysX; it fills every hollow and gap.
- ``vertex_clustering``: points are snapped to a grid of ``cell_m`` from the mesh's lowest
  corner, each cell's points become their mean, and triangles that collapse are dropped. Fewer
  triangles, the same topology class; edges shorter than a cell disappear.

What is measured, in metres in the link frame (the geometry's origin and the file's unit
applied to both meshes):

- bounds of the source and of the candidate, and the largest change of a bound;
- deviation, the sampled two-sided Hausdorff distance: the largest distance from a point of one
  surface to the other surface, both ways. Points are every vertex plus ``samples``
  area-weighted points per surface from a seeded generator, so the value is a lower bound of
  the exact distance that tightens with ``samples``. Also its RMS and 95th percentile;
- the deviation near each contact frame of the link (points within ``contact_radius_m``);
- triangle counts, open and non-manifold edges of the source, and the time it took.

A candidate whose deviation, bounds change or contact deviation is above ``tolerance_m`` is
flagged with the reason. Nothing here derives a mass, a centre of mass or an inertia, and a
candidate is never called a certified collision model.
"""
from __future__ import annotations

import hashlib
import struct
import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Contract, Diagnostic, DiagnosticError

ALGORITHM = "rdsa.proxy/1"
Method = Literal["convex_hull", "vertex_clustering"]
SEED = 268
MAX_PAIRS = 4_000_000  # point-triangle pairs per numpy block


class Request(Contract):
    """How to derive a proxy, and how much change is accepted."""

    method: Method
    tolerance_m: float = Field(gt=0, description="Largest accepted deviation, m")
    cell_m: float | None = Field(default=None, gt=0, description="vertex_clustering: grid, m")
    samples: int = Field(default=2000, ge=100, le=50_000, description="Points per surface")
    contact_radius_m: float = Field(default=0.01, gt=0, description="Around contact frames")


class Deviation(Contract):
    hausdorff_m: float
    source_to_proxy_m: float  # a feature of the source the proxy lost
    proxy_to_source_m: float  # volume the proxy added, such as a filled gap
    rms_m: float
    p95_m: float
    samples: int


class Contact(Contract):
    frame: str
    radius_m: float
    samples: int
    max_m: float | None


class Metrics(Contract):
    unit_m: float
    source_triangles: int
    proxy_triangles: int
    source_bounds_m: tuple[tuple[float, float, float], tuple[float, float, float]]
    proxy_bounds_m: tuple[tuple[float, float, float], tuple[float, float, float]]
    bounds_change_m: float
    deviation: Deviation
    contacts: tuple[Contact, ...] = ()
    open_edges: int
    non_manifold_edges: int
    seconds: float
    pairs: int  # point-triangle distances evaluated: the measured cost


class Candidate(Contract):
    algorithm: str = ALGORITHM
    request: Request
    source_sha256: str
    proxy_sha256: str
    metrics: Metrics
    flagged: bool
    reasons: tuple[Diagnostic, ...] = ()
    warnings: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class Result:
    candidate: Candidate
    stl: bytes  # binary STL in the source file's own units
    points: Any  # numpy (n, 3), file units
    triangles: Any  # numpy (m, 3)
    proxy_distances: Any  # per proxy vertex, metres: for the overlay
    proxy_samples: Any = None  # sampled points on the proxy, link frame, metres
    sample_distances: Any = None  # their distance to the source, metres


def _np():
    try:
        import numpy
    except ImportError as error:
        raise DiagnosticError([Diagnostic(
            code="RUNTIME_MISSING", entity="numpy", category="environment",
            message="deriving a proxy needs numpy",
            next_action="pip install -r rdsa/requirements-mcp.txt")]) from error
    return numpy


def _problem(code: str, message: str, **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, category="input", **more)


# Methods -------------------------------------------------------------------------------------


def convex_hull(points):
    """Triangles of the convex hull of points (n, 3), indices into points, outward."""
    np = _np()
    p = np.asarray(points, dtype=float)
    extent = float(np.max(p.max(axis=0) - p.min(axis=0))) if len(p) else 0.0
    eps = max(extent, 1e-12) * 1e-9
    if len(p) < 4 or extent == 0.0:
        raise DiagnosticError([_problem("PROXY_DEGENERATE", "a hull needs points that span a "
                                        "volume", observed=len(p))])
    axis = int(np.argmax(p.max(axis=0) - p.min(axis=0)))
    a, b = int(np.argmin(p[:, axis])), int(np.argmax(p[:, axis]))
    line = p[b] - p[a]
    distance = np.linalg.norm(np.cross(p - p[a], line), axis=1)
    c = int(np.argmax(distance))
    normal = np.cross(p[b] - p[a], p[c] - p[a])
    if distance[c] <= eps or np.linalg.norm(normal) == 0:
        raise DiagnosticError([_problem("PROXY_DEGENERATE", "the points lie on a line")])
    height = (p - p[a]) @ (normal / np.linalg.norm(normal))
    d = int(np.argmax(np.abs(height)))
    if abs(height[d]) <= eps:
        raise DiagnosticError([_problem("PROXY_DEGENERATE", "the points lie in a plane: a "
                                        "flat part needs a box or a thickness")])
    centre = p[[a, b, c, d]].mean(axis=0)
    faces: dict[int, tuple[int, int, int]] = {}
    planes: dict[int, tuple[Any, float]] = {}
    outside: dict[int, Any] = {}
    edges: dict[tuple[int, int], int] = {}
    counter = [0]

    def add(i: int, j: int, k: int) -> int:
        n = np.cross(p[j] - p[i], p[k] - p[i])
        if (n @ (centre - p[i])) > 0:
            j, k = k, j
            n = -n
        n = n / np.linalg.norm(n)
        face = counter[0]
        counter[0] += 1
        faces[face] = (i, j, k)
        planes[face] = (n, float(n @ p[i]))
        for e in ((i, j), (j, k), (k, i)):
            edges[e] = face
        return face

    def remove(face: int) -> None:
        i, j, k = faces.pop(face)
        planes.pop(face)
        outside.pop(face, None)
        for e in ((i, j), (j, k), (k, i)):
            edges.pop(e, None)

    def assign(candidates, new_faces: list[int]) -> None:
        if len(candidates) == 0 or not new_faces:
            return
        normals = np.array([planes[f][0] for f in new_faces])
        offsets = np.array([planes[f][1] for f in new_faces])
        heights = p[candidates] @ normals.T - offsets
        best = np.argmax(heights, axis=1)
        keep = heights[np.arange(len(candidates)), best] > eps
        for column, face in enumerate(new_faces):
            mine = candidates[keep & (best == column)]
            if len(mine):
                outside[face] = mine

    first = [add(a, b, c), add(a, b, d), add(a, c, d), add(b, c, d)]
    rest = np.array([i for i in range(len(p)) if i not in (a, b, c, d)], dtype=int)
    assign(rest, first)
    while outside:
        face = min(outside)
        candidates = outside[face]
        n, offset = planes[face]
        apex = int(candidates[int(np.argmax(p[candidates] @ n - offset))])
        visible, todo = set(), [face]
        while todo:
            f = todo.pop()
            if f in visible or f not in faces:
                continue
            nf, of = planes[f]
            if p[apex] @ nf - of > eps:
                visible.add(f)
                i, j, k = faces[f]
                for e in ((j, i), (k, j), (i, k)):
                    neighbour = edges.get(e)
                    if neighbour is not None and neighbour not in visible:
                        todo.append(neighbour)
        horizon = []
        for f in sorted(visible):
            i, j, k = faces[f]
            for e in ((i, j), (j, k), (k, i)):
                twin = edges.get((e[1], e[0]))
                if twin is not None and twin not in visible:
                    horizon.append(e)
        pool = [outside[f] for f in sorted(visible) if f in outside]
        for f in sorted(visible):
            remove(f)
        new_faces = []
        for i, j in horizon:
            nf = counter[0]
            counter[0] += 1
            faces[nf] = (i, j, apex)
            normal = np.cross(p[j] - p[i], p[apex] - p[i])
            length = np.linalg.norm(normal)
            planes[nf] = (normal / length if length else normal, float(
                (normal / length if length else normal) @ p[i]))
            for e in ((i, j), (j, apex), (apex, i)):
                edges[e] = nf
            new_faces.append(nf)
        if pool:
            gathered = np.concatenate(pool)
            assign(gathered[gathered != apex], new_faces)
    used = sorted({v for face in faces.values() for v in face})
    index = {v: n for n, v in enumerate(used)}
    triangles = np.array([[index[v] for v in faces[f]] for f in sorted(faces)], dtype=np.int64)
    return p[used], triangles


def vertex_clustering(points, triangles, cell: float):
    """Points snapped to cells of size cell (file units), means kept, collapsed triangles out."""
    np = _np()
    p = np.asarray(points, dtype=float)
    t = np.asarray(triangles, dtype=np.int64)
    keys = np.floor((p - p.min(axis=0)) / cell).astype(np.int64)
    _unique, first, inverse = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    inverse = inverse.reshape(-1)
    order = np.argsort(first)  # clusters in the order their first point appears
    rank = np.empty_like(order)
    rank[order] = np.arange(len(order))
    cluster = rank[inverse]
    count = np.bincount(cluster, minlength=len(order)).astype(float)
    means = np.stack([np.bincount(cluster, weights=p[:, i], minlength=len(order)) / count
                      for i in range(3)], axis=1)
    mapped = cluster[t]
    alive = (mapped[:, 0] != mapped[:, 1]) & (mapped[:, 1] != mapped[:, 2]) \
        & (mapped[:, 0] != mapped[:, 2])
    mapped = mapped[alive]
    if len(mapped) == 0:
        raise DiagnosticError([_problem("PROXY_DEGENERATE", "every triangle collapsed: the "
                                        "cell is larger than the part", observed=cell)])
    _keys, keep = np.unique(np.sort(mapped, axis=1), axis=0, return_index=True)
    mapped = mapped[np.sort(keep)]
    used = np.unique(mapped)
    remap = np.full(len(means), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return means[used], remap[mapped]


# Measuring -----------------------------------------------------------------------------------


def _weld(points, triangles):
    np = _np()
    _unique, inverse = np.unique(np.asarray(points, dtype=float), axis=0, return_inverse=True)
    return inverse.reshape(-1)[np.asarray(triangles, dtype=np.int64)]


def edge_counts(points, triangles) -> tuple[int, int]:
    """Open edges (one triangle) and non-manifold edges (more than two), after welding."""
    np = _np()
    t = _weld(points, triangles)
    e = np.concatenate([t[:, [0, 1]], t[:, [1, 2]], t[:, [2, 0]]])
    e = np.sort(e, axis=1)
    _u, counts = np.unique(e, axis=0, return_counts=True)
    return int(np.sum(counts == 1)), int(np.sum(counts > 2))


def sample(points, triangles, count: int, seed: int = SEED):
    """Every vertex, plus count area-weighted points on the triangles."""
    np = _np()
    p = np.asarray(points, dtype=float)
    t = np.asarray(triangles, dtype=np.int64)
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
    rng = np.random.Generator(np.random.PCG64(seed))
    if area.sum() <= 0:
        return p
    chosen = rng.choice(len(t), size=count, p=area / area.sum())
    u, v = rng.random(count), rng.random(count)
    flip = u + v > 1
    u[flip], v[flip] = 1 - u[flip], 1 - v[flip]
    on = a[chosen] + (b[chosen] - a[chosen]) * u[:, None] + (c[chosen] - a[chosen]) * v[:, None]
    return np.concatenate([p, on])


def distances(points, mesh_points, mesh_triangles) -> tuple[Any, int]:
    """The distance from each point to the triangle surface, and the pairs evaluated."""
    np = _np()
    q = np.asarray(points, dtype=float)
    m = np.asarray(mesh_points, dtype=float)
    t = np.asarray(mesh_triangles, dtype=np.int64)
    a, b, c = m[t[:, 0]], m[t[:, 1]], m[t[:, 2]]
    ab, ac = b - a, c - a
    block = max(1, MAX_PAIRS // max(1, len(t)))
    out = np.empty(len(q))
    for start in range(0, len(q), block):
        x = q[start:start + block, None, :]
        best = _point_triangle(x, a[None], b[None], c[None], ab[None], ac[None])
        out[start:start + block] = np.sqrt(best.min(axis=1))
    return out, len(q) * len(t)


def _point_triangle(p, a, b, c, ab, ac):
    """Squared distance from each p to each triangle (Ericson, Real-Time Collision Detection,
    5.1.5), vectorised over a block of points and all triangles."""
    np = _np()

    def dot(u, v):
        return np.einsum("...i,...i->...", u, v)

    ap = p - a
    d1, d2 = dot(ab, ap), dot(ac, ap)
    bp = p - b
    d3, d4 = dot(ab, bp), dot(ac, bp)
    cp = p - c
    d5, d6 = dot(ab, cp), dot(ac, cp)
    va = d3 * d6 - d5 * d4
    vb = d5 * d2 - d1 * d6
    vc = d1 * d4 - d3 * d2
    with np.errstate(divide="ignore", invalid="ignore"):
        denominator = va + vb + vc
        v = np.where(denominator != 0, vb / denominator, 0.0)
        w = np.where(denominator != 0, vc / denominator, 0.0)
        closest = a + ab * v[..., None] + ac * w[..., None]  # inside the face
        t_ab = np.where(d1 - d3 != 0, d1 / (d1 - d3), 0.0)
        t_ac = np.where(d2 - d6 != 0, d2 / (d2 - d6), 0.0)
        t_bc = np.where((d4 - d3) + (d5 - d6) != 0, (d4 - d3) / ((d4 - d3) + (d5 - d6)), 0.0)
    region = [
        ((d1 <= 0) & (d2 <= 0), a + 0 * p),
        ((d3 >= 0) & (d4 <= d3), b + 0 * p),
        ((d6 >= 0) & (d5 <= d6), c + 0 * p),
        ((vc <= 0) & (d1 >= 0) & (d3 <= 0), a + ab * t_ab[..., None]),
        ((vb <= 0) & (d2 >= 0) & (d6 <= 0), a + ac * t_ac[..., None]),
        ((va <= 0) & ((d4 - d3) >= 0) & ((d5 - d6) >= 0), b + (c - b) * t_bc[..., None]),
    ]
    for mask, point in reversed(region):
        closest = np.where(mask[..., None], point, closest)
    delta = p - closest
    return dot(delta, delta)


def stl(points, triangles, name: str) -> bytes:
    """A binary STL with the normals of its triangles."""
    np = _np()
    p = np.asarray(points, dtype=float)
    t = np.asarray(triangles, dtype=np.int64)
    out = [name.encode("ascii", "replace")[:80].ljust(80, b" "), struct.pack("<I", len(t))]
    for i, j, k in t:
        n = np.cross(p[j] - p[i], p[k] - p[i])
        length = float(np.linalg.norm(n))
        n = n / length if length else n
        out.append(struct.pack("<12fH", *n, *p[i], *p[j], *p[k], 0))
    return b"".join(out)


def _placed(points, placement):
    np = _np()
    m = np.asarray(placement, dtype=float)
    return np.asarray(points, dtype=float) @ m[:3, :3].T + m[:3, 3]


def derive(points, triangles, *, unit_m: float, placement, request: Request,
           source_sha256: str, contacts: dict[str, tuple[float, float, float]] | None = None,
           label: str = "proxy") -> Result:
    """A candidate proxy of the mesh (points in the file's units), measured in the link frame.

    placement: 4x4, the geometry's origin in its link (metres), applied after unit_m."""
    np = _np()
    started = time.perf_counter()
    p = np.asarray(points, dtype=float)
    t = np.asarray(triangles, dtype=np.int64)
    if len(t) == 0:
        raise DiagnosticError([_problem("PROXY_DEGENERATE", "the mesh has no triangles")])
    if request.method == "convex_hull":
        proxy_points, proxy_triangles = convex_hull(p)
    else:
        if request.cell_m is None:
            raise DiagnosticError([_problem(
                "PROXY_SETTING_MISSING", "vertex_clustering needs cell_m, the grid size",
                path="cell_m", unit="m", next_action="Give cell_m, such as 0.002.")])
        proxy_points, proxy_triangles = vertex_clustering(p, t, request.cell_m / unit_m)
    scale = np.diag([unit_m, unit_m, unit_m, 1.0])
    to_link = np.asarray(placement, dtype=float) @ scale
    source_link = _placed(p, to_link)
    proxy_link = _placed(proxy_points, to_link)
    on_source = sample(source_link, t, request.samples)
    on_proxy = sample(proxy_link, proxy_triangles, request.samples)
    to_proxy, pairs_a = distances(on_source, proxy_link, proxy_triangles)
    to_source, pairs_b = distances(on_proxy, source_link, t)
    proxy_vertex = to_source[:len(proxy_link)]
    both = np.concatenate([to_proxy, to_source])
    deviation = Deviation(
        hausdorff_m=float(both.max()), source_to_proxy_m=float(to_proxy.max()),
        proxy_to_source_m=float(to_source.max()), rms_m=float(np.sqrt(np.mean(both ** 2))),
        p95_m=float(np.percentile(both, 95)), samples=int(len(both)))
    low_s, high_s = source_link.min(axis=0), source_link.max(axis=0)
    low_p, high_p = proxy_link.min(axis=0), proxy_link.max(axis=0)
    bounds_change = float(max(np.abs(low_s - low_p).max(), np.abs(high_s - high_p).max()))
    found_contacts = []
    for frame, where in sorted((contacts or {}).items()):
        centre = np.asarray(where, dtype=float)
        near = np.concatenate([
            to_proxy[np.linalg.norm(on_source - centre, axis=1) <= request.contact_radius_m],
            to_source[np.linalg.norm(on_proxy - centre, axis=1) <= request.contact_radius_m]])
        found_contacts.append(Contact(frame=frame, radius_m=request.contact_radius_m,
                                      samples=int(len(near)),
                                      max_m=float(near.max()) if len(near) else None))
    open_edges, non_manifold = edge_counts(p, t)
    reasons, warnings = [], []
    tolerance = request.tolerance_m
    if deviation.hausdorff_m > tolerance:
        reasons.append(Diagnostic(
            code="PROXY_TOLERANCE_EXCEEDED", category="input", unit="m",
            observed=deviation.hausdorff_m, expected=tolerance,
            message=f"the proxy deviates {deviation.hausdorff_m * 1000:.3g} mm from the mesh, "
                    f"more than {tolerance * 1000:.3g} mm ("
                    + ("it adds volume, such as a filled gap or hollow"
                       if deviation.proxy_to_source_m >= deviation.source_to_proxy_m
                       else "it loses a feature of the mesh") + ")",
            next_action="Discard it, choose another method or a smaller cell, or accept the "
                        "deviation by name when applying."))
    if bounds_change > tolerance:
        reasons.append(Diagnostic(
            code="PROXY_BOUNDS_CHANGED", category="input", unit="m", observed=bounds_change,
            expected=tolerance, message=f"a bound moved by {bounds_change * 1000:.3g} mm",
            next_action="Discard it or choose a smaller cell."))
    for contact in found_contacts:
        if contact.max_m is not None and contact.max_m > tolerance:
            reasons.append(Diagnostic(
                code="PROXY_CONTACT_CHANGED", category="input", unit="m", entity=contact.frame,
                observed=contact.max_m, expected=tolerance,
                message=f"near the contact frame {contact.frame} the proxy deviates "
                        f"{contact.max_m * 1000:.3g} mm",
                next_action="Keep the authored mesh at contact surfaces."))
        elif contact.max_m is None:
            warnings.append(Diagnostic(
                code="PROXY_CONTACT_UNSAMPLED", category="input", severity="warning",
                entity=contact.frame, message=f"no sampled point lies within "
                f"{contact.radius_m * 1000:.3g} mm of {contact.frame}",
                next_action="Raise contact_radius_m or samples."))
    if open_edges or non_manifold:
        warnings.append(Diagnostic(
            code="PROXY_SOURCE_NOT_CLOSED", category="input", severity="warning",
            observed={"open_edges": open_edges, "non_manifold_edges": non_manifold},
            message="the mesh is not one closed surface, so what is inside it is not defined "
                    "by it; the deviation is still measured surface to surface",
            next_action="Check the proxy in the overlay before applying it."))
    data = stl(proxy_points, proxy_triangles, f"{ALGORITHM} {request.method} {label}")
    metrics = Metrics(
        unit_m=unit_m, source_triangles=int(len(t)), proxy_triangles=int(len(proxy_triangles)),
        source_bounds_m=(tuple(map(float, low_s)), tuple(map(float, high_s))),  # type: ignore
        proxy_bounds_m=(tuple(map(float, low_p)), tuple(map(float, high_p))),  # type: ignore
        bounds_change_m=bounds_change, deviation=deviation, contacts=tuple(found_contacts),
        open_edges=open_edges, non_manifold_edges=non_manifold,
        seconds=round(time.perf_counter() - started, 3), pairs=int(pairs_a + pairs_b))
    candidate = Candidate(request=request, source_sha256=source_sha256,
                          proxy_sha256=hashlib.sha256(data).hexdigest(), metrics=metrics,
                          flagged=bool(reasons), reasons=tuple(reasons),
                          warnings=tuple(warnings))
    return Result(candidate=candidate, stl=data, points=proxy_points,
                  triangles=proxy_triangles, proxy_distances=proxy_vertex,
                  proxy_samples=on_proxy, sample_distances=to_source)
