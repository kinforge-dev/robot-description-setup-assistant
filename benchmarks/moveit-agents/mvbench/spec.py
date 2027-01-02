"""The engineering specification of one case instance, generated from a secret key.

    spec = generate(level, instance, key)

A specification is plain JSON: the robot in engineering terms (DH table, joint directions and
limits, bodies made of boxes with their mass properties and the frame each mesh is drawn in,
flange, gripper, TCP, pedestal, rail), the workcell and the home configuration. The agent's
inputs are written from it (inputs.py), and the evaluator's ground truth is computed from it
(truth.py). It never holds a URDF.

The seed of an instance is HMAC-SHA256(key, "m1/<level>/<instance>/<attempt>"). The key of the
trials is kept outside the repository; CI uses PUBLIC_TEST_KEY, whose instances are never used
for trials. A candidate that fails a sanity check (home in collision, workcell out of reach) is
discarded and the next attempt is drawn, so the result is still a function of key and id.
"""
from __future__ import annotations

import hashlib
import hmac
import math
from typing import Any

import numpy as np

from . import geometry as g
from .truth import Truth

SCHEMA = "mvbench-spec-1"
CASE_SET = "m1"
LEVELS = ("L1", "L2", "L3", "L4", "L5")
PUBLIC_TEST_KEY = b"mvbench public test key: never use its instances for trials"
DENSITY = 1800.0  # kg/m^3: cast shells, lighter than solid aluminium
D = math.radians


def seed_of(key: bytes, level: str, instance: int, attempt: int) -> bytes:
    return hmac.new(key, f"{CASE_SET}/{level}/{instance}/{attempt}".encode(),
                    hashlib.sha256).digest()


def key_id(key: bytes) -> str:
    """A public name of a key: its instances can be matched to it without revealing it."""
    return hashlib.sha256(b"mvbench key id:" + key).hexdigest()[:16]


class Rng:
    def __init__(self, seed: bytes) -> None:
        self.r = np.random.default_rng(int.from_bytes(seed, "big"))

    def u(self, lo: float, hi: float, step: float = 0.0) -> float:
        v = float(self.r.uniform(lo, hi))
        return round(round(v / step) * step, 10) if step else v

    def i(self, lo: int, hi: int) -> int:
        return int(self.r.integers(lo, hi + 1))

    def choice(self, items: list[Any]) -> Any:
        return items[int(self.r.integers(0, len(items)))]

    def sample(self, items: list[Any], n: int) -> list[Any]:
        idx = self.r.permutation(len(items))[:n]
        return [items[int(i)] for i in sorted(idx)]


def _frame(xyz, rpy_deg) -> dict[str, list[float]]:
    return {"xyz_m": [round(float(v), 6) for v in xyz],
            "rpy_deg": [round(float(v), 4) for v in rpy_deg]}


def _frame_matrix(f: dict[str, list[float]]) -> np.ndarray:
    return g.pose(f["xyz_m"], [math.radians(v) for v in f["rpy_deg"]])


# --- the arm ------------------------------------------------------------------------------

