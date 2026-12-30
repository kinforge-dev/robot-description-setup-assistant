"""The bases and simple tools of rdsa_parts, as Gazebo and KDL read them (#175, #222)."""
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

MACROS = sorted((Path(__file__).resolve().parents[1] / "rdsa_parts/urdf").glob("*_macro.xacro"))


def test_there_are_bases_and_tools():
    assert len(MACROS) == 7  # five bases, a vacuum cup and an adapter plate


@pytest.mark.parametrize("path", MACROS, ids=lambda p: p.stem)
def test_each_link_with_a_shape_has_a_mass(path):
    for link in ET.parse(path).getroot().iter("link"):
        if link.find("visual") is None:
            continue  # a frame, such as mount_point
        inertial = link.find("inertial")
        assert inertial is not None, link.get("name")
        assert float(inertial.find("mass").get("value")) > 0
        tensor = inertial.find("inertia")
        assert all(float(tensor.get(k)) == 0 for k in ("ixy", "ixz", "iyz"))
        ixx, iyy, izz = (float(tensor.get(k)) for k in ("ixx", "iyy", "izz"))
        assert min(ixx, iyy, izz) > 0
        # A real body: each moment is at most the sum of the others.
        assert ixx <= iyy + izz and iyy <= ixx + izz and izz <= ixx + iyy
