"""Reproducible pose studies of a pick-and-place task (#327): bounded IK, FK, collisions.

For one arm, every candidate base pose and every waypoint of a task (#326) is a sample: the
flange target that the complete tool transform gives, solved by damped least squares from
declared seeds within a time and iteration budget. Each returned configuration is checked
with rdsa.export.kinematics.link_pose, which shares no code with the solver here, so a solver
bug cannot confirm itself.

A sample is one of:

- ``feasible``: a configuration within the joint limits whose independent FK is within the
  waypoint's tolerances, and, if a collision backend is given, free of the modelled obstacles at
  that state. Feasible says nothing about the states in between.
- ``collision``: such a configuration, in contact with a modelled obstacle at that state.
- ``excluded``: analytically out of reach: farther from the first joint than the chain is long.
- ``unresolved``: the budget ran out before a solution. Never "impossible".
- ``not_found``: every seed converged elsewhere within the budget. Unknown, not impossible.
- ``skipped``: the task does not determine the flange target (#326 asks for what is missing).

Between consecutive waypoints, the joint path is sampled at a declared resolution and checked
for collisions. That is a sampled observation; a cycle is ``feasible`` only if every sample of
every waypoint is feasible and every transition sampled clear. Without a backend, collisions and
cycles stay ``unknown``. Continuous path planning (#257) is reported separately when available.

Each sample has a key: a digest of the arm's chain, the base pose, the flange target and the
settings. Run again with the previous study, only samples whose key changed are solved again,
so a 15 mm spacer refreshes exactly the poses of the affected base.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Sequence
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from rdsa.applications.pick_place import (
    Normalized,
    PickPlaceTask,
    Pose12,
    _full,
    _rpy,
    compose,
    inverse,
    normalize,
    to_si,
)
from rdsa.contracts.diagnostics import CheckStatus

SCHEMA = "rdsa.pose-study"
VERSION = "1.0"
SampleStatus = Literal["feasible", "collision", "excluded", "unresolved", "not_found", "skipped"]


class Study(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Settings(Study):
    """Everything that decides a result. Recorded in the study, part of every sample's key."""

    solver: Literal["dls-numeric-1"] = "dls-numeric-1"
    seeds: int = Field(default=8, ge=1, le=256, description="Zero, then random in the limits")
    seed: int = Field(default=0, description="Of the random seeds")
    max_iterations: int = Field(default=200, ge=1, le=10_000, description="Per seed")
    time_budget_s: float = Field(default=2.0, gt=0, description="Per sample, all seeds")
    damping: float = Field(default=0.05, gt=0)
    position_tolerance_m: float = Field(default=1e-4, gt=0,
                                        description="Where the waypoint gives none")
    orientation_tolerance_rad: float = Field(default=1e-3, gt=0,
                                             description="Where the waypoint gives none")
    joint_margin_rad: float = Field(default=0.05, ge=0, description="Below it: a warning")
    manipulability_floor: float = Field(default=1e-3, ge=0,
                                        description="sqrt(det(J Jt)) below it: near singular")
    path_resolution_rad: float = Field(default=0.05, gt=0,
                                       description="Largest joint step between path samples")


# The chain ------------------------------------------------------------------------------------

class ChainJoint(Study):
    name: str
    type: Literal["revolute", "continuous", "prismatic", "fixed"]
    parent: str
    child: str
    xyz: tuple[float, float, float]
    rpy: tuple[float, float, float]
    axis: tuple[float, float, float]
    lower: float | None
    upper: float | None


class Chain(Study):
    base: str
    flange: str
    joints: tuple[ChainJoint, ...] = Field(description="From base to flange")
    digest: str

    @property
    def movable(self) -> list[ChainJoint]:
        return [j for j in self.joints if j.type != "fixed"]


