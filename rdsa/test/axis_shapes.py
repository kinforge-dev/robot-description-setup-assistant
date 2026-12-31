"""Deterministic shapes for the axis suggestions (#309): hinges, a bolt pattern, a pin through
two links, a fused part, spheres and boxes. Each is a list of bodies in metres with known axes,
worked out from the numbers below and never from the fitting code."""
from __future__ import annotations

import math
import random

from rdsa.geometry.axes import Body

Vector = tuple[float, float, float]
HINGE_AXIS: Vector = (1 / 3, 2 / 3, 2 / 3)  # unit, deliberately not along x, y or z
HINGE_POINT: Vector = (0.05, -0.02, 0.10)  # on the axis


def _basis(axis: Vector) -> tuple[Vector, Vector]:
    helper = (1.0, 0.0, 0.0) if abs(axis[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = (axis[1] * helper[2] - axis[2] * helper[1], axis[2] * helper[0] - axis[0] * helper[2],
         axis[0] * helper[1] - axis[1] * helper[0])
    n = math.sqrt(sum(v * v for v in u))
    u = (u[0] / n, u[1] / n, u[2] / n)
    v = (axis[1] * u[2] - axis[2] * u[1], axis[2] * u[0] - axis[0] * u[2],
         axis[0] * u[1] - axis[1] * u[0])
    return u, v


class Mesh:
    def __init__(self) -> None:
        self.points: list[Vector] = []
        self.triangles: list[tuple[int, int, int]] = []

    def add(self, points: list[Vector], triangles: list[tuple[int, int, int]]) -> Mesh:
        base = len(self.points)
        self.points += points
        self.triangles += [(a + base, b + base, c + base) for a, b, c in triangles]
        return self

    def body(self, id_: str, noise_m: float = 0.0, seed: int = 0) -> Body:
        rng = random.Random(seed)
        jitter: dict[Vector, Vector] = {}
        points = []
        for p in self.points:  # the same corner moves the same way, so the mesh stays closed
            if p not in jitter:
                jitter[p] = tuple(v + rng.uniform(-noise_m, noise_m) for v in p)  # type: ignore
            points.append(jitter[p])
        return Body(id=id_, points=tuple(points), triangles=tuple(self.triangles))


def tube(point: Vector, axis: Vector, radius: float, start: float, end: float,
         inward: bool, segments: int = 24) -> tuple[list[Vector], list[tuple[int, int, int]]]:
    """The side of a cylinder; inward (a bore) faces the axis."""
    u, v = _basis(axis)
    points = []
    for along in (start, end):
        for k in range(segments):
            a = 2 * math.pi * k / segments
            points.append(tuple(point[i] + along * axis[i] + radius * (math.cos(a) * u[i]
                                                                        + math.sin(a) * v[i])
                                for i in range(3)))
    tris = []
    for k in range(segments):
        a, b = k, (k + 1) % segments
        c, d = a + segments, b + segments
        tris += [(a, b, d), (a, d, c)] if not inward else [(a, d, b), (a, c, d)]
    return points, tris  # type: ignore[return-value]


def box(low: Vector, high: Vector) -> tuple[list[Vector], list[tuple[int, int, int]]]:
    corners = [(x, y, z) for z in (low[2], high[2]) for y in (low[1], high[1])
               for x in (low[0], high[0])]
    faces = [(0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
             (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5)]
    return corners, faces


def sphere(centre: Vector, radius: float, rings: int = 12, segments: int = 24
           ) -> tuple[list[Vector], list[tuple[int, int, int]]]:
    points = [(centre[0], centre[1], centre[2] + radius)]
    for r in range(1, rings):
        t = math.pi * r / rings
        for k in range(segments):
            a = 2 * math.pi * k / segments
            points.append((centre[0] + radius * math.sin(t) * math.cos(a),
                           centre[1] + radius * math.sin(t) * math.sin(a),
                           centre[2] + radius * math.cos(t)))
    points.append((centre[0], centre[1], centre[2] - radius))
    tris = []
    for k in range(segments):
        tris.append((0, 1 + k, 1 + (k + 1) % segments))
    for r in range(rings - 2):
        for k in range(segments):
            a, b = 1 + r * segments + k, 1 + r * segments + (k + 1) % segments
            tris += [(a, a + segments, b + segments), (a, b + segments, b)]
    last = len(points) - 1
    for k in range(segments):
        a, b = last - segments + k, last - segments + (k + 1) % segments
        tris.append((a, last, b))
    return points, tris  # type: ignore[return-value]


def hinge(noise_m: float = 0.0) -> list[Body]:
    """A bracket with two bored lugs and an arm whose pin passes through both, on HINGE_AXIS."""
    bracket = Mesh().add(*tube(HINGE_POINT, HINGE_AXIS, 0.005, -0.03, -0.01, inward=True)) \
        .add(*tube(HINGE_POINT, HINGE_AXIS, 0.005, 0.01, 0.03, inward=True))
    arm = Mesh().add(*tube(HINGE_POINT, HINGE_AXIS, 0.0049, -0.035, 0.035, inward=False))
    return [bracket.body("bracket", noise_m, 1), arm.body("arm", noise_m, 2)]


def pinned(noise_m: float = 0.0) -> list[Body]:
    """A separate pin through a bore of each of two links: which pair turns is a choice."""
    a = Mesh().add(*tube(HINGE_POINT, HINGE_AXIS, 0.005, -0.03, -0.005, inward=True))
    b = Mesh().add(*tube(HINGE_POINT, HINGE_AXIS, 0.005, 0.005, 0.03, inward=True))
    pin = Mesh().add(*tube(HINGE_POINT, HINGE_AXIS, 0.0049, -0.035, 0.035, inward=False))
    return [a.body("link_a", noise_m, 1), b.body("link_b", noise_m, 2),
            pin.body("pin", noise_m, 3)]


BOLT_CIRCLE = [(0.03 * math.cos(math.radians(45 + 90 * k)),
                0.03 * math.sin(math.radians(45 + 90 * k)), 0.0) for k in range(4)]


def bolted() -> list[Body]:
    """Two 0.1 m square plates, one on the other at z = 0.01, with four bolt holes through both
    on a 30 mm circle about z: concentric, parallel and fixed."""
    lower = Mesh().add(*box((-0.05, -0.05, 0.0), (0.05, 0.05, 0.01)))
    upper = Mesh().add(*box((-0.05, -0.05, 0.01), (0.05, 0.05, 0.02)))
    for x, y, _ in BOLT_CIRCLE:
        lower.add(*tube((x, y, 0.0), (0.0, 0.0, 1.0), 0.003, 0.0, 0.01, inward=True))
        upper.add(*tube((x, y, 0.0), (0.0, 0.0, 1.0), 0.003, 0.01, 0.02, inward=True))
    return [lower.body("lower_plate"), upper.body("upper_plate")]


def fused() -> list[Body]:
    """The hinge as one exported mesh: one body, so nothing can move."""
    one = Mesh()
    for body in hinge():
        one.add(list(body.points), list(body.triangles))
    return [one.body("everything")]


def spheres() -> list[Body]:
    """Two touching balls: no cylinder, no plane, nothing mechanical."""
    return [Mesh().add(*sphere((0.0, 0.0, 0.0), 0.05)).body("ball_a"),
            Mesh().add(*sphere((0.1, 0.0, 0.0), 0.05)).body("ball_b")]


def blocks() -> list[Body]:
    """Two equal cubes side by side: symmetric, with a shared face and no axis."""
    return [Mesh().add(*box((0.0, 0.0, 0.0), (0.1, 0.1, 0.1))).body("block_a"),
            Mesh().add(*box((0.1, 0.0, 0.0), (0.2, 0.1, 0.1))).body("block_b")]
