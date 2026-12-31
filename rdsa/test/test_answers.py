"""The answers of the API and the types of the page agree (#210).

frontend/src/api.ts writes the types by hand, with their comments. This test reads them and
compares each field, and whether it may be left out, with the models of rdsa.catalog.answers.
"""
import re
from pathlib import Path

import pytest
from pydantic import BaseModel
from rdsa.catalog.answers import (
    BadgeOut,
    BrandOut,
    PartOut,
    SourceOut,
    SpecificationsOut,
    UrdfOut,
)

API = Path(__file__).resolve().parents[2] / "frontend/src/api.ts"


def interfaces(text: str) -> dict[str, dict[str, bool]]:
    """Each interface: its fields, and whether each one may be left out."""
    found = {}
    for name, body in re.findall(r"^export interface (\w+) \{\n(.*?)^\}", text, re.M | re.S):
        found[name] = {field: bool(optional) for field, optional in
                       re.findall(r"^  (\w+)(\??):", body, re.M)}
    return found


def fields(model: type[BaseModel]) -> dict[str, bool]:
    return {name: not info.is_required() for name, info in model.model_fields.items()}


TYPES = interfaces(API.read_text(encoding="utf-8"))
# Fields that only the browser sets: the user's own parts, and the frames of a joined model.
BROWSER = {"RobotConfig": {"custom"}, "UrdfResponse": {"frames"}}


@pytest.mark.parametrize(("interface", "model"), [
    ("RobotConfig", PartOut), ("RobotSpecifications", SpecificationsOut),
    ("CategoryInfo", BrandOut), ("PackageSource", SourceOut),
    ("CompatibilityBadge", BadgeOut)])
def test_same_fields(interface, model):
    page = {k: v for k, v in TYPES[interface].items() if k not in BROWSER.get(interface, ())}
    assert page == fields(model)


def test_model_answer():
    # The website sends no revision and no error, so the page may go without them.
    page = TYPES["UrdfResponse"]
    assert set(page) - BROWSER["UrdfResponse"] == set(fields(UrdfOut))
    assert not page["urdf_xml"] and not page["mesh_base"]


def test_reads_the_interfaces():
    text = "export interface A {\n  b: string;\n  c?: number; // why\n}\n"
    assert interfaces(text) == {"A": {"b": False, "c": True}}

