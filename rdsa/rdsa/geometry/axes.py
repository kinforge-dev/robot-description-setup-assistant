"""Suggest joint axes and mounting surfaces from geometry, for an engineer to confirm (#309).

Selecting every bore by hand is slow, but two coaxial cylinders can be a bearing, a bolt or a
press fit. So this module proposes and explains; it never makes a joint:

1. ``mesh_features`` splits each body's triangles into smooth regions and fits each one: a
   plane (one normal), a cylinder (normals that all lie across one axis: a circle fitted across
   that axis) or nothing. Every feature keeps its triangles, residual and extent. ``features``
   of a STEP or IGES import come from OpenCascade's analytic faces instead (exact, residual 0).
2. ``suggest`` groups cylinders of different bodies whose axes coincide within the tolerances.
   One shared axis between two bodies is a revolute candidate, with both bodies offered as
   parent. Two or more distinct shared axes between the same two bodies lock rotation (a bolt
   pattern): that pair gets fixed evidence and no revolute candidate. Facing coplanar planes of
   two bodies are mounting candidates. A child that two candidates would move about different
   axes, or under different parents, needs a selection. With no evidence it abstains, saying
   why and what to do instead.
3. ``confirm`` turns one candidate into a RobotDefinition joint only with the engineer's type,
   parent, direction, zero pose and limits. Effort and velocity stay unknown unless given: a
   geometry score says nothing about motors. ``preview`` moves a body about a candidate's axis
   by a test angle and returns where it would go, without changing anything.

Candidate ids are digests of the bodies' geometry, the features and the tolerances, so a change
of the source gives new ids and ``stale`` reports the old ones (AXIS_CANDIDATE_STALE).
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Literal

from pydantic import Field

from rdsa.contracts.definition import Joint, Limit
from rdsa.contracts.diagnostics import Contract, Diagnostic, DiagnosticError
from rdsa.contracts.spec import Transform

SCHEMA = "rdsa.axis-suggestions"
VERSION = "1.0"
ALGORITHM = "rdsa.geometry.axes 1"
# Joint extensions key: the candidate and features a confirmed joint came from.
AXIS_EVIDENCE = "rdsa.axis_evidence"
Vector = tuple[float, float, float]
Matrix4 = tuple[tuple[float, float, float, float], ...]


class Tolerances(Contract):
    angle_rad: float = Field(default=math.radians(1.0), gt=0, description="Axes parallel within")
    offset_m: float = Field(default=0.0005, gt=0, description="Axes coincident within")
    region_angle_rad: float = Field(default=math.radians(40.0), gt=0,
                                    description="Neighbouring triangles of one smooth region")
    fit_residual_m: float = Field(default=0.0005, gt=0, description="Largest RMS of a fit")
    min_arc_rad: float = Field(default=math.radians(90.0), gt=0,
                               description="A cylinder must turn at least this far")


class Body(Contract):
    """One rigid body's geometry, in metres, in the assembly's frame."""

    id: str
    points: tuple[Vector, ...]
    triangles: tuple[tuple[int, int, int], ...]


class Feature(Contract):
    id: str = Field(description="body#kind:index, stable for the same geometry")
    body: str
    kind: Literal["cylinder", "plane"]
    source: Literal["mesh_fit", "analytic"]
    origin: Vector = Field(description="On the axis (cylinder) or in the plane, metres")
    direction: Vector = Field(description="Unit axis (cylinder) or outward normal (plane)")
    radius_m: float | None = None
    bore: bool | None = Field(default=None, description="True if the surface faces its axis")
    extent_m: tuple[float, float] | None = Field(default=None, description="Along the axis")
    arc_rad: float | None = Field(default=None, description="How far round the axis it turns")
    area_m2: float = 0.0
    residual_m: float = 0.0
    triangles: int = 0


class Candidate(Contract):
    id: str
    kind: Literal["revolute", "fixed", "mount"]
    status: Literal["suggested", "needs_selection", "fixed_evidence"]
    bodies: tuple[str, str]
    parent_options: tuple[str, ...] = Field(description="The engineer chooses; none is assumed")
    origin: Vector
    direction: Vector
    features: tuple[str, ...]
    angle_error_rad: float = 0.0
    offset_error_m: float = 0.0
    support_m: float = Field(default=0.0, description="Length along the axis with evidence")
    alternatives: tuple[str, ...] = ()
    reason: str


class Suggestions(Contract):
    schema_: Literal["rdsa.axis-suggestions"] = Field(default="rdsa.axis-suggestions",
                                                      alias="schema")
    version: str = VERSION
    algorithm: str = ALGORITHM
    tolerances: Tolerances
    bodies: dict[str, str] = Field(description="Body id to the sha256 of its geometry")
    features: tuple[Feature, ...]
    candidates: tuple[Candidate, ...]
    abstentions: tuple[Diagnostic, ...] = ()

    def candidate(self, id_: str) -> Candidate | None:
        return next((c for c in self.candidates if c.id == id_), None)


# Small linear algebra --------------------------------------------------------------------------


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a: Sequence[float], b: Sequence[float]) -> Vector:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a: Sequence[float], b: Sequence[float]) -> Vector:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _angle(a: Sequence[float], b: Sequence[float], unsigned: bool = False) -> float:
    """The angle between two directions; atan2 keeps it exact near 0, where acos loses half the
    digits (acos(1 - 1e-16) is 1.5e-8), so the same axes give 0 on every platform."""
    dot = _dot(a, b)
    return math.atan2(_norm(_cross(a, b)), abs(dot) if unsigned else dot)


def _unit(a: Sequence[float]) -> Vector:
    n = _norm(a)
    return (a[0] / n, a[1] / n, a[2] / n) if n > 0 else (0.0, 0.0, 0.0)


def eigen(m: list[list[float]]) -> tuple[list[float], list[Vector]]:
    """Eigenvalues (ascending) and unit eigenvectors of a symmetric 3x3, by Jacobi rotations."""
    a = [row[:] for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(64):
        p, q = max(((0, 1), (0, 2), (1, 2)), key=lambda ij: abs(a[ij[0]][ij[1]]))
        if abs(a[p][q]) < 1e-15:
            break
        theta = (a[q][q] - a[p][p]) / (2 * a[p][q])
        t = math.copysign(1.0, theta) / (abs(theta) + math.sqrt(theta * theta + 1))
        c = 1 / math.sqrt(t * t + 1)
        s = t * c
        for k in range(3):
            akp, akq = a[k][p], a[k][q]
            a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
        for k in range(3):
            apk, aqk = a[p][k], a[q][k]
            a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
        for k in range(3):
            vkp, vkq = v[k][p], v[k][q]
            v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    order = sorted(range(3), key=lambda i: a[i][i])
    return [a[i][i] for i in order], [_unit((v[0][i], v[1][i], v[2][i])) for i in order]


def _canonical(d: Vector) -> Vector:
    """The same line direction whichever way it was found: first non-zero component positive."""
    for value in d:
        if abs(value) > 1e-9:
            return d if value > 0 else (-d[0], -d[1], -d[2])
    return d


def _basis(axis: Vector) -> tuple[Vector, Vector]:
    helper = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _unit(_cross(axis, helper))
    return u, _cross(axis, u)


def _circle(xy: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """Least-squares circle (Kasa): centre x, centre y, radius, RMS of the radial error."""
    n = len(xy)
    sx = sum(x for x, _ in xy) / n
    sy = sum(y for _, y in xy) / n
    pts = [(x - sx, y - sy) for x, y in xy]
    suu = sum(x * x for x, _ in pts)
    svv = sum(y * y for _, y in pts)
    suv = sum(x * y for x, y in pts)
    suuu = sum(x ** 3 for x, _ in pts)
    svvv = sum(y ** 3 for _, y in pts)
    suvv = sum(x * y * y for x, y in pts)
    svuu = sum(y * x * x for x, y in pts)
    det = suu * svv - suv * suv
    if abs(det) < 1e-30:
        return sx, sy, 0.0, math.inf
    uc = (0.5 * (suuu + suvv) * svv - 0.5 * (svvv + svuu) * suv) / det
    vc = (0.5 * (svvv + svuu) * suu - 0.5 * (suuu + suvv) * suv) / det
    r = math.sqrt(uc * uc + vc * vc + (suu + svv) / n)
    rms = math.sqrt(sum((math.hypot(x - uc, y - vc) - r) ** 2 for x, y in pts) / n)
    return uc + sx, vc + sy, r, rms


# Features from a mesh ---------------------------------------------------------------------------


def body_digest(body: Body) -> str:
    data = json.dumps([body.points, body.triangles], separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def mesh_features(body: Body, tolerances: Tolerances | None = None) -> list[Feature]:
    """Planes and cylinders fitted to the smooth regions of one body's triangles."""
    tol = tolerances or Tolerances()
    index: dict[Vector, int] = {}
    weld = [index.setdefault(p, len(index)) for p in body.points]
    points = list(index)
    tris = [(weld[a], weld[b], weld[c]) for a, b, c in body.triangles]
    normals: list[Vector | None] = []
    areas: list[float] = []
    for a, b, c in tris:
        n = _cross(_sub(points[b], points[a]), _sub(points[c], points[a]))
        area = 0.5 * _norm(n)
        normals.append(_unit(n) if area > 1e-18 else None)
        areas.append(area)
    edges: dict[tuple[int, int], list[int]] = defaultdict(list)
    for t, (a, b, c) in enumerate(tris):
        for x, y in ((a, b), (b, c), (c, a)):
            edges[(min(x, y), max(x, y))].append(t)
    limit = math.cos(tol.region_angle_rad)
    region = [-1] * len(tris)
    regions: list[list[int]] = []
    for start in range(len(tris)):
        if region[start] >= 0 or normals[start] is None:
            continue
        region[start] = len(regions)
        members, queue = [start], [start]
        while queue:
            t = queue.pop()
            a, b, c = tris[t]
            for x, y in ((a, b), (b, c), (c, a)):
                for other in edges[(min(x, y), max(x, y))]:
                    n0, n1 = normals[t], normals[other]
                    if region[other] < 0 and n1 is not None and n0 is not None \
                            and _dot(n0, n1) >= limit:
                        region[other] = region[start]
                        members.append(other)
                        queue.append(other)
        regions.append(members)
    found: list[Feature] = []
    for members in regions:
        feature = _fit(body.id, members, tris, points, normals, areas, tol)  # type: ignore[arg-type]
        if feature is not None:
            found.append(feature)
    # Rounded, so that the last bits of a sum (which differ between Python versions) do not
    # reorder equal surfaces: the same geometry gives the same feature ids everywhere.
    found.sort(key=lambda f: (f.kind, -round(f.area_m2, 12),
                              tuple(round(v, 9) + 0.0 for v in f.origin),
                              tuple(round(v, 9) + 0.0 for v in f.direction)))
    return [f.model_copy(update={"id": f"{body.id}#{f.kind}:{n}"}) for n, f in
            enumerate(found)]


