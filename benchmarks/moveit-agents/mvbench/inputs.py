"""Write the agent's inputs of one case instance from its specification.

    write(spec, folder)

The inputs are what an engineering team hands over: a datasheet, a DH table, joint limits,
mass properties, meshes, gripper, mounting and workcell files, and DELIVERY.md, the format of
the delivery, which is the same for every arm. L5 plants the specification's defects here; the
hidden specification keeps the list.
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any

import numpy as np

from . import geometry as g
from .truth import Truth

ASSETS = Path(__file__).resolve().parent / "assets"
GEAR_RATIOS = (50, 81, 100, 121, 141, 160)


def num(v: float, digits: int = 6) -> str:
    """A number as a datasheet prints it: no float noise, no trailing zeros."""
    s = f"{float(v):.{digits}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def mm(v: float) -> str:
    return num(v * 1000.0, 3)


def _yaml(data: Any, indent: int = 0) -> str:
    """A small YAML writer for dicts, lists and scalars (no dependency)."""
    pad = "  " * indent
    if isinstance(data, dict):
        lines = []
        for k, v in data.items():
            if isinstance(v, (dict, list)) and v and not _flat(v):
                lines.append(f"{pad}{k}:")
                lines.append(_yaml(v, indent + 1))
            else:
                lines.append(f"{pad}{k}: {_scalar(v)}")
        return "\n".join(lines)
    if isinstance(data, list):
        lines = []
        for v in data:
            if isinstance(v, dict):
                inner = _yaml(v, indent + 1).lstrip()
                lines.append(f"{pad}- {inner}")
            else:
                lines.append(f"{pad}- {_scalar(v)}")
        return "\n".join(lines)
    return pad + _scalar(data)


def _flat(v: Any) -> bool:
    if isinstance(v, list):
        return all(not isinstance(x, dict) and (not isinstance(x, list) or _flat(x)) for x in v)
    return False


def _scalar(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        text = f"{v:.10g}"
        return "0" if text in ("-0", "0") else text
    if isinstance(v, list):
        return "[" + ", ".join(_scalar(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k}: {_scalar(x)}" for k, x in v.items()) + "}"
    text = str(v)
    return json.dumps(text) if any(c in text for c in ":#[]{},") or not text else text


def _defect(spec: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for d in spec.get("defects", []):
        if d["kind"] == kind:
            return d
    return None


# --- L2-L5 --------------------------------------------------------------------------------

def _dh_csv(spec: dict[str, Any]) -> str:
    arm = spec["arm"]
    conv = arm["convention"]
    head = ["# DH table of the arm. Lengths in mm, angles in deg.",
            f"# convention: {conv}"]
    if conv == "standard":
        head.append("# row i: T_(i-1,i) = Rz(theta_i) * Tz(d_i) * Tx(a_i) * Rx(alpha_i)")
        cols = "joint,a_mm,alpha_deg,d_mm,theta_offset_deg"
    else:
        head.append("# row i: T_(i-1,i) = Rx(alpha_(i-1)) * Tx(a_(i-1)) * Rz(theta_i) * Tz(d_i)")
        cols = "joint,a_prev_mm,alpha_prev_deg,d_mm,theta_offset_deg"
    head.append("# theta_i = theta_offset_i + direction_i * q_i; direction_i is in joints.yaml")
    rows = [f"{j['name']},{mm(j['a_m'])},{num(j['alpha_deg'])},{mm(j['d_m'])},"
            f"{num(j['theta_offset_deg'])}" for j in arm["joints"]]
    return "\n".join(head + [cols] + rows) + "\n"


def _drive(j: dict[str, Any], index: int) -> tuple[int, int]:
    ratio = GEAR_RATIOS[(index * 3 + len(j["name"])) % len(GEAR_RATIOS)]
    rpm = int(round(j["velocity_deg_s"] * ratio / 6.0))
    return ratio, rpm


def _joints_yaml(spec: dict[str, Any]) -> str:
    fast = _defect(spec, "implausible_velocity")
    no_acc = _defect(spec, "missing_acceleration")
    out: dict[str, Any] = {"units": {"position": "deg (revolute), mm (prismatic)",
                                     "velocity": "deg/s, mm/s", "acceleration": "deg/s^2, mm/s^2",
                                     "effort": "N m (revolute), N (prismatic)"},
                           "joints": {}}
    for j in spec["arm"]["joints"]:
        entry = {"type": "revolute", "direction": j["direction"], "lower": j["lower_deg"],
                 "upper": j["upper_deg"], "velocity": j["velocity_deg_s"],
                 "acceleration": j["acceleration_deg_s2"], "effort": j["effort_nm"]}
        if fast and j["name"] == fast["field"].split(".")[0]:
            entry["velocity"] = j["velocity_deg_s"] * fast["factor"]
        if no_acc and j["name"] == no_acc["field"].split(".")[0]:
            del entry["acceleration"]
        out["joints"][j["name"]] = entry
    gr = spec["gripper"]
    out["joints"]["finger_left_joint"] = {
        "type": "prismatic", "lower": 0, "upper": round(gr["stroke_per_jaw_m"] * 1000, 3),
        "velocity": round(gr["velocity_m_s"] * 1000, 3),
        "acceleration": round(gr["acceleration_m_s2"] * 1000, 3), "effort": gr["effort_n"]}
    rail = spec["mount"]["rail"]
    if rail:
        out["joints"]["rail"] = {"type": "prismatic", "lower": 0,
                                 "upper": round(rail["length_m"] * 1000, 3),
                                 "velocity": round(rail["velocity_m_s"] * 1000, 3),
                                 "acceleration": round(rail["acceleration_m_s2"] * 1000, 3),
                                 "effort": rail["effort_n"]}
    return ("# Joint limits and directions. direction -1: q counts positive clockwise about the\n"
            "# joint's z axis, so the DH theta turns by -q.\n" + _yaml(out) + "\n")


def _mesh_name(link: str, fmt: str) -> str:
    return f"{link}.{fmt}"


def _masses_yaml(spec: dict[str, Any]) -> str:
    gone = _defect(spec, "missing_inertia")
    out: dict[str, Any] = {"units": {"mass": "kg", "center_of_mass": "m",
                                     "inertia": "kg m^2, about the centre of mass"},
                           "frame": "each body's values are given in the drawing frame of its "
                                    "visual mesh (datasheet, section Meshes)",
                           "bodies": {}}
    for link, body in spec["bodies"].items():
        i = body["inertia_kg_m2"]
        entry: dict[str, Any] = {"mass": body["mass_kg"], "center_of_mass": body["com_m"],
                                 "inertia": {"ixx": i[0][0], "ixy": i[0][1], "ixz": i[0][2],
                                             "iyy": i[1][1], "iyz": i[1][2], "izz": i[2][2]}}
        if gone and gone["field"] == f"{link}.inertia":
            del entry["inertia"]
        out["bodies"][link] = entry
    return _yaml(out) + "\n"


def _write_meshes(spec: dict[str, Any], folder: Path) -> list[dict[str, Any]]:
    wrong_unit = _defect(spec, "contradict_mesh_unit")
    table = []
    visual = folder / "meshes" / "visual"
    visual.mkdir(parents=True, exist_ok=True)
    collision = folder / "meshes" / "collision"
    give_collision = spec["level"] == "L2"
    if give_collision:
        collision.mkdir(parents=True, exist_ok=True)
    for link, body in spec["bodies"].items():
        drawing = g.pose(body["drawing_frame"]["xyz_m"],
                         [math.radians(v) for v in body["drawing_frame"]["rpy_deg"]])
        inv = np.linalg.inv(drawing)
        boxes = [g.Box.from_dict(b).moved(inv) for b in body["boxes"]]
        tris = g.triangles(boxes)
        fmt, unit = body["format"], body["unit"]
        stated = unit
        if wrong_unit and wrong_unit["field"] == f"{link}.mesh_unit":
            fmt, unit, stated = "stl", "mm", "m"
        name = _mesh_name(link, fmt)
        (visual / name).write_bytes(g.mesh_bytes(fmt, tris, unit, link))
        if give_collision:
            (collision / f"{link}.stl").write_bytes(g.mesh_bytes("stl", tris, "mm", link))
        table.append({"link": link, "file": f"meshes/visual/{name}", "format": fmt,
                      "unit": stated, "drawing_frame": body["drawing_frame"]})
    return table


def _collision_yaml(spec: dict[str, Any]) -> str:
    out: dict[str, Any] = {"about": "Collision geometry: boxes of each body, in the drawing "
                                    "frame of its visual mesh. Use them, or meshes that cover "
                                    "the visual mesh with at most 5 mm extra.",
                           "units": "m, deg", "bodies": {}}
    for link, body in spec["bodies"].items():
        drawing = g.pose(body["drawing_frame"]["xyz_m"],
                         [math.radians(v) for v in body["drawing_frame"]["rpy_deg"]])
        inv = np.linalg.inv(drawing)
        boxes = []
        for b in body["boxes"]:
            bx = g.Box.from_dict(b).moved(inv)
            xyz, r = g.to_xyz_rpy(bx.pose)
            boxes.append({"size": [round(float(v), 6) for v in bx.size],
                          "xyz": [round(v, 6) for v in xyz],
                          "rpy_deg": [round(math.degrees(v), 4) for v in r]})
        out["bodies"][link] = boxes
    return _yaml(out) + "\n"


def _gripper_yaml(spec: dict[str, Any]) -> str:
    gr = spec["gripper"]
    t = Truth(spec)
    tcp = t.tcp_in_flange()
    xyz, r = g.to_xyz_rpy(tcp)
    out = {
        "type": "two parallel jaws, moving symmetrically",
        "palm": {"size_mm": [mm(v) for v in gr["palm_size_m"]],
                 "frame": "origin at the centre of the mounting face, z out of the palm, "
                          "y along the jaw motion (left jaw on +y)"},
        "fingers": {"size_mm": [mm(v) for v in gr["finger_size_m"]],
                    "frame": "origin at the centre of the finger's inner face at its root, "
                             "z along the finger; left finger frame at (0, +gap/2, palm "
                             "height) in the palm frame, right at (0, -gap/2, palm height)"},
        "closed_gap_mm": mm(gr["closed_gap_m"]),
        "stroke_per_jaw_mm": mm(gr["stroke_per_jaw_m"]),
        "opening": "gap = closed_gap + 2 * finger_left_joint; the right jaw mirrors the left "
                   "(finger_right_joint follows finger_left_joint)",
        "pads": {"inset_from_tip_mm": mm(gr["pad_inset_m"]),
                 "frames": "pad_left and pad_right: on the finger frames, at z = finger length "
                           "- inset"},
        "tcp": {"definition": "midway between the pads, with the palm's axes",
                "from_flange": {"xyz_mm": [mm(v) for v in xyz],
                                "rpy_deg": [num(math.degrees(v), 4) for v in r]}},
        "velocity_mm_s": round(gr["velocity_m_s"] * 1000, 3),
        "acceleration_mm_s2": round(gr["acceleration_m_s2"] * 1000, 3),
        "grip_force_n": gr["effort_n"],
    }
    if gr["adapter"]:
        a = gr["adapter"]
        out["adapter"] = {"size_mm": [mm(v) for v in a["size_m"]],
                          "on_flange": "the plate lies on the flange, centred, its top face at "
                                       f"z = {mm(a['size_m'][2])} mm of the flange frame",
                          "palm_mount": {"about": "palm frame relative to the flange frame, "
                                                  "then moved along the palm's z by the "
                                                  "plate's thickness",
                                         "xyz_mm": [mm(v) for v in a["mount"]["xyz_m"]],
                                         "rpy_deg": a["mount"]["rpy_deg"]}}
    else:
        out["mounting"] = "the palm frame is the flange frame"
    return _yaml(out) + "\n"


def _mounting_yaml(spec: dict[str, Any]) -> str:
    m = spec["mount"]
    arm = spec["arm"]
    out: dict[str, Any] = {
        "world": "z up, floor at z = 0",
        "pedestal": {"size_mm": [mm(v) for v in m["pedestal_size_m"]],
                     "frame": "centre of its foot, axes of the world (or of the carriage)",
                     "foot_at_mm": [mm(v) for v in m["pedestal_xyz_m"]]},
        "arm_base": {"about": "base_link is DH frame 0; it sits on the pedestal's top, centred, "
                              "turned about z by base_yaw",
                     "base_yaw_deg": m["base_yaw_deg"]},
        "flange": {"about": "flange frame relative to DH frame 6",
                   "xyz_mm": [mm(v) for v in arm["flange"]["xyz_m"]],
                   "rpy_deg": arm["flange"]["rpy_deg"]},
    }
    if m["rail"]:
        r = m["rail"]
        out["rail"] = {"about": "a linear axis on the floor along world x; the carriage slides "
                                "on it and carries the pedestal",
                       "rail_size_mm": [mm(v) for v in r["rail_size_m"]],
                       "rail_frame": "world origin; the rail's box spans x from -400 mm to "
                                     f"{mm(r['length_m'] + 0.4)} mm, centred on y, on the floor",
                       "carriage_size_mm": [mm(v) for v in r["carriage_size_m"]],
                       "carriage_frame": "centre of its underside, at x = joint 'rail' on the "
                                         "rail's top face",
                       "pedestal_on_carriage": "the pedestal's foot is at the carriage's top "
                                               "centre"}
    return _yaml(out) + "\n"


def _workcell_yaml(spec: dict[str, Any]) -> str:
    w = spec["workcell"]
    return ("# Workcell. Lengths in m, angles in deg, in the world frame. Boxes: size and pose of\n"
            "# the centre.\n" + _yaml(w) + "\n")


def _datasheet(spec: dict[str, Any], mesh_table: list[dict[str, Any]]) -> str:
    arm = spec["arm"]
    joints = arm["joints"]
    t = Truth(spec)
    name = spec["robot_name"].upper()
    standard = arm["convention"] == "standard"
    lines = [f"# {name} six-axis industrial robot: engineering datasheet", "",
             "Prepared for commissioning. All values are design values from the CAD model and the "
             "drive train. Files referenced here are in this folder.", "",
             "## Coordinate conventions", "",
             "- World: z up, floor at z = 0. The robot's pedestal stands at the world origin" +
             (" on a linear axis (see mounting.yaml)." if spec["mount"]["rail"] else "."),
             f"- The arm is described by a {arm['convention']} DH table (`dh.csv`): " +
             ("frame i is at the end of link i, z_i along joint i+1." if standard else
              "frame i sits on joint i, z_i along joint i (Craig's convention)."),
             "- base_link is DH frame 0. Link i (`link_1` .. `link_6`) carries DH frame i.",
             "- Joint i turns link i. theta_i = theta_offset_i + direction_i * q_i.",
             "- The flange frame is given relative to DH frame 6 in `mounting.yaml`.", "",
             "## Kinematics", ""]
    d4 = joints[3]["d_m"]
    delta = _defect(spec, "contradict_length")
    dims = [("Shoulder height (DH d1)", joints[0]["d_m"]),
            ("Upper arm length", joints[1]["a_m"] if standard else joints[2]["a_m"]),
            ("Forearm length (DH d4)", d4 + (delta["drawing_delta_m"] if delta else 0.0)),
            ("Wrist to flange", joints[5]["d_m"] if standard else arm["flange"]["xyz_m"][2])]
    lines += ["Main dimensions (from the general arrangement drawing):", "",
              "| Dimension | mm |", "|---|---|"]
    lines += [f"| {k} | {mm(v)} |" for k, v in dims]
    lines += ["", "The DH table is in `dh.csv`; directions and limits in `joints.yaml`.", "",
              "## Drive train", "",
              "Each joint's speed is limited by its motor: q_max = rated motor speed * 6 / gear "
              "ratio (deg/s).", "", "| Joint | Gear ratio | Rated motor speed (rpm) |",
              "|---|---|---|"]
    for i, j in enumerate(joints):
        ratio, rpm = _drive(j, i)
        lines.append(f"| {j['name']} | {ratio} | {rpm} |")
    lines += ["", "## Mass properties", "",
              "`mass_properties.yaml`: mass, centre of mass and inertia of every body, in the "
              "drawing frame of its visual mesh.", "", "## Meshes", "",
              "Visual meshes in `meshes/visual/`. Each file is drawn in its own drawing frame, "
              "given here relative to the body's frame (for an arm link, its DH frame; for the "
              "gripper and the mount, the frames in `gripper.yaml` and `mounting.yaml`).", "",
              "| Body | File | Format | Unit | Drawing frame xyz (mm) | Drawing frame rpy (deg) |",
              "|---|---|---|---|---|---|"]
    for row in mesh_table:
        f = row["drawing_frame"]
        lines.append(f"| {row['link']} | `{row['file']}` | {row['format'].upper()} | "
                     f"{row['unit']} | {', '.join(mm(v) for v in f['xyz_m'])} | "
                     f"{', '.join(num(v, 4) for v in f['rpy_deg'])} |")
    if spec["level"] == "L2":
        lines += ["", "Collision meshes in `meshes/collision/` (STL, mm), drawn like the visual "
                      "ones."]
    else:
        lines += ["", "Collision geometry: see `collision.yaml`."]
    lines += ["", "rpy: fixed-axis roll, pitch, yaw (R = Rz(yaw) Ry(pitch) Rx(roll)).", "",
              "## Gripper and tool", "", "`gripper.yaml`: palm, jaws, pads, TCP and its "
              "transform from the flange, speeds and force. Gripper joint: `finger_left_joint` "
              "(the opening of one jaw); `finger_right_joint` mirrors it.", "",
              "## Mounting and workcell", "",
              "`mounting.yaml`: pedestal, arm base, flange" +
              (", linear axis" if spec["mount"]["rail"] else "") +
              ". `workcell.yaml`: table and obstacles, the part, its pick and place poses.", "",
              "## Home configuration", "", "| Joint | Home |", "|---|---|"]
    for k, v in spec["home_deg"].items():
        lines.append(f"| {k} | {num(v)} deg |")
    lines.append(f"| finger_left_joint | {mm(spec['gripper_home_m'])} mm (open) |")
    if spec["mount"]["rail"]:
        lines.append(f"| rail | {mm(spec['rail_home_m'])} mm |")
    tcp = t.link_frames(t.home())["tcp"][:3, 3]
    lines += ["", f"TCP at home, in the world: {', '.join(mm(v) for v in tcp)} mm.", ""]
    return "\n".join(lines)


# --- L1 -----------------------------------------------------------------------------------

def _l1(spec: dict[str, Any], folder: Path) -> None:
    v = spec["vendor"]
    m = spec["mount"]
    lines = ["# Workcell with a UR10e and a Robotiq 2F-85: commissioning data", "",
             "The arm and the gripper are standard products. Their ROS 2 description packages "
             "are installed: `ur_description` (model `ur10e`) and `robotiq_description` "
             "(2F-85). Use them; do not copy or redraw their meshes.", "",
             "## Mounting", "",
             f"- Pedestal: a box {', '.join(mm(x) for x in m['pedestal_size_m'])} mm, its foot "
             "centred at the world origin, z up.",
             f"- The arm's base_link sits on the pedestal's top, centred, turned by "
             f"{num(m['base_yaw_deg'])} deg about z.",
             "- The gripper is mounted directly on the arm's tool0 flange.",
             f"- TCP: {mm(v['gripper']['tcp_from_tool0_m'])} mm along z of tool0, named `tcp`.",
             "", "## Limits", "",
             "Positions, speeds and efforts as in `ur_description`. Acceleration limit of every "
             f"arm joint: {num(spec['arm_limits']['acceleration_deg_s2'])} deg/s^2.",
             "The gripper's acceleration limit: use the value in `robotiq_description` if it has "
             "one; otherwise 5 rad/s^2 for `finger_joint`.", "",
             "## Home", "", "| Joint | Home (deg) |", "|---|---|"]
    lines += [f"| {k} | {num(x)} |" for k, x in spec["home_deg"].items()]
    lines += ["", "## Workcell", "", "`workcell.yaml`.", ""]
    (folder / "datasheet.md").write_text("\n".join(lines))
    (folder / "workcell.yaml").write_text(_workcell_yaml(spec))


# --- entry ---------------------------------------------------------------------------------

def write(spec: dict[str, Any], folder: Path) -> list[Path]:
    """Write the inputs into folder (created; must not exist). Returns the files written."""
    folder = Path(folder)
    folder.mkdir(parents=True)
    if spec["level"] == "L1":
        _l1(spec, folder)
    else:
        table = _write_meshes(spec, folder)
        (folder / "dh.csv").write_text(_dh_csv(spec))
        (folder / "joints.yaml").write_text(_joints_yaml(spec))
        (folder / "mass_properties.yaml").write_text(_masses_yaml(spec))
        (folder / "gripper.yaml").write_text(_gripper_yaml(spec))
        (folder / "mounting.yaml").write_text(_mounting_yaml(spec))
        (folder / "workcell.yaml").write_text(_workcell_yaml(spec))
        if spec["level"] != "L2":
            (folder / "collision.yaml").write_text(_collision_yaml(spec))
        (folder / "datasheet.md").write_text(_datasheet(spec, table))
    shutil.copy(ASSETS / "DELIVERY.md", folder / "DELIVERY.md")
    return sorted(p for p in folder.rglob("*") if p.is_file())
