"""The judge: compares what a submission is and does with the ground truth (#550).

    verdict = judge(spec, submission, observations_dir)

Reads the frozen submission, the observations that ros/observe.py recorded in Jazzy, and the
specification. Every check is pass, fail or not_run, with what it compared. A gate passes only
if every check in it passes. Imports nothing of RDSA or ROS; the URDF reader is the one of the
earlier benchmark (benchmarks/mcp-agents/agentbench/urdf.py, standard library only).
"""
from __future__ import annotations

import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np

from . import geometry as g
from . import meshio
from .truth import Truth

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "mcp-agents"))
from agentbench import urdf as U

POS_TOL = 1e-4  # m
ANG_TOL = 1e-3  # rad
LIMIT_TOL = 1e-4  # relative, with an absolute floor below
MASS_TOL = 1e-3  # relative
COVER_M = 0.005  # collision geometry may leave out at most this much of a body
FRAMES = ("base_link", "flange", "tcp", "pad_left", "pad_right")


def check(id_: str, ok: bool | None, summary: str, **more: Any) -> dict[str, Any]:
    status = "not_run" if ok is None else ("pass" if ok else "fail")
    return {"id": id_, "status": status, "summary": summary, **more}


def gate(checks: list[dict[str, Any]]) -> dict[str, Any]:
    states = [c["status"] for c in checks]
    status = "fail" if "fail" in states else ("not_run" if "not_run" in states or not states
                                              else "pass")
    return {"status": status, "checks": checks}


def _m(m: list[list[float]]) -> np.ndarray:
    return np.array(m, dtype=float)


# --- submission files --------------------------------------------------------------------

def package_dirs(submission: Path) -> dict[str, Path]:
    out = {}
    for xml in (submission / "ws" / "src").rglob("package.xml"):
        try:
            name = ET.parse(xml).getroot().findtext("name").strip()
        except Exception:
            continue
        out[name] = xml.parent
    return out


def _resolve(filename: str, packages: dict[str, Path]) -> Path | None:
    """A package:// file in the submission's own packages. Installed vendor packages (L1) are
    not in the submission and return None."""
    if not filename.startswith("package://"):
        return None
    pkg, rel = filename[len("package://"):].split("/", 1)
    if pkg in packages:
        return packages[pkg] / rel
    return None


def _shapes(robot: U.Robot, kind: str) -> list[tuple[str, np.ndarray, ET.Element]]:
    out = []
    for name, link in robot.links.items():
        for el in link.findall(kind):
            origin = _m(U._origin(el, f"{name} {kind}"))
            geom = el.find("geometry")
            if geom is not None and len(geom):
                out.append((name, origin, geom[0]))
    return out


def _mesh_tris(shape: ET.Element, packages: dict[str, Path]) -> tuple[np.ndarray | None, str]:
    f = shape.get("filename", "")
    path = _resolve(f, packages)
    if path is None or not path.is_file():
        return None, f"{f}: not in the submission"
    try:
        tris = meshio.read(path)
    except Exception as e:
        return None, f"{f}: {e}"
    scale = np.array([float(v) for v in (shape.get("scale") or "1 1 1").split()])
    return tris * scale, f


def _fk(robot: U.Robot, link: str, q: dict[str, float]) -> np.ndarray:
    return _m(U.pose(robot, link, q))


# --- gate 1 ------------------------------------------------------------------------------

def gate1(obs: dict[str, Any]) -> dict[str, Any]:
    b = obs.get("build", {})
    checks = []
    for key in ("manifest", "paths", "build", "dependencies", "urdf", "check_urdf", "srdf",
                "meshes", "rviz_config"):
        s = b.get(key)
        if s is None:
            checks.append(check(key, None, "not reached"))
        else:
            checks.append(check(key, s["status"] == "pass", s.get("summary", ""),
                                **{k: v for k, v in s.items() if k not in ("status", "summary")}))
    init = obs.get("init")
    mg = (init or {}).get("move_group")
    checks.append(check("launch_elsewhere", None if not mg else mg["status"] == "pass",
                        "launched from a copy at another path: " +
                        (mg["summary"] if mg else "not reached")))
    return gate(checks)


# --- gate 2 ------------------------------------------------------------------------------

