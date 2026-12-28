"""Check every robot model of a package without starting ROS. check.sh runs this."""
import hashlib
import math
import re
import struct
import subprocess
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path

import mesh_checks
import numpy as np
import yaml
from ament_index_python.packages import get_package_share_directory
from models import MODELS, PACKAGE, ROOT, VARIANTS, every_model, expand, pose

SHARE = Path(get_package_share_directory(PACKAGE))
PREFIX = "left_"
# A mesh has lost faces when both shares are above these. Sound meshes stay below: many are
# open where another part covers them, but then the gaps are not small holes.
MAX_OPEN_EDGES = 0.10
MAX_HOLES = 0.04


@lru_cache(maxsize=None)
def mesh_error(path):
    """Return what is wrong with a mesh file, or None."""
    if not path.is_file():
        return "missing"
    if path.suffix.lower() == ".dae":
        data = path.read_bytes()
        if data[:2] == b"\x1f\x8b":
            return "still gzip-compressed: run scripts/setup-git-filters.sh"
        try:
            root = ET.fromstring(data)
        except ET.ParseError as error:
            return f"invalid XML: {error}"
        if any(root.find(f".//{{*}}{tag}") is not None for tag in ("triangles", "polylist")):
            return None
        return "no triangles"
    size = path.stat().st_size
    with path.open("rb") as mesh:
        header = mesh.read(84)
    if len(header) == 84 and size == 84 + 50 * struct.unpack("<I", header[80:])[0] and size > 84:
        return None
    return None if header.startswith(b"solid") else "not a valid STL"


@lru_cache(maxsize=None)
def mesh_facts(digest, path):
    """Return (vertices in use, vertices and faces after cleaning, is it finite)."""
    vertices, faces = mesh_checks.read(path)
    assert len(faces) and faces.min() >= 0 and faces.max() < len(vertices), f"{path}: bad index"
    used = vertices[np.unique(faces)]
    return used, mesh_checks.clean(vertices, faces), np.isfinite(used).all()


def facts(path):
    return mesh_facts(hashlib.md5(path.read_bytes()).digest(), path)


@lru_cache(maxsize=None)
def lost_faces(digest, path):
    vertices, faces = facts(path)[1]
    open_edges = mesh_checks.open_edges(vertices, faces)
    if open_edges <= MAX_OPEN_EDGES:
        return None
    holes = mesh_checks.hole_share(vertices, faces)
    if holes <= MAX_HOLES:
        return None
    return f"{holes:.0%} of the surface is small holes, {open_edges:.0%} of the edges are open"


def link_points(robot, kind):
    """Return {link: points in metres in the link's frame} from the visual or collision meshes."""
    points = {}
    for link in robot.findall("link"):
        parts = []
        for element in link.findall(kind):
            mesh = element.find("geometry/mesh")
            if mesh is None:
                continue
            path = ROOT / mesh.get("filename").split(f"package://{PACKAGE}/")[1]
            scale = [float(v) for v in (mesh.get("scale") or "1 1 1").split()]
            matrix = pose(element.find("origin"))
            parts.append(facts(path)[0] * scale @ matrix[:3, :3].T + matrix[:3, 3])
        if parts:
            points[link.get("name")] = np.concatenate(parts)
    return points


def test_models_exist():
    assert MODELS


