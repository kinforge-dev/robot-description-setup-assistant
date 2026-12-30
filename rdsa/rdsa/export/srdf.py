"""A starting SRDF for the MoveIt Setup Assistant (#217): what the assembly already says.

The arm group is the chain from the link before the first moving joint of the arm to its flange,
the gripper group all links above the flange, and links that share a joint never collide. The
Setup Assistant adds the rest, such as the full collision matrix.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

MOVING = {"revolute", "continuous", "prismatic"}


def _link(joint: ET.Element, end: str) -> str:
    """The parent or child link of a joint."""
    found = joint.find(end)
    return "" if found is None else found.get("link", "")


def _home(joint: ET.Element) -> float:
    """Zero, or the limit nearest to it."""
    limit = joint.find("limit")
    if limit is None or joint.get("type") == "continuous":
        return 0.0
    return min(max(0.0, float(limit.get("lower", 0))), float(limit.get("upper", 0)))


def starter_srdf(urdf: str, flange: str, has_gripper: bool) -> str | None:
    """None if the flange of the arm is not a link of this robot."""
    robot = ET.fromstring(urdf)
    joints = list(robot.iter("joint"))
    by_child = {_link(j, "child"): j for j in joints}
    if flange not in {link.get("name") for link in robot.iter("link")}:
        return None
    path: list[ET.Element] = []  # the joints from the root up to the flange
    link = flange
    while link in by_child:
        path.insert(0, by_child[link])
        link = _link(by_child[link], "parent")
    moving = [j for j in path if j.get("type") in MOVING and j.find("mimic") is None]
    if not moving:
        return None
    base = _link(moving[0], "parent")
    out = ET.Element("robot", name=robot.get("name", "robot"))
    out.append(ET.Comment(" A start for MoveIt: see docs/next-steps.md of the assistant. "))
    arm = ET.SubElement(out, "group", name="arm")
    ET.SubElement(arm, "chain", base_link=base, tip_link=flange)
    if has_gripper:
        above = {flange}
        links: list[str] = []
        changed = True
        while changed:
            changed = False
            for joint in joints:
                parent, child = _link(joint, "parent"), _link(joint, "child")
                if parent in above and child not in above:
                    above.add(child)
                    links.append(child)
                    changed = True
        if links:
            gripper = ET.SubElement(out, "group", name="gripper")
            for name in links:
                ET.SubElement(gripper, "link", name=name)
    home = ET.SubElement(out, "group_state", name="home", group="arm")
    for joint in moving:
        ET.SubElement(home, "joint", name=joint.get("name", ""), value=f"{_home(joint):g}")
    if has_gripper and out.find("group[@name='gripper']") is not None:
        ET.SubElement(out, "end_effector", name="gripper", parent_link=flange, group="gripper",
                      parent_group="arm")
    for joint in joints:
        ET.SubElement(out, "disable_collisions", link1=_link(joint, "parent"),
                      link2=_link(joint, "child"), reason="Adjacent")
    ET.indent(out)
    return '<?xml version="1.0"?>\n' + ET.tostring(out, encoding="unicode") + "\n"