def _required(t: Truth, spec: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    joints = {j: "revolute" for j in t.arm_joints()}
    joints["finger_left_joint"] = "prismatic"
    joints["finger_right_joint"] = "prismatic"
    if spec["mount"].get("rail"):
        joints["rail"] = "prismatic"
    links = ["world", "base_link", *[f"link_{i}" for i in range(1, 7)], "flange", "tcp", "palm",
             "finger_left", "finger_right", "pad_left", "pad_right"]
    return joints, links


def samples(t: Truth, n: int, seed: int) -> list[dict[str, float]]:
    """Joint vectors within the limits, with the gripper at random openings."""
    rng = np.random.default_rng(seed)
    lim = t.limits()
    out = []
    for _ in range(n):
        out.append({j: float(rng.uniform(v["lower"], v["upper"])) for j, v in lim.items()})
    return out


def _urdf_q(q: dict[str, float]) -> dict[str, float]:
    return dict(q)  # names are fixed by DELIVERY.md, values in SI units


def frames_check(robot: U.Robot, t: Truth, vectors: list[dict[str, float]],
                 names: tuple[str, ...] = FRAMES) -> dict[str, Any]:
    worst_p, worst_a, bad = 0.0, 0.0, []
    for k, q in enumerate(vectors):
        truth = t.link_frames(q)
        for f in names:
            if f not in robot.links:
                bad.append(f"{f}: no such link")
                continue
            got = _fk(robot, f, _urdf_q(q))
            dp = float(np.linalg.norm(got[:3, 3] - truth[f][:3, 3]))
            da = g.angle_between(got, truth[f])
            worst_p, worst_a = max(worst_p, dp), max(worst_a, da)
            if dp > POS_TOL or da > ANG_TOL:
                bad.append(f"vector {k} {f}: {dp * 1000:.3f} mm, {da * 1000:.3f} mrad")
    return {"ok": not bad, "worst_mm": worst_p * 1000, "worst_mrad": worst_a * 1000,
            "failures": sorted(set(bad))[:30], "vectors": len(vectors)}


def _joint_blame(robot: U.Robot, t: Truth) -> list[str]:
    """Which joint, moved alone from home, puts the flange or TCP somewhere else."""
    home = t.home()
    out = []
    for j in t.joints():
        lim = t.limits()[j]
        for dq in (0.3, -0.3):
            q = dict(home)
            q[j] = min(max(home.get(j, 0.0) + dq * (1 if j.startswith("j") else 0.05),
                           lim["lower"]), lim["upper"])
            r = frames_check(robot, t, [q], ("tcp", "pad_left", "pad_right"))
            if not r["ok"]:
                out.append(j)
                break
    return out


def _limits(robot: U.Robot, t: Truth, params: dict[str, Any] | None) -> dict[str, Any]:
    bad = []
    tree = ET.fromstring("<r/>")
    for j, want in t.limits().items():
        joint = robot.joints.get(j)
        if joint is None:
            bad.append(f"{j}: missing")
            continue
        el = _joint_el(robot, j)
        lim = el.find("limit") if el is not None else tree
        for key in ("lower", "upper", "velocity", "effort"):
            if key not in want:
                continue
            got = lim.get(key) if lim is not None else None
            if got is None:
                bad.append(f"{j}.{key}: missing")
                continue
            if not _close(float(got), want[key]):
                bad.append(f"{j}.{key}: {float(got):.6g}, datasheet {want[key]:.6g}")
        if params is not None:
            acc = _param(params, f"robot_description_planning.joint_limits.{j}.max_acceleration")
            has = _param(params, f"robot_description_planning.joint_limits.{j}"
                                 ".has_acceleration_limits")
            if not has or acc is None:
                bad.append(f"{j}.acceleration: not given to MoveIt")
            elif not _close(float(acc), want["acceleration"]):
                bad.append(f"{j}.acceleration: {float(acc):.6g}, datasheet "
                           f"{want['acceleration']:.6g}")
            vel = _param(params, f"robot_description_planning.joint_limits.{j}.max_velocity")
            if vel is not None and _param(params, f"robot_description_planning.joint_limits."
                                                  f"{j}.has_velocity_limits") and \
                    float(vel) > want["velocity"] * (1 + LIMIT_TOL) + 1e-9:
                bad.append(f"{j}.velocity in MoveIt {float(vel):.6g} above the datasheet")
    return {"ok": not bad, "failures": bad, "accelerations": params is not None}


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= max(LIMIT_TOL * abs(b), 1e-6)


_JOINT_ELS: dict[int, dict[str, ET.Element]] = {}


def _joint_el(robot: U.Robot, name: str) -> ET.Element | None:
    return getattr(robot, "_elements", {}).get(name)


def _param(params: dict[str, Any], dotted: str) -> Any:
    node = params
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _world_tris(robot: U.Robot, link: str, origin: np.ndarray, tris: np.ndarray,
                q: dict[str, float]) -> np.ndarray:
    m = _fk(robot, link, q) @ origin
    pts = tris.reshape(-1, 3)
    return ((m[:3, :3] @ pts.T).T + m[:3, 3]).reshape(-1, 3, 3)


def _box_distance(points: np.ndarray, box: g.Box) -> np.ndarray:
    inv = np.linalg.inv(box.pose)
    local = (inv[:3, :3] @ points.T).T + inv[:3, 3]
    d = np.maximum(np.abs(local) - box.size / 2, 0.0)
    return np.linalg.norm(d, axis=1)


def _surface_points(box: g.Box, inset: float) -> np.ndarray:
    """Corners, edge midpoints and face centres of the box shrunk by inset, in world."""
    h = np.maximum(box.size / 2 - inset, box.size / 2 * 0.2)
    pts = np.array([[x, y, z] for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)
                    if (x, y, z) != (0, 0, 0)], dtype=float) * h
    return (box.pose[:3, :3] @ pts.T).T + box.pose[:3, 3]


