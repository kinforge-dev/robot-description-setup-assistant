"""Check that a URDF is one tree. xacro only checks that it is XML."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from collections import Counter

ROOT = "world"
SHOWN = 5  # names in a message


def _names(names: list[str]) -> str:
    more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
    return ", ".join(names[:SHOWN]) + more


def _cycles(links: list[str], parents: dict[str, str]) -> list[list[str]]:
    """Each cycle once, from parent to child, such as [a, b, a]."""
    found, seen = [], set()
    for start in links:
        path = []
        link = start
        while link in parents and link not in seen:
            seen.add(link)
            path.append(link)
            link = parents[link]
        if link in path:
            found.append([link, *reversed(path[path.index(link):])])
    return found


def tree_problems(urdf: str) -> list[str]:
    """What keeps this URDF from being one tree that starts at the link "world"."""
    try:
        robot = ET.fromstring(urdf)
    except ET.ParseError as error:
        return [f"not XML: {error}"]
    problems = []
    names = {kind: [node.get("name") for node in robot.findall(kind)] for kind in ("link", "joint")}
    for kind, found in names.items():
        if not all(found):
            problems.append(f"a {kind} has no name")
        problems += [f"more than one {kind} is called {name}"
                     for name, count in Counter(filter(None, found)).items() if count > 1]
    links = list(dict.fromkeys(filter(None, names["link"])))

    joints_to: dict[str, list[str]] = {}  # child link -> joints
    parents: dict[str, str] = {}  # child link -> parent link
    for joint in robot.findall("joint"):
        name = joint.get("name")
        ends = {}
        for end in ("parent", "child"):
            node = joint.find(end)
            ends[end] = link = node.get("link") if node is not None else None
            if not link:
                problems.append(f"joint {name}: has no {end} link")
            elif link not in links:
                problems.append(f"joint {name}: {end} link {link} does not exist")
        if ends["child"] in links:
            joints_to.setdefault(ends["child"], []).append(str(name))
            if ends["parent"] in links:
                parents.setdefault(ends["child"], ends["parent"])
    problems += [f"link {link} has {len(joints)} parents: {_names(joints)}"
                 for link, joints in joints_to.items() if len(joints) > 1]

    cycles = _cycles(links, parents)
    problems += [f"cycle: {' -> '.join(cycle)}" for cycle in cycles]
    if ROOT not in links:
        return [*problems, f"no link is called {ROOT}"]
    children: dict[str, list[str]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    reached, to_visit = set(), [ROOT]
    while to_visit:
        link = to_visit.pop()
        if link not in reached:
            reached.add(link)
            to_visit += children.get(link, [])
    in_cycles = {link for cycle in cycles for link in cycle}
    loose = [link for link in links if link not in reached | in_cycles]
    if loose:
        problems.append(f"not connected to {ROOT}: {_names(loose)}")
    return problems