def chain_of(urdf: str, base: str, flange: str) -> Chain:
    """The joints from base to flange, with their limits. Mimic joints are not supported."""
    by_child: dict[str, ET.Element] = {}
    for node in ET.fromstring(urdf).findall("joint"):
        child = node.find("child")
        if child is not None:
            by_child[child.get("link") or ""] = node
    nodes: list[ET.Element] = []
    link = flange
    while link != base:
        found = by_child.get(link)
        if found is None or len(nodes) > len(by_child):
            raise ValueError(f"{flange} is not below {base}")
        nodes.append(found)
        link = found.find("parent").get("link") or ""  # type: ignore[union-attr]
    joints = []
    for node in reversed(nodes):
        if node.find("mimic") is not None:
            raise ValueError(f"joint {node.get('name')} is a mimic joint, not supported here")
        kind = node.get("type") or "fixed"
        if kind not in ("revolute", "continuous", "prismatic", "fixed"):
            raise ValueError(f"joint {node.get('name')} of type {kind} is not supported")
        origin, axis, limit = node.find("origin"), node.find("axis"), node.find("limit")

        def floats(element: ET.Element | None, key: str, default: str) -> tuple[float, ...]:
            return tuple(float(v) for v in ((element.get(key) if element is not None else None)
                                            or default).split())

        bounded = kind in ("revolute", "prismatic") and limit is not None
        joints.append(ChainJoint(
            name=node.get("name") or "", type=kind,  # type: ignore[arg-type]
            parent=node.find("parent").get("link") or "",  # type: ignore[union-attr]
            child=node.find("child").get("link") or "",  # type: ignore[union-attr]
            xyz=floats(origin, "xyz", "0 0 0"), rpy=floats(origin, "rpy", "0 0 0"),  # type: ignore[arg-type]
            axis=floats(axis, "xyz", "1 0 0"),  # type: ignore[arg-type]
            lower=float(limit.get("lower", 0)) if bounded else None,  # type: ignore[union-attr]
            upper=float(limit.get("upper", 0)) if bounded else None))  # type: ignore[union-attr]
    body = json.dumps([j.model_dump() for j in joints], sort_keys=True)
    return Chain(base=base, flange=flange, joints=tuple(joints),
                 digest="sha256:" + hashlib.sha256(body.encode()).hexdigest()[:16])


def _axis_angle(axis: tuple[float, float, float], angle: float) -> Pose12:
    n = math.sqrt(sum(v * v for v in axis))
    x, y, z = (v / n for v in axis)
    c, s, t = math.cos(angle), math.sin(angle), 1 - math.cos(angle)
    return (0.0, 0.0, 0.0,
            t * x * x + c, t * x * y - s * z, t * x * z + s * y,
            t * x * y + s * z, t * y * y + c, t * y * z - s * x,
            t * x * z - s * y, t * y * z + s * x, t * z * z + c)


def _origin(joint: ChainJoint) -> Pose12:
    r = _rpy(*joint.rpy)
    return (*joint.xyz, *r[0], *r[1], *r[2])


