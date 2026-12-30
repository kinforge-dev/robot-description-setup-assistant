import io
import json
import os
import re
import zipfile
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("httpx")
from conftest import ARM, add_package
from fastapi.testclient import TestClient
from rdsa.assembly import Assembly, AssemblyError
from rdsa.catalog import Catalog
from rdsa.hosted import write_site
from rdsa.server import create_app

LINK = '<link name="${prefix}base_link"/>'
WITH_MESHES = """<link name="${prefix}base_link">
      <visual><geometry><mesh filename="package://acme_descriptions/meshes/a.dae"/></geometry></visual>
      <!-- <mesh filename="package://acme_descriptions/meshes/visual/old.dae"/> -->
      <collision><geometry><mesh filename="package://acme_descriptions/meshes/base.stl"/></geometry>
      </collision></link>"""


@pytest.fixture
def folders(workspace, tmp_path):
    add_package(workspace, "acme_descriptions", {
        "meshes/a.dae": "large", "meshes/unused.stl": "x",
        "urdf/cobot_macro.xacro": ARM.format(name="cobot").replace(LINK, WITH_MESHES)})
    page, bundle = tmp_path / "page", tmp_path / "bundle"
    page.mkdir()
    (page / "index.html").write_text("<title>page</title>")
    bundle.mkdir()
    (bundle / "a.glb").write_text("small")
    (bundle / "manifest.json").write_text(json.dumps({"meshes": {
        "acme_descriptions/meshes/a.dae": "a.glb", "acme_descriptions/meshes/b.dae": "b.glb"}}))
    for package in ("rdsa", "acme_descriptions"):
        (bundle / "licenses" / package).mkdir(parents=True)
        (bundle / "licenses" / package / "LICENSE").write_text(f"<terms> of {package}")
    return tmp_path / "site", page, bundle


def test_the_files_are_the_answers_of_the_server(folders):
    site, page, bundle = folders
    catalog = Catalog.installed()
    # hand and stand alone, and two arms with or without each of them
    assert write_site(catalog, site, page, bundle) == 2 + 2 * 2 * 2
    server = TestClient(create_app(catalog))
    assert json.loads((site / "data/robots.json").read_text()) == server.get("/api/robots").json()
    assert (json.loads((site / "data/categories.json").read_text())
            == server.get("/api/categories").json())
    for name, ids in {"cobot": {"arm": "cobot"}, "stand": {"base": "stand"}, "m_10ia_hand_stand": {
            "arm": "m_10ia", "end_effector": "hand", "base": "stand"}}.items():
        urdf = (site / f"data/models/{name}.urdf").read_text()
        assert urdf == server.get("/api/assembly/urdf", params=ids).json()["urdf_xml"]
        with zipfile.ZipFile(site / f"data/models/{name}_bringup.zip") as archive:
            assert f"{name}_bringup/urdf/{name}.urdf.xacro" in archive.namelist()
    assert (site / "index.html").is_file()
    assert (site / "data/robots/m_10ia/image.webp").read_text() == "picture"


def test_few_xacro_programs_run_at_once(folders, monkeypatch):
    """Each takes memory: a computer with many cores and little memory must not run out (#191)."""
    import rdsa.hosted as hosted
    seen = []
    real = hosted.ThreadPoolExecutor
    monkeypatch.setattr(hosted, "ThreadPoolExecutor",
                        lambda workers: seen.append(workers) or real(workers))
    site, page, bundle = folders
    write_site(Catalog.installed(), site, page, bundle)
    assert seen == [2]
    with pytest.raises(ValueError, match="at least 1"):
        write_site(Catalog.installed(), site.parent / "other", page, bundle, jobs=0)


def test_only_the_meshes_that_the_page_loads(folders):
    write_site(Catalog.installed(), *folders)
    site = folders[0]
    assert sorted(str(path.relative_to(site)) for folder in ("meshes", "meshes-opt")
                  for path in (site / folder).rglob("*") if path.is_file()) == [
        "meshes-opt/a.glb", "meshes-opt/manifest.json", "meshes/acme_descriptions/meshes/base.stl"]
    manifest = json.loads((site / "meshes-opt/manifest.json").read_text())
    assert manifest == {"meshes": {"acme_descriptions/meshes/a.dae": "a.glb"}}


def test_the_licenses_go_with_the_meshes(folders):
    write_site(Catalog.installed(), *folders)
    page = (folders[0] / "licenses.html").read_text()
    assert "&lt;terms&gt; of rdsa" in page and "&lt;terms&gt; of acme_descriptions" in page


