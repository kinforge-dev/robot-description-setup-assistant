import logging

import pytest
from conftest import add_package

from rdsa.catalog import Catalog, CatalogError, Filter, find_files, read_file


def ids(parts):
    return [part.id for part in parts]


def test_finds_the_catalog_of_every_installed_package(workspace, caplog):
    with caplog.at_level(logging.WARNING):
        catalog = Catalog.installed()
    assert ids(catalog.parts) == ["cobot", "hand", "m_10ia", "stand"]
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
])
def test_mistakes_are_reported(tmp_path, text, message):
    path = tmp_path / "catalog.yaml"
    path.write_text(text)
    with pytest.raises(CatalogError, match=message):
        read_file(path, package="p")


@pytest.mark.parametrize("wanted, expected", [
    (Filter(), ["cobot", "hand", "m_10ia", "stand"]),
    (Filter(type="base"), ["stand"]),
    (Filter(category="acme"), ["cobot", "m_10ia"]),
    (Filter(degrees_of_freedom=6), ["cobot", "m_10ia"]),
    (Filter(collaborative_only=True), ["cobot"]),
    (Filter(min_payload=6), ["m_10ia"]),
    (Filter(max_payload=6), ["hand"]),  # not those without a known payload
    (Filter(min_reach=1000, max_reach=2000), ["m_10ia"]),
    (Filter(search_text="m10ia"), ["m_10ia"]),
    (Filter(search_text="7l ACME"), ["m_10ia"]),
    (Filter(search_text="collaborative"), ["cobot"]),
    (Filter(search_text="acme nothing"), []),
])
def test_filter(workspace, wanted, expected):
    assert ids(Catalog.installed().find(wanted)) == expected


def test_only_packages_with_a_catalog_are_read(workspace):
    assert [path.parent.name for path in find_files()] == ["acme_descriptions", "parts"]
