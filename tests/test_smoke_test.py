"""Does smoke_test.py find a broken robot? It needs a running app for everything else."""
import xml.etree.ElementTree as ET

import pytest
from smoke_test import check_tree


def robot(links: str, *joints: str) -> ET.Element:
    """A URDF from "a b" and "parent>child"."""
    root = ET.Element("robot")
    for name in links.split():
        ET.SubElement(root, "link", name=name)
    for joint in joints:
        parent, child = joint.split(">")
        node = ET.SubElement(root, "joint", name=f"{parent}_{child}")
        ET.SubElement(node, "parent", link=parent)
        ET.SubElement(node, "child", link=child)
    return root


def test_a_tree_is_fine():
    check_tree(robot("world a b c", "world>a", "a>b", "a>c"))


@pytest.mark.parametrize("urdf, message", [
    (robot("world a", "world>a", "nowhere>a"), "missing"),
    (robot("world a a", "world>a"), "two links"),
    (robot("world a", "world>a", "world>a"), "two joints"),
    (robot("world a b", "world>a", "world>b", "a>b"), "twice"),
    (robot("world a", "world>a", "a>world"), "twice"),
    (robot("world a b c", "world>a", "b>c", "c>b"), "not connected"),
    (robot("a b", "a>b"), "no link is called world"),
])
def test_a_broken_tree_is_found(urdf, message):
    with pytest.raises(AssertionError, match=message):
        check_tree(urdf)
