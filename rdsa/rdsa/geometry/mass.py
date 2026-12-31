"""Mass properties of a closed mesh, as a reviewable estimate (#307).

Only on request (``opt_in``), and only for a mesh that encloses a volume: every edge has two
triangles of opposite direction (measure.watertight == "pass"). The mesh is split at its vertex
origin into signed tetrahedra (divergence theorem), which is exact for the polyhedron the
triangles bound; a cube of 10 mm and 10 g gives 1.6667e-7 kg m^2 per diagonal to rounding.

The result says how it was made and when it no longer holds: algorithm and version, the mesh's
SHA-256, its unit, the mass or the density with its source, the frame, the caveats. It is an
estimate (Trace provenance "estimated"), kept beside a source's or a measured value and never in
their place (``apply_to_model``), and is refused as a whole when #251's checks find the tensor
impossible.

Frames: the mesh frame is the file's axes after its unit (and up-axis turn, see ingest). The
centre of mass is in that frame; the tensor is about the centre of mass in the mesh axes.
``in_link`` moves both into the link with the geometry origin: COM' = R COM + t,
I' = R I R^T. The tensor is about the centre of mass, so no parallel-axis term enters there; it
enters where bodies are combined (``separate``), I = sum(I_i + m_i (|d_i|^2 E - d_i d_i^T)).
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Contract, Diagnostic, DiagnosticError
from rdsa.contracts.model import Inertial, Origin, ResolvedModel, Trace
from rdsa.contracts.spec import Transform
from rdsa.geometry.decode import Decoded, Point
from rdsa.geometry.measure import measure
from rdsa.geometry.transform import apply, from_transform
from rdsa.rules import physical

ALGORITHM = "rdsa.geometry.mass/1: signed tetrahedra from the vertex origin (divergence theorem)"
Vector = tuple[float, float, float]
Matrix = tuple[Vector, Vector, Vector]
Inertia6 = tuple[float, float, float, float, float, float]
Bodies = Literal["single", "union", "separate"]
# The covariance of the tetrahedron (0, e1, e2, e3) of unit density, about the origin.
_CANONICAL = ((2 / 120, 1 / 120, 1 / 120), (1 / 120, 2 / 120, 1 / 120),
              (1 / 120, 1 / 120, 2 / 120))
CAVEATS = (
    "uniform density over the enclosed volume",
    "cavities, holes and parts that the mesh does not draw are not modelled",
    "the mesh is taken as the solid it bounds: tessellation error enters the result",
)


class BodyProperties(Contract):
    volume_m3: float
    com_m: Vector
    # ixx, ixy, ixz, iyy, iyz, izz about the body's own centre of mass, per unit density (m^5)
    second_moment_m5: Inertia6


class MassEstimate(Contract):
    algorithm: str = ALGORITHM
    mesh: str = Field(description="Path under the input root, as the inventory names it")
    mesh_sha256: str
    metres_per_unit: float
    bodies: Bodies
    volume_m3: float
    mass_kg: float
    mass_basis: Literal["given_mass", "density"]
    density_kg_m3: float = Field(description="Mass / volume, given or derived")
    density_source: str | None = None
    com_m: Vector = Field(description="In the mesh frame")
    inertia: Inertia6 = Field(description="kg m^2 about the COM, in the mesh axes")
    winding: Literal["outward", "inward_corrected"]
    caveats: tuple[str, ...] = CAVEATS
    recompute_when: str = ("the mesh bytes (mesh_sha256), its unit, the mass, the density or "
                           "the body mode change")
    diagnostics: tuple[Diagnostic, ...] = ()


def _refuse(code: str, message: str, entity: str, **fields: object) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, entity=entity,
                                       role="inertial", **fields)])  # type: ignore[arg-type]


def _det(a: Point, b: Point, c: Point) -> float:
    return (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
            + a[2] * (b[0] * c[1] - b[1] * c[0]))


def _integrate(points: Sequence[Point] | dict[int, Point], triangles: Sequence[tuple[int, int, int]]
               ) -> tuple[float, Vector, list[list[float]]]:
    """Signed volume, first moment and covariance about the origin, at unit density."""
    volume = 0.0
    first = [0.0, 0.0, 0.0]
    cov = [[0.0] * 3 for _ in range(3)]
    for i, j, k in triangles:
        a, b, c = points[i], points[j], points[k]
        d = _det(a, b, c)  # 6 x the signed volume of (0, a, b, c)
        volume += d / 6
        for n in range(3):
            first[n] += d / 24 * (a[n] + b[n] + c[n])
        # det(A) A C A^T, with A's columns a, b, c
        cols = (a, b, c)
        for r in range(3):
            for s in range(r, 3):
                total = sum(cols[p][r] * _CANONICAL[p][q] * cols[q][s]
                            for p in range(3) for q in range(3))
                cov[r][s] += d * total
    for r in range(3):
        for s in range(r):
            cov[r][s] = cov[s][r]
    return volume, (first[0], first[1], first[2]), cov


def _about_com(volume: float, first: Vector, cov: list[list[float]]
               ) -> tuple[Vector, Inertia6]:
    com = (first[0] / volume, first[1] / volume, first[2] / volume)
    c = [[cov[r][s] - volume * com[r] * com[s] for s in range(3)] for r in range(3)]
    trace = c[0][0] + c[1][1] + c[2][2]
    return com, (trace - c[0][0], -c[0][1], -c[0][2], trace - c[1][1], -c[1][2],
                 trace - c[2][2])


def _components(triangles: Sequence[tuple[int, int, int]], count: int) -> list[list[int]]:
    parent = list(range(count))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b, c in triangles:
        for x, y in ((a, b), (b, c)):
            rx, ry = find(x), find(y)
            if rx != ry:
                parent[rx] = ry
    groups: dict[int, list[int]] = {}
    for n, (a, _b, _c) in enumerate(triangles):
        groups.setdefault(find(a), []).append(n)
    return list(groups.values())


def _weld(mesh: Decoded) -> tuple[list[Point], list[tuple[int, int, int]]]:
    index: dict[Point, int] = {}
    weld = [index.setdefault(p, len(index)) for p in mesh.points]
    return list(index), [(weld[a], weld[b], weld[c]) for a, b, c in mesh.triangles]


def estimate(mesh: Decoded, entity: str, sha256: str, metres_per_unit: float, *,
             opt_in: bool = False, mass_kg: float | Sequence[float] | None = None,
             density_kg_m3: float | None = None, density_source: str | None = None,
             bodies: Bodies = "single", up_axis_turn_rpy: Vector = (0.0, 0.0, 0.0)
             ) -> MassEstimate:
    """Volume, mass, COM and tensor of a closed mesh. Raises DiagnosticError with MASS_ codes
    when the mesh gives no defensible volume or the inputs are incomplete.

    mass_kg is the total mass, or for bodies="separate" one mass per body in the order of
    their first triangle. A density needs density_source (what it is and why it holds).
    """
    if not opt_in:
        raise _refuse("MASS_ESTIMATE_NOT_ALLOWED", "mass properties are estimated from a mesh "
                      "only when asked for", entity, category="input",
                      next_action="Pass opt_in=True to accept a mesh estimate for this part.")
    if not (math.isfinite(metres_per_unit) and metres_per_unit > 0):
        raise _refuse("MASS_UNIT_MISSING", "the mesh's unit is needed for its volume", entity,
                      category="input", next_action="Give the unit of the mesh first.")
    if mesh.primitive == "points" or not mesh.triangles:
        raise _refuse("MASS_POINTS_ONLY", "the file holds points and no faces, so it encloses "
                      "no volume", entity, category="artifact", observed=len(mesh.points),
                      next_action="Give the mass, centre of mass and inertia from the CAD tool. "
                                  "RDSA does not turn a scan into a solid.")
    found = measure(mesh)
    if found.non_finite:
        raise _refuse("MASS_MESH_NOT_FINITE", "the mesh has coordinates that are not numbers",
                      entity, category="artifact")
    if found.watertight != "pass":
        raise _refuse("MASS_MESH_NOT_CLOSED",
                      "the mesh does not enclose a volume: its edges are not each shared by two "
                      "triangles of opposite direction", entity, category="artifact",
                      observed={"open_edges": found.open_edges, "winding": found.winding},
                      next_action="Give the mass, centre of mass and inertia from the CAD tool, "
                                  "or close the mesh and ask again.")
    rotation = from_transform(Transform(translation_m=(0, 0, 0), rpy_rad=up_axis_turn_rpy))
    points, triangles = _weld(mesh)
    s = metres_per_unit
    points = [apply(rotation, (p[0] * s, p[1] * s, p[2] * s)) for p in points]
    groups = _components(triangles, len(points))
    if bodies == "single" and len(groups) > 1:
        raise _refuse("MASS_BODIES_AMBIGUOUS", f"the mesh has {len(groups)} separate bodies",
                      entity, category="input", observed=len(groups),
                      next_action="Say whether they are one solid (union, one mass shared by "
                                  "volume) or separate parts (separate, a mass each).")
    parts: list[BodyProperties] = []
    signs = set()
    for group in groups:
        # About a point of the body itself: integrals about a far origin (a CAD world frame)
        # cancel to leave a small tensor, and lose digits on the way.
        used = sorted({i for n in group for i in triangles[n]})
        ref = tuple(sum(points[i][k] for i in used) / len(used) for k in range(3))
        local = {i: (points[i][0] - ref[0], points[i][1] - ref[1], points[i][2] - ref[2])
                 for i in used}
        volume, first, cov = _integrate(local, [triangles[n] for n in group])  # type: ignore
        span = max(max(p[i] for p in points) - min(p[i] for p in points) for i in range(3))
        if abs(volume) <= 1e-12 * span ** 3:
            raise _refuse("MASS_VOLUME_ZERO", "a body of the mesh encloses no volume", entity,
                          category="artifact", observed=volume, unit="m^3",
                          next_action="Check the mesh: a flat or doubled surface has no volume.")
        signs.add(volume > 0)
        at, moment = _about_com(volume, first, cov)
        at = (at[0] + ref[0], at[1] + ref[1], at[2] + ref[2])
        if volume < 0:  # all faces point inward: the same solid, its integrals negated
            volume, moment = -volume, tuple(-v for v in moment)  # type: ignore[assignment]
        parts.append(BodyProperties(volume_m3=volume, com_m=at, second_moment_m5=moment))
    if len(signs) > 1:
        raise _refuse("MASS_BODIES_NESTED", "some bodies face outward and some inward, as a "
                      "cavity inside a solid would", entity, category="artifact",
                      next_action="Give the mass properties from the CAD tool: whether a body "
                                  "is a cavity cannot be decided from the mesh here.")
    if len(parts) > 1 and _overlap(points, triangles, groups):
        raise _refuse("MASS_BODIES_OVERLAP", "the bounding boxes of separate bodies overlap, so "
                      "they may intersect or nest", entity, category="artifact",
                      next_action="Give the mass properties from the CAD tool, or split the "
                                  "bodies into their own files.")
    total = sum(p.volume_m3 for p in parts)
    masses = _masses(parts, total, entity, bodies, mass_kg, density_kg_m3, density_source)
    mass = sum(masses)
    com: Vector = tuple(sum(m * p.com_m[i] for m, p in zip(masses, parts, strict=True))  # type: ignore
                        / mass for i in range(3))
    inertia = [0.0] * 6
    for m, p in zip(masses, parts, strict=True):
        d = [p.com_m[i] - com[i] for i in range(3)]
        dd = sum(v * v for v in d)
        shift = (dd - d[0] * d[0], -d[0] * d[1], -d[0] * d[2], dd - d[1] * d[1], -d[1] * d[2],
                 dd - d[2] * d[2])  # parallel axis
        own = m / p.volume_m3
        for n in range(6):
            inertia[n] += own * p.second_moment_m5[n] + m * shift[n]
    result = MassEstimate(
        mesh=entity, mesh_sha256=sha256, metres_per_unit=metres_per_unit, bodies=bodies,
        volume_m3=total, mass_kg=mass,
        mass_basis="density" if density_kg_m3 is not None else "given_mass",
        density_kg_m3=mass / total, density_source=density_source,
        com_m=com, inertia=tuple(inertia),  # type: ignore[arg-type]
        winding="outward" if signs == {True} else "inward_corrected")
    problems = physical._problems(entity, _as_inertial(result, Origin()))
    if problems:
        raise DiagnosticError(problems)
    notes = []
    if result.winding == "inward_corrected":
        notes.append(Diagnostic(code="MASS_WINDING_INWARD", severity="warning", entity=entity,
                                role="inertial", category="artifact",
                                message="every face of the mesh points inward; the volume is "
                                        "taken with its sign turned",
                                next_action="Fine for mass properties. Flip the normals in the "
                                            "mesh tool if a simulator shades it inside out."))
    return result.model_copy(update={"diagnostics": tuple(notes)})


def _overlap(points: Sequence[Point], triangles: Sequence[tuple[int, int, int]],
             groups: list[list[int]]) -> bool:
    boxes = []
    for group in groups:
        used = {i for n in group for i in triangles[n]}
        boxes.append([(min(points[i][k] for i in used), max(points[i][k] for i in used))
                      for k in range(3)])
    for x in range(len(boxes)):
        for y in range(x + 1, len(boxes)):
            if all(boxes[x][k][0] < boxes[y][k][1] and boxes[y][k][0] < boxes[x][k][1]
                   for k in range(3)):
                return True
    return False


def _masses(parts: list[BodyProperties], total: float, entity: str, bodies: Bodies,
            mass_kg: float | Sequence[float] | None, density: float | None,
            density_source: str | None) -> list[float]:
    if (mass_kg is None) == (density is None):
        raise _refuse("MASS_INPUT_MISSING", "give the mass or a uniform density, one of them",
                      entity, category="input", unit="kg",
                      next_action="Give the part's mass from its datasheet or a scale, or a "
                                  "density with its source.")
    if density is not None:
        if not (math.isfinite(density) and density > 0):
            raise _refuse("MASS_DENSITY_INVALID", "a density is a positive number", entity,
                          category="input", observed=density, unit="kg/m^3")
        if not (density_source and density_source.strip()):
            raise _refuse("MASS_DENSITY_SOURCE", "a density needs its source", entity,
                          category="input", next_action="Say what the part is made of, how "
                          "full it is, and where the density comes from.")
        return [density * p.volume_m3 for p in parts]
    assert mass_kg is not None
    values: list[float] = list(mass_kg) if isinstance(mass_kg, Sequence) else [mass_kg]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in values):
        raise _refuse("MASS_INPUT_INVALID", "a mass is a positive number", entity,
                      category="input", observed=values, unit="kg")
    if bodies == "separate":
        if len(values) != len(parts):
            raise _refuse("MASS_INPUT_INVALID", f"separate bodies need one mass each "
                          f"({len(parts)})", entity, category="input", observed=len(values),
                          expected=len(parts))
        return [float(v) for v in values]
    if len(values) != 1:
        raise _refuse("MASS_INPUT_INVALID", "one solid takes one total mass", entity,
                      category="input", observed=len(values))
    return [values[0] * p.volume_m3 / total for p in parts]


# Into the link -------------------------------------------------------------------------------


def in_link(est: MassEstimate, geometry_origin: Transform | None) -> tuple[Vector, Inertia6]:
    """The COM in the link and the tensor about it in the link's axes."""
    m = from_transform(geometry_origin) if geometry_origin else None
    if m is None:
        return est.com_m, est.inertia
    r: Matrix = tuple(tuple(m[i][k] for k in range(3)) for i in range(3))  # type: ignore
    com = tuple(sum(r[i][k] * est.com_m[k] for k in range(3)) + m[i][3] for i in range(3))
    turned = physical.rotate(physical.tensor(est.inertia), r)
    return com, (turned[0][0], turned[0][1], turned[0][2], turned[1][1], turned[1][2],  # type: ignore
                 turned[2][2])


