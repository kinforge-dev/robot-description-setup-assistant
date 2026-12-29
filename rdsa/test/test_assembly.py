import io
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import replace

import pytest
import yaml
from conftest import ARM, add_package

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


def test_dashes_in_a_name_give_good_xml(of):
    arm = of("m_10ia").parts[0]
    xacro = Assembly.of(replace(arm, name="Arm---X--")).xacro()
    comment = re.search(r"<!--(.*?)-->", xacro, re.S)[1]
    assert "--" not in comment
    ET.fromstring(xacro)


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
    files = package_files(assembly, assembly.urdf())
    assert files["urdf/m_10ia_hand_stand.urdf.xacro"] == assembly.xacro()
    depends = [e.text for e in ET.fromstring(files["package.xml"]).iter("exec_depend")]
    assert {"parts", "acme_descriptions", "other_tools", "xacro"} <= set(depends)
    assert "(https://example.com/acme_descriptions)" in files["README.md"]
    compile(files["launch/view.launch.py"], "view.launch.py", "exec")
    assert "m_10ia_hand_stand.urdf.xacro" in files["launch/view.launch.py"]


def test_the_package_opens_the_robot_in_rviz(of):
    assembly = of("m_10ia", "hand", "stand")
    files = package_files(assembly, assembly.urdf())
    display = yaml.safe_load(files["rviz/view.rviz"])["Visualization Manager"]
    assert display["Global Options"]["Fixed Frame"] == "world"  # the root of every assembly
    model = next(d for d in display["Displays"] if d["Name"] == "RobotModel")
    # The robot is sent once, before RViz is ready. Without this, RViz never gets it.
    assert model["Description Topic"]["Durability Policy"] == "Transient Local"
    assert model["Description Topic"]["Value"] == "/robot_description"
    assert "<exec_depend>rviz2</exec_depend>" in files["package.xml"]
    installed = re.search(r"DIRECTORY (.*) DEST", files["CMakeLists.txt"])[1].split()
    assert set(installed) == {path.split("/")[0] for path in files if "/" in path}


def test_the_camera_of_rviz_fits_the_robot(of, workspace):
    def distance(*ids):
        view = yaml.safe_load(package_files(of(*ids), of(*ids).urdf())["rviz/view.rviz"])
        return view["Visualization Manager"]["Views"]["Current"]["Distance"]

    assert distance("hand") < distance("stand") < distance("m_10ia")
    assert distance("m_10ia") < distance("m_10ia", "stand")
    assert distance("cobot") > 1  # its reach is not known


def test_the_zip_has_one_folder_with_the_name_of_the_package(of):
    assembly = of("m_10ia")
    assert package_name(assembly) == "m_10ia_bringup"
    with zipfile.ZipFile(io.BytesIO(package_zip(assembly, assembly.urdf()))) as archive:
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


def test_a_macro_that_needs_a_link_for_its_end(of, workspace):
    """Such as the macros of FANUC. The next part still goes on the flange."""
    share = workspace / "share/acme_descriptions"
    macro = share / "urdf/m_10ia_macro.xacro"
    macro.write_text(macro.read_text().replace('parent *origin"', 'parent *origin tip"').replace(
        "  </xacro:macro>", """    <joint name="${prefix}end" type="fixed">
      <parent link="${prefix}tool0"/><child link="${tip}"/>
    </joint>
  </xacro:macro>"""))
    path = share / "catalog.yaml"
    path.write_text(path.read_text().replace("payload_kg: 7", "payload_kg: 7, child: tip"))
    arm, hand = (Catalog.installed().get(part_id) for part_id in ("m_10ia", "hand"))
    assert tree(Assembly.of(arm, hand).urdf()) == {
        "base_link": "world", "tool0": "base_link", "m_10ia_end": "tool0", "hand": "tool0"}


