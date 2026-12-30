import json
import logging
from pathlib import Path

import pytest
from conftest import add_package
from rdsa.catalog import Catalog, CatalogError, Filter, find_files, read_file
from rdsa.catalog.answers import part_json


def ids(parts):
    return [part.id for part in parts]


def test_finds_the_catalog_of_every_installed_package(workspace, caplog):
    with caplog.at_level(logging.WARNING):
        catalog = Catalog.installed()
    assert ids(catalog.parts) == ["cobot", "m_10ia", "hand", "stand"]
    assert [brand.name for brand in catalog.brands] == ["Acme", "Tools & More", "Bases"]
    assert "not_installed is not installed: 1 of its models" in caplog.text


def test_an_entry_needs_little_when_the_files_follow_the_convention(workspace):
    arm = Catalog.installed().get("m_10ia")
    assert (arm.package, arm.xacro) == ("acme_descriptions", "urdf/m_10ia_macro.xacro")
    assert (arm.type, arm.macro, arm.prefix, arm.flange) == ("arm", "m_10ia", "prefix", "tool0")
    assert arm.image.read_text() == "picture"
    assert arm.description == "Acme industrial robot"
    assert Catalog.installed().get("cobot").description == "Acme collaborative robot"


def test_a_brand_can_set_values_for_all_its_parts(workspace):
    hand = Catalog.installed().get("hand")
    assert (hand.package, hand.xacro) == ("other_tools", "urdf/all_tools.xacro")
    assert (hand.macro, hand.prefix) == ("tool", "tf_prefix")
    assert hand.args == {"model": "hand", "fingers": "2"}


def test_a_broken_file_does_not_hide_the_others(workspace, caplog):
    add_package(workspace, "broken", {"catalog.yaml": "catalog_version: 1\nbrands: ["})
    assert len(Catalog.installed().parts) == 4
    assert "Skipped a catalog file" in caplog.text


def test_the_first_package_keeps_an_id_that_two_use(workspace, caplog):
    add_package(workspace, "zz_copy", {"catalog.yaml": (
        "catalog_version: 1\nbrands: {zz: {name: Z, parts: {cobot: {name: Other}}}}")})
    assert Catalog.installed().get("cobot").name == "Acme Cobot"
    assert "lists cobot, which acme_descriptions has already" in caplog.text


@pytest.mark.parametrize("text, message", [
    ("robots: {}", "unknown key robots"),
    ("catalog_version: 2\nbrands: {}", "catalog_version must be 1"),
    ("catalog_version: 1", "expected a mapping"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {}}}}", "x: name is missing"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: null}}}", "expected a mapping"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x-1: {name: X}}}}", "an id is made of"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, paylod_kg: 1}}}}",
     "unknown key paylod_kg"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, payload_kg: -1}}}}",
     "payload_kg cannot be -1"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, payload_kg: 5 kg}}}}",
     "payload_kg cannot be '5 kg'"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, axes: 6.5}}}}",
     "axes cannot be 6.5"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, type: leg}}}}",
     "type cannot be 'leg'"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, flange_rpy: 0 0}}}}",
     "flange_rpy must be three numbers"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, flange_rpy: 0 nan 0}}}}",
     "flange_rpy must be three numbers"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, flange_rpy: a b c}}}}",
     "flange_rpy must be three numbers"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, type: end_effector, "
     "tcp: 0 0}}}}", "tcp must be three numbers"),
    ("catalog_version: 1\nbrands: {a: {name: A, parts: {x: {name: X, tcp: 0 0 0.1}}}}",
     "only an end-effector has a tcp"),
])
def test_mistakes_are_reported(tmp_path, text, message):
    path = tmp_path / "catalog.yaml"
    path.write_text(text)
    with pytest.raises(CatalogError, match=message):
        read_file(path, package="p")


def brand(text: str) -> str:
    return f"catalog_version: 1\nbrands: {{a: {{name: A, {text}}}}}"


# What is wrong, and where the message says it is.
WRONG_SHAPES = {
    "[]": "catalog.yaml: expected a mapping, not a list",
    "": "catalog.yaml: expected a mapping, not nothing",
    "{1: x, a: y}": "catalog.yaml: unknown key 1, a",
    "catalog_version: 1\nbrands: [abb]": "catalog.yaml: brands: expected a mapping, not a list",
    "catalog_version: 1\nbrands: 5": "catalog.yaml: brands: expected a mapping",
    "catalog_version: 1\nbrands: {a: b}": "catalog.yaml: a: expected a mapping, not text",
    "catalog_version: 1\nbrands: {3: {name: A}}": "catalog.yaml: 3: expected text as the id",
    brand("parts: [ur3]"): "catalog.yaml: a: parts: expected a mapping, not a list",
    brand("parts: ur3"): "a: parts: expected a mapping, not text",
    brand("parts: 0"): "a: parts: expected a mapping, not a number",
    brand("parts: {x: [1]}"): "a: x: expected a mapping, not a list",
    brand("parts: {x: X}"): "a: x: expected a mapping, not text",
    brand("args: null, parts: {x: {name: X}}"): "a: args: expected a mapping, not nothing",
    brand("args: [1]"): "a: args: expected a mapping, not a list",
    brand("parts: {x: {name: X, args: null}}"): "x: args: expected a mapping, not nothing",
    brand("parts: {x: {name: X, args: [1]}}"): "x: args: expected a mapping, not a list",
    brand("parts: {x: {name: X, args: {b: null}}}"): "x: args: b: expected text, not nothing",
    brand("args: {b: {c: d}}"): "a: args: b: expected text, not a mapping",
    brand("parts: {x: {name: [X]}}"): "x: name: expected text, not a list",
    brand("parts: {x: {name: X, xacro: null}}"): "x: xacro: expected text, not nothing",
    brand("website: {}"): "a: website: expected text, not a mapping",
    brand("package: [p]"): "a: package: expected text, not a list",
    brand("parts: {x: {name: X, payload_kg: [5]}}"): "x: payload_kg cannot be [5]",
    brand("parts: {x: {name: X, payload_kg: .nan}}"): "x: payload_kg cannot be nan",
    brand("parts: {x: {name: X, reach_mm: .inf}}"): "x: reach_mm cannot be inf",
}


