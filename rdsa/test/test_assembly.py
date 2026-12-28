import io
import xml.etree.ElementTree as ET
import zipfile

import pytest

from rdsa.assembly import Assembly, AssemblyError, expand
from rdsa.assembly.tree import tree_problems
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


# ---- the tree check -----------------------------------------------------------------------
def robot(links: str, *joints: str) -> str:
    """A URDF from "a b" and "name:parent>child"."""
    text = "".join(f'<link name="{name}"/>' for name in links.split())
    for joint in joints:
        name, ends = joint.split(":")
        parent, child = ends.split(">")
        text += (f'<joint name="{name}" type="fixed"><parent link="{parent}"/>'
                 f'<child link="{child}"/></joint>')
    return f"<robot name='r'>{text}</robot>"


@pytest.mark.parametrize("urdf, message", [
    (robot("world a", "j:world>a", "k:nowhere>a"), "joint k: parent link nowhere does not exist"),
    (robot("world a", "j:world>a", "k:a>nowhere"), "joint k: child link nowhere does not exist"),
    (robot("world a a", "j:world>a"), "more than one link is called a"),
    (robot("world a b", "j:world>a", "j:a>b"), "more than one joint is called j"),
    (robot("world a b", "j:world>a", "k:world>b", "l:a>b"), "link b has 2 parents: k, l"),
    (robot("world a", "j:world>a", "k:a>world"), "cycle: world -> a -> world"),
    # Only one link has no parent here, so counting them is not enough.
    (robot("world a b c", "j:world>a", "k:b>c", "l:c>b"), "cycle: b -> c -> b"),
    (robot("world a b", "j:world>a"), "not connected to world: b"),
    (robot("a b", "j:a>b"), "no link is called world"),
    ("<robot><link name='world'/><link/></robot>", "a link has no name"),
    ("<robot><link name='world'/><joint name='j'/></robot>", "joint j: has no parent link"),
])
def test_a_broken_tree_is_reported(urdf, message):
    assert message in "; ".join(tree_problems(urdf))


def test_a_long_list_of_loose_links_is_cut_short():
    problem, = tree_problems(robot("world " + " ".join(f"l{n}" for n in range(40))))
    assert problem.endswith("l0, l1, l2, l3, l4 and 35 more")


def test_a_wrong_flange_is_an_error_that_names_the_link(of, workspace):
    path = workspace / "share/acme_descriptions/catalog.yaml"
    path.write_text(path.read_text().replace("payload_kg: 7", "payload_kg: 7, flange: wrong_frame"))
    broken = Assembly.of(*(Catalog.installed().get(i) for i in ("m_10ia", "hand")))
    with pytest.raises(AssemblyError, match="parent link wrong_frame does not exist"):
        broken.urdf()
    assert Assembly.of(Catalog.installed().get("m_10ia")).urdf()  # alone it is fine


def test_mimic_joints_and_a_prefix_are_fine(of, workspace):
    path = workspace / "share/other_tools/urdf/all_tools.xacro"
    path.write_text(path.read_text().replace('<link name="${tf_prefix}hand"/>', """
      <link name="${tf_prefix}hand"/><link name="${tf_prefix}finger"/>
      <joint name="${tf_prefix}finger_joint" type="prismatic">
        <parent link="${tf_prefix}hand"/><child link="${tf_prefix}finger"/>
        <limit lower="0" upper="1" effort="1" velocity="1"/>
        <mimic joint="${tf_prefix}joint_1"/>
      </joint>"""))
    text = of("m_10ia", "hand", "stand").xacro().replace('name="prefix" default=""',
                                                         'name="prefix" default="left_"')
    assert tree(expand(text))["left_finger"] == "left_hand"