def _as_inertial(est: MassEstimate, origin: Origin) -> Inertial:
    return Inertial(mass_kg=est.mass_kg, origin=origin, inertia=est.inertia,
                    trace=_trace(est))


def _trace(est: MassEstimate) -> Trace:
    basis = (f"density {est.density_kg_m3:.6g} kg/m^3 ({est.density_source})"
             if est.mass_basis == "density" else f"mass {est.mass_kg:.6g} kg given")
    return Trace(provenance="estimated", formula=est.algorithm,
                 source=f"{est.mesh} sha256:{est.mesh_sha256}, {est.metres_per_unit:g} m per "
                        f"unit, {basis}, bodies {est.bodies}",
                 note="; ".join(est.caveats) + f". Recompute when {est.recompute_when}.")


def inertial(est: MassEstimate, geometry_origin: Transform | None = None) -> Inertial:
    """As a ResolvedModel inertial in the link (origin at the COM, link axes)."""
    com, tensor6 = in_link(est, geometry_origin)
    return Inertial(mass_kg=est.mass_kg, origin=Origin(xyz=com), inertia=tensor6,
                    trace=_trace(est))


def apply_to_model(model: ResolvedModel, link: str, est: MassEstimate,
                   geometry_origin: Transform | None = None, *, replace: bool = False
                   ) -> ResolvedModel:
    """Keep the estimate as the link's override, beside the source's value.

    A user's or measured override is never replaced silently: that needs replace=True. A
    rejected estimate raises and returns nothing, so the model and its values stay as they were.
    """
    found = model.link(link)
    if found is None:
        raise _refuse("LINK_NOT_FOUND", f"the model has no link {link}", link)
    value = inertial(est, geometry_origin)
    problems = physical._problems(link, value)
    if problems:
        raise DiagnosticError(problems)
    current = found.inertial
    if current is not None and current.override is not None and not replace:
        kept = current.override.trace
        raise _refuse("MASS_OVERRIDE_EXISTS", f"link {link} already has a "
                      f"{kept.provenance} value ({kept.confidence or 'unqualified'})", link,
                      category="input", observed=kept.source,
                      next_action="Keep it, or pass replace=True to put the estimate in its "
                                  "place.")
    if current is None:
        new = found.model_copy(update={"inertial": Inertial(
            mass_kg=0.0, inertia=(0.0,) * 6, origin=Origin(),  # type: ignore[arg-type]
            trace=Trace(provenance="unknown", note="the source has none"), override=value)})
    else:
        new = found.model_copy(update={"inertial": current.model_copy(
            update={"override": value})})
    return model.model_copy(update={"links": tuple(new if x.name == link else x
                                                   for x in model.links)})