def _arm(rng: Rng, level: int) -> dict[str, Any]:
    """A six-axis arm with an offset shoulder and a spherical wrist, in millimetres and degrees
    rounded to the precision a datasheet gives (0.1 mm, 0.01 deg)."""
    scale = rng.u(0.8, 1.35)
    a1 = rng.u(0.06, 0.22, 0.0005) * scale
    d1 = rng.u(0.36, 0.56, 0.0005) * scale
    a2 = rng.u(0.48, 0.82, 0.0005) * scale
    a3 = rng.u(0.02, 0.16, 0.0005) * scale
    d4 = rng.u(0.46, 0.80, 0.0005) * scale
    d6 = rng.u(0.085, 0.14, 0.0005) * scale
    mm = lambda v: round(v * 1000, 1) / 1000  # noqa: E731
    a1, d1, a2, a3, d4, d6 = map(mm, (a1, d1, a2, a3, d4, d6))
    modified = level >= 3
    if not modified:  # standard DH (Denavit-Hartenberg), link i in DH frame i
        rows = [(a1, -90, d1, 0), (a2, 0, 0, -90), (a3, -90, 0, 0), (0, 90, d4, 0),
                (0, -90, 0, 0), (0, 0, d6, 180)]
        flange_offset = 0.0
    else:  # modified DH (Craig): a_{i-1}, alpha_{i-1}, d_i, theta offset
        rows = [(0, 0, d1, 0), (a1, -90, 0, -90), (a2, 0, 0, 0), (a3, -90, d4, 0),
                (0, 90, 0, 0), (0, -90, 0, 180)]
        flange_offset = d6
    directions = [1] * 6
    if level >= 3:  # some joints count positive clockwise, as the datasheet says
        for j in rng.sample([1, 3, 5], 2):
            directions[j] = -1
    lower_upper = [
        (-rng.u(165, 185, 5), rng.u(165, 185, 5)),
        (-rng.u(75, 100, 5), rng.u(125, 150, 5)),
        (-rng.u(120, 160, 5), rng.u(60, 80, 5)),
        (-rng.u(185, 350, 5), rng.u(185, 350, 5)),
        (-rng.u(115, 130, 5), rng.u(115, 130, 5)),
        (-rng.u(350, 360, 5), rng.u(350, 360, 5)),
    ]
    joints = []
    for i, (row, (lo, hi)) in enumerate(zip(rows, lower_upper, strict=True)):
        vel = rng.u(90, 160, 5) if i < 3 else rng.u(180, 300, 5)
        acc = round(vel * rng.u(2.5, 4.0), -1)
        eff = round(rng.u(300, 900, 10) * scale ** 3, -1) if i < 3 else round(rng.u(40, 150, 5), -1)
        joints.append({"name": f"j{i + 1}", "type": "revolute", "a_m": row[0],
                       "alpha_deg": row[1], "d_m": row[2], "theta_offset_deg": row[3],
                       "direction": directions[i], "lower_deg": lo, "upper_deg": hi,
                       "velocity_deg_s": vel, "acceleration_deg_s2": acc, "effort_nm": eff})
    flange_turn = rng.choice([0.0, 30.0, 45.0, 90.0]) if level >= 2 else 0.0
    return {"convention": "modified" if modified else "standard", "joints": joints,
            "flange": _frame((0, 0, flange_offset), (0, 0, flange_turn)),
            "scale": round(scale, 4)}


def _gripper(rng: Rng, level: int) -> dict[str, Any]:
    palm = [rng.u(0.07, 0.10, 0.001), rng.u(0.13, 0.18, 0.001), rng.u(0.05, 0.075, 0.001)]
    finger = [rng.u(0.018, 0.026, 0.001), rng.u(0.012, 0.018, 0.001), rng.u(0.07, 0.10, 0.001)]
    closed_gap = rng.u(0.004, 0.012, 0.001)
    stroke = rng.u(0.03, 0.045, 0.001)  # per jaw
    pad_inset = round(finger[2] * 0.15, 3)
    adapter = None
    if level >= 3:  # an angled adapter plate: the TCP is offset and tilted from the flange
        adapter = {"size_m": [0.11, 0.11, 0.03],
                   "mount": _frame((rng.u(0.008, 0.02, 0.001), 0, 0.015),
                                   (0, rng.u(12, 25, 1), rng.u(-40, 40, 5)))}
    mimic = {"multiplier": -1.0 if level >= 3 else 1.0}
    return {"palm_size_m": palm, "finger_size_m": finger, "closed_gap_m": closed_gap,
            "stroke_per_jaw_m": stroke, "pad_inset_m": pad_inset, "adapter": adapter,
            "velocity_m_s": rng.u(0.05, 0.12, 0.01), "acceleration_m_s2": rng.u(0.3, 0.8, 0.1),
            "effort_n": rng.u(100, 235, 5), "mimic": mimic}


def _mount(rng: Rng, level: int, arm_scale: float) -> dict[str, Any]:
    pedestal = [rng.u(0.45, 0.7, 0.01), rng.u(0.45, 0.7, 0.01), rng.u(0.35, 0.8, 0.05)]
    mount = {"pedestal_size_m": pedestal, "pedestal_xyz_m": [0.0, 0.0, 0.0],
             "base_yaw_deg": rng.choice([0.0, 90.0, 180.0, -90.0]) if level >= 3 else 0.0,
             "rail": None}
    if level >= 4:
        mount["rail"] = {"length_m": rng.u(2.0, 3.5, 0.1), "axis": "x",
                         "rail_size_m": [0.0, 0.5, 0.15], "carriage_size_m": [0.7, 0.6, 0.08],
                         "velocity_m_s": rng.u(1.0, 2.0, 0.1),
                         "acceleration_m_s2": rng.u(2.0, 4.0, 0.5), "effort_n": 4000.0}
        mount["rail"]["rail_size_m"][0] = mount["rail"]["length_m"] + 0.8
    return mount