@every_model
def test_kinematic_tree(model, args, tmp_path):
    """The URDF is one tree, and tool0 sits at the end of all moving joints."""
    text = expand(model, args)
    urdf = tmp_path / "robot.urdf"
    urdf.write_text(text)
    result = subprocess.run(["check_urdf", str(urdf)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr

    joints = ET.fromstring(text).findall("joint")
    by_child = {j.find("child").get("link"): j for j in joints}
    chain = []
    link = "tool0"
    while link in by_child:
        chain.append(by_child[link].get("name"))
        link = by_child[link].find("parent").get("link")
    # Parts beside the arm that follow a joint, such as a balancer, need not lead to tool0.
    moving = {j.get("name") for j in joints
              if j.get("type") != "fixed" and j.find("mimic") is None}
    assert moving <= set(chain), f"tool0 does not move with {moving - set(chain)}"


def test_readme_lists_every_model():
    """The README names every model, and no model that is gone."""
    text = (ROOT / "README.md").read_text()
    rows = [line.split("|") for line in text.splitlines()]
    listed = {row[2].strip(" `") for row in rows if len(row) > 4 and row[3].strip().isdigit()}
    assert listed == {model for model in MODELS if model != "kuka"}
    kuka_types = [args["kuka_type"] for _, model, args in VARIANTS if model == "kuka"]
    assert [name for name in kuka_types if f"`{name}`" not in text] == []


@every_model
def test_meshes(model, args):
    """Every mesh the model uses is in this package and can be read."""
    names = {m.get("filename") for m in ET.fromstring(expand(model, args)).iter("mesh")}
    assert names, "the model has no meshes"
    problems = {}
    for name in names:
        match = re.fullmatch(rf"package://{PACKAGE}/(.+)", name)
        error = mesh_error(ROOT / match[1]) if match else "not in this package"
        if not error and not (SHARE / match[1]).is_file():
            error = "not installed"
        if not error and not facts(ROOT / match[1])[2]:
            error = "coordinates that are not numbers"
        if error:
            problems[name] = error
    assert not problems


@every_model
def test_no_missing_faces(model, args):
    """No visual mesh is shattered, as when a tool cuts it down to too few triangles."""
    problems = {}
    for mesh in ET.fromstring(expand(model, args)).findall("link/visual/geometry/mesh"):
        path = ROOT / mesh.get("filename").split(f"package://{PACKAGE}/")[1]
        error = lost_faces(hashlib.md5(path.read_bytes()).digest(), path)
        if error:
            problems[path.name] = error
    assert not problems


@every_model
def test_collision_fits_visual(model, args):
    """Each link has a collision mesh as large as its visual mesh, give or take 2 % and 1 cm."""
    robot = ET.fromstring(expand(model, args))
    visual, collision = link_points(robot, "visual"), link_points(robot, "collision")
    assert visual.keys() == collision.keys()
    problems = {}
    for link, points in visual.items():
        size = np.linalg.norm(np.ptp(points, axis=0))
        assert 0.01 < size < 5, f"{link} is {size:.3g} m large: wrong unit?"
        other = collision[link]
        error = max(np.abs(points.min(0) - other.min(0)).max(),
                    np.abs(points.max(0) - other.max(0)).max())
        if error > 0.02 * size + 0.01:
            problems[link] = f"differs by {error:.3f} m"
    assert not problems


@every_model
def test_links_touch(model, args):
    """With all joints at zero, no link floats more than 2 cm away from the link before it."""
    robot = ET.fromstring(expand(model, args))
    points = link_points(robot, "visual")
    parents = {j.find("child").get("link"): j for j in robot.findall("joint")}
    problems = {}
    for link in points:
        matrix, parent = np.eye(4), link
        while parent in parents and (parent == link or parent not in points):
            matrix = pose(parents[parent].find("origin")) @ matrix
            parent = parents[parent].find("parent").get("link")
        if parent == link or parent not in points:
            continue
        moved = points[link] @ matrix[:3, :3].T + matrix[:3, 3]
        low, high = points[parent].min(axis=0), points[parent].max(axis=0)
        gap = np.linalg.norm(np.maximum(0, np.maximum(low - moved, moved - high)), axis=1).min()
        if gap > 0.02:
            problems[link] = f"{gap:.3f} m from {parent}"
    assert not problems


@every_model
def test_wrist_stays_level(model, args):
    """On four-axis arms whose rods hold the wrist, the flange points down in any pose."""
    joints = ET.fromstring(expand(model, args)).findall("joint")
    by_child = {j.find("child").get("link"): j for j in joints}
    moving = [j for j in joints if j.get("type") != "fixed" and j.find("mimic") is None]
    if len(moving) != 4 or not any(j.find("mimic") is not None for j in joints):
        return
    for share in (0.0, 0.3, 0.6, 1.0):
        angles = {}
        for joint in moving:
            low, high = (float(joint.find("limit").get(k)) for k in ("lower", "upper"))
            angles[joint.get("name")] = low + share * (high - low)
        matrix, link = np.eye(4), "tool0"
        while link in by_child:
            joint = by_child[link]
            angle, mimic = angles.get(joint.get("name"), 0.0), joint.find("mimic")
            if mimic is not None:
                angle = angles[mimic.get("joint")] * float(mimic.get("multiplier"))
            turn = np.eye(4)
            if angle:
                axis = [float(v) for v in joint.find("axis").get("xyz").split()]
                assert axis[:2] == [0, 0], f"{joint.get('name')}: axis {axis}"
                turn[:2, :2] = [[math.cos(angle), -math.sin(angle) * axis[2]],
                                [math.sin(angle) * axis[2], math.cos(angle)]]
            matrix = pose(joint.find("origin")) @ turn @ matrix
            link = joint.find("parent").get("link")
        assert np.allclose(matrix[:3, 2], [0, 0, -1], atol=1e-5), f"tilted at {angles}"


@every_model
def test_joints(model, args):
    """Joint limits are usable and match config/<model>/joint_limits.yaml."""
    joints = {j.get("name"): j for j in ET.fromstring(expand(model, args)).iter("joint")}
    moving = {n: j for n, j in joints.items() if j.get("type") in ("revolute", "prismatic")}
    assert moving, "the model has no moving joints"
    for name, joint in moving.items():
        limit = joint.find("limit")
        # Equal limits are a locked axis, as on some palletizers.
        assert float(limit.get("lower")) <= float(limit.get("upper")), name
        assert float(limit.get("velocity")) > 0, name
        axis = [float(v) for v in joint.find("axis").get("xyz").split()]
        assert math.isclose(math.hypot(*axis), 1, abs_tol=1e-3), f"{name}: axis {axis}"
    if model == "kuka":
        return  # its limits are in degrees and read by the xacro itself
    config = yaml.safe_load((ROOT / "config" / model / "joint_limits.yaml").read_text())
    for name, expected in config["joint_limits"].items():
        limit = moving[name].find("limit")
        for attribute, key in (("lower", "min_position"), ("upper", "max_position"),
                               ("velocity", "max_velocity")):
            assert math.isclose(float(limit.get(attribute)), expected[key], abs_tol=1e-3), (
                f"{name} {attribute}"
            )


@every_model
def test_prefix(model, args):
    """The prefix reaches every link and joint, so two robots can share one URDF."""
    argument = "tf_prefix" if model == "kuka" else "prefix"
    robot = ET.fromstring(expand(model, {**args, argument: PREFIX}))
    names = [e.get("name") for tag in ("link", "joint") for e in robot.findall(tag)]
    assert [n for n in names if n != "world" and not n.startswith(PREFIX)] == []
