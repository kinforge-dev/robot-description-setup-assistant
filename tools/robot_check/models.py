"""The robot models of the package that is checked. The tests of a package can use this too."""
import math
import os
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pytest
import xacro

ROOT = Path(os.environ["ROBOT_PACKAGE"]).resolve()
PACKAGE = ET.parse(ROOT / "package.xml").findtext("name")
MODELS = sorted(p.name[: -len(".urdf.xacro")] for p in (ROOT / "urdf").glob("*.urdf.xacro"))


def variants():
    """Yield (id, model, xacro args) for every robot, expanding kuka.urdf.xacro's types."""
    for model in MODELS:
        if model != "kuka":
            yield model, model, {}
            continue
        for config in sorted((ROOT / "config").glob("*/default_kinematics.yaml")):
            # The YAML has xacro-only tags such as !degrees, so do not parse it here.
            dof = "7" if "\n  link_7:" in config.read_text() else "6"
            name = config.parent.name
            yield f"kuka-{name}", model, {"name": "kuka", "kuka_type": name, "dof": dof}


VARIANTS = list(variants())
every_model = pytest.mark.parametrize(
    "model, args", [v[1:] for v in VARIANTS], ids=[v[0] for v in VARIANTS]
)


def expand(model, args):
    path = ROOT / "urdf" / f"{model}.urdf.xacro"
    return xacro.process_file(str(path), mappings=args).toxml()


def pose(element):
    """Return the 4x4 matrix of an <origin> element, or of none."""
    matrix = np.eye(4)
    if element is not None:
        r, p, y = (float(v) for v in (element.get("rpy") or "0 0 0").split())
        turns = (((1, 2), r), ((2, 0), p), ((0, 1), y))
        for (i, j), angle in turns:
            turn = np.eye(4)
            turn[[i, j], [i, j]] = math.cos(angle)
            turn[j, i], turn[i, j] = math.sin(angle), -math.sin(angle)
            matrix = turn @ matrix
        matrix[:3, 3] = [float(v) for v in (element.get("xyz") or "0 0 0").split()]
    return matrix


def joint_axes(model, args):
    """Return the direction of every moving joint at zero, and the 4x4 matrix of tool0."""
    joints = ET.fromstring(expand(model, args)).findall("joint")
    by_child = {j.find("child").get("link"): j for j in joints}
    chain, link = [], "tool0"
    while link in by_child:
        chain.insert(0, by_child[link])
        link = by_child[link].find("parent").get("link")
    axes, matrix = {}, np.eye(4)
    for joint in chain:
        matrix = matrix @ pose(joint.find("origin"))
        if joint.get("type") != "fixed" and joint.find("mimic") is None:
            axis = [float(v) for v in joint.find("axis").get("xyz").split()]
            axes[joint.get("name")] = matrix[:3, :3] @ axis
    return axes, matrix
