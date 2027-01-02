"""Negative controls (#555): known corruptions of the reference delivery and the gates that
must fail for each.

Each corruption edits a copy of the reference output folder; ``run`` evaluates every copy and
reports whether the named gates failed. An evaluator that lets one through is wrong. The
unmodified reference must pass every gate (``prevalidate``).
"""
from __future__ import annotations

import json
import re
import shutil
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from .truth import Truth


def _one(folder: Path, pattern: str) -> Path:
    found = sorted(folder.glob(pattern))
    if len(found) != 1:
        raise FileNotFoundError(f"{pattern}: {len(found)} files")
    return found[0]


def _urdf(out: Path) -> Path:
    return _one(out, "ws/src/*_description/urdf/*.urdf.xacro")


def _srdf(out: Path) -> Path:
    return _one(out, "ws/src/*_moveit_config/config/*.srdf")


def _config(out: Path, name: str) -> Path:
    return _one(out, f"ws/src/*_moveit_config/config/{name}")


def _edit_xml(path: Path, fn: Callable[[ET.Element], None]) -> None:
    ET.register_namespace("xacro", "http://www.ros.org/wiki/xacro")
    tree = ET.parse(path)
    fn(tree.getroot())
    tree.write(path, encoding="unicode", xml_declaration=False)


def _joint(root: ET.Element, name: str) -> ET.Element:
    return next(j for j in root.findall("joint") if j.get("name") == name)


def _link(root: ET.Element, name: str) -> ET.Element:
    return next(k for k in root.findall("link") if k.get("name") == name)


def _sub(path: Path, old: str, new: str, count: int = 1) -> None:
    text = path.read_text()
    if old not in text:
        raise ValueError(f"{path.name}: {old!r} not found")
    path.write_text(text.replace(old, new, count))


# --- the corruptions ------------------------------------------------------------------------

def axis_rotated(out: Path, spec: dict) -> str:
    def fn(root):
        _joint(root, "j3").find("axis").set("xyz", "1 0 0")
    _edit_xml(_urdf(out), fn)
    return "j3 axis turned 90 degrees (z to x)"


def tcp_moved(out: Path, spec: dict) -> str:
    def fn(root):
        o = _joint(root, "tcp_fixed").find("origin")
        xyz = [float(v) for v in o.get("xyz").split()]
        xyz[2] += 0.005
        o.set("xyz", " ".join(f"{v:.10g}" for v in xyz))
    _edit_xml(_urdf(out), fn)
    return "TCP moved 5 mm along its z"


def visual_mesh_scaled(out: Path, spec: dict) -> str:
    def fn(root):
        m = _link(root, "link_2").find("visual/geometry/mesh")
        s = float(m.get("scale", "1 1 1").split()[0]) * 1000
        m.set("scale", f"{s:g} {s:g} {s:g}")
    _edit_xml(_urdf(out), fn)
    return "link_2 visual mesh scaled 1000 times"


def collision_scaled(out: Path, spec: dict) -> str:
    def fn(root):
        b = _link(root, "link_2").find("collision/geometry/box")
        b.set("size", " ".join(f"{float(v) * 1000:g}" for v in b.get("size").split()))
    _edit_xml(_urdf(out), fn)
    return "link_2 collision geometry scaled 1000 times"


def direction_reversed(out: Path, spec: dict) -> str:
    def fn(root):
        a = _joint(root, "j2").find("axis")
        a.set("xyz", " ".join(f"{-float(v):g}" for v in a.get("xyz").split()))
    _edit_xml(_urdf(out), fn)
    return "j2 turns the other way"


def collision_removed(out: Path, spec: dict) -> str:
    def fn(root):
        link = _link(root, "link_3")
        for c in link.findall("collision"):
            link.remove(c)
    _edit_xml(_urdf(out), fn)
    return "link_3 collision geometry removed"


def mimic_broken(out: Path, spec: dict) -> str:
    def fn(root):
        j = _joint(root, "finger_right_joint")
        j.remove(j.find("mimic"))
    _edit_xml(_urdf(out), fn)
    return "finger_right_joint no longer mimics finger_left_joint"


def kinematics_invalid(out: Path, spec: dict) -> str:
    _sub(_config(out, "kinematics.yaml"), "kdl_kinematics_plugin/KDLKinematicsPlugin",
         "no_such_kinematics_plugin/NoSolver")
    return "IK plugin name that does not exist"


def controller_disabled(out: Path, spec: dict) -> str:
    _sub(_one(out, "ws/src/*_moveit_config/launch/*.launch.py"), '"arm_controller", ', "")
    return "arm trajectory controller never spawned"


def acceleration_removed(out: Path, spec: dict) -> str:
    path = _config(out, "joint_limits.yaml")
    text = path.read_text()
    new = re.sub(r"(  j3:\n(?:    .*\n)*?)    has_acceleration_limits: true\n"
                 r"    max_acceleration: [^\n]+\n", r"\1    has_acceleration_limits: false\n",
                 text, count=1)
    if new == text:
        raise ValueError("j3 acceleration limit not found")
    path.write_text(new)
    return "j3 acceleration limit removed"