@pytest.mark.parametrize("package", ["aaa_wrong", "zzz_wrong"])  # read first, and read last
@pytest.mark.parametrize("text", WRONG_SHAPES)
def test_a_wrong_shape_is_reported_and_hides_nothing_else(workspace, caplog, text, package):
    add_package(workspace, package, {"catalog.yaml": text})
    catalog = Catalog.installed()
    assert ids(catalog.find(Filter(search_text="acme"))) == ["cobot", "m_10ia"]
    assert len(catalog.parts) == 4
    message, = (r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)
    assert f"{package}/catalog.yaml: " in message
    assert WRONG_SHAPES[text] in message


def test_a_file_in_another_encoding_is_reported(tmp_path):
    path = tmp_path / "catalog.yaml"
    path.write_bytes("catalog_version: 1 # für".encode("latin-1"))
    with pytest.raises(CatalogError, match="catalog.yaml: .*utf-8"):
        read_file(path, package="p")


def test_optional_fields_can_be_left_out(tmp_path):
    path = tmp_path / "catalog.yaml"
    path.write_text("catalog_version: 1\nbrands:\n  a: {name: 3}\n  b: {name: B, parts: }\n"
                    "  c: {name: C, parts: {x: {name: 7, args: {n: 2, flag: false, empty: ''}}}}")
    brands, (part,) = read_file(path, package="p")
    assert [b.name for b in brands] == ["3", "B", "C"]
    assert (part.name, part.args) == ("7", {"n": "2", "flag": "False", "empty": ""})


@pytest.mark.parametrize(("text", "kept"), [
    ("' 0 0 0.0'", "0 0 0"), ("'-0 0 0'", "0 0 0"), ("'0  -1.5708 0'", "0 -1.5708 0"),
    ("'0 0 3.14159265'", "0 0 3.14159265")])
def test_a_flange_turn_is_read_as_numbers(tmp_path, text, kept):
    """The browser compares numbers, so the server must not see a turn in "0 0 0.0" (#174)."""
    path = tmp_path / "catalog.yaml"
    path.write_text(f"catalog_version: 1\nbrands: {{a: {{name: A, parts: {{x: {{name: X, "
                    f"flange_rpy: {text}}}}}}}}}")
    _, (part,) = read_file(path, package="p")
    assert part.flange_rpy == kept


def test_a_gripper_can_have_a_tool_point(tmp_path):
    """#215: metres from where the gripper is mounted, as "x y z"."""
    path = tmp_path / "catalog.yaml"
    path.write_text("catalog_version: 1\nbrands: {a: {name: A, type: end_effector, parts: "
                    "{x: {name: X, tcp: '0  0 0.149'}, y: {name: Y}}}}")
    _, (x, y) = read_file(path, package="p")
    assert (x.tcp, y.tcp) == ("0 0 0.149", "")


def test_args_can_name_the_package_and_the_part(tmp_path):
    path = tmp_path / "catalog.yaml"
    path.write_text("catalog_version: 1\nbrands: {a: {name: A, args: {from: '{package}/{id}'}, "
                    "parts: {x: {name: X, package: other}, y: {name: Y}}}}")
    parts = read_file(path, package="p")[1]
    assert [part.args["from"] for part in parts] == ["other/x", "p/y"]


def test_a_mistake_in_our_own_code_is_not_hidden(workspace, monkeypatch):
    monkeypatch.setattr("rdsa.catalog.catalog.read_file", lambda path, package: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        Catalog.installed()


# The website filters in the browser. Its test (hosted.test.ts) uses the same file.
CASES = json.loads(
    (Path(__file__).parents[2] / "frontend/src/__tests__/filterCases.json").read_text())


def test_the_filter_cases_are_about_this_catalog(workspace):
    assert CASES["robots"] == [part_json(part) for part in Catalog.installed().parts]


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: str(case["filter"]))
def test_filter(workspace, case):
    assert ids(Catalog.installed().find(Filter(**case["filter"]))) == case["found"]


def test_only_packages_with_a_catalog_are_read(workspace):
    assert [path.parent.name for path in find_files()] == ["acme_descriptions", "parts"]


def test_the_catalog_is_in_order_of_kind_brand_and_name(tmp_path):
    """#222: arms first, then grippers, then bases; by brand and model, with UR3 before UR10."""
    path = tmp_path / "catalog.yaml"
    path.write_text("""catalog_version: 1
brands:
  zeta: {name: Alpha Robots, parts: {ur10: {name: UR10}, ur3: {name: UR3}, ur3e: {name: UR3e}}}
  alpha: {name: Zeta, parts: {a1: {name: A1}}}
  bases: {name: Bases, type: base, parts: {plate: {name: Plate}}}
  tools: {name: Robotiq, type: end_effector, parts: {g: {name: Gripper}}}
""")
    brands, parts = read_file(path, package="p")
    assert ids(Catalog(brands, parts).parts) == ["ur3", "ur3e", "ur10", "a1", "g", "plate"]