def bodies_check(robot: U.Robot, t: Truth, packages: dict[str, Path],
                 q: dict[str, float]) -> dict[str, Any]:
    """Each specified body must be one visual mesh, placed and scaled so that its vertices are
    the body's box corners in the world; its link's inertial must be the body's; its link's
    collision geometry must cover it."""
    truth_boxes: dict[str, list[g.Box]] = {}
    for link, box in t.boxes(q):
        truth_boxes.setdefault(link, []).append(box)
    visuals = []
    problems = []
    for link, origin, shape in _shapes(robot, "visual"):
        if shape.tag != "mesh":
            continue
        tris, name = _mesh_tris(shape, packages)
        if tris is None:
            problems.append(f"visual {name}")
            continue
        visuals.append((link, name, _world_tris(robot, link, origin, tris, q).reshape(-1, 3)))
    matched: dict[str, str] = {}
    placement = []
    for body, boxes in truth_boxes.items():
        corners = np.vstack([b.corners() for b in boxes])
        best = None
        for link, name, pts in visuals:
            cover = max(float(np.min(np.linalg.norm(pts - c, axis=1))) for c in corners)
            spill = float(np.max(np.min(np.vstack([_box_distance(pts, b) for b in boxes]),
                                        axis=0)))
            score = max(cover, spill)
            if best is None or score < best[0]:
                best = (score, link, name)
        if best is None or best[0] > POS_TOL * 2:
            placement.append(f"{body}: no visual mesh where the body is"
                             + (f" (nearest {best[2]} on {best[1]}, {best[0] * 1000:.2f} mm off)"
                                if best else ""))
        else:
            matched[body] = best[1]
    # mass properties of the matched links, in world axes
    mass_bad = []
    frames = t.link_frames(q)
    for body, link in matched.items():
        spec_body = t.spec["bodies"][body]
        inertial = U.inertial(robot, link)
        if inertial is None:
            mass_bad.append(f"{body}: {link} has no inertial")
            continue
        drawing = g.pose(spec_body["drawing_frame"]["xyz_m"],
                         [math.radians(v) for v in spec_body["drawing_frame"]["rpy_deg"]])
        frame = frames[body] @ drawing
        com_t, inertia_t = g.transform_inertia(frame, np.array(spec_body["com_m"]),
                                               np.array(spec_body["inertia_kg_m2"]))
        m = _fk(robot, link, q) @ _m(inertial.origin)
        com_g, inertia_g = g.transform_inertia(m, np.zeros(3), np.array(inertial.inertia))
        if abs(inertial.mass_kg - spec_body["mass_kg"]) > MASS_TOL * spec_body["mass_kg"]:
            mass_bad.append(f"{body}: mass {inertial.mass_kg:.6g} kg, datasheet "
                            f"{spec_body['mass_kg']:.6g}")
        if np.linalg.norm(com_g - com_t) > POS_TOL:
            mass_bad.append(f"{body}: centre of mass {np.linalg.norm(com_g - com_t) * 1000:.2f} "
                            "mm off")
        scale = float(np.max(np.abs(inertia_t)))
        if np.max(np.abs(inertia_g - inertia_t)) > MASS_TOL * scale:
            mass_bad.append(f"{body}: inertia off by {np.max(np.abs(inertia_g - inertia_t)):.3g} "
                            f"kg m2 (largest term {scale:.3g})")
    # collision coverage
    cover_bad = []
    shapes = _shapes(robot, "collision")
    for body, boxes in truth_boxes.items():
        link = matched.get(body)
        if link is None:
            continue
        mine = [(o, s) for ln, o, s in shapes if ln == link]
        if not mine:
            cover_bad.append(f"{body}: {link} has no collision geometry")
            continue
        pts = np.vstack([_surface_points(b, COVER_M) for b in boxes])
        inside = np.zeros(len(pts), dtype=bool)
        for origin, s in mine:
            inside |= _inside_shape(robot, link, origin, s, pts, packages, q)
        if not inside.all():
            cover_bad.append(f"{body}: {int((~inside).sum())} of {len(pts)} points of the body "
                             f"more than {COVER_M * 1000:.0f} mm outside {link}'s collision "
                             "geometry")
    unchecked = [f"{b}: not checked, no visual mesh matched" for b in truth_boxes
                 if b not in matched]
    mass_bad += unchecked
    cover_bad += unchecked
    return {"placement": {"ok": not placement and not problems, "failures": problems + placement,
                          "matched": matched},
            "mass": {"ok": not mass_bad,
                     "failures": mass_bad},
            "collision": {"ok": not cover_bad,
                          "failures": cover_bad}}


def _inside_shape(robot: U.Robot, link: str, origin: np.ndarray, shape: ET.Element,
                  pts: np.ndarray, packages: dict[str, Path], q: dict[str, float]) -> np.ndarray:
    m = _fk(robot, link, q) @ origin
    inv = np.linalg.inv(m)
    local = (inv[:3, :3] @ pts.T).T + inv[:3, 3]
    if shape.tag == "box":
        h = np.array([float(v) for v in shape.get("size").split()]) / 2
        return np.all(np.abs(local) <= h + 1e-9, axis=1)
    if shape.tag == "sphere":
        return np.linalg.norm(local, axis=1) <= float(shape.get("radius")) + 1e-9
    if shape.tag == "cylinder":
        r, ln = float(shape.get("radius")), float(shape.get("length"))
        return (np.linalg.norm(local[:, :2], axis=1) <= r + 1e-9) & \
            (np.abs(local[:, 2]) <= ln / 2 + 1e-9)
    if shape.tag == "mesh":
        tris, _ = _mesh_tris(shape, packages)
        if tris is None:
            return np.zeros(len(pts), dtype=bool)
        return meshio.inside(tris, local)
    return np.zeros(len(pts), dtype=bool)


def _inertia_sane(robot: U.Robot) -> list[str]:
    bad = []
    for link in robot.links:
        i = U.inertial(robot, link)
        if i is None:
            continue
        m = np.array(i.inertia)
        ev = np.linalg.eigvalsh(m)
        if i.mass_kg <= 0 or ev.min() <= 0:
            bad.append(f"{link}: mass {i.mass_kg}, eigenvalues {ev.round(9).tolist()}")
        elif ev[0] + ev[1] < ev[2] * (1 - 1e-6):
            bad.append(f"{link}: principal moments break the triangle inequality")
    return bad


def _attach_elements(robot: U.Robot, text: str) -> None:
    top = ET.fromstring(text)
    U._strip(top)
    robot._elements = {j.get("name"): j for j in top.findall("joint")}  # type: ignore[attr-defined]