def test_a_license_that_packages_share_is_written_once(folders):
    for package in ("rdsa", "acme_descriptions"):
        (folders[2] / "licenses" / package / "LICENSE").write_text("the same")
    write_site(Catalog.installed(), *folders)
    page = (folders[0] / "licenses.html").read_text()
    assert page.count("the same") == 1 and "<h3>rdsa, acme_descriptions: LICENSE</h3>" in page


def test_a_robot_with_terms_of_its_own_is_left_out(folders):
    terms = folders[2] / "licenses/acme_descriptions/meshes/LICENSE.txt"
    terms.parent.mkdir()
    terms.write_text("ask first")
    assert write_site(Catalog.installed(), *folders) == 2 + 2 * 2
    robots = json.loads((folders[0] / "data/robots.json").read_text())
    assert {robot["id"] for robot in robots} == {"m_10ia", "hand", "stand"}
    assert not list(folders[0].rglob("cobot*"))


def test_a_brand_whose_robots_are_all_left_out_is_not_listed(folders, workspace):
    arm = workspace / "share/acme_descriptions/urdf/m_10ia_macro.xacro"
    arm.write_text(ARM.format(name="m_10ia").replace(LINK, WITH_MESHES))
    terms = folders[2] / "licenses/acme_descriptions/meshes/LICENSE.txt"
    terms.parent.mkdir()
    terms.write_text("ask first")
    write_site(Catalog.installed(), *folders)
    brands = json.loads((folders[0] / "data/categories.json").read_text())
    assert [brand["id"] for brand in brands] == ["tools", "bases"]


def test_new_credits_and_notices_are_on_the_page(folders):
    terms = folders[2] / "licenses/acme_descriptions"
    (terms / "THIRD_PARTY.md").write_text("made by somebody else")
    (terms / "NOTICE").write_text("a notice")
    write_site(Catalog.installed(), *folders)
    page = (folders[0] / "licenses.html").read_text()
    assert "made by somebody else" in page and "a notice" in page


def test_a_package_without_a_license_is_an_error(folders):
    (folders[2] / "licenses/acme_descriptions/LICENSE").unlink()
    with pytest.raises(ValueError, match="no license of acme_descriptions"):
        write_site(Catalog.installed(), *folders)


def test_a_mesh_that_is_missing_is_an_error(folders, workspace):
    (folders[2] / "manifest.json").write_text('{"meshes": {}}')
    with pytest.raises(ValueError, match="not in the bundle, such as .*a.dae"):
        write_site(Catalog.installed(), *folders)


def test_a_broken_model_is_an_error(folders, workspace):
    (workspace / "share/acme_descriptions/urdf/cobot_macro.xacro").write_text("<robot/>")
    with pytest.raises(AssemblyError, match="xacro failed"):
        write_site(Catalog.installed(), *folders)


def test_a_folder_with_files_is_left_alone(folders):
    folders[0].mkdir()
    (folders[0] / "mine.txt").write_text("mine")
    with pytest.raises(ValueError, match="not empty"):
        write_site(Catalog.installed(), *folders)
    assert [path.name for path in folders[0].iterdir()] == ["mine.txt"]


# ---- parts turned on the website, as the app turns them (frontend/src/hostedTurns.ts) ---------
CASES = Path(__file__).resolve().parents[2] / "frontend/src/__tests__/turnCases.json"
TURNS = [{"end_effector": 90}, {"arm": -45, "end_effector": 30, "base": 180}, {"arm": 0.001}]
# Offsets as well (#218): x, y, z in mm, roll and pitch in degrees, by kind of part.
OFFSETS = [{}, {"arm": [0, 300, 0, 0, -90]}, {"end_effector": [10, 0, -25.5, 190, 0]}]


def parents_of(xacro: str, ids) -> list[str]:
    """The flange below each turned part, as the URDF names it."""
    return [re.search(rf'name="\$\(arg prefix\){i}_turn_joint" type="fixed">\n'
                      rf'    <parent link="(?:\$\(arg prefix\))?([^"]+)"/>', xacro)[1]
            for i in ids]


