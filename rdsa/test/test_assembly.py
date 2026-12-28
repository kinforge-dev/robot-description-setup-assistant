import io
import xml.etree.ElementTree as ET
import zipfile

import pytest

from rdsa.assembly import Assembly, AssemblyError
from rdsa.catalog import Catalog
from rdsa.export import package_files, package_name, package_zip


@pytest.fixture
def of(workspace):
    catalog = Catalog.installed()
    return lambda *ids: Assembly.of(*(catalog.get(part_id) for part_id in ids))


def tree(urdf: str) -> dict[str, str]:
    """child link -> parent link"""
    return {joint.find("child").get("link"): joint.find("parent").get("link")
            for joint in ET.fromstring(urdf).iter("joint")}


def test_the_parts_stand_on_each_other_in_any_order(of):
    assert tree(of("hand", "m_10ia", "stand").urdf()) == {
        "mount_point": "world", "base_link": "mount_point", "tool0": "base_link",
        "hand": "tool0"}


def test_a_single_part_stands_in_the_world(of):
    assert tree(of("m_10ia").urdf()) == {"base_link": "world", "tool0": "base_link"}
    assert tree(of("hand").urdf()) == {"hand": "world"}


def test_names_and_titles(of):
    everything = of("stand", "hand", "m_10ia")
    assert everything.id == "m_10ia_hand_stand"
    assert everything.title == "Acme M-10iA/7L with Hand on Stand"
    assert of("m_10ia", "hand").title == "Acme M-10iA/7L with Hand"
    assert of("hand").title == "Hand"


@pytest.mark.parametrize("ids, message", [
    ((), "at least one part"),
    (("m_10ia", "cobot"), "one part of each kind"),
    (("hand", "stand"), "needs an arm"),
])
def test_parts_that_do_not_go_together(of, ids, message):
    with pytest.raises(AssemblyError, match=message):
        of(*ids)


def test_an_error_of_xacro_is_reported(of, workspace):
    (workspace / "share/acme_descriptions/urdf/cobot_macro.xacro").write_text("<robot/>")
    with pytest.raises(AssemblyError, match="xacro failed"):
        of("cobot").urdf()


def test_the_package_holds_the_file_that_the_3d_view_shows(of):
    assembly = of("m_10ia", "hand", "stand")
    files = package_files(assembly)
    assert files["urdf/m_10ia_hand_stand.urdf.xacro"] == assembly.xacro()
    depends = [e.text for e in ET.fromstring(files["package.xml"]).iter("exec_depend")]
    assert {"parts", "acme_descriptions", "other_tools", "xacro"} <= set(depends)
    assert "(https://example.com/acme_descriptions)" in files["README.md"]
    compile(files["launch/view.launch.py"], "view.launch.py", "exec")
    assert "m_10ia_hand_stand.urdf.xacro" in files["launch/view.launch.py"]


def test_the_zip_has_one_folder_with_the_name_of_the_package(of):
    assembly = of("m_10ia")
    assert package_name(assembly) == "m_10ia_bringup"
    with zipfile.ZipFile(io.BytesIO(package_zip(assembly))) as archive:
        assert {name.split("/")[0] for name in archive.namelist()} == {"m_10ia_bringup"}