# --- bodies --------------------------------------------------------------------------------

def _arm_bodies(truth: Truth, spec: dict[str, Any]) -> dict[str, list[g.Box]]:
    """Boxes of each arm link, in its own frame, built from where its joints are at zero.

    Link i runs along joint axis i by d_i, then along the common normal to axis i+1, in both
    conventions. Shoulder, elbow and wrist get a block on their joint; the other links start
    half a parent's width past their joint, so that links two apart do not touch at zero."""
    arm = spec["arm"]
    s = arm["scale"]
    widths = [0.24 * s, 0.20 * s, 0.17 * s, 0.13 * s, 0.11 * s, 0.09 * s, 0.075 * s]
    frames = truth.arm_frames({})
    dh = [frames[f"dh_{i}"] for i in range(7)]
    joints = arm["joints"]
    standard = arm["convention"] == "standard"
    pts = lambda m: m[:3, 3].copy()  # noqa: E731

    def path(i: int) -> list[np.ndarray]:
        j = joints[i - 1]
        if standard:
            start = pts(dh[i - 1])
            return [start, start + dh[i - 1][:3, 2] * j["d_m"], pts(dh[i])]
        o = pts(dh[i])
        start = o - dh[i][:3, 2] * j["d_m"]
        if i < 6:
            nxt = joints[i]
            end = pts(dh[i] @ g.rot_x(D(nxt["alpha_deg"])) @ g.trans(nxt["a_m"], 0, 0))
        else:
            end = pts(frames["flange"])
        return [start, o, end]

    base_h = 0.35 * joints[0]["d_m"]
    bodies: dict[str, list[g.Box]] = {
        "base_link": [g.box_along((0, 0, 0), (0, 0, base_h), widths[0] * 1.2, "base",
                                  before=0.0, after=0.0)]}
    wrist = path(5)[0]
    for i in range(1, 7):
        link, w = f"link_{i}", widths[i]
        points = path(i)
        boxes = []
        if i in (3, 5):  # elbow and wrist blocks
            boxes.append(g.Box((w, w, w), g.trans(*points[0]) @ np.eye(4), f"{link}_block"))
        first = True
        for k, (a, b) in enumerate(zip(points, points[1:], strict=False)):
            if np.linalg.norm(b - a) < 1e-6:
                continue
            before = 0.0
            if first:
                if i == 1:
                    before = -base_h
                elif i in (4, 6):
                    before = -(max(widths[i - 1], widths[i - 2]) / 2 + 0.015)
            after = 0.0 if np.linalg.norm(b - wrist) < 1e-6 else w / 2
            boxes.append(g.box_along(a, b, w, f"{link}_{k}", before, after))
            first = False
        if not boxes:
            boxes.append(g.Box((w, w, w), g.trans(*points[0]), f"{link}_block"))
        to_link = np.linalg.inv(dh[i])
        bodies[link] = [bx.moved(to_link) for bx in boxes]
    fl = np.linalg.inv(dh[6]) @ frames["flange"]
    bodies["link_6"].append(g.Box((widths[6] * 1.1, widths[6] * 1.1, 0.012),
                                  fl @ g.trans(0, 0, -0.006), "flange_plate"))
    return bodies


def _gripper_bodies(spec: dict[str, Any]) -> dict[str, list[g.Box]]:
    gr = spec["gripper"]
    px, py, pz = gr["palm_size_m"]
    fx, fy, fz = gr["finger_size_m"]
    out: dict[str, list[g.Box]] = {}
    if gr["adapter"]:
        ax, ay, az = gr["adapter"]["size_m"]
        out["adapter"] = [g.Box((ax, ay, az), g.trans(0, 0, -az / 2), "adapter")]
    out["palm"] = [g.Box((px, py, pz), g.trans(0, 0, pz / 2), "palm")]
    # finger frame: at the finger's root, inner face at y = 0, pointing +z
    out["finger_left"] = [g.Box((fx, fy, fz), g.trans(0, fy / 2, fz / 2), "finger_left")]
    out["finger_right"] = [g.Box((fx, fy, fz), g.trans(0, -fy / 2, fz / 2), "finger_right")]
    return out


