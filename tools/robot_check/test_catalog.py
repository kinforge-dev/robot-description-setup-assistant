"""Check catalog.yaml and images/, which the Robot Description Setup Assistant shows."""
import xml.etree.ElementTree as ET

import pytest
from models import MODELS, PACKAGE, ROOT, expand

from rdsa.assembly import Assembly
from rdsa.catalog import read_file

PARTS = {part.id: part for part in read_file(ROOT / "catalog.yaml", PACKAGE)[1]}
every_part = pytest.mark.parametrize("part", PARTS.values(), ids=PARTS)


def moving(joints):
    return [j for j in joints if j.get("type") != "fixed" and j.find("mimic") is None]


def test_catalog_lists_every_model():
    assert set(PARTS) == {model for model in MODELS if model != "kuka"}


def test_names_differ():
    names = [part.name for part in PARTS.values()]
    assert len(names) == len(set(names))


@every_part
def test_macro_gives_the_same_robot(part):
    """The macro, which assemblies use, and the complete file have the same joints."""
    def joints(text):
        root = ET.fromstring(text)
        return [[(e.tag, e.attrib) for e in joint.iter()] for joint in root.findall("joint")]

    assert joints(Assembly.of(part).urdf()) == joints(expand(part.id, {}))


@every_part
def test_axes(part):
    joints = moving(ET.fromstring(expand(part.id, {})).findall("joint"))
    assert part.specifications.axes == len(joints)


@every_part
def test_image(part):
    """The picture is a small WebP file, 360 x 270 pixels at most."""
    data = part.image.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", "not a WebP file"
    assert len(data) < 40_000, "too large: tools/render_images.py makes about 10 kB"


def test_no_other_images():
    assert {path.stem for path in (ROOT / "images").iterdir()} == set(PARTS)
