import json
import zipfile

import pytest

pytest.importorskip("httpx")
from conftest import ARM, add_package  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from rdsa.assembly import AssemblyError  # noqa: E402
from rdsa.catalog import Catalog  # noqa: E402
from rdsa.hosted import write_site  # noqa: E402
from rdsa.server import create_app  # noqa: E402

LINK = '<link name="${prefix}base_link"/>'
WITH_MESHES = """<link name="${prefix}base_link">
      <visual><geometry><mesh filename="package://acme_descriptions/meshes/a.dae"/></geometry></visual>
      <!-- <mesh filename="package://acme_descriptions/meshes/visual/old.dae"/> -->
      <collision><geometry><mesh filename="package://acme_descriptions/meshes/base.stl"/></geometry>
      </collision></link>"""  # noqa: E501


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
    assert page.count("the same") == 1 and "<h2>rdsa, acme_descriptions: LICENSE</h2>" in page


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