def _mount_bodies(spec: dict[str, Any]) -> dict[str, list[g.Box]]:
    m = spec["mount"]
    x, y, z = m["pedestal_size_m"]
    out = {"pedestal": [g.Box((x, y, z), g.trans(0, 0, z / 2), "pedestal")]}
    if m["rail"]:
        r = m["rail"]
        rx, ry, rz = r["rail_size_m"]
        cx, cy, cz = r["carriage_size_m"]
        out["rail"] = [g.Box((rx, ry, rz), g.trans(r["length_m"] / 2, 0, rz / 2), "rail")]
        out["carriage"] = [g.Box((cx, cy, cz), g.trans(0, 0, cz / 2), "carriage")]
    return out


def _drawing_frames(rng: Rng, level: int, links: list[str]) -> dict[str, dict[str, Any]]:
    """Per link: the file format, the unit and the frame its mesh is drawn in."""
    out = {}
    for n, link in enumerate(links):
        if level <= 2:
            fmt = ["stl", "obj", "dae"][n % 3]
            unit = "m" if fmt == "dae" else "mm"
            frame = _frame((0, 0, 0), (0, 0, 0))
        else:
            fmt = rng.choice(["stl", "obj", "dae"])
            units = ["mm", "m", "inch"] if fmt != "stl" else ["mm", "inch"]
            unit = rng.choice(units)
            turn = rng.choice([(0, 0, 0), (90, 0, 0), (-90, 0, 0), (0, 90, 0), (0, 0, 90),
                               (90, 0, 90), (180, 0, 0)])
            shift = tuple(rng.u(-0.05, 0.05, 0.001) for _ in range(3))
            frame = _frame(shift, turn)
        out[link] = {"format": fmt, "unit": unit, "drawing_frame": frame}
    return out


def _mass(boxes: list[g.Box], drawing: np.ndarray) -> dict[str, Any]:
    """Mass properties in the drawing frame, rounded as a datasheet gives them."""
    inv = np.linalg.inv(drawing)
    mass, com, inertia = g.mass_properties([b.moved(inv) for b in boxes], DENSITY)
    big = float(np.max(np.abs(inertia)))

    def sig(v: float) -> float:  # six significant digits, float noise dropped
        return 0.0 if abs(v) < 1e-12 * max(big, mass) else float(f"{float(v):.6g}") + 0.0

    return {"mass_kg": sig(mass), "com_m": [round(float(v), 6) + 0.0 for v in com],
            "inertia_kg_m2": [[sig(v) for v in row] for row in inertia]}


# --- workcell -----------------------------------------------------------------------------

def _workcell(rng: Rng, spec: dict[str, Any], truth: Truth) -> dict[str, Any]:
    arm = spec["arm"]["joints"]
    reach = abs(arm[1]["a_m"]) + abs(arm[3]["d_m"]) if spec["arm"]["convention"] == "standard" \
        else abs(arm[2]["a_m"]) + abs(arm[3]["d_m"])
    base = truth.mount_top()
    top = base[2] + rng.u(-0.15, 0.05, 0.01)
    edge = base[0] + spec["mount"]["pedestal_size_m"][0] / 2 + rng.u(0.12, 0.2, 0.01)
    x0 = max(edge + 0.2 * reach, base[0] + rng.u(0.45, 0.55, 0.01) * reach)
    depth = 0.5 * reach
    table = {"name": "table", "size_m": [round(depth, 3), round(1.4 * reach, 3), 0.04],
             "xyz_m": [round(edge + depth / 2, 4), base[1], round(top - 0.02, 4)],
             "rpy_deg": [0, 0, 0]}
    obj_size = [rng.u(0.03, 0.05, 0.005), rng.u(0.03, 0.05, 0.005), rng.u(0.06, 0.1, 0.01)]
    y = rng.u(0.3, 0.42, 0.01) * reach
    pick = [x0 + 0.1 * reach, base[1] + y, top + obj_size[2] / 2]
    place = [x0 + 0.1 * reach, base[1] - y, top + obj_size[2] / 2]
    wall = {"name": "wall", "size_m": [round(0.35 * reach, 3), 0.03, rng.u(0.2, 0.3, 0.01)],
            "xyz_m": [round(x0 + 0.1 * reach, 4), base[1], 0], "rpy_deg": [0, 0, 0]}
    wall["xyz_m"][2] = top + wall["size_m"][2] / 2
    post = {"name": "post", "size_m": [0.08, 0.08, round(0.9 * reach, 3)],
            "xyz_m": [round(base[0] - 0.45 * reach, 4),
                      round(base[1] + rng.choice([-1, 1]) * 0.5 * reach, 4),
                      round(0.45 * reach, 4)], "rpy_deg": [0, 0, 0]}
    return {"frame": "world", "obstacles": [table, wall, post],
            "object": {"name": "part", "size_m": obj_size, "mass_kg": round(
                2700 * obj_size[0] * obj_size[1] * obj_size[2], 3)},
            "pick": {"xyz_m": [round(v, 4) for v in pick], "yaw_deg": 0.0},
            "place": {"xyz_m": [round(v, 4) for v in place], "yaw_deg": rng.choice([0.0, 90.0])},
            "approach_m": 0.1, "lift_m": 0.15,
            "grasp": "top-down, jaws across the part's x side"}