def stale(est: MassEstimate, sha256: str, metres_per_unit: float) -> Diagnostic | None:
    """MASS_ESTIMATE_STALE if the mesh or its unit changed since the estimate."""
    if est.mesh_sha256 == sha256 and math.isclose(est.metres_per_unit, metres_per_unit):
        return None
    return Diagnostic(code="MASS_ESTIMATE_STALE", entity=est.mesh, role="inertial",
                      category="artifact", expected=est.mesh_sha256, observed=sha256,
                      message="the mesh or its unit changed since its mass properties were "
                              "estimated", next_action="Estimate them again, or give them.")


def for_definition(est: MassEstimate, link: str, geometry_origin: Transform | None = None
                   ) -> tuple[dict, dict[str, Trace]]:
    """The link's ``inertial`` for a RobotDefinition (#292), and its provenance entries.

    The caller puts them into a draft only where the definition has no sourced or measured value:
    a definition keeps one inertial per link, so choosing between them is the user's step.
    """
    com, tensor6 = in_link(est, geometry_origin)
    names = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    value = {"mass_kg": est.mass_kg,
             "center_of_mass": {"translation_m": list(com), "rpy_rad": [0.0, 0.0, 0.0]},
             "inertia": dict(zip(names, tensor6, strict=True))}
    trace = _trace(est)
    where = f"links.{link}.inertial"
    return value, {f"{where}.mass_kg": trace, f"{where}.center_of_mass": trace,
                   f"{where}.inertia": trace}
