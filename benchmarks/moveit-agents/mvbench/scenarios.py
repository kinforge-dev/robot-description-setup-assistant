"""Hidden test scenarios for gates 4-6 (#553), drawn from the case specification.

The specification itself is hidden (its seed comes from the secret key), so scenarios seeded
from its digest are hidden too. Every state's label comes from the ground truth's boxes
(`truth.py`), never from a URDF or from MoveIt:

- ``fk``: joint vectors within the limits; the judge compares MoveIt's TCP and flange poses.
- ``ik``: TCP poses of collision-free states; MoveIt must find joints that reach them.
- ``controls``: states that are clearly free (every gap at least ``FREE_GAP``) or clearly in
  collision (boxes overlap even when shrunk by ``DEEP``), with the workcell in the scene.
- ``plans``: joint goals, TCP pose goals, goals behind an extra obstacle, unreachable TCP poses
  and goals in collision. The last two must fail.

Scenario lists are prevalidated on the evaluator's reference delivery; ``freeze`` records which
ones the reference passed and the digest of the frozen list.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

import numpy as np

from . import geometry as g
from .truth import Truth

SCHEMA = "mvbench-scenarios-1"
FREE_GAP = 0.03  # m between any two boxes that may not touch, in a "free" state
DEEP = 0.01  # m: boxes still overlap when each is shrunk by this much
PROBE_M = 0.04  # m: edge of a probe cube
PROBE_SMALL_M = 0.02  # m: edge of the probe for a link too short for PROBE_M
PROBE_IN_M = 0.005  # m: how far its centre sits inside the link's surface
SPAN = 0.85  # fraction of each joint's range the draws use, centred
STEP = 0.04  # rad or m between the states checked along a straight joint move
COUNTS = {"fk": 100, "ik": 20, "free": 20, "colliding": 20, "joint": 20, "pose": 20,
          "obstacle": 10, "unreachable": 5, "blocked": 5}


def seed_of(spec: dict[str, Any]) -> int:
    text = json.dumps(spec, sort_keys=True, separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(b"mvbench-scenarios-1\0" + text.encode()).digest()[:8],
                          "big")


def world_boxes(spec: dict[str, Any]) -> list[g.Box]:
    return [g.Box(o["size_m"], g.pose(o["xyz_m"], [math.radians(v) for v in o["rpy_deg"]]),
                  o["name"]) for o in spec.get("workcell", {}).get("obstacles", [])]


class Labeller:
    """Collision labels of joint vectors from the ground truth's boxes."""

    def __init__(self, t: Truth, world: list[g.Box], seed: int = 0) -> None:
        self.t = t
        self.world = world
        self.adjacent = t.adjacent()
        self.close: set[frozenset[str]] = set()
        self.close = self._close_by_design(seed)

    def _close_by_design(self, seed: int, n: int = 200) -> set[frozenset[str]]:
        """Pairs that sit closer than FREE_GAP in most states by construction (two links
        apart along the chain, around a short link). For them "free" means not touching."""
        rng = np.random.default_rng(seed)
        lim = self.t.limits()
        near: dict[frozenset[str], int] = {}
        home = self.t.home()
        for _ in range(n):
            q = dict(home)
            q.update({j: float(rng.uniform(v["lower"], v["upper"])) for j, v in lim.items()
                      if j != "finger_left_joint"})
            for la, lb in set(self._pairs(q, [], FREE_GAP / 2, robot_only=True)):
                key = frozenset((la, lb))
                near[key] = near.get(key, 0) + 1
        return {k for k, c in near.items() if c >= n // 2}

    def _pairs(self, q: dict[str, float], extra: list[g.Box], margin: float,
               robot_only: bool = False):
        boxes = self.t.boxes(q)
        for i, (la, a) in enumerate(boxes):
            for lb, b in boxes[i + 1:]:
                key = frozenset((la, lb))
                if la == lb or key in self.adjacent:
                    continue
                m = min(margin, 0.0) if key in self.close else margin
                if g.boxes_overlap(a, b, m):
                    yield la, lb
            if robot_only:
                continue
            for o in [*self.world, *extra]:
                if g.boxes_overlap(a, o, margin):
                    yield la, o.name

    def free(self, q: dict[str, float], extra: list[g.Box] = ()) -> bool:
        return next(self._pairs(q, list(extra), FREE_GAP / 2), None) is None

    def deep(self, q: dict[str, float], extra: list[g.Box] = ()) -> list[tuple[str, str]]:
        return list(self._pairs(q, list(extra), -DEEP))

    def touching(self, q: dict[str, float], extra: list[g.Box] = (),
                 margin: float = 0.0, exact: bool = False) -> list[tuple[str, str]]:
        """Pairs that overlap at q. exact: also the pairs close by design, with the margin."""
        if not exact:
            return list(self._pairs(q, list(extra), margin))
        close, self.close = self.close, set()
        try:
            return list(self._pairs(q, list(extra), margin))
        finally:
            self.close = close


def _vec(q: dict[str, float]) -> dict[str, float]:
    return {k: round(float(v), 9) for k, v in q.items()}


def _pose(m: np.ndarray) -> dict[str, list[float]]:
    return {"xyz": [round(float(v), 9) for v in m[:3, 3]],
            "quat": [round(float(v), 12) for v in g.quat(m)]}


def _probe_cube(t: Truth, lab: Labeller, home: dict[str, float], link: str,
                grid_half: float = 0.3) -> g.Box | None:
    """A 40 mm cube across the outer surface of one of link's boxes at home: 25 mm of it in the
    link (deep contact, DEEP), 15 mm out, at least 2.5 mm from everything else. Failing that,
    a 20 mm cube 15 mm in, or a cube around a thin link. Across the
    surface, not buried inside: a mesh collides only where its triangles cross the cube, so a
    cube deep inside a correct collision mesh reads as free in MoveIt."""
    mine = [b for lk, b in t.boxes(home) if lk == link]
    others = [b for lk, b in t.boxes(home) if lk != link] + lab.world
    grid = np.linspace(-grid_half, grid_half, 7)
    # the 40 mm cube first; the 20 mm one for a link sandwiched between others (an adapter)
    for edge, thinnest in ((PROBE_M, 0.03), (PROBE_SMALL_M, 0.025)):
        for i, b in enumerate(mine):
            if min(b.size) <= thinnest:
                continue
            rest = mine[:i] + mine[i + 1:]
            for axis in range(3):
                for sign in (1.0, -1.0):
                    u, v = [a for a in range(3) if a != axis]
                    for fu in grid:
                        for fv in grid:
                            local = np.zeros(3)
                            local[axis] = sign * (b.size[axis] / 2 - PROBE_IN_M)
                            local[u], local[v] = fu * b.size[u], fv * b.size[v]
                            centre = b.pose[:3, :3] @ local + b.pose[:3, 3]
                            cube = g.Box([edge] * 3, g.trans(*centre), f"probe_{link}")
                            # a face inside another box of the same link is no outer surface
                            if any(g.boxes_overlap(cube, o, 0.0025) for o in rest + others):
                                continue
                            return cube
    # a link too thin for that (a finger, a small adapter): a cube around it, so that its
    # sides cross the cube; at least 5 mm of cube on each side of the thin dimensions
    for b in mine:
        if sorted(b.size)[1] > PROBE_M - 0.01:
            continue
        for f in np.linspace(-grid_half, grid_half, 5):
            local = np.zeros(3)
            long = int(np.argmax(b.size))
            local[long] = f * b.size[long]
            centre = b.pose[:3, :3] @ local + b.pose[:3, 3]
            cube = g.Box([PROBE_M] * 3, g.trans(*centre), f"probe_{link}")
            if not any(g.boxes_overlap(cube, o, 0.0025) for o in others):
                return cube
    return None


def generate(spec: dict[str, Any], counts: dict[str, int] | None = None) -> dict[str, Any]:
    if spec["level"] not in ("L2", "L3", "L4", "L5"):
        raise ValueError("scenarios cover the generated robots, L2-L5")
    n = dict(COUNTS, **(counts or {}))
    t = Truth(spec)
    rng = np.random.default_rng(seed_of(spec))
    lab = Labeller(t, world_boxes(spec), seed_of(spec) ^ 1)
    lim = t.limits()
    home = t.home()
    moving = [j for j in t.joints() if j != "finger_left_joint"]

    def draw() -> dict[str, float]:
        q = dict(home)
        for j in moving:
            lo, hi = lim[j]["lower"], lim[j]["upper"]
            mid, half = (lo + hi) / 2, (hi - lo) / 2 * SPAN
            q[j] = float(rng.uniform(mid - half, mid + half))
        return q

    def segment_free(a: dict[str, float], b: dict[str, float], extra=()) -> bool:
        span = max(abs(b[j] - a[j]) for j in moving)
        n_steps = max(1, int(math.ceil(span / STEP)))
        return not any(lab.touching({j: a[j] + s / n_steps * (b[j] - a[j]) for j in a},
                                    list(extra), 0.0, exact=True)
                       for s in range(1, n_steps + 1))

    # goals must be reachable from home: the states form a tree whose edges are straight
    # joint-space moves that the ground truth finds free, so a plan exists for each of them
    reached = [dict(home)]

    def draw_free(extra=()) -> dict[str, float]:
        for _ in range(20000):
            q = draw()
            if not lab.free(q, extra):
                continue
            near = sorted(reached, key=lambda r: max(abs(r[j] - q[j]) for j in moving))[:4]
            if any(segment_free(r, q) for r in near):
                reached.append(q)
                return q
        raise RuntimeError("no free state reachable from home found")

    out: dict[str, Any] = {"schema": SCHEMA, "robot": spec["robot_name"], "level": spec["level"],
                           "moving_joints": moving, "home": _vec(home),
                           "world": [o.to_dict() for o in lab.world],
                           "close_by_design": sorted("|".join(sorted(p)) for p in lab.close)}
    out["fk"] = [_vec(draw()) for _ in range(n["fk"])]
    out["ik"] = []
    for _ in range(n["ik"]):
        q = draw_free()
        out["ik"].append({"pose": _pose(t.link_frames(q)["tcp"]), "from": _vec(q)})
    controls = [{"q": _vec(draw_free()), "expect_valid": True} for _ in range(n["free"])]
    # colliding states: first one for every link, in which only that link touches anything,
    # so that a link without collision geometry makes its state free. A probe cube across
    # the link's surface, at home or another free state, is such a state by construction;
    # then random colliding states
    hits = 0
    # every link gets its own, whatever n["colliding"] says: n counts the random ones
    for link in sorted(spec.get("bodies", {})):
        for k in range(40):
            q = home if k == 0 else draw_free()
            cube = _probe_cube(t, lab, q, link, 0.3 if k == 0 else 0.45)
            if cube is not None:
                controls.append({"q": _vec(q), "expect_valid": False, "link": link,
                                 "obstacle": cube.to_dict(), "pairs": [f"{link}|{cube.name}"]})
                hits += 1
                break
        else:
            # too small for a probe (a finger): a state where only this link touches anything
            for _ in range(5000):
                q = draw()
                deep = [p for p in lab.deep(q) if link in p]
                if deep and all(link in p for p in lab.touching(q)):
                    controls.append({"q": _vec(q), "expect_valid": False, "link": link,
                                     "pairs": sorted({"|".join(sorted(p)) for p in deep})})
                    hits += 1
                    break
    # a link enclosed by its neighbours (a short link_6) can get no state of its own: the
    # scenario file says so, and gate 5 cannot see that link's collision geometry missing
    out["uncovered_links"] = sorted(set(spec.get("bodies", {})) -
                                    {c["link"] for c in controls if c.get("link")})
    # random colliding states, a quarter of them at least the robot against itself
    robot = set(spec.get("bodies", {}))
    selfs = hits = 0
    for k in range(50000):
        if hits >= n["colliding"]:
            break
        q = draw()
        deep = lab.deep(q)
        own = any(set(p) <= robot for p in deep)
        if deep and (own or k >= 40000 or selfs >= n["colliding"] // 4 or
                     n["colliding"] - hits > n["colliding"] // 4 - selfs):
            controls.append({"q": _vec(q), "expect_valid": False,
                             "pairs": sorted({"|".join(sorted(p)) for p in deep})})
            hits += 1
            selfs += own
    out["controls"] = controls
    plans = []
    for k in range(n["joint"]):
        plans.append({"id": f"joint-{k}", "kind": "joint", "start": _vec(home),
                      "goal": _vec(draw_free()), "must_succeed": True})
    for k in range(n["pose"]):
        q = draw_free()
        plans.append({"id": f"pose-{k}", "kind": "pose", "start": _vec(home),
                      "pose": _pose(t.link_frames(q)["tcp"]), "from": _vec(q),
                      "must_succeed": True})
    made = 0
    for _ in range(5000):
        if made == n["obstacle"]:
            break
        a, b = draw_free(), draw_free()
        steps = [{j: a[j] + s * (b[j] - a[j]) for j in a} for s in np.linspace(0, 1, 41)]
        mid = t.link_frames(steps[20])["tcp"][:3, 3]
        box = g.Box([0.12, 0.12, 0.12], g.trans(*mid), f"obstacle_{made}")
        if not (lab.free(a, [box]) and lab.free(b, [box])):
            continue
        # a straight joint move must hit it, so that the planner has to go round
        if not any(lab.touching(q, [box]) for q in steps):
            continue
        plans.append({"id": f"obstacle-{made}", "kind": "joint", "start": _vec(a),
                      "goal": _vec(b), "obstacle": box.to_dict(), "must_succeed": True})
        made += 1
    reach = max(float(np.linalg.norm(t.link_frames(draw())["tcp"][:3, 3] -
                                     t.base_frame(draw())[:3, 3])) for _ in range(500))
    base = t.base_frame(home)[:3, 3]
    for k in range(n["unreachable"]):
        d = rng.normal(size=3)
        d[2] = abs(d[2]) + 1.5
        d /= np.linalg.norm(d)
        far = g.trans(*(base + d * reach * 1.6))
        plans.append({"id": f"unreachable-{k}", "kind": "pose", "start": _vec(home),
                      "pose": _pose(far), "must_succeed": False})
    made = 0
    for _ in range(50000):
        if made == n["blocked"]:
            break
        q = draw()
        deep = lab.deep(q)
        if any(p[1] in {o.name for o in lab.world} for p in deep):
            plans.append({"id": f"blocked-{made}", "kind": "joint", "start": _vec(home),
                          "goal": _vec(q), "must_succeed": False,
                          "pairs": sorted({"|".join(p) for p in deep})})
            made += 1
    out["plans"] = plans
    out["counts"] = {"fk": len(out["fk"]), "ik": len(out["ik"]),
                     "controls": len(controls), **{
                         kind: sum(1 for p in plans if p["id"].startswith(kind))
                         for kind in ("joint", "pose", "obstacle", "unreachable", "blocked")}}
    return out


def digest(scen: dict[str, Any]) -> str:
    body = {k: v for k, v in scen.items() if k not in ("digest", "reference")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def freeze(scen: dict[str, Any], verdict: dict[str, Any]) -> dict[str, Any]:
    """Drop the scenarios the reference delivery failed and record them; adds the digest.

    A scenario that the evaluator's own reference misses says nothing about a submission, so
    it is not used. What was dropped, and why, stays in the file for the report.
    """
    failed: dict[str, str] = {}
    for gate_id in ("4", "6"):
        for c in verdict.get("gates", {}).get(gate_id, {}).get("checks", []):
            for f in c.get("failures", []):
                key, _, why = f.partition(": ")
                failed[f"{c['id']}:{key}"] = why
    out = dict(scen)
    out["ik"] = [p for k, p in enumerate(scen["ik"]) if f"ik:pose {k}" not in failed]
    out["plans"] = [p for p in scen["plans"]
                    if f"{p['id'].rsplit('-', 1)[0]}:{p['id']}" not in failed]
    hard = [k for k in failed if not k.startswith(("ik:", "joint:", "pose:", "obstacle:"))]
    out["reference"] = {"dropped": failed, "blocking": hard,
                        "gates": {k: v["status"] for k, v in verdict.get("gates", {}).items()}}
    out["counts"] = {"fk": len(out["fk"]), "ik": len(out["ik"]),
                     "controls": len(out["controls"]), **{
                         kind: sum(1 for p in out["plans"] if p["id"].startswith(kind))
                         for kind in ("joint", "pose", "obstacle", "unreachable", "blocked")}}
    out["digest"] = digest(out)
    return out


# the part is released this far above the table: resting on it exactly is a contact that makes
# MoveIt refuse the last step of the descent
RELEASE_M = 0.002
TOUCH_LINKS = ["palm", "finger_left", "finger_right", "pad_left", "pad_right"]


def _grasp_pose(xyz: list[float], yaw: float) -> dict[str, list[float]]:
    """TCP pose for a top-down grasp: TCP z points down, the jaws close along the part's x."""
    c, s = math.cos(yaw), math.sin(yaw)
    m = np.eye(4)
    m[:3, 0] = [-s, c, 0.0]
    m[:3, 1] = [c, s, 0.0]
    m[:3, 2] = [0.0, 0.0, -1.0]
    m[:3, 3] = xyz
    return _pose(m)


def execution(spec: dict[str, Any], scen: dict[str, Any]) -> dict[str, Any]:
    """What gates 7 and 8 ask the robot to do, in world coordinates."""
    moving = scen["moving_joints"]
    home = {j: scen["home"][j] for j in moving}
    goals = [{j: p["goal"][j] for j in moving} for p in scen["plans"]
             if p["id"].startswith("joint-")][:2]
    wc = spec["workcell"]
    obj = wc["object"]
    gr = spec["gripper"]
    pick, place = wc["pick"], wc["place"]
    yaw_pick, yaw_place = math.radians(pick["yaw_deg"]), math.radians(place["yaw_deg"])

    def up(p: dict, dz: float) -> dict:
        return {"xyz": [p["xyz"][0], p["xyz"][1], p["xyz"][2] + dz], "quat": p["quat"]}

    grasp = _grasp_pose(pick["xyz_m"], yaw_pick)
    put = _grasp_pose([*place["xyz_m"][:2], place["xyz_m"][2] + RELEASE_M], yaw_place)
    grip = obj["size_m"][0] / 2 - gr["closed_gap_m"] / 2
    part = {"name": obj["name"], "size_m": obj["size_m"], "xyz_m": pick["xyz_m"],
            "rpy_rad": [0.0, 0.0, yaw_pick]}
    return {"home": home, "joint_goals": [*goals, goals[0]] if goals else [],
            "world": scen["world"],
            "pick_place": {"part": part, "grip": {"finger_left_joint": round(grip, 9)},
                           "pre_grasp": up(grasp, wc["approach_m"]), "grasp": grasp,
                           "lifted": up(grasp, wc["lift_m"]), "pre_place": up(put, wc["lift_m"]),
                           "place": put, "retreat": up(put, wc["approach_m"]),
                           "attach_link": "palm", "touch_links": TOUCH_LINKS}}