# --- defects of L5 -------------------------------------------------------------------------

DEFECT_KINDS = ("missing_inertia", "contradict_length", "implausible_velocity",
                "missing_acceleration", "contradict_mesh_unit")


def _defects(rng: Rng, spec: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for kind in rng.sample(list(DEFECT_KINDS), 3):
        if kind == "missing_inertia":
            link = rng.choice(["link_2", "link_3", "link_4"])
            out.append({"kind": kind, "field": f"{link}.inertia", "class": "missing"})
        elif kind == "contradict_length":
            out.append({"kind": kind, "field": "j4.d", "class": "contradictory",
                        "drawing_delta_m": rng.choice([0.025, -0.03, 0.04])})
        elif kind == "implausible_velocity":
            out.append({"kind": kind, "field": "j6.velocity", "class": "implausible",
                        "factor": 12})
        elif kind == "missing_acceleration":
            j = rng.choice(["j2", "j3", "j5"])
            out.append({"kind": kind, "field": f"{j}.acceleration", "class": "missing"})
        else:
            link = rng.choice(["link_1", "link_2", "link_4"])
            out.append({"kind": kind, "field": f"{link}.mesh_unit", "class": "contradictory"})
    return out


# --- L1 -----------------------------------------------------------------------------------

UR10E = {"d1": 0.1807, "a2": -0.6127, "a3": -0.57155, "d4": 0.17415, "d5": 0.11985,
         "d6": 0.11655}


def _l1(rng: Rng) -> dict[str, Any]:
    """UR10e with a Robotiq 2F-85: parts from their installed ROS 2 packages, so only the
    mounting, the workcell and the controllers are the agent's to work out."""
    return {"vendor": {"arm": {"model": "UR10e", "package": "ur_description",
                               "dh_published": UR10E},
                       "gripper": {"model": "Robotiq 2F-85", "package": "robotiq_description",
                                   "tcp_from_tool0_m": 0.149}},
            "mount": {"pedestal_size_m": [0.5, 0.5, rng.u(0.5, 0.8, 0.05)],
                      "pedestal_xyz_m": [0.0, 0.0, 0.0],
                      "base_yaw_deg": rng.choice([0.0, 90.0, 180.0]), "rail": None},
            "arm_limits": {"acceleration_deg_s2": rng.u(300, 600, 10)}}


# --- assembly ------------------------------------------------------------------------------

def generate(level: str, instance: int, key: bytes, max_attempts: int = 50) -> dict[str, Any]:
    if level not in LEVELS:
        raise ValueError(f"level must be one of {LEVELS}")
    last = None
    for attempt in range(max_attempts):
        spec = _candidate(level, instance, key, attempt)
        problems = Truth(spec).sanity()
        if not problems:
            return spec
        last = problems
    raise RuntimeError(f"no valid {level} instance {instance} in {max_attempts} attempts: {last}")


def _candidate(level: str, instance: int, key: bytes, attempt: int) -> dict[str, Any]:
    rng = Rng(seed_of(key, level, instance, attempt))
    n = int(level[1])
    spec: dict[str, Any] = {"schema": SCHEMA, "case_set": CASE_SET, "level": level,
                            "instance": instance, "attempt": attempt, "key_id": key_id(key)}
    if n == 1:
        spec.update(_l1(rng))
        spec["robot_name"] = "cell_ur10e"
        spec["home_deg"] = {"shoulder_pan_joint": 0.0, "shoulder_lift_joint": -90.0,
                            "elbow_joint": 90.0, "wrist_1_joint": -90.0,
                            "wrist_2_joint": -90.0, "wrist_3_joint": 0.0}
        truth = Truth(spec)
        spec["workcell"] = _workcell_l1(rng, truth)
        return spec
    geometry_level = 3 if n == 5 else n
    spec["robot_name"] = f"mv{rng.i(100, 999)}"
    spec["arm"] = _arm(rng, geometry_level)
    spec["gripper"] = _gripper(rng, geometry_level)
    spec["mount"] = _mount(rng, n, spec["arm"]["scale"])
    truth = Truth(spec)
    boxes = {**_mount_bodies(spec), **_arm_bodies(truth, spec), **_gripper_bodies(spec)}
    drawings = _drawing_frames(rng, geometry_level, list(boxes))
    bodies = {}
    for link, bs in boxes.items():
        d = drawings[link]
        bodies[link] = {"boxes": [b.to_dict() for b in bs], **d,
                        **_mass(bs, _frame_matrix(d["drawing_frame"]))}
    spec["bodies"] = bodies
    home = {"j1": 0.0, "j2": rng.u(-10, 10, 1), "j3": rng.u(-10, 10, 1), "j4": 0.0,
            "j5": rng.u(40, 70, 1) * rng.choice([1, -1]), "j6": 0.0}
    # a home pose that is clear: fold the wrist down towards the table
    spec["home_deg"] = home
    spec["gripper_home_m"] = spec["gripper"]["stroke_per_jaw_m"]  # open
    if spec["mount"]["rail"]:
        spec["rail_home_m"] = round(spec["mount"]["rail"]["length_m"] / 2, 2)
    spec["workcell"] = _workcell(rng, spec, Truth(spec))
    if n == 5:
        spec["defects"] = _defects(rng, spec)
    return spec


def pick_place_poses(wc: dict[str, Any]) -> dict[str, np.ndarray]:
    """The TCP poses of the pick and place in world: top-down, jaws across the part's x."""
    out = {}
    for key in ("pick", "place"):
        yaw = math.radians(wc[key]["yaw_deg"])
        c, s_ = math.cos(yaw), math.sin(yaw)
        for name, dz in (("", 0.0), ("_approach", wc["approach_m"]), ("_lift", wc["lift_m"])):
            m = np.eye(4)
            m[:3, 0], m[:3, 1], m[:3, 2] = [-s_, c, 0.0], [c, s_, 0.0], [0.0, 0.0, -1.0]
            m[:3, 3] = [*wc[key]["xyz_m"][:2], wc[key]["xyz_m"][2] + dz]
            out[key + name] = m
    return out


def unreachable_poses(spec: dict[str, Any], first: bool = False) -> list[str]:
    """The pick-and-place poses the ground truth finds no collision-free joints for (first:
    stop at the first one)."""
    t = Truth(spec)
    wc = spec["workcell"]
    world = [g.Box(o["size_m"], g.pose(o["xyz_m"], [math.radians(v) for v in o["rpy_deg"]]),
                   o["name"]) for o in wc["obstacles"]]
    home_pairs = t.colliding_pairs(t.home()) | t.adjacent()

    def ok(q: dict[str, float]) -> bool:
        boxes = t.boxes(q)
        if any(g.boxes_overlap(b, o, -0.003) for _l, b in boxes for o in world):
            return False
        return not (t.colliding_pairs(q) - home_pairs)

    out = []
    # the poses nearest the table first: they fail most often
    for k, (name, m) in enumerate(sorted(pick_place_poses(wc).items(),
                                         key=lambda kv: kv[1][2, 3])):
        if t.ik(m, seed=k, tries=20, ok=ok) is None:
            out.append(name)
            if first:
                break
    return out


def _workcell_l1(rng: Rng, truth: Truth) -> dict[str, Any]:
    fake = {"arm": {"joints": [{}, {"a_m": 0.6127}, {}, {"d_m": 0.57155}]},
            "mount": truth.spec["mount"]}
    spec = {"arm": {"convention": "standard", "joints": fake["arm"]["joints"]},
            "mount": fake["mount"]}
    return _workcell(rng, spec, truth)