def test_a_macro_without_parent_and_a_flange_that_points_sideways(of, workspace):
    """Such as the macros of Yaskawa. The app joins their first link to the part below."""
    share = workspace / "share/acme_descriptions"
    macro = share / "urdf/m_10ia_macro.xacro"
    text = macro.read_text().replace(" parent *origin", "")
    start, end = text.index("    <joint"), text.index('    <link name="${prefix}base_link"')
    macro.write_text(text[:start] + text[end:])
    path = share / "catalog.yaml"
    path.write_text(path.read_text().replace(
        "payload_kg: 7", 'payload_kg: 7, root: base_link, flange_rpy: "0 1.5708 0"'))
    parts = [Catalog.installed().get(part_id) for part_id in ("m_10ia", "hand", "stand")]
    urdf = Assembly.of(*parts).urdf()
    assert tree(urdf) == {"mount_point": "world", "base_link": "mount_point",
                          "tool0": "base_link", "m_10ia_flange": "tool0", "hand": "m_10ia_flange"}
    turns = {j.find("child").get("link"): j.find("origin").get("rpy")
             for j in ET.fromstring(urdf).iter("joint") if j.find("origin") is not None}
    assert turns["base_link"] == turns["hand"] == "0 0 0"
    # The macro of the next part can use its origin as it likes, so it gets none.
    assert turns["m_10ia_flange"] == "0 1.5708 0"
    alone = Assembly.of(parts[0]).xacro()
    assert "$(arg prefix)m_10ia_mount" in alone and "_flange" not in alone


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


# ---- always the files as they are now ----------------------------------------------------
@pytest.fixture
def cobot(workspace):
    """An arm whose limit is in a YAML file, read by a file that its macro includes."""
    share = workspace / "share/acme_descriptions"
    macro = share / "urdf/cobot_macro.xacro"
    macro.write_text(macro.read_text().replace(
        '<xacro:macro name="cobot"',
        '<xacro:include filename="$(find acme_descriptions)/urdf/limits.xacro"/>\n'
        '  <xacro:macro name="cobot"').replace('upper="1"', 'upper="${limits[\'upper\']}"'))
    (share / "urdf/limits.xacro").write_text(
        '<robot xmlns:xacro="http://www.ros.org/wiki/xacro"><xacro:property name="limits" '
        'value="${xacro.load_yaml(\'$(find acme_descriptions)/config/limits.yaml\')}"/></robot>')
    (share / "config").mkdir()
    (share / "config/limits.yaml").write_text("upper: 1.5\n")
    return share


def upper(urdf: str) -> str:
    return ET.fromstring(urdf).find("joint/limit").get("upper")


def test_a_changed_macro_shows_at_once(of, cobot):
    assembly, macro = of("cobot"), cobot / "urdf/cobot_macro.xacro"
    original = macro.read_text()
    assert upper(assembly.urdf()) == upper(assembly.urdf()) == "1.5"
    macro.write_text(original.replace("${limits['upper']}", "3"))
    assert upper(assembly.urdf()) == "3"
    macro.unlink()
    with pytest.raises(AssemblyError, match="cobot_macro.xacro"):
        assembly.urdf()
    macro.write_text(original)
    assert upper(assembly.urdf()) == "1.5"


@pytest.mark.parametrize("file, old, new", [
    ("urdf/limits.xacro", "config/limits.yaml", "config/other.yaml"),
    ("config/limits.yaml", "1.5", "2.5"),
])
def test_a_changed_file_behind_the_macro_shows_at_once(of, cobot, file, old, new):
    (cobot / "config/other.yaml").write_text("upper: 2.5\n")
    assembly = of("cobot")
    assert upper(assembly.urdf()) == "1.5"
    (cobot / file).write_text((cobot / file).read_text().replace(old, new))
    assert upper(assembly.urdf()) == "2.5"


def test_another_workspace_gives_its_own_robot(of, workspace, tmp_path, monkeypatch):
    assembly = of("cobot")
    assert upper(assembly.urdf()) == "1"
    overlay = tmp_path / "overlay"
    add_package(overlay, "acme_descriptions", {
        "urdf/cobot_macro.xacro": ARM.format(name="cobot").replace('upper="1"', 'upper="2"')})
    monkeypatch.setenv("AMENT_PREFIX_PATH", f"{overlay}:{workspace}")
    assert upper(assembly.urdf()) == "2"