def turn_cases(catalog: Catalog, site: Path) -> dict:
    parts = {part.type: part for part in catalog.parts if part.id in ("m_10ia", "hand", "stand")}
    assembly = Assembly.of(*parts.values())
    name = f"{assembly.id}_bringup"
    with zipfile.ZipFile(site / f"data/models/{name}.zip") as archive:
        files = {path: archive.read(f"{name}/{path}").decode() for path in (
            f"urdf/{assembly.id}.urdf.xacro", f"urdf/{assembly.id}.urdf", "assembly.json")}
    alone = {kind: (site / f"data/models/{part.id}.urdf").read_text()
             for kind, part in parts.items()}
    packages = []
    for turns, offsets in [*zip(TURNS, OFFSETS, strict=True), ({}, {"base": [5, 5, 5, 0, 0]})]:
        turned = Assembly.of(*parts.values(), turns={parts[k].id: d for k, d in turns.items()},
                             offsets={parts[k].id: v for k, v in offsets.items()})
        packages.append({"turns": turns, "offsets": offsets, "xacro": turned.xacro(),
                         "urdf": turned.urdf()})
    # Parts of other shapes: with a first link of their own, a link at their end, a flange that
    # is turned. Only their xacro, which needs no files.
    arm, hand, stand = parts["arm"], parts["end_effector"], parts["base"]
    shapes = [replace(stand, root="mount_point"),
              replace(arm, child="tip", flange_rpy="0 0 1.5708"),
              replace(hand, child="tip", tcp="0 0 0.1")]
    xacros = []
    for ids in (["stand"], ["m_10ia"], ["hand"], ["stand", "m_10ia", "hand"]):
        plain = Assembly.of(*shapes)
        moved = {ids[-1]: (1.5, -2, 300, 45, -30)}
        turned = Assembly.of(*shapes, turns={i: 60 for i in ids}, offsets=moved)
        xacro = turned.xacro()
        xacros.append({"turns": [{"id": i, "degrees": 60, **({"offset": list(moved[i])}
                                                            if i in moved else {})} for i in ids],
                       "plain": plain.xacro(),
                       "parents": parents_of(xacro, sorted(ids, key=lambda i: [
                           p.id for p in turned.parts].index(i))), "xacro": xacro})
    return {"package": {"files": files, "alone": alone, "cases": packages}, "xacro": xacros}


def test_the_website_turns_parts_as_the_app_does(folders):
    """The cases are those of the page. RDSA_WRITE_CASES=1 writes them anew."""
    site, page, bundle = folders
    catalog = Catalog.installed()
    write_site(catalog, site, page, bundle)
    cases = turn_cases(catalog, site)
    text = json.dumps(cases, indent=1) + "\n"
    assert str(site.parent) not in text
    if os.environ.get("RDSA_WRITE_CASES"):
        CASES.write_text(text)
    assert json.loads(CASES.read_text()) == cases, "run with RDSA_WRITE_CASES=1 to write them"


def test_the_website_says_where_each_package_comes_from(folders, workspace):
    """#221: data/sources.json and a table above the license texts, as /api/sources says."""
    (workspace / "share/acme_descriptions/package.xml").write_text(
        "<package><name>acme_descriptions</name><license>Apache-2.0</license></package>")
    write_site(Catalog.installed(), *folders)
    site = folders[0]
    sources = json.loads((site / "data/sources.json").read_text())
    server = TestClient(create_app(Catalog.installed()))
    assert sources["acme_descriptions"] == server.get("/api/sources/acme_descriptions").json()
    assert sources["acme_descriptions"]["license"] == "Apache-2.0"
    page = (site / "licenses.html").read_text()
    table = page[page.index("<table"):page.index("</table>")]
    assert "acme_descriptions" in table and "Apache-2.0" in table
    assert page.index("</table>") < page.index("&lt;terms&gt;")  # the summary first
    assert 'href="./"' in page  # back to the website


# ---- the same robot from every path (#168, docs/assembly-spec.md) ---------------------------
SEMANTICS = Path(__file__).resolve().parents[2] / "frontend/src/__tests__/semanticsCases.json"
# A tool of your own as the browser reads it: a mesh, a box, a mimic joint, a small inertia.
TOOL = """<robot name="tool">
  <link name="world"/>
  <joint name="tool_mount" type="fixed"><parent link="world"/><child link="tool_base"/>
    <origin xyz="0 0 0.01" rpy="0 0 1.5708"/></joint>
  <link name="tool_base">
    <inertial><mass value="0.2"/><origin xyz="0 0 0.02"/>
      <inertia ixx="1e-9" ixy="0" ixz="0" iyy="2e-5" iyz="0" izz="3e-5"/></inertial>
    <visual><origin xyz="0 0 0.01"/><geometry><mesh filename="package://rdsa_custom/t/base.stl"
      scale="0.001 0.001 0.001"/></geometry></visual>
    <collision><geometry><box size="0.05 0.05 0.02"/></geometry></collision>
  </link>
  <joint name="finger_a" type="prismatic"><parent link="tool_base"/><child link="tool_a"/>
    <origin xyz="0.01 0 0.03"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.02" effort="20" velocity="0.1"/></joint>
  <link name="tool_a"><collision><geometry><cylinder radius="0.005" length="0.03"/></geometry>
    </collision></link>
  <joint name="finger_b" type="prismatic"><parent link="tool_base"/><child link="tool_b"/>
    <origin xyz="-0.01 0 0.03" rpy="0 0 3.14159265"/><axis xyz="1 0 0"/>
    <limit lower="0" upper="0.02" effort="20" velocity="0.1"/>
    <mimic joint="finger_a" multiplier="1" offset="0"/></joint>
  <link name="tool_b"/>
  <link name="lost"/>
</robot>"""
# Offsets as text, as a link or the server reads them: both must take and refuse the same.
OFFSET_TEXTS = ["1,2,3,4,5", " -1.5 , +2e2,.5,0,0", "0,0,10000,180,-180", "1,2,3", "1,2,3,4,x",
                "1,2,3,4,nan", "1,2,3,4,inf", "1,2,3,4,5,6", "1,2,1e9,4,5", "1,,3,4,5",
                "1_0,2,3,4,5", "", "0x1,2,3,4,5", "0,0,10000.5,0,0"]