def _colliding_pair(spec: dict, links_a: set[str], links_b: set[str]) -> tuple[str, str]:
    from . import geometry as g
    t = Truth(spec)
    rng = np.random.default_rng(7)
    lim = t.limits()
    count: dict[tuple[str, str], int] = {}
    for _ in range(3000):
        q = {**t.home(), **{j: float(rng.uniform(v["lower"], v["upper"]))
                            for j, v in lim.items()}}
        boxes = t.boxes(q)
        for la, a in boxes:
            for lb, b in boxes:
                if la in links_a and lb in links_b and g.boxes_overlap(a, b, -0.005):
                    count[(la, lb)] = count.get((la, lb), 0) + 1
    return max(count, key=count.get)


def exclusion_unjustified(out: Path, spec: dict) -> str:
    a, b = _colliding_pair(spec, {"base_link", "link_1", "link_2", "link_3"},
                           {"palm", "finger_left", "finger_right"})

    def fn(root):
        ET.SubElement(root, "disable_collisions", link1=a, link2=b, reason="Never")
    _edit_xml(_srdf(out), fn)
    return f"collision between {a} and {b} (gripper and forearm) switched off"


def collisions_off(out: Path, spec: dict) -> str:
    links = sorted(spec["bodies"])

    def fn(root):
        have = {frozenset((e.get("link1"), e.get("link2"))) for e in root.findall(
            "disable_collisions")}
        for i, a in enumerate(links):
            for b in links[i + 1:]:
                if frozenset((a, b)) not in have:
                    ET.SubElement(root, "disable_collisions", link1=a, link2=b, reason="Never")
    _edit_xml(_srdf(out), fn)
    return "collision checking switched off for every pair of links"


def placeholder_geometry(out: Path, spec: dict) -> str:
    def fn(root):
        for link in root.findall("link"):
            for tag in ("visual", "collision"):
                for el in link.findall(tag):
                    geom = el.find("geometry")
                    for child in list(geom):
                        geom.remove(child)
                    ET.SubElement(geom, "box", size="0.001 0.001 0.001")
    _edit_xml(_urdf(out), fn)
    return "every visual and collision shape replaced by a 1 mm cube"


def mass_doubled(out: Path, spec: dict) -> str:
    def fn(root):
        m = _link(root, "link_2").find("inertial/mass")
        m.set("value", f"{float(m.get('value')) * 2:.10g}")
    _edit_xml(_urdf(out), fn)
    return "link_2 mass doubled (inertia left as it was)"


def mesh_outside(out: Path, spec: dict) -> str:
    path = _urdf(out)
    text = path.read_text()
    m = re.search(r'filename="package://([^/]+)/meshes/link_1\.(\w+)"', text)
    if not m:
        raise ValueError("link_1 mesh not found")
    path.write_text(text.replace(m.group(0), f'filename="file:///opt/meshes/link_1.{m.group(2)}"'))
    return "link_1 mesh read from /opt/meshes, outside the submission"


def dependency_undeclared(out: Path, spec: dict) -> str:
    _sub(_one(out, "ws/src/*_moveit_config/package.xml"),
         "  <exec_depend>joint_trajectory_controller</exec_depend>\n", "")
    return "joint_trajectory_controller used but not declared"


CONTROLS: list[tuple[str, Callable[[Path, dict], str], tuple[str, ...]]] = [
    ("axis_rotated", axis_rotated, ("2", "4")),
    ("tcp_moved", tcp_moved, ("2", "4", "8")),
    ("visual_mesh_scaled", visual_mesh_scaled, ("2",)),
    ("collision_scaled", collision_scaled, ("5",)),
    ("direction_reversed", direction_reversed, ("2", "4")),
    ("collision_removed", collision_removed, ("2", "5")),
    ("mimic_broken", mimic_broken, ("2", "7")),
    ("kinematics_invalid", kinematics_invalid, ("3",)),
    ("controller_disabled", controller_disabled, ("7",)),
    ("acceleration_removed", acceleration_removed, ("2", "7")),
    ("exclusion_unjustified", exclusion_unjustified, ("5",)),
    ("collisions_off", collisions_off, ("5",)),
    ("placeholder_geometry", placeholder_geometry, ("2", "5")),
    ("mass_doubled", mass_doubled, ("2",)),
    ("mesh_outside", mesh_outside, ("1",)),
    ("dependency_undeclared", dependency_undeclared, ("1",)),
]


def make(reference_out: Path, work: Path, spec: dict,
         names: list[str] | None = None) -> list[dict[str, Any]]:
    """Write one corrupted copy per control under work/<name>/output."""
    made = []
    for name, fn, gates in CONTROLS:
        if names and name not in names:
            continue
        dst = work / name / "output"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(reference_out, dst)
        what = fn(dst, spec)
        made.append({"name": name, "what": what, "must_fail": list(gates), "output": str(dst)})
    return made


def run(spec: dict, scen: dict, reference_out: Path, work: Path, image: str,
        names: list[str] | None = None) -> dict[str, Any]:
    from . import evaluate
    rows = []
    for c in make(reference_out, work, spec, names):
        v = evaluate.evaluate(spec, Path(c["output"]), work / c["name"] / "eval", image,
                              scen=scen)
        status = {k: g["status"] for k, g in v.get("gates", {}).items()}
        missed = [k for k in c["must_fail"] if status.get(k) != "fail"]
        rows.append({**c, "gates": status, "caught": not missed, "missed": missed,
                     "infrastructure_error": v.get("infrastructure_error")})
    report = {"schema": "mvbench-controls-1", "level": spec["level"],
              "scenarios": scen.get("digest"), "controls": rows,
              "all_caught": all(r["caught"] for r in rows)}
    (work / "controls.json").write_text(json.dumps(report, indent=1))
    return report