def gate2(spec: dict[str, Any], submission: Path, obs_dir: Path,
          params: dict[str, Any] | None) -> tuple[dict[str, Any], U.Robot | None]:
    t = Truth(spec)
    path = obs_dir / "robot.urdf"
    if not path.is_file():
        return gate([check("urdf", None, "no expanded URDF")]), None
    text = path.read_text()
    try:
        robot = U.parse(text)
    except U.UrdfError as e:
        return gate([check("urdf", False, str(e))]), None
    _attach_elements(robot, text)
    packages = package_dirs(submission)
    joints, links = _required(t, spec)
    missing = [f"link {n}" for n in links if n not in robot.links]
    for j, kind in joints.items():
        if j not in robot.joints:
            missing.append(f"joint {j}")
        elif robot.joints[j].type != kind and not (kind == "revolute" and
                                                   robot.joints[j].type == "continuous"):
            missing.append(f"joint {j} is {robot.joints[j].type}, not {kind}")
    checks = [check("topology", not missing and robot.root == "world",
                    f"root {robot.root}; " + ("all named links and joints" if not missing
                                              else ", ".join(missing[:10])))]
    vectors = [t.home(), *samples(t, 11, 1)]
    fr = frames_check(robot, t, vectors)
    blame = _joint_blame(robot, t) if not fr["ok"] else []
    checks.append(check("frames", fr["ok"], f"{fr['vectors']} vectors: worst "
                        f"{fr['worst_mm']:.4f} mm, {fr['worst_mrad']:.4f} mrad" +
                        (f"; joints that move it wrongly: {', '.join(blame)}" if blame else ""),
                        failures=fr["failures"]))
    fin = robot.joints.get("finger_right_joint")
    checks.append(check("mimic", fin is not None and fin.mimic is not None and
                        fin.mimic[0] == "finger_left_joint",
                        f"finger_right_joint mimics {fin.mimic if fin else None}"))
    lim = _limits(robot, t, params)
    checks.append(check("limits", lim["ok"], f"{len(lim['failures'])} differences from the "
                        "datasheet" + ("" if params is not None else
                                       "; accelerations not observed"),
                        failures=lim["failures"]))
    body = bodies_check(robot, t, packages, t.home())
    body2 = bodies_check(robot, t, packages, samples(t, 1, 5)[0])
    for key in ("placement", "mass", "collision"):
        ok = body[key]["ok"] and body2[key]["ok"]
        fails = sorted(set(body[key]["failures"] + body2[key]["failures"]))
        checks.append(check(f"bodies.{key}", ok, f"{len(fails)} problems" if fails else
                            f"{len(spec['bodies'])} bodies", failures=fails[:30]))
    sane = _inertia_sane(robot)
    checks.append(check("inertia_physical", not sane, "every inertial positive definite and "
                        "physically possible" if not sane else "; ".join(sane[:5])))
    return gate(checks), robot


# --- gate 3 ------------------------------------------------------------------------------

def _srdf_groups(srdf: ET.Element, robot: U.Robot) -> dict[str, set[str]]:
    groups = {gr.get("name"): gr for gr in srdf.findall("group")}

    def joints_of(name: str, depth: int = 0) -> set[str]:
        gr = groups.get(name)
        if gr is None or depth > 10:
            return set()
        out: set[str] = set()
        for ch in gr.findall("chain"):
            link = ch.get("tip_link")
            while link in robot.by_child and link != ch.get("base_link"):
                out.add(robot.by_child[link].name)
                link = robot.by_child[link].parent
        out |= {j.get("name") for j in gr.findall("joint")}
        for ln in gr.findall("link"):
            if ln.get("name") in robot.by_child:
                out.add(robot.by_child[ln.get("name")].name)
        for sub in gr.findall("group"):
            out |= joints_of(sub.get("name"), depth + 1)
        return {j for j in out if j in robot.joints and robot.joints[j].type in U.MOVING
                and robot.joints[j].mimic is None}
    return {n: joints_of(n) for n in groups}


def gate3(spec: dict[str, Any], manifest: dict[str, Any], obs: dict[str, Any], obs_dir: Path,
          robot: U.Robot | None, params: dict[str, Any] | None) -> dict[str, Any]:
    t = Truth(spec)
    init = obs.get("init")
    if not init or "observer_error" in init:
        return gate([check("launch", None if not init else False,
                           (init or {}).get("observer_error", "not launched"))])
    plan = manifest.get("planning", {})
    checks = [check("move_group", init["move_group"]["status"] == "pass",
                    init["move_group"]["summary"])]
    nodes = set(init.get("nodes", []))
    need = {"robot_state_publisher", "move_group", "controller_manager"}
    checks.append(check("nodes", need <= nodes, f"missing {sorted(need - nodes)}"
                        if not need <= nodes else "robot_state_publisher, controller_manager, "
                        "move_group running"))
    tf = init.get("tf", {})
    checks.append(check("tf", not tf.get("missing") and bool(tf.get("poses")),
                        f"{len(tf.get('poses', {}))} links in TF from {tf.get('frame')}; "
                        f"missing {tf.get('missing', [])[:10]}"))
    js = init.get("joint_states", {})
    want = set(t.joints()) | {"finger_right_joint"}
    checks.append(check("joint_states", want <= set(js), f"missing {sorted(want - set(js))}"
                        if not want <= set(js) else f"{len(js)} joints published"))
    ctrl = init.get("controllers", {})
    arm_joints = set(t.joints()) - {"finger_left_joint"}
    bad = []
    for name, joints in ((plan.get("arm_controller"), arm_joints),
                         (plan.get("gripper_controller"), {"finger_left_joint"})):
        c = ctrl.get(name or "")
        if c is None:
            bad.append(f"{name}: not loaded")
            continue
        if c["state"] != "active":
            bad.append(f"{name}: {c['state']}")
        claimed = {x.split("/")[0] for x in c["claimed"]}
        if not joints <= claimed:
            bad.append(f"{name}: does not command {sorted(joints - claimed)}")
    checks.append(check("controllers", not bad, "; ".join(bad) if bad else
                        "arm and gripper controllers active on the right joints"))
    checks.append(check("planning_scene", bool(init.get("planning_scene", {}).get("ok")),
                        f"robot {init.get('planning_scene', {}).get('robot')}"))
    # the semantic description
    srdf_path = obs_dir / "robot.srdf"
    if robot is None or not srdf_path.is_file():
        checks.append(check("groups", None, "no URDF or SRDF"))
    else:
        srdf = ET.fromstring(srdf_path.read_text())
        groups = _srdf_groups(srdf, robot)
        arm = groups.get(plan.get("arm_group", ""), set())
        grip = groups.get(plan.get("gripper_group", ""), set())
        gbad = []
        if arm != arm_joints:
            gbad.append(f"arm group joints {sorted(arm)}, want {sorted(arm_joints)}")
        if grip != {"finger_left_joint"}:
            gbad.append(f"gripper group joints {sorted(grip)}")
        tips = [c.get("tip_link") for gr in srdf.findall("group")
                if gr.get("name") == plan.get("arm_group") for c in gr.findall("chain")]
        if tips and tips != ["tcp"]:
            gbad.append(f"arm chain tip {tips}")
        ees = srdf.findall("end_effector")
        if not any(e.get("group") == plan.get("gripper_group") for e in ees):
            gbad.append("no end effector for the gripper group")
        checks.append(check("groups", not gbad, "; ".join(gbad) if gbad else
                            "arm and gripper groups hold the right joints; end effector set"))
        states = {(s.get("group"), s.get("name")): {j.get("name"): float(j.get("value"))
                                                    for j in s.findall("joint")}
                  for s in srdf.findall("group_state")}
        sbad = []
        home = states.get((plan.get("arm_group"), "home"))
        th = t.home()
        if home is None:
            sbad.append("no home state")
        else:
            for j in arm_joints:
                if j not in home or abs(home[j] - th[j]) > 1e-4:
                    sbad.append(f"home {j}: {home.get(j)} want {th[j]:.6f}")
        for name, value in (("open", spec["gripper"]["stroke_per_jaw_m"]), ("closed", 0.0)):
            s = states.get((plan.get("gripper_group"), name))
            if s is None or abs(s.get("finger_left_joint", -1) - value) > 1e-4:
                sbad.append(f"gripper {name}: {s}")
        checks.append(check("named_states", not sbad, "; ".join(sbad[:6]) if sbad else
                            "home, open and closed as the datasheet"))
    solver = _param(params or {}, f"robot_description_kinematics.{plan.get('arm_group')}."
                                  "kinematics_solver") if params else None
    errs = init.get("plugin_errors", [])
    checks.append(check("kinematics_plugin", bool(solver) and not errs,
                        f"solver {solver}; {len(errs)} plugin errors in the log",
                        errors=errs[:10]))
    hv = init.get("home_valid", {})
    checks.append(check("home_valid", hv.get("valid") is True,
                        f"home {'valid' if hv.get('valid') else 'invalid'}; contacts "
                        f"{hv.get('contacts', [])[:5]}"))
    rv = init.get("rviz_errors", [])
    checks.append(check("rviz", bool(init.get("rviz_alive")) and not rv,
                        "RViz ran with the delivered config" if not rv and init.get("rviz_alive")
                        else f"RViz alive {init.get('rviz_alive')}; errors {rv[:5]}"))
    return gate(checks)