def forward(chain: Chain, q: Sequence[float]) -> list[Pose12]:
    """The pose of every joint's child link in the base frame. The solver's own FK."""
    poses = []
    at: Pose12 = (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
    values = iter(q)
    for joint in chain.joints:
        at = compose(at, _origin(joint))
        if joint.type in ("revolute", "continuous"):
            at = compose(at, _axis_angle(joint.axis, next(values)))
        elif joint.type == "prismatic":
            n = math.sqrt(sum(v * v for v in joint.axis))
            d = next(values)
            at = compose(at, (*(v / n * d for v in joint.axis), 1.0, 0.0, 0.0, 0.0, 1.0, 0.0,
                              0.0, 0.0, 1.0))
        poses.append(at)
    return poses


def _error(at: Pose12, target: Pose12) -> list[float]:
    """Position error, then the rotation vector from at to target, both in the base frame."""
    dp = [target[i] - at[i] for i in range(3)]
    ra, rt = at[3:], target[3:]
    # R = Rt Ra^T
    r = [[sum(rt[i * 3 + k] * ra[j * 3 + k] for k in range(3)) for j in range(3)]
         for i in range(3)]
    cos = max(-1.0, min(1.0, (r[0][0] + r[1][1] + r[2][2] - 1) / 2))
    angle = math.acos(cos)
    v = [r[2][1] - r[1][2], r[0][2] - r[2][0], r[1][0] - r[0][1]]
    s = math.sin(angle)
    if s < 1e-9:
        if angle < 1e-6:
            dr = [x / 2 for x in v]
        else:  # a half turn: the axis from the diagonal
            axis = [math.sqrt(max(0.0, (r[i][i] + 1) / 2)) for i in range(3)]
            k = max(range(3), key=lambda i: axis[i])
            for i in range(3):
                if i != k and r[k][i] < 0:
                    axis[i] = -axis[i]
            dr = [a * angle for a in axis]
    else:
        dr = [x * angle / (2 * s) for x in v]
    return dp + dr


def jacobian(chain: Chain, q: Sequence[float], h: float = 1e-7) -> list[list[float]]:
    """6 x n, by central differences of the error to the current pose."""
    here = forward(chain, q)[-1]
    columns = []
    for i in range(len(q)):
        plus, minus = list(q), list(q)
        plus[i] += h
        minus[i] -= h
        a, b = _error(here, forward(chain, plus)[-1]), _error(here, forward(chain, minus)[-1])
        columns.append([(x - y) / (2 * h) for x, y in zip(a, b, strict=True)])
    return [[columns[j][i] for j in range(len(q))] for i in range(6)]


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        if abs(m[c][c]) < 1e-15:
            raise ZeroDivisionError
        for r in range(n):
            if r != c:
                f = m[r][c] / m[c][c]
                m[r] = [x - f * y for x, y in zip(m[r], m[c], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def _det(a: list[list[float]]) -> float:
    n, m, det = len(a), [row[:] for row in a], 1.0
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[p][c]) < 1e-300:
            return 0.0
        if p != c:
            m[c], m[p], det = m[p], m[c], -det
        det *= m[c][c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            m[r] = [x - f * y for x, y in zip(m[r], m[c], strict=True)]
    return det


def manipulability(chain: Chain, q: Sequence[float]) -> float:
    """Yoshikawa's sqrt(det(J Jt)): zero at a singularity, in the units of J."""
    j = jacobian(chain, q)
    jjt = [[sum(a * b for a, b in zip(r1, r2, strict=True)) for r2 in j] for r1 in j]
    return math.sqrt(max(0.0, _det(jjt)))


def _within(chain: Chain, q: Sequence[float]) -> bool:
    return all((j.lower is None or v >= j.lower - 1e-12) and (j.upper is None or v <= j.upper
                                                               + 1e-12)
               for j, v in zip(chain.movable, q, strict=True))


def _clamp(chain: Chain, q: list[float]) -> list[float]:
    return [min(max(v, j.lower if j.lower is not None else -math.inf),
                j.upper if j.upper is not None else math.inf)
            for j, v in zip(chain.movable, q, strict=True)]


def _seeds(chain: Chain, settings: Settings) -> list[list[float]]:
    rng = random.Random(settings.seed)
    out = [_clamp(chain, [0.0] * len(chain.movable))]
    for _ in range(settings.seeds - 1):
        out.append([rng.uniform(j.lower if j.lower is not None else -math.pi,
                                j.upper if j.upper is not None else math.pi)
                    for j in chain.movable])
    return out


def solve(chain: Chain, target: Pose12, settings: Settings, position_m: float,
          orientation_rad: float, clock: Callable[[], float] = time.monotonic
          ) -> tuple[Literal["solved", "timeout", "not_found"], list[float] | None, int]:
    """Damped least squares from each seed. The seed index of a solution, or of the last."""
    start = clock()
    for index, seed in enumerate(_seeds(chain, settings)):
        q = list(seed)
        for _ in range(settings.max_iterations):
            if clock() - start > settings.time_budget_s:
                return "timeout", None, index
            e = _error(forward(chain, q)[-1], target)
            if math.sqrt(sum(v * v for v in e[:3])) <= position_m / 10 and \
                    math.sqrt(sum(v * v for v in e[3:])) <= orientation_rad / 10:
                if _within(chain, q):
                    return "solved", q, index
                break
            j = jacobian(chain, q)
            n = len(q)
            jjt = [[sum(j[r][k] * j[c][k] for k in range(n)) + (settings.damping ** 2 if r == c
                                                                 else 0.0)
                    for c in range(6)] for r in range(6)]
            try:
                y = _solve(jjt, e)
            except ZeroDivisionError:
                break
            q = _clamp(chain, [q[k] + sum(j[r][k] * y[r] for r in range(6)) for k in range(n)])
    return "not_found", None, settings.seeds - 1


# Collisions -----------------------------------------------------------------------------------

class Box(Study):
    id: str
    min_xyz: tuple[float, float, float] = Field(description="Corner in world, m")
    max_xyz: tuple[float, float, float]


class CollisionBackend(Protocol):
    name: str

    def contacts(self, points: Sequence[tuple[float, float, float]]) -> list[str]:
        """The obstacles that the robot's segments through these points touch."""


class SegmentBoxes:
    """The robot as capsules of one radius between consecutive joint origins, the obstacles as
    boxes in world. A model, stated as such: a coarse stand-in for meshes."""

    def __init__(self, boxes: Sequence[Box], radius_m: float, samples: int = 8) -> None:
        self.boxes, self.radius, self.samples = list(boxes), radius_m, samples
        self.name = f"segment-boxes-1 (capsule radius {radius_m:g} m, {samples} samples/segment)"

    def contacts(self, points: Sequence[tuple[float, float, float]]) -> list[str]:
        hit = []
        for box in self.boxes:
            for a, b in zip(points, points[1:], strict=False):
                if any(_box_distance(box, tuple(a[i] + (b[i] - a[i]) * k / self.samples
                                                for i in range(3))) <= self.radius  # type: ignore[arg-type]
                       for k in range(self.samples + 1)):
                    hit.append(box.id)
                    break
        return hit


def _box_distance(box: Box, p: tuple[float, float, float]) -> float:
    return math.sqrt(sum(max(lo - v, 0.0, v - hi) ** 2
                         for v, lo, hi in zip(p, box.min_xyz, box.max_xyz, strict=True)))


# The study ------------------------------------------------------------------------------------

class Sample(Study):
    key: str
    base: str
    waypoint: str
    status: SampleStatus
    seed_index: int | None = None
    q: tuple[float, ...] | None = Field(default=None, description="Witness, rad or m")
    fk_position_residual_m: float | None = Field(default=None,
                                                 description="Independent FK to the target")
    fk_orientation_residual_rad: float | None = None
    joint_margin: float | None = Field(default=None, description="Smallest distance to a limit")
    manipulability: float | None = None
    near_singular: bool | None = None
    contacts: tuple[str, ...] = ()
    collision: CheckStatus = Field(description="pass: no contact at this state; unknown: no "
                                   "backend; not_run: no configuration")
    seconds: float = 0.0
    reason: str = ""


class Transition(Study):
    base: str
    start: str
    end: str
    status: CheckStatus = Field(description="pass: every sampled state clear. Not a path "
                                "guarantee")
    samples: int
    blocked_at: float | None = Field(default=None, description="Fraction of the way")
    contacts: tuple[str, ...] = ()


class Coverage(Study):
    base: str
    feasible: int
    total: int
    skipped: tuple[str, ...]
    worst_margin: float | None
    failing_waypoint: str | None
    cycle: CheckStatus = Field(description="pass: every waypoint feasible and every transition "
                               "sampled clear; never extrapolated from endpoints")
    path_planning: CheckStatus = "not_run"


class PoseStudy(Study):
    schema_: Literal["rdsa.pose-study"] = Field(default="rdsa.pose-study", alias="schema")
    version: str = VERSION
    arm: str
    chain: str = Field(description="Digest of the joints from base to flange")
    task_sha256: str
    settings: Settings
    collision_backend: str | None
    samples: tuple[Sample, ...]
    transitions: tuple[Transition, ...]
    coverage: tuple[Coverage, ...]
    reused: int = Field(description="Samples taken from the previous study, same key")
    solved: int
    limitations: tuple[str, ...]


LIMITATIONS = (
    "Feasible is reachability of that configuration under this model and these tolerances; it "
    "is not a motion plan.",
    "Collisions are observed only at sampled states with the stated backend; a clear sample says "
    "nothing about the space between samples.",
    "A seed policy can miss solutions: not_found and unresolved are unknown, not impossible.",
    "Payload, wrist load, speed, cycle time and the manufacturer's and commissioning review are "
    "outside this study.",
)


def _key(*parts: Any) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(parts, sort_keys=True, default=str)
                                      .encode()).hexdigest()[:24]


def _tolerances(task: PickPlaceTask, waypoint: str, settings: Settings) -> tuple[float, float]:
    si = to_si(task)
    w = next(w for w in si.waypoints if w.id == waypoint)
    t = w.tolerance
    return ((t.position if t and t.position else settings.position_tolerance_m),
            (t.orientation if t and t.orientation else settings.orientation_tolerance_rad))


def _reach_bound(chain: Chain) -> float:
    """No point beyond this distance from the first movable joint's origin is reachable."""
    first = next(i for i, j in enumerate(chain.joints) if j.type != "fixed")
    total = 0.0
    for j in chain.joints[first + 1:]:
        total += math.sqrt(sum(v * v for v in j.xyz))
        if j.type == "prismatic":
            total += max(abs(j.lower or 0.0), abs(j.upper or 0.0))
    return total


def study(task: PickPlaceTask, arm: str, urdf: str, base_link: str, flange_link: str,
          settings: Settings | None = None, collision: CollisionBackend | None = None,
          previous: PoseStudy | None = None, clock: Callable[[], float] = time.monotonic
          ) -> PoseStudy:
    """Every base and waypoint of the task for one arm."""
    from rdsa.export.kinematics import angle_between, joints_of, link_pose, quaternion

    settings = settings or Settings()
    chain = chain_of(urdf, base_link, flange_link)
    tree = joints_of(urdf)
    norm: Normalized = normalize(task)
    si = to_si(task)
    old = {s.key: s for s in (previous.samples if previous else ())}
    shoulder_index = next(i for i, j in enumerate(chain.joints) if j.type != "fixed")
    shoulder = forward(chain, [0.0] * len(chain.movable))[shoulder_index][:3]
    bound = _reach_bound(chain)
    backend = collision.name if collision else None
    samples: list[Sample] = []
    reused = solved = 0
    world_points: dict[tuple[str, str], list[tuple[float, float, float]]] = {}
    for b in si.bases:
        base = _full(b.pose)
        assert base is not None
        to_base = inverse(base)
        for w in si.waypoints:
            flange = norm.flange_in_world[w.id]
            target = compose(to_base, flange) if flange is not None else None
            key = _key(chain.digest, b.pose.model_dump(), target, settings.model_dump(), backend)
            if key in old:
                samples.append(old[key])
                reused += 1
                continue
            if target is None:
                samples.append(Sample(key=key, base=b.id, waypoint=w.id, status="skipped",
                                      collision="not_run", reason="needs " + ", ".join(
                                          norm.missing[w.id])))
                continue
            pos_tol, rot_tol = _tolerances(task, w.id, settings)
            distance = math.dist(target[:3], shoulder)
            if distance > bound + pos_tol:
                samples.append(Sample(key=key, base=b.id, waypoint=w.id, status="excluded",
                                      collision="not_run", reason=(
                                          f"{distance:.4f} m from the first joint, the chain "
                                          f"reaches at most {bound:.4f} m")))
                continue
            began = clock()
            outcome, q, seed = solve(chain, target, settings, pos_tol, rot_tol, clock)
            seconds = clock() - began
            solved += 1
            if q is None:
                samples.append(Sample(
                    key=key, base=b.id, waypoint=w.id, seed_index=seed, seconds=seconds,
                    status="unresolved" if outcome == "timeout" else "not_found",
                    collision="not_run", reason=(
                        f"the {settings.time_budget_s:g} s budget ran out" if outcome ==
                        "timeout" else f"{settings.seeds} seeds, no solution within limits")))
                continue
            values = {j.name: v for j, v in zip(chain.movable, q, strict=True)}
            check = link_pose(tree, flange_link, values, base=base_link)
            want = target
            want_q = quaternion(((want[3], want[4], want[5]), (want[6], want[7], want[8]),
                                 (want[9], want[10], want[11])))
            pos_res = math.dist(check.xyz, want[:3])
            rot_res = angle_between(check.quat, want_q)
            margin = min(min(v - j.lower, j.upper - v) for j, v in
                         zip(chain.movable, q, strict=True)
                         if j.lower is not None and j.upper is not None) if any(
                j.lower is not None for j in chain.movable) else None
            w_m = manipulability(chain, q)
            points = [tuple(p[:3]) for p in [(0.0, 0.0, 0.0)] + forward(chain, q)]
            world = [tuple(compose(base, (*p, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0))[:3])
                     for p in points]
            world_points[(b.id, w.id)] = world  # type: ignore[assignment]
            contacts = tuple(collision.contacts(world)) if collision else ()  # type: ignore[arg-type]
            valid = pos_res <= pos_tol and rot_res <= rot_tol
            status: SampleStatus = ("collision" if contacts else "feasible") if valid \
                else "not_found"
            samples.append(Sample(
                key=key, base=b.id, waypoint=w.id, status=status, seed_index=seed,
                q=tuple(q), fk_position_residual_m=pos_res, fk_orientation_residual_rad=rot_res,
                joint_margin=margin, manipulability=w_m,
                near_singular=w_m < settings.manipulability_floor, contacts=contacts,
                collision=("fail" if contacts else "pass") if collision else "unknown",
                seconds=seconds, reason="" if valid else (
                    f"independent FK is {pos_res:.2e} m, {rot_res:.2e} rad from the target")))

    transitions: list[Transition] = []
    coverage: list[Coverage] = []
    for b in si.bases:
        mine = [s for s in samples if s.base == b.id]
        base = _full(b.pose)
        for a, c in zip(mine, mine[1:], strict=False):
            if a.q is None or c.q is None:
                transitions.append(Transition(base=b.id, start=a.waypoint, end=c.waypoint,
                                              status="not_run", samples=0))
                continue
            steps = max(1, math.ceil(max(abs(x - y) for x, y in zip(a.q, c.q, strict=True))
                                     / settings.path_resolution_rad))
            if collision is None:
                transitions.append(Transition(base=b.id, start=a.waypoint, end=c.waypoint,
                                              status="unknown", samples=steps + 1))
                continue
            blocked: tuple[float, tuple[str, ...]] | None = None
            for k in range(steps + 1):
                q = [x + (y - x) * k / steps for x, y in zip(a.q, c.q, strict=True)]
                points = [(0.0, 0.0, 0.0)] + [tuple(p[:3]) for p in forward(chain, q)]
                world = [tuple(compose(base, (*p, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0,  # type: ignore[arg-type]
                                              1.0))[:3]) for p in points]
                hit = collision.contacts(world)  # type: ignore[arg-type]
                if hit:
                    blocked = (k / steps, tuple(hit))
                    break
            transitions.append(Transition(
                base=b.id, start=a.waypoint, end=c.waypoint,
                status="fail" if blocked else "pass", samples=steps + 1,
                blocked_at=blocked[0] if blocked else None,
                contacts=blocked[1] if blocked else ()))
        considered = [s for s in mine if s.status != "skipped"]
        feasible = [s for s in considered if s.status == "feasible"]
        failing = next((s for s in considered if s.status != "feasible"), None)
        margins = [s.joint_margin for s in feasible if s.joint_margin is not None]
        moves = [t for t in transitions if t.base == b.id]
        if any(s.status in ("excluded", "collision") for s in considered) or \
                any(t.status == "fail" for t in moves):
            cycle: CheckStatus = "fail"
        elif len(feasible) == len(mine) and mine and all(t.status == "pass" for t in moves):
            cycle = "pass"
        else:  # something unresolved, skipped or not checked for collisions
            cycle = "unknown"
        coverage.append(Coverage(
            base=b.id, feasible=len(feasible), total=len(considered),
            skipped=tuple(s.waypoint for s in mine if s.status == "skipped"),
            worst_margin=min(margins) if margins else None,
            failing_waypoint=failing.waypoint if failing else None, cycle=cycle))
    return PoseStudy(arm=arm, chain=chain.digest, task_sha256=norm.sha256, settings=settings,
                     collision_backend=backend, samples=tuple(samples),
                     transitions=tuple(transitions), coverage=tuple(coverage), reused=reused,
                     solved=solved, limitations=LIMITATIONS)
