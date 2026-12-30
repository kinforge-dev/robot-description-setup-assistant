"""The page and the server know the kinds of parts the same way (#209)."""
import json
import re
from pathlib import Path

from rdsa.assembly import ID_ORDER, ORDER
from rdsa.catalog.files import FLANGES

PARTS = Path(__file__).parents[2] / "frontend/src/parts.ts"


def constant(name: str):
    """The value of a constant of parts.ts, as JSON."""
    found = re.search(rf"export const {name}\b[^=]*= (.*?);\n", PARTS.read_text(), re.S)
    assert found, name
    text = re.sub(r"(\w+):", r'"\1":', found.group(1))  # keys in quotes
    return json.loads(re.sub(r",(\s*[}\]])", r"\1", text))  # no trailing commas


def test_from_the_floor_up():
    assert tuple(constant("FLOOR_UP")) == ORDER


def test_the_arm_first_in_an_id():
    assert tuple(constant("ID_ORDER")) == ID_ORDER


def test_the_flanges():
    assert constant("FLANGES") == FLANGES