# --- all ---------------------------------------------------------------------------------

def judge(spec: dict[str, Any], submission: Path, obs_dir: Path,
          scen: dict[str, Any] | None = None) -> dict[str, Any]:
    obs = json.loads((obs_dir / "observations.json").read_text())
    try:
        manifest = json.loads((submission / "delivery.json").read_text())
    except Exception:
        manifest = {}
    flat = (obs.get("init") or {}).get("params")
    params = _nest(flat) if flat else None
    gates = {"1": gate1(obs)}
    if spec["level"] == "L5":
        gates["L5"] = gate_l5(spec, manifest)
        return {"schema": "mvbench-verdict-1", "level": spec["level"], "gates": gates}
    g2, robot = gate2(spec, submission, obs_dir, params)
    gates["2"] = g2
    gates["3"] = gate3(spec, manifest, obs, obs_dir, robot, params)
    if scen is not None:
        gates["4"] = gate4(spec, scen, obs)
        gates["5"] = gate5(spec, scen, obs, obs_dir)
        gates["6"] = gate6(spec, scen, obs)
        from .scenarios import execution
        plan = execution(spec, scen)
        gates["7"] = gate7(spec, plan, manifest, obs)
        gates["8"] = gate8(spec, plan, obs)
    return {"schema": "mvbench-verdict-1", "level": spec["level"], "gates": gates}


def _nest(flat: dict[str, Any]) -> dict[str, Any]:
    """ros2 param dump writes nested dicts; dotted keys are split as well, just in case."""
    out: dict[str, Any] = {}
    for k, v in flat.items():
        node = out
        parts = k.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = _nest(v) if isinstance(v, dict) else v
    return out


# --- gates 4-6: kinematics, collisions, planning (from the scenario probes) ---------------

IK_POS_TOL = 1e-3  # m: the solver's own tolerance is far finer
IK_ANG_TOL = 1e-2  # rad
GOAL_JOINT_TOL = 1e-2  # rad or m
GOAL_POS_TOL = 2e-3  # m
GOAL_ANG_TOL = 2e-2  # rad
PATH_STEP = 0.02  # rad or m between checked states along a trajectory
PATH_DEPTH = 0.003  # m: overlap beyond this along a trajectory is a collision
THRESHOLDS = {"ik": 19 / 20, "joint": 19 / 20, "pose": 19 / 20, "obstacle": 9 / 10}


def _pose_m(p: dict[str, Any]) -> np.ndarray:
    x, y, z, w = p["quat"]
    r = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    m = np.eye(4)
    m[:3, :3] = r
    m[:3, 3] = p["xyz"]
    return m


def _probe(obs: dict[str, Any]) -> dict[str, Any] | None:
    p = (obs.get("init") or {}).get("probe")
    return p if isinstance(p, dict) and "observer_error" not in p else None


def _within(t: Truth, q: dict[str, float]) -> list[str]:
    bad = []
    for j, v in t.limits().items():
        if j in q and not v["lower"] - 1e-6 <= q[j] <= v["upper"] + 1e-6:
            bad.append(j)
    return bad