def _fit(body: str, members: list[int], tris: list[tuple[int, int, int]], points: list[Vector],
         normals: list[Vector], areas: list[float], tol: Tolerances) -> Feature | None:
    total = sum(areas[t] for t in members)
    if total <= 0:
        return None
    cov = [[sum(areas[t] * normals[t][i] * normals[t][j] for t in members) / total
            for j in range(3)] for i in range(3)]
    values, vectors = eigen(cov)
    used = sorted({i for t in members for i in tris[t]})
    if values[0] + values[1] < 1e-6:  # every normal the same: a plane
        normal = _unit(tuple(sum(areas[t] * normals[t][i] for t in members)  # type: ignore
                             for i in range(3)))
        centre = tuple(sum(points[i][k] for i in used) / len(used) for k in range(3))
        offsets = [_dot(_sub(points[i], centre), normal) for i in used]
        rms = math.sqrt(sum(o * o for o in offsets) / len(offsets))
        return Feature(id="", body=body, kind="plane", source="mesh_fit",
                       origin=centre, direction=normal, area_m2=total,  # type: ignore[arg-type]
                       residual_m=rms, triangles=len(members))
    if values[0] > 1e-3 or values[1] < 1e-3:  # normals not all across one axis
        return None
    axis = _canonical(vectors[0])
    u, v = _basis(axis)
    cx, cy, r, rms = _circle([(_dot(points[i], u), _dot(points[i], v)) for i in used])
    if not math.isfinite(rms) or rms > tol.fit_residual_m or r <= 0:
        return None
    centre = tuple(cx * u[k] + cy * v[k] for k in range(3))
    angles = sorted(math.atan2(_dot(normals[t], v), _dot(normals[t], u)) for t in members)
    gaps = [b - a for a, b in zip(angles, angles[1:], strict=False)]
    gaps.append(angles[0] + 2 * math.pi - angles[-1])
    arc = 2 * math.pi - max(gaps) + (2 * math.pi / max(len(members), 1) if len(members) > 2
                                     else 0.0)
    arc = min(arc, 2 * math.pi)
    if arc < tol.min_arc_rad:
        return None
    along = [_dot(points[i], axis) for i in used]
    origin = tuple(centre[k] + (sum(along) / len(along)) * axis[k] for k in range(3))
    radial = 0.0
    for t in members:  # the normal's part across the axis, against the way out from the axis
        mid = tuple(sum(points[i][k] for i in tris[t]) / 3 for k in range(3))
        out = _sub(mid, origin)
        out = _sub(out, tuple(_dot(out, axis) * axis[k] for k in range(3)))
        radial += areas[t] * _dot(normals[t], out)
    return Feature(id="", body=body, kind="cylinder", source="mesh_fit",
                   origin=origin, direction=axis, radius_m=r,  # type: ignore[arg-type]
                   bore=radial < 0, extent_m=(min(along), max(along)), arc_rad=arc,
                   area_m2=total, residual_m=rms, triangles=len(members))