def test_every_path_gives_the_same_robot(folders):
    """Python and the browser read URDFs alike, and each exporter's package holds that robot.
    RDSA_WRITE_CASES=1 writes semanticsCases.json anew."""
    from rdsa.assembly import parse_offset
    from rdsa.assembly.semantics import differences, semantics
    site, page, bundle = folders
    catalog = Catalog.installed()
    write_site(catalog, site, page, bundle)
    turned = turn_cases(catalog, site)["package"]
    parts = {part.type: part for part in catalog.parts if part.id in ("m_10ia", "hand", "stand")}
    plain = Assembly.of(*parts.values())
    # The website's package and the app's model of the catalog assembly.
    on_site = turned["files"][f"urdf/{plain.id}.urdf"]
    assert differences(semantics(on_site), semantics(plain.urdf())) == []
    # The app's real package, turned and moved, against the model it shows.
    client = TestClient(create_app(catalog))
    for case in turned["cases"]:
        query = {kind: part.id for kind, part in parts.items()}
        query |= {f"{kind}_turn": degrees for kind, degrees in case["turns"].items()}
        query |= {f"{kind}_offset": ",".join(map(str, v)) for kind, v in case["offsets"].items()}
        answer = client.get("/api/assembly/package", params=query)
        assert answer.status_code == 200, answer.text
        with zipfile.ZipFile(io.BytesIO(answer.content)) as archive:
            urdf = archive.read(f"{plain.id}_bringup/urdf/{plain.id}.urdf").decode()
        assert differences(semantics(urdf), semantics(case["urdf"])) == []
    cases = {
        "tool": {"urdf": TOOL, "semantics": semantics(TOOL)},
        "catalog": semantics(on_site),
        "turned": [semantics(case["urdf"]) for case in turned["cases"]],
        "offsets": [{"text": text, "offset": list(parse_offset(text) or []) or None}
                    for text in OFFSET_TEXTS],
    }
    text = json.dumps(cases, indent=1) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        SEMANTICS.write_text(text)
    assert json.loads(SEMANTICS.read_text()) == cases, "run with RDSA_WRITE_CASES=1 to write them"


def test_a_difference_is_found():
    """A deliberate mismatch: one axis, one place, one lost inertia, one link less (#168)."""
    from rdsa.assembly.semantics import differences, semantics
    good = semantics(TOOL)
    assert differences(good, semantics(TOOL.replace("1.5708\"", "1.5708000001\""))) \
        == []  # the same within the tolerance
    for change, found in [
        (('<axis xyz="1 0 0"/>\n    <limit lower="0" upper="0.02" effort="20" velocity="0.1"/>\n'
          '    <mimic', '<axis xyz="0 1 0"/>\n    <limit lower="0" upper="0.02" effort="20" '
          'velocity="0.1"/>\n    <mimic'), "joints finger_b axis 0: 1.0 != 0.0"),
        (('xyz="0.01 0 0.03"', 'xyz="0.02 0 0.03"'), "links tool_a frame 1"),
        (('ixx="1e-9"', 'ixx="0"'), "links tool_base inertial inertia 0"),
        (('<link name="lost"/>', ''), "links lost: only in the first"),
        (('multiplier="1"', 'multiplier="-1"'), "joints finger_b mimic multiplier"),
        (('scale="0.001 0.001 0.001"', ''), "links tool_base geometry 1 scale 0"),
    ]:
        found_all = differences(good, semantics(TOOL.replace(*change)))
        assert any(line.startswith(found) for line in found_all), (found, found_all)