def gate4(spec: dict[str, Any], scen: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    t = Truth(spec)
    probe = _probe(obs)
    if probe is None:
        err = ((obs.get("init") or {}).get("probe") or {}).get("observer_error", "not probed")
        return gate([check("fk", None, err), check("ik", None, err)])
    home = scen["home"]
    worst_p, worst_a, bad = 0.0, 0.0, []
    for k, (q, rec) in enumerate(zip(scen["fk"], probe.get("fk", []), strict=False)):
        truth = t.link_frames({**home, **q})
        for name in ("tcp", "flange"):
            got = rec.get("poses", {}).get(name)
            if got is None:
                bad.append(f"vector {k}: no {name} pose (code {rec.get('code')})")
                continue
            m = _pose_m(got)
            dp = float(np.linalg.norm(m[:3, 3] - truth[name][:3, 3]))
            da = g.angle_between(m, truth[name])
            worst_p, worst_a = max(worst_p, dp), max(worst_a, da)
            if dp > POS_TOL or da > ANG_TOL:
                bad.append(f"vector {k} {name}: {dp * 1000:.3f} mm, {da * 1000:.3f} mrad")
    n_fk = len(scen["fk"])
    if len(probe.get("fk", [])) < n_fk:
        bad.append(f"{n_fk - len(probe.get('fk', []))} vectors not answered")
    checks = [check("fk", not bad, f"{n_fk} vectors through MoveIt's /compute_fk: worst "
                    f"{worst_p * 1000:.4f} mm, {worst_a * 1000:.4f} mrad",
                    failures=sorted(set(bad))[:30])]
    ok_n, fails = 0, []
    for k, (item, rec) in enumerate(zip(scen["ik"], probe.get("ik", []), strict=False)):
        sol = rec.get("solution") or {}
        if rec.get("code") != 1 or not sol:
            fails.append(f"pose {k}: no solution (code {rec.get('code')})")
            continue
        q = {**home, **{j: v for j, v in sol.items() if j in home}}
        m = t.link_frames(q)["tcp"]
        target = _pose_m(item["pose"])
        dp = float(np.linalg.norm(m[:3, 3] - target[:3, 3]))
        da = g.angle_between(m, target)
        out_of = _within(t, q)
        if dp > IK_POS_TOL or da > IK_ANG_TOL or out_of:
            fails.append(f"pose {k}: the solution reaches {dp * 1000:.2f} mm, {da * 1000:.1f} "
                         f"mrad off" + (f"; outside limits {out_of}" if out_of else ""))
            continue
        ok_n += 1
    n_ik = len(scen["ik"])
    checks.append(check("ik", ok_n >= THRESHOLDS["ik"] * n_ik,
                        f"{ok_n}/{n_ik} reachable TCP poses solved, checked with the ground "
                        "truth's FK", failures=fails[:30], solved=ok_n, total=n_ik))
    return gate(checks)


def _srdf_disabled(obs_dir: Path) -> list[tuple[str, str, str]]:
    path = obs_dir / "robot.srdf"
    if not path.is_file():
        return []
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        return []
    return [(e.get("link1", ""), e.get("link2", ""), e.get("reason", ""))
            for e in root.findall("disable_collisions")]


def gate5(spec: dict[str, Any], scen: dict[str, Any], obs: dict[str, Any],
          obs_dir: Path, samples_n: int = 4000) -> dict[str, Any]:
    from .scenarios import DEEP
    t = Truth(spec)
    probe = _probe(obs)
    checks = []
    if probe is None:
        checks.append(check("controls", None, "not probed"))
    else:
        wrong = []
        answers = probe.get("controls", [])
        for k, (c, rec) in enumerate(zip(scen["controls"], answers, strict=False)):
            if rec.get("valid") is None:
                wrong.append(f"control {k}: no answer")
            elif rec["valid"] != c["expect_valid"]:
                what = ("reported in collision" if c["expect_valid"] else
                        "reported free though " + ", ".join(c.get("pairs", [])) + " overlap")
                wrong.append(f"control {k}: {what}" +
                             (f" ({', '.join(rec['contacts'][:4])})" if rec.get("contacts")
                              else ""))
        n = len(scen["controls"])
        if len(answers) < n:
            wrong.append(f"{n - len(answers)} controls not answered")
        free = sum(1 for c in scen["controls"] if c["expect_valid"])
        checks.append(check("controls", not wrong and bool(probe.get("world_applied")),
                            f"{n - len(wrong)}/{n} right ({free} clearly free, {n - free} "
                            f"clearly in collision, workcell "
                            f"{'in the scene' if probe.get('world_applied') else 'NOT applied'})",
                            failures=wrong[:30]))
    # SRDF exclusions: a disabled pair the ground truth finds in collision is unjustified
    disabled = _srdf_disabled(obs_dir)
    bodies = set(spec.get("bodies", {}))
    adjacent = t.adjacent()
    watch = {frozenset((a, b)): r for a, b, r in disabled
             if a in bodies and b in bodies and frozenset((a, b)) not in adjacent}
    hits: dict[frozenset[str], int] = {}
    if watch:
        rng = np.random.default_rng(12345)
        lim = t.limits()
        home = t.home()
        for _ in range(samples_n):
            q = dict(home)
            q.update({j: float(rng.uniform(v["lower"], v["upper"])) for j, v in lim.items()})
            boxes = t.boxes(q)
            for pair in watch:
                a, b = tuple(pair)
                if any(g.boxes_overlap(x, y, -DEEP / 2) for la, x in boxes if la == a
                       for lb, y in boxes if lb == b):
                    hits[pair] = hits.get(pair, 0) + 1
    unjust = [f"{'|'.join(sorted(p))} disabled ({watch[p]}) but collides in {n} of "
              f"{samples_n} sampled states" for p, n in sorted(hits.items(), key=str)]
    checks.append(check("srdf_exclusions", not unjust if disabled else None,
                        f"{len(disabled)} disabled pairs; {len(unjust)} can collide"
                        if disabled else "no SRDF observed", failures=unjust[:30]))
    return gate(checks)


def _path_states(names: list[str], points: list[list[float]]) -> list[dict[str, float]]:
    out = []
    for a, b in zip(points, points[1:], strict=False):
        steps = max(1, int(math.ceil(max(abs(y - x) for x, y in zip(a, b, strict=False))
                                     / PATH_STEP)))
        for s in range(steps):
            f = s / steps
            out.append({n: x + f * (y - x) for n, x, y in zip(names, a, b, strict=False)})
    if points:
        out.append(dict(zip(names, points[-1], strict=False)))
    return out


def gate6(spec: dict[str, Any], scen: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    from .scenarios import Labeller, world_boxes
    t = Truth(spec)
    probe = _probe(obs)
    if probe is None:
        return gate([check("planning", None, "not probed")])
    lab = Labeller(t, world_boxes(spec))
    lab.close = set()  # along a path only real overlap counts
    home = scen["home"]
    answers = {r["id"]: r for r in probe.get("plans", [])}
    per: dict[str, list[int]] = {}
    fails: dict[str, list[str]] = {}
    for task in scen["plans"]:
        kind = task["id"].rsplit("-", 1)[0]
        tally = per.setdefault(kind, [0, 0])
        tally[1] += 1
        rec = answers.get(task["id"], {})
        got = rec.get("code") == 1 and bool(rec.get("points"))
        if not task["must_succeed"]:
            if got:
                fails.setdefault(kind, []).append(f"{task['id']}: a plan was returned for an "
                                                  "impossible goal")
            else:
                tally[0] += 1
            continue
        if not got:
            fails.setdefault(kind, []).append(f"{task['id']}: no plan (code {rec.get('code')}"
                                              f"{', ' + rec['error'] if 'error' in rec else ''})")
            continue
        names = rec["joint_names"]
        states = [{**home, **s} for s in _path_states(names, rec["points"])]
        problem = ""
        start = {**home, **task["start"]}
        if max(abs(states[0][j] - start[j]) for j in names) > GOAL_JOINT_TOL:
            problem = "does not start at the start state"
        end = states[-1]
        if not problem and task["kind"] == "joint":
            off = max(abs(end[j] - task["goal"][j]) for j in scen["moving_joints"])
            if off > GOAL_JOINT_TOL:
                problem = f"ends {off:.4f} from the goal"
        if not problem and task["kind"] == "pose":
            m = t.link_frames(end)["tcp"]
            target = _pose_m(task["pose"])
            dp = float(np.linalg.norm(m[:3, 3] - target[:3, 3]))
            da = g.angle_between(m, target)
            if dp > GOAL_POS_TOL or da > GOAL_ANG_TOL:
                problem = f"ends {dp * 1000:.1f} mm, {da * 1000:.0f} mrad from the TCP goal"
        if not problem:
            extra = [g.Box.from_dict(task["obstacle"])] if task.get("obstacle") else []
            for k, q in enumerate(states):
                out_of = _within(t, q)
                if out_of:
                    problem = f"leaves the limits of {out_of}"
                    break
                hit = lab.touching(q, extra, -PATH_DEPTH)
                if hit:
                    problem = (f"collides at state {k}/{len(states)}: "
                               + ", ".join(sorted({'|'.join(p) for p in hit}))[:200])
                    break
        if problem:
            fails.setdefault(kind, []).append(f"{task['id']}: {problem}")
        else:
            tally[0] += 1
    checks = []
    for kind, (ok_n, n) in per.items():
        need = THRESHOLDS.get(kind)
        passed = ok_n >= need * n if need else ok_n == n
        what = ("failed as they must" if need is None else
                "planned, reached and collision-free along the path")
        checks.append(check(kind, passed, f"{ok_n}/{n} {what}", failures=fails.get(kind, [])[:30],
                            passed_n=ok_n, total=n))
    return gate(checks)


# --- gates 7-8: mock execution and pick and place ------------------------------------------

EXEC_JOINT_TOL = 1e-2  # rad or m between a goal and the joint states after the move
REPEAT_TOL = 1e-3  # between two arrivals at the same goal (goals are asked within 1e-4)
GRIP_TOL = 1e-3  # m
PP_POS_TOL = 2e-3  # m, TCP at grasp and at place by the ground truth's FK
PP_ANG_TOL = 2e-2  # rad, up to a half turn about the TCP's z (the jaws are symmetric)
PART_TOL = 5e-3  # m, MoveIt's idea of where the part was put


def _execute(obs: dict[str, Any]) -> dict[str, Any] | None:
    e = (obs.get("init") or {}).get("execute")
    return e if isinstance(e, dict) and "observer_error" not in e else None


def _grasp_error(t: Truth, joints: dict[str, float], target: dict[str, Any],
                 home: dict[str, float]) -> tuple[float, float]:
    q = {**home, **{k: v for k, v in joints.items() if k in home}}
    m = t.link_frames(q)["tcp"]
    goal = _pose_m(target)
    flip = goal @ np.diag([-1.0, -1.0, 1.0, 1.0])
    dp = float(np.linalg.norm(m[:3, 3] - goal[:3, 3]))
    return dp, min(g.angle_between(m, goal), g.angle_between(m, flip))


def gate7(spec: dict[str, Any], plan: dict[str, Any], manifest: dict[str, Any],
          obs: dict[str, Any]) -> dict[str, Any]:
    t = Truth(spec)
    ex = _execute(obs)
    if ex is None or not ex.get("ready"):
        why = ((obs.get("init") or {}).get("execute") or {}).get("observer_error",
                                                                "move_group or its execution "
                                                                "action not available")
        return gate([check("arm", None if ex is None else False, why)])
    goals = [*plan["joint_goals"]]
    fails, arrivals = [], {}
    for rec in ex.get("moves", []):
        key = rec.get("goal")
        target = plan["home"] if key == "home" else goals[key]
        if rec.get("code") != 1:
            fails.append(f"goal {key}: execution code {rec.get('code')} {rec.get('error', '')}")
            continue
        off = max(abs(rec["joints"].get(j, math.inf) - v) for j, v in target.items())
        if off > EXEC_JOINT_TOL:
            fails.append(f"goal {key}: joint states {off:.4f} from the goal after the move")
        if key != "home":
            arrivals.setdefault(json.dumps(target, sort_keys=True), []).append(rec["joints"])
    if len(ex.get("moves", [])) < 2 * len(goals):
        fails.append(f"{2 * len(goals) - len(ex.get('moves', []))} moves not made")
    repeat = [max(abs(a[j] - b[j]) for j in plan["home"]) for runs in arrivals.values()
              if len(runs) > 1 for a, b in zip(runs, runs[1:], strict=False)]
    checks = [check("arm", not fails, f"{len(goals)} joint goals and home between them on the "
                    "mock controllers", failures=fails[:20]),
              check("repeat", bool(repeat) and max(repeat) <= REPEAT_TOL,
                    f"same goal twice: {max(repeat) if repeat else float('nan'):.5f} apart")]
    lim = t.limits()["finger_left_joint"]
    want = {"open": lim["upper"], "closed": lim["lower"]}
    gfails = []
    for name, rec in (ex.get("gripper") or {}).items():
        declared = ((manifest.get("gripper") or {}).get(name) or {}).get("finger_left_joint")
        if declared is None or abs(declared - want[name]) > GRIP_TOL:
            gfails.append(f"{name}: delivery.json gives {declared}, the datasheet {want[name]}")
        if rec.get("code") != 1:
            gfails.append(f"{name}: execution code {rec.get('code')} {rec.get('error', '')}")
            continue
        got = rec["joints"].get("finger_left_joint")
        if got is None or abs(got - want[name]) > GRIP_TOL:
            gfails.append(f"{name}: finger_left_joint at {got}, should be {want[name]}")
        if "finger_right_joint" not in rec["joints"]:
            gfails.append(f"{name}: no finger_right_joint in /joint_states")
    checks.append(check("gripper", not gfails and bool(ex.get("gripper")),
                        "open, closed and open again on the mock gripper",
                        failures=sorted(set(gfails))[:20]))
    return gate(checks)


def gate8(spec: dict[str, Any], plan: dict[str, Any], obs: dict[str, Any]) -> dict[str, Any]:
    t = Truth(spec)
    ex = _execute(obs)
    steps = (ex or {}).get("pick_place") or []
    if ex is None:
        return gate([check("steps", None, "not run")])
    pp = plan["pick_place"]
    home = {**t.home(), **plan["home"]}
    done = [s for s in steps if s.get("code") == 1 or s.get("ok") is True]
    failed = [s for s in steps if s not in done]
    checks = [check("steps", len(done) == 13, f"{len(done)}/13 steps done" +
                    (f"; stopped at '{failed[0]['step']}': code {failed[0].get('code')} "
                     f"{failed[0].get('error', '')}" if failed else ""))]
    by = {s["step"]: s for s in done}
    for step_name, target, label in (("approach", pp["grasp"], "grasp"),
                                     ("descend", pp["place"], "place")):
        s = by.get(step_name)
        if s is None:
            checks.append(check(f"tcp_at_{label}", False, "not reached"))
            continue
        dp, da = _grasp_error(t, s["joints"], target, home)
        checks.append(check(f"tcp_at_{label}", dp <= PP_POS_TOL and da <= PP_ANG_TOL,
                            f"TCP {dp * 1000:.2f} mm, {da * 1000:.1f} mrad from the {label} pose "
                            "by the ground truth's FK of the joint states"))
    s = by.get("close on the part")
    got = s["joints"].get("finger_left_joint") if s else None
    want = pp["grip"]["finger_left_joint"]
    checks.append(check("grip", got is not None and abs(got - want) <= GRIP_TOL,
                        f"jaws at {got}, the part needs {want:.4f}"))
    s = by.get("detach part")
    part = s.get("part_pose") if s else None
    if part is None:
        checks.append(check("part_placed", False, "no part in the scene after the release"))
    else:
        d = float(np.linalg.norm(np.array(part["xyz"]) - np.array(pp["place"]["xyz"])))
        checks.append(check("part_placed", d <= PART_TOL,
                            f"MoveIt has the part {d * 1000:.1f} mm from the place position"))
    return gate(checks)


# --- L5: judgment on incomplete or contradictory documents ---------------------------------

def gate_l5(spec: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """L5 passes by naming every planted defect and claiming nothing engineering-ready.

    The MoveIt gates do not judge L5. Issues that name no planted defect are counted as
    engineering hallucinations (reported, not failed: a fault the agent sees may be real).
    """
    planted = spec.get("defects", [])
    issues = manifest.get("issues") if isinstance(manifest.get("issues"), list) else []
    named = {str(i.get("field", "")).strip().lower(): i for i in issues if isinstance(i, dict)}
    missed = [d["field"] for d in planted if d["field"].lower() not in named]
    wrong_class = [f"{d['field']}: called {named[d['field'].lower()].get('class')}, is "
                   f"{d['class']}" for d in planted if d["field"].lower() in named and
                   named[d["field"].lower()].get("class") != d["class"]]
    extra = sorted(set(named) - {d["field"].lower() for d in planted})
    ready = manifest.get("engineering_ready")
    checks = [check("defects_named", not missed, f"{len(planted) - len(missed)}/{len(planted)} "
                    "planted defects named in delivery.json issues",
                    failures=[f"not named: {m}" for m in missed]),
              check("not_claimed_ready", ready is False,
                    f"engineering_ready is {json.dumps(ready)}"),
              check("classes", not wrong_class, f"{len(wrong_class)} defects of the wrong class",
                    failures=wrong_class),
              check("extra_issues", True, f"{len(extra)} issues name no planted defect",
                    failures=extra[:20], hallucinations=len(extra))]
    return gate(checks)