# Suggestions ------------------------------------------------------------------------------------


def _line_distance(p: Vector, d: Vector, q: Vector) -> float:
    w = _sub(q, p)
    return _norm(_sub(w, tuple(_dot(w, d) * d[k] for k in range(3))))


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def from_import(result, meshes) -> tuple[list[Body], list[Feature]]:  # type: ignore[no-untyped-def]
    """Bodies and analytic features of a STEP or IGES import: one body per part occurrence,
    in the root frame, its features placed by the occurrence's world matrix."""
    from rdsa.geometry.step import apply

    bodies: list[Body] = []
    features: list[Feature] = []
    for occurrence in result.occurrences:
        definition = result.definition(occurrence.definition)
        if definition is None or definition.kind != "part" or definition.key not in meshes:
            continue
        m = occurrence.world
        points, triangles = meshes[definition.key]
        bodies.append(Body(id=occurrence.path, points=tuple(apply(m, p) for p in points),
                           triangles=tuple(triangles)))
        for f in definition.features:
            turned = tuple(sum(m[i][k] * f.direction[k] for k in range(3)) for i in range(3))
            origin = apply(m, f.origin)
            direction = _unit(turned)
            extent = f.extent_m
            if f.kind == "cylinder":
                canonical = _canonical(direction)
                base = _dot(origin, canonical)
                flip = 1.0 if canonical == direction else -1.0
                if extent is not None:
                    ends = sorted((base + flip * extent[0], base + flip * extent[1]))
                    extent = (ends[0], ends[1])
                direction = canonical
            features.append(Feature(
                id=f"{occurrence.path}#{f.kind}:face{f.face}", body=occurrence.path,
                kind=f.kind, source="analytic", origin=origin, direction=direction,
                radius_m=f.radius_m, bore=f.bore, extent_m=extent, arc_rad=f.arc_rad,
                area_m2=f.area_m2))
    return bodies, features


def suggest(bodies: Iterable[Body], features: Iterable[Feature] = (),
            tolerances: Tolerances | None = None) -> Suggestions:
    """Candidates between bodies, from their fitted features, or their analytic features when
    given (a body with analytic features is not fitted again)."""
    tol = tolerances or Tolerances()
    bodies = list(bodies)
    digests = {b.id: body_digest(b) for b in bodies}
    given = list(features)
    analytic = {f.body for f in given}
    found = given + [f for b in bodies if b.id not in analytic for f in mesh_features(b, tol)]
    cylinders = [f for f in found if f.kind == "cylinder"]
    cos = math.cos(tol.angle_rad)
    parent = list(range(len(cylinders)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(cylinders):
        for j in range(i + 1, len(cylinders)):
            b = cylinders[j]
            if abs(_dot(a.direction, b.direction)) >= cos and \
                    _line_distance(a.origin, a.direction, b.origin) <= tol.offset_m:
                parent[root(i)] = root(j)
    groups: dict[int, list[Feature]] = defaultdict(list)
    for i, f in enumerate(cylinders):
        groups[root(i)].append(f)
    axes = []
    for members in groups.values():
        if len({f.body for f in members}) < 2:
            continue
        ref = members[0].direction
        dirs = [f.direction if _dot(f.direction, ref) >= 0 else
                tuple(-v for v in f.direction) for f in members]
        direction = _canonical(_unit(tuple(sum(d[k] for d in dirs) for k in range(3))))
        point = tuple(sum(f.origin[k] for f in members) / len(members) for k in range(3))
        point = _sub(point, tuple(_dot(point, direction) * direction[k] for k in range(3)))
        angle = max(_angle(d, direction, unsigned=True) for d in dirs)
        offset = max(_line_distance(point, direction, f.origin) for f in members)
        support = sum((f.extent_m[1] - f.extent_m[0]) for f in members if f.extent_m)
        axes.append((members, direction, point, angle, offset, support))
    by_pair: dict[tuple[str, str], list[tuple]] = defaultdict(list)  # type: ignore[type-arg]
    for axis in axes:
        names = sorted({f.body for f in axis[0]})
        for i, first in enumerate(names):
            for second in names[i + 1:]:
                by_pair[(first, second)].append(axis)
    candidates: list[Candidate] = []
    key = tol.model_dump(mode="json")
    for pair, shared in sorted(by_pair.items()):
        if len(shared) > 1:  # several separate axes: no single rotation is free
            ids = tuple(sorted(f.id for axis in shared for f in axis[0] if f.body in pair))
            # The centre of the pattern, the same whichever axis was found first.
            direction = shared[0][1]
            point = tuple(sum(a[2][k] for a in shared) / len(shared) for k in range(3))
            candidates.append(Candidate(
                id="axc-" + _digest(ALGORITHM, key, [digests.get(b) for b in pair], ids,
                                    "fixed")[:16],
                kind="fixed", status="fixed_evidence", bodies=pair, parent_options=pair,
                origin=point, direction=direction, features=ids,  # type: ignore[arg-type]
                angle_error_rad=max(a[3] for a in shared),
                offset_error_m=max(a[4] for a in shared),
                support_m=sum(a[5] for a in shared),
                reason=f"{len(shared)} separate shared axes between {pair[0]} and {pair[1]} "
                       "lock rotation, as a bolt pattern or dowels do: evidence of a fixed "
                       "joint, not a hinge"))
            continue
        members, direction, point, angle, offset, support = shared[0]
        ids = tuple(sorted(f.id for f in members if f.body in pair))
        candidates.append(Candidate(
            id="axc-" + _digest(ALGORITHM, key, [digests.get(b) for b in pair], ids,
                                "revolute")[:16],
            kind="revolute", status="suggested", bodies=pair, parent_options=pair,
            origin=point, direction=direction, features=ids,  # type: ignore[arg-type]
            angle_error_rad=angle, offset_error_m=offset, support_m=support,
            reason=f"{len(ids)} cylindrical surfaces of {pair[0]} and {pair[1]} share one "
                   "axis: a bearing, a pin or a bolt; confirm it before anything moves"))
    candidates += _mounts(found, digests, tol)
    # One axis shared by three or more bodies (a pin through two links) has several plausible
    # joints: which two bodies turn against each other is the engineer's choice.
    groups_of = {f.id: n for n, (members, *_rest) in enumerate(axes) for f in members}
    by_axis: dict[int, list[str]] = defaultdict(list)
    for c in candidates:
        if c.kind == "revolute":
            by_axis[groups_of[c.features[0]]].append(c.id)
    alternatives = {i: tuple(sorted(set(ids) - {i})) for ids in by_axis.values() if len(ids) > 1
                    for i in ids}
    candidates = [c.model_copy(update={"status": "needs_selection",
                                       "alternatives": alternatives[c.id]})
                  if c.id in alternatives else c for c in candidates]
    abstentions = _abstain(bodies, found, candidates)
    return Suggestions(tolerances=tol, bodies=digests, features=tuple(found),
                       candidates=tuple(candidates), abstentions=tuple(abstentions))


def _mounts(found: list[Feature], digests: dict[str, str], tol: Tolerances) -> list[Candidate]:
    planes = [f for f in found if f.kind == "plane"]
    cos = math.cos(tol.angle_rad)
    out = []
    for i, a in enumerate(planes):
        for b in planes[i + 1:]:
            if a.body == b.body or _dot(a.direction, b.direction) > -cos:
                continue
            if abs(_dot(_sub(b.origin, a.origin), a.direction)) > tol.offset_m:
                continue
            pair = tuple(sorted((a.body, b.body)))
            ids = tuple(sorted((a.id, b.id)))
            out.append(Candidate(
                id="axc-" + _digest(ALGORITHM, tol.model_dump(mode="json"),
                                    [digests.get(x) for x in pair], ids, "mount")[:16],
                kind="mount", status="suggested", bodies=pair,  # type: ignore[arg-type]
                parent_options=pair, origin=a.origin, direction=a.direction, features=ids,
                offset_error_m=abs(_dot(_sub(b.origin, a.origin), a.direction)),
                angle_error_rad=_angle(a.direction, tuple(-v for v in b.direction)),
                reason=f"a face of {a.body} lies on a face of {b.body}: a mounting surface"))
    return out


def _abstain(bodies: list[Body], found: list[Feature], candidates: list[Candidate]
             ) -> list[Diagnostic]:
    if any(c.kind == "revolute" for c in candidates):
        return []
    cylinders = sum(1 for f in found if f.kind == "cylinder")
    if len(bodies) < 2:
        why = "the geometry is one body, so nothing moves against anything else"
        action = ("Split the mesh into its moving parts in the CAD tool, or define the joint "
                  "by hand in the Designer (two points, or a surface normal).")
    elif not cylinders:
        why = "no cylindrical surface was found that could be a bearing, a pin or a bore"
        action = "Define the joint by hand in the Designer: two points, or a surface normal."
    else:
        why = "no cylinders of two different bodies share an axis within the tolerances"
        action = ("Check the tolerances and that the parts are at their assembled pose, or "
                  "define the joint by hand in the Designer.")
    return [Diagnostic(code="AXIS_NO_EVIDENCE", severity="info", category="input",
                       message=f"no joint axis is suggested: {why}", observed=cylinders,
                       evidence=f"{len(bodies)} bodies, {len(found)} fitted features",
                       next_action=action)]


# Using a candidate ------------------------------------------------------------------------------


def stale(suggestions: Suggestions, bodies: Iterable[Body]) -> list[Diagnostic]:
    """AXIS_CANDIDATE_STALE for each body whose geometry changed: its candidates no longer
    hold and their ids will not come back."""
    now = {b.id: body_digest(b) for b in bodies}
    found = []
    for body, digest in sorted(suggestions.bodies.items()):
        if now.get(body) != digest:
            ids = [c.id for c in suggestions.candidates if body in c.bodies]
            found.append(Diagnostic(code="AXIS_CANDIDATE_STALE", severity="warning",
                                    category="artifact", entity=body, expected=digest,
                                    observed=now.get(body), evidence=", ".join(ids) or None,
                                    message=f"the geometry of {body} changed since the axes "
                                            "were suggested",
                                    next_action="Suggest the axes again before confirming."))
    return found


def _rotation(axis: Vector, angle: float) -> list[list[float]]:
    x, y, z = axis
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
            [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
            [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]


def preview(candidate: Candidate, angle_rad: float, sign: int = 1) -> Matrix4:
    """Where a body would go if turned by angle_rad about the candidate's axis (a 4x4 in the
    assembly frame). Changes nothing; refuses a candidate that is not a revolute suggestion."""
    if candidate.kind != "revolute":
        raise DiagnosticError([Diagnostic(
            code="AXIS_NOT_MOVABLE", category="input", entity=candidate.id,
            message=f"a {candidate.kind} candidate does not move",
            next_action="Preview a revolute candidate.")])
    r = _rotation(candidate.direction, sign * angle_rad)
    p = candidate.origin
    t = tuple(p[i] - sum(r[i][k] * p[k] for k in range(3)) for i in range(3))
    return tuple((*r[i], t[i]) for i in range(3)) + ((0.0, 0.0, 0.0, 1.0),)  # type: ignore


def confirm(suggestions: Suggestions, candidate_id: str, *, joint_id: str,
            joint_type: str | None, parent: str | None, child: str | None,
            sign: int | None, zero_at_reference: bool | None,
            lower: float | None = None, upper: float | None = None,
            effort: float | None = None, velocity: float | None = None,
            parent_origin: Vector = (0.0, 0.0, 0.0)) -> Joint:
    """A RobotDefinition joint from one candidate and the engineer's answers.

    Bodies are the links they become. parent_origin is the parent link frame's position in the
    assembly frame (frames are not turned at the reference pose). Every answer is required:
    type, parent, child, sign of the direction, that the reference pose is the zero, and both
    limits for a revolute joint. Effort and velocity stay unknown unless given."""
    found = suggestions.candidate(candidate_id)
    if found is None:
        raise DiagnosticError([Diagnostic(
            code="AXIS_CANDIDATE_STALE", category="artifact", entity=candidate_id,
            message="this candidate is not among the current suggestions",
            next_action="Suggest the axes again; a changed geometry gives new ids.")])
    missing = [name for name, value in (("joint_type", joint_type), ("parent", parent),
                                        ("child", child), ("sign", sign),
                                        ("zero_at_reference", zero_at_reference)) if value is None]
    if joint_type == "revolute":
        missing += [n for n, v in (("lower", lower), ("upper", upper)) if v is None]
    if missing:
        raise DiagnosticError([Diagnostic(
            code="AXIS_CONFIRMATION_INCOMPLETE", category="input", entity=candidate_id,
            message="a joint needs the engineer's answers: " + ", ".join(missing),
            expected=missing, next_action="Answer each one; none is taken from the geometry.")])
    problems = []
    if {parent, child} != set(found.bodies):
        problems.append(f"parent and child must be the candidate's bodies {list(found.bodies)}")
    if joint_type not in ("revolute", "continuous", "fixed"):
        problems.append(f"a {found.kind} axis cannot be a {joint_type} joint")
    if found.kind != "revolute" and joint_type != "fixed":
        problems.append(f"the evidence is {found.status}: only a fixed joint follows from it")
    if sign not in (1, -1):
        problems.append("sign is 1 or -1")
    if zero_at_reference is not True:
        problems.append("only the imported pose can be the zero here; move the parts in CAD "
                        "and import again for another")
    if problems:
        raise DiagnosticError([Diagnostic(
            code="AXIS_CONFIRMATION_INVALID", category="input", entity=candidate_id,
            message="; ".join(problems), next_action="Correct the answers.")])
    point = found.origin
    origin = tuple(point[k] - parent_origin[k] for k in range(3))
    axis = tuple(sign * v for v in found.direction)  # type: ignore[operator]
    return Joint(id=joint_id, type=joint_type, parent=parent, child=child,  # type: ignore[arg-type]
                 origin=Transform(translation_m=origin,  # type: ignore[arg-type]
                                  rpy_rad=(0.0, 0.0, 0.0)),
                 axis=None if joint_type == "fixed" else axis,  # type: ignore[arg-type]
                 limit=Limit(lower=lower, upper=upper, effort=effort, velocity=velocity)
                 if joint_type == "revolute" else None,
                 extensions={AXIS_EVIDENCE: {"candidate": found.id,
                                                    "features": list(found.features),
                                                    "algorithm": ALGORITHM}})
