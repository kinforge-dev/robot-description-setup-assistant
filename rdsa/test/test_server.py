import asyncio
import io
import json
import time
import xml.etree.ElementTree as ET
import zipfile

import pytest

pytest.importorskip("httpx")
from conftest import ARM
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from rdsa.assembly import expand
from rdsa.catalog import Catalog
from rdsa.live import Relays
from rdsa.server import create_app


def on_loop(expected: bool) -> None:
    """rclpy may take seconds to start a node: that must not hold up the server's loop (#180)."""
    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    assert running == expected, "a relay started or stopped on the event loop"


class FakeRelay:
    error = None
    running: list[str] = []
    urdf: str | None = None

    def __init__(self, topic):
        self.topic = topic

    def start(self):
        on_loop(False)
        if self.error:
            raise self.error
        if self.topic not in self.running:
            self.running.append(self.topic)

    def stop(self):
        on_loop(False)
        self.running.remove(self.topic)

    def latest(self):
        value = {"/joint_states": 0.5}.get(self.topic, 0.75)
        return {"joints": {"joint_1": value}, "ages": {"joint_1": 0.1}}

    def topics(self):
        return ["/cell_a/joint_states", "/joint_states"]

    def description(self):
        return self.urdf


@pytest.fixture
def client(workspace, tmp_path):
    page, meshes = tmp_path / "dist", tmp_path / "meshes-opt"
    page.mkdir()
    meshes.mkdir()
    (page / "index.html").write_text("<title>page</title>")
    (meshes / "manifest.json").write_text("{}")
    (tmp_path / "secret.txt").write_text("secret")
    # One event loop for all requests, as in uvicorn: a relay stops after its viewer has gone.
    with TestClient(create_app(Catalog.installed(), page, meshes, Relays(FakeRelay))) as client:
        yield client


def test_lists_and_pages(client):
    everything = client.get("/api/robots")
    assert [r["id"] for r in everything.json()] == ["cobot", "m_10ia", "hand", "stand"]
    page = client.get("/api/robots", params={"offset": 1, "limit": 2})
    assert [r["id"] for r in page.json()] == ["m_10ia", "hand"]
    assert page.headers["X-Total-Count"] == "4"


def test_filter(client):
    answer = client.post("/api/robots/filter", json={"min_payload": 6, "type": "arm"})
    assert [r["id"] for r in answer.json()] == ["m_10ia"]
    assert answer.json()[0]["specifications"]["reach_mm"] == 1633


def test_sort_by_payload_or_reach(client):
    """#222: the largest first; an unknown sort is refused."""
    answer = client.post("/api/robots/filter", json={"sort_by": "payload"})
    assert [r["id"] for r in answer.json()] == ["m_10ia", "hand", "cobot", "stand"]
    assert client.post("/api/robots/filter", json={"sort_by": "price"}).status_code == 422


def test_brands_say_what_they_have(client):
    brands = {b["id"]: b["types"] for b in client.get("/api/categories").json()}
    assert brands == {"acme": ["arm"], "tools": ["end_effector"], "bases": ["base"]}


def test_one_robot(client):
    assert client.get("/api/robots/cobot").json()["display_name"] == "Acme Cobot"
    assert client.get("/api/robots/m_10ia/image").content == b"picture"
    assert client.get("/api/robots/cobot/image").status_code == 404
    assert client.get("/api/robots/nope").status_code == 404


def test_the_same_urdf_alone_and_as_an_assembly(client):
    alone = client.get("/api/robots/m_10ia/urdf").json()
    assert 'name="tool0"' in alone["urdf_xml"] and not alone["error"]
    assert client.get("/api/assembly/urdf", params={"arm": "m_10ia"}).json() == alone


def test_assembly(client):
    ids = {"arm": "m_10ia", "end_effector": "hand", "base": "stand"}
    assert 'link="hand"' in client.get("/api/assembly/urdf", params=ids).json()["urdf_xml"]
    package = client.get("/api/assembly/package", params=ids)
    assert "m_10ia_hand_stand_bringup.zip" in package.headers["content-disposition"]


@pytest.mark.parametrize("ids, status", [
    ({}, 422), ({"base": "stand", "end_effector": "hand"}, 422),
    ({"arm": "stand"}, 404), ({"arm": "nope"}, 404),
])
def test_assemblies_that_do_not_work(client, ids, status):
    assert client.get("/api/assembly/urdf", params=ids).status_code == status


def test_a_broken_model_is_an_answer_not_a_crash(client, workspace):
    (workspace / "share/acme_descriptions/urdf/cobot_macro.xacro").unlink()
    answer = client.get("/api/robots/cobot/urdf")
    assert answer.status_code == 200
    assert "xacro failed" in answer.json()["error"]


def test_meshes_gives_meshes_and_pictures_only(client, workspace):
    (workspace / "share/acme_descriptions/meshes/skin.PNG").write_text("picture")
    assert client.get("/meshes/acme_descriptions/meshes/skin.PNG").content == b"picture"
    for path in ("catalog.yaml", "urdf/cobot_macro.xacro", "images/m_10ia.webp.txt"):
        assert client.get(f"/meshes/acme_descriptions/{path}").status_code == 404, path


def test_files_only_from_inside_the_folders(client):
    assert client.get("/meshes/acme_descriptions/meshes/base.stl").content == b"solid base"
    assert client.get("/meshes-opt/manifest.json").json() == {}
    for path in ("/meshes/acme_descriptions/%2e%2e/%2e%2e/%2e%2e/secret.txt",
                 "/meshes/acme_descriptions/meshes", "/meshes/not_installed/a.stl",
                 "/meshes/%2e%2e/a.stl", "/meshes-opt/%2e%2e/secret.txt"):
        assert client.get(path).status_code == 404, path


def test_a_changed_mesh_is_not_taken_from_the_cache(client, workspace):
    path = "/meshes/acme_descriptions/meshes/base.stl"
    first = client.get(path)
    assert first.headers["cache-control"] == "no-cache"
    tag = {"If-None-Match": first.headers["etag"]}
    assert client.get(path, headers=tag).status_code == 304
    mesh = workspace / "share/acme_descriptions/meshes/base.stl"
    mesh.write_bytes(b"solid a new base")
    assert client.get(path, headers=tag).content == b"solid a new base"


def test_page_and_health(client):
    assert "page" in client.get("/").text
    assert client.get("/api/health").json() == {"status": "ok"}


def until(condition):
    end = time.monotonic() + 5
    while not condition() and time.monotonic() < end:
        time.sleep(0.01)
    assert condition()


def test_joint_states(client):
    with client.websocket_connect("/ws/joint_states") as socket:
        for _ in range(2):
            assert socket.receive_json() == {
                "joints": {"joint_1": 0.5}, "ages": {"joint_1": 0.1},
                "topics": ["/cell_a/joint_states", "/joint_states"]}
    until(lambda: not FakeRelay.running)


def test_other_web_pages_cannot_follow_the_robot(client):
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws/joint_states",
                                      headers={"origin": "https://elsewhere.example"}):
            pass
    assert refused.value.code == 1008
    assert not FakeRelay.running
    # The page of the app itself, and programs that send no Origin, can.
    with client.websocket_connect("/ws/joint_states", headers={"origin": "http://testserver"}) as s:
        assert s.receive_json()["joints"]


@pytest.mark.parametrize("topic", ["joint_states", "/a//b", "/a b", "/1a", "/a/" + "b" * 300])
def test_only_names_of_topics_are_followed(client, topic):
    with client.websocket_connect("/ws/joint_states", params={"topic": topic}) as socket:
        assert "not a ROS topic name" in socket.receive_json()["error"]
    assert not FakeRelay.running


def test_two_viewers_follow_two_topics(client):
    def value(socket):
        return socket.receive_json()["joints"]["joint_1"]

    with client.websocket_connect("/ws/joint_states") as one:
        with client.websocket_connect("/ws/joint_states?topic=/cell_a/joint_states") as two:
            with client.websocket_connect("/ws/joint_states") as three:
                assert [value(s) for s in (one, two, three, one, two)] == [.5, .75, .5, .5, .75]
                assert sorted(FakeRelay.running) == ["/cell_a/joint_states", "/joint_states"]
        until(lambda: FakeRelay.running == ["/joint_states"])
        assert value(one) == 0.5  # goes on without the others
    until(lambda: not FakeRelay.running)


def test_the_robot_description_comes_when_it_changes(client, monkeypatch):
    def next_with_description(socket):
        while "description" not in (message := socket.receive_json()):
            pass
        return message["description"]

    monkeypatch.setattr(FakeRelay, "urdf", "<robot/>")
    with client.websocket_connect("/ws/joint_states") as socket:
        assert socket.receive_json()["description"] == "<robot/>"
        assert "description" not in socket.receive_json()
        monkeypatch.setattr(FakeRelay, "urdf", None)
        assert next_with_description(socket) is None


def test_without_ros_live_says_why_and_can_be_tried_again(client, monkeypatch):
    monkeypatch.setattr(FakeRelay, "error", ImportError("No module named 'rclpy'"))
    for _ in range(2):
        with client.websocket_connect("/ws/joint_states") as socket:
            assert socket.receive_json() == {"error": "No module named 'rclpy'"}
            with pytest.raises(WebSocketDisconnect):  # nothing that looks like joints follows
                socket.receive_json()
    monkeypatch.setattr(FakeRelay, "error", None)
    with client.websocket_connect("/ws/joint_states") as socket:
        assert socket.receive_json()["joints"]


def test_a_broken_tree_gives_a_message_and_no_model(client, workspace):
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(path.read_text().replace('<child link="${prefix}tool0"/>',
                                             '<child link="${prefix}tool_0"/>'))
    answer = client.get("/api/assembly/urdf", params={"arm": "cobot"}).json()
    assert answer["urdf_xml"] == ""
    assert "joint joint_1: child link tool_0 does not exist" in answer["error"]
    assert "not connected to world: tool0" in answer["error"]


def test_a_model_follows_its_files_without_a_restart(client, workspace):
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    original = path.read_text()

    def answer():
        return client.get("/api/assembly/urdf", params={"arm": "cobot"}).json()

    before = answer()
    assert before["urdf_xml"] and answer() == before
    path.unlink()
    assert answer()["urdf_xml"] == "" and "cobot_macro.xacro" in answer()["error"]
    path.write_text(original)
    assert answer() == before


@pytest.mark.parametrize("url", [
    "/api/robots/cobot/package", "/api/assembly/package?arm=cobot&end_effector=hand&base=stand"])
@pytest.mark.parametrize("old, new, message", [
    (None, None, "cobot_macro.xacro"),  # deleted
    ('<child link="${prefix}tool0"/>', '<child link="${prefix}tool_0"/>', "tool_0 does not exist"),
])
def test_no_package_of_a_broken_model(client, workspace, url, old, new, message):
    """Also when nobody looked at the model before."""
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    original = path.read_text()
    if old:
        path.write_text(original.replace(old, new))
    else:
        path.unlink()
    answer = client.get(url)
    assert answer.status_code == 422
    assert message in answer.json()["detail"]
    assert "content-disposition" not in answer.headers
    path.write_text(original)
    assert client.get(url).headers["content-type"] == "application/zip"


def test_the_package_expands_to_the_model_of_the_preview(client, tmp_path):
    ids = {"arm": "m_10ia", "end_effector": "hand", "base": "stand"}
    shown = client.get("/api/assembly/urdf", params=ids).json()["urdf_xml"]
    with zipfile.ZipFile(io.BytesIO(
            client.get("/api/assembly/package", params=ids).content)) as archive:
        name, = (n for n in archive.namelist() if n.endswith(".xacro"))
        assert expand(archive.read(name).decode()) == shown


# ---- meshes that do not exist --------------------------------------------------------------
def give_mesh(workspace, kind, address):
    """The last link of the cobot gets this mesh."""
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(ARM.format(name="cobot").replace(
        '<link name="${prefix}tool0"/>',
        f'<link name="${{prefix}}tool0"><{kind}><geometry><mesh filename="{address}"/></geometry>'
        f'</{kind}></link>'))


@pytest.mark.parametrize("part, assembly", [
    ("/api/robots/cobot", "/api/robots/cobot"),
    ("/api/assembly", "/api/assembly?arm=cobot&end_effector=hand&base=stand")])
@pytest.mark.parametrize("kind", ["visual", "collision"])
def test_no_package_while_a_mesh_is_missing(client, workspace, tmp_path, part, assembly, kind):
    def url(what):
        return assembly.replace(part, f"{part}/{what}")

    address = "package://acme_descriptions/meshes/tool.dae"
    give_mesh(workspace, kind, address)
    # The small copy for the browser is of no use to ROS.
    (tmp_path / "meshes-opt/tool.glb").write_text("small")
    (tmp_path / "meshes-opt/manifest.json").write_text(
        '{"meshes": {"acme_descriptions/meshes/tool.dae": "tool.glb"}}')
    refused = client.get(url("package"))  # nobody has looked at the model before
    assert refused.status_code == 422 and "content-disposition" not in refused.headers
    shown = client.get(url("urdf")).json()
    assert shown["urdf_xml"] == ""
    for text in (refused.json()["detail"], shown["error"]):
        assert f"{kind} mesh of link tool0: {address}: does not exist" in text

    mesh = workspace / "share/acme_descriptions/meshes/tool.dae"
    source = tmp_path / "source.dae"
    source.write_text("mesh")
    mesh.symlink_to(source)  # as colcon build --symlink-install does
    assert client.get(url("urdf")).json()["urdf_xml"]
    assert client.get(url("package")).headers["content-type"] == "application/zip"
    source.unlink()  # between the preview and the download
    assert client.get(url("package")).status_code == 422
    source.write_text("mesh")
    (tmp_path / "meshes-opt/tool.glb").unlink()  # the viewer then takes the original
    assert client.get(url("package")).status_code == 200


@pytest.mark.parametrize("address, problem", [
    ("package://nowhere/a.stl", "nowhere is not installed"),
    ("package://acme_descriptions/../../../secret.txt", "does not exist"),
    ("file:///nowhere/a.stl", "does not exist"),
    ("meshes/a.stl", "does not start with package://"),
    ("", "no file name"),
])
def test_addresses_that_ros_cannot_load(client, workspace, address, problem):
    give_mesh(workspace, "visual", address)
    assert problem in client.get("/api/robots/cobot/package").json()["detail"]


def test_shapes_without_a_file_are_fine(client, workspace):
    give_mesh(workspace, "visual", "package://acme_descriptions/meshes/base.stl")
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(path.read_text().replace(
        '<mesh filename="package://acme_descriptions/meshes/base.stl"/>', '<sphere radius="1"/>'))
    assert client.get("/api/robots/cobot/package").status_code == 200


def test_file_addresses_of_a_package_become_package_addresses(client, workspace):
    """As xacro writes file://$(find pkg)/...: the downloaded URDF must work on other computers."""
    give_mesh(workspace, "visual", "file://$(find acme_descriptions)/meshes/base.stl")
    urdf = client.get("/api/robots/cobot/urdf").json()["urdf_xml"]
    assert 'filename="package://acme_descriptions/meshes/base.stl"' in urdf
    package = client.get("/api/robots/cobot/package")
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        text = archive.read("cobot_bringup/urdf/cobot.urdf").decode()
    assert "file://" not in text and str(workspace) not in text


def test_file_addresses_outside_of_packages_give_no_package(client, workspace, tmp_path):
    (tmp_path / "a b.stl").write_text("solid")
    give_mesh(workspace, "visual", f"file://{tmp_path}/a%20b.stl")
    refused = client.get("/api/robots/cobot/package")
    assert refused.status_code == 422
    assert "not of a ROS package" in refused.json()["detail"]


# ---- a model that changes between the preview and the download -------------------------------
@pytest.mark.parametrize("part", ["/api/robots/cobot/", "/api/assembly/?arm=cobot&base=stand"])
def test_the_package_is_of_the_model_that_was_shown(client, workspace, part):
    path, _, query = part.partition("?")

    def ask(what, **more):
        return client.get(f"{path}{what}?{query}", params={**dict(
            pair.split("=") for pair in query.split("&") if pair), **more})

    macro = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    shown = ask("urdf").json()
    assert ask("package", revision=shown["revision"]).status_code == 200
    # Another way to write the same robot is no other robot.
    macro.write_text(macro.read_text().replace(
        '<limit lower="-1" upper="1"', '<!-- new -->\n  <limit   upper="1" lower="-1"'))
    assert ask("urdf").json()["revision"] == shown["revision"]
    assert ask("package", revision=shown["revision"]).status_code == 200

    macro.write_text(macro.read_text().replace('upper="1"', 'upper="0.75"'))
    refused = ask("package", revision=shown["revision"])
    assert refused.status_code == 409 and "has changed" in refused.json()["detail"]
    assert "content-disposition" not in refused.headers
    assert ask("package").status_code == 200  # who names no revision gets the one of now

    again = ask("urdf").json()
    assert again["revision"] != shown["revision"]
    package = ask("package", revision=again["revision"])
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        name, = (n for n in archive.namelist() if n.endswith(".xacro"))
        assert expand(archive.read(name).decode()) == again["urdf_xml"]
    assert 'upper="0.75"' in again["urdf_xml"]

    macro.unlink()  # broken is not the same as changed
    assert ask("package", revision=again["revision"]).status_code == 422
    assert ask("urdf").json()["revision"] == ""


@pytest.mark.parametrize("kind", ["visual", "collision"])
def test_a_mesh_changed_in_its_file_is_another_model(client, workspace, kind):
    """The URDF names the same file, but RViz would show another shape (#162)."""
    give_mesh(workspace, kind, "package://acme_descriptions/meshes/base.stl")
    mesh = workspace / "share/acme_descriptions/meshes/base.stl"
    mesh.write_text("solid a\n vertex 0.1 0 0\nendsolid a\n")
    shown = client.get("/api/robots/cobot/urdf").json()["revision"]
    (workspace / "share/acme_descriptions/notes.txt").write_text("not a mesh")
    assert client.get("/api/robots/cobot/urdf").json()["revision"] == shown

    mesh.write_text("solid a\n vertex 0.8 0 0\nendsolid a\n")  # the same size
    for what, ids in (("/api/robots/cobot/package", {}),
                      ("/api/assembly/package", {"arm": "cobot"})):
        refused = client.get(what, params={**ids, "revision": shown})
        assert refused.status_code == 409, what
    now = client.get("/api/robots/cobot/urdf").json()["revision"]
    assert now != shown
    assert client.get("/api/robots/cobot/package", params={"revision": now}).status_code == 200

    mesh.unlink()  # gone is still the error it was
    refused = client.get("/api/robots/cobot/package", params={"revision": now})
    assert refused.status_code == 422 and "does not exist" in refused.json()["detail"]


# ---- parts turned about the flange below them ------------------------------------------------
def test_a_turned_part_is_in_the_model_and_in_the_package(client):
    query = {"arm": "cobot", "end_effector": "hand", "end_effector_turn": 90}
    shown = client.get("/api/assembly/urdf", params=query).json()
    joint = next(j for j in ET.fromstring(shown["urdf_xml"]).iter("joint")
                 if j.get("name") == "hand_turn_joint")
    assert joint.find("parent").get("link") == "tool0"
    assert joint.find("origin").get("rpy") == "0 0 1.5708"
    plain = client.get("/api/assembly/urdf", params={"arm": "cobot", "end_effector": "hand"})
    assert plain.json()["revision"] != shown["revision"]

    package = client.get("/api/assembly/package",
                         params={**query, "revision": shown["revision"]})
    assert package.status_code == 200
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        names = archive.namelist()
        xacro = archive.read("cobot_hand_bringup/urdf/cobot_hand.urdf.xacro").decode()
        recipe = json.loads(archive.read("cobot_hand_bringup/assembly.json"))
    assert "cobot_hand_bringup/dependencies.repos" in names
    assert expand(xacro) == shown["urdf_xml"]
    assert {p["id"]: p["turn_degrees"] for p in recipe["parts"]} == {"cobot": 0, "hand": 90}


@pytest.mark.parametrize("turn, rpy", [(360, None), (-270, "0 0 1.5708"), (180, "0 0 -3.14159")])
def test_turns_are_counted_as_the_page_shows_them(client, turn, rpy):
    urdf = client.get("/api/assembly/urdf", params={"arm": "cobot", "arm_turn": turn}).json()
    joints = {j.get("name"): j for j in ET.fromstring(urdf["urdf_xml"]).iter("joint")}
    if rpy is None:
        assert "cobot_turn_joint" not in joints
    else:
        assert joints["cobot_turn_joint"].find("origin").get("rpy") == rpy


def test_a_turn_that_is_no_number_is_refused(client):
    answer = client.get("/api/assembly/urdf", params={"arm": "cobot", "arm_turn": "nan"})
    assert answer.status_code == 422


# ---- parts moved off the flange below them (#218) --------------------------------------------
def test_an_offset_moves_and_tilts_a_part_on_the_flange(client):
    """x, y, z in mm, then roll and pitch in degrees; the yaw stays the turn."""
    query = {"arm": "cobot", "end_effector": "hand", "end_effector_offset": "10,0,-25.5,90,0",
             "end_effector_turn": 45}
    shown = client.get("/api/assembly/urdf", params=query).json()
    joint = next(j for j in ET.fromstring(shown["urdf_xml"]).iter("joint")
                 if j.get("name") == "hand_turn_joint")
    assert joint.find("origin").attrib == {"xyz": "0.01 0 -0.0255", "rpy": "1.5708 0 0.785398"}
    package = client.get("/api/assembly/package", params=query)
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        recipe = json.loads(archive.read("cobot_hand_bringup/assembly.json"))
    offsets = {p["id"]: p["offset"] for p in recipe["parts"]}
    assert offsets == {"cobot": [0, 0, 0, 0, 0], "hand": [10, 0, -25.5, 90, 0]}


def test_an_offset_alone_also_gets_its_link(client):
    query = {"arm": "cobot", "arm_offset": "0,300,0,0,0"}
    urdf = client.get("/api/assembly/urdf", params=query).json()["urdf_xml"]
    joint = next(j for j in ET.fromstring(urdf).iter("joint")
                 if j.get("name") == "cobot_turn_joint")
    assert joint.find("origin").attrib == {"xyz": "0 0.3 0", "rpy": "0 0 0"}


@pytest.mark.parametrize(
    "text", ["1,2,3", "1,2,3,4,x", "1,2,3,4,nan", "1,2,3,4,5,6", "1,2,1e9,4,5"])
def test_a_wrong_offset_is_refused(client, text):
    answer = client.get("/api/assembly/urdf", params={"arm": "cobot", "arm_offset": text})
    assert answer.status_code == 422


@pytest.mark.parametrize("kind", ["visual", "collision"])
def test_meshes_that_were_not_looked_for_are_not_called_there(client, workspace, kind):
    give_mesh(workspace, kind, "https://example.invalid/absent.stl")
    package = client.get("/api/assembly/package", params={"arm": "cobot"})
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        checks = json.loads(archive.read("cobot_bringup/assembly.json"))["checks"]
    assert checks["all_meshes_exist"] is None
    assert checks["unchecked_meshes"] == [
        {"link": "tool0", "kind": kind, "address": "https://example.invalid/absent.stl"}]


def test_meshes_that_were_all_found_say_so(client):
    package = client.get("/api/assembly/package", params={"arm": "cobot"})
    with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
        checks = json.loads(archive.read("cobot_bringup/assembly.json"))["checks"]
    assert checks["all_meshes_exist"] is True and checks["unchecked_meshes"] == []


def test_api_says_what_it_sends(client):
    """The schema of /openapi.json names the answers, for programs that read it (#210)."""
    schema = client.get("/openapi.json").json()
    assert {"PartOut", "BrandOut", "UrdfOut", "SpecificationsOut"} <= set(
        schema["components"]["schemas"])
    answer = schema["paths"]["/api/robots/{part_id}"]["get"]["responses"]["200"]
    assert answer["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/PartOut"}


def test_where_a_package_comes_from(client):
    """#221: its license and source, for the line under the 3D view."""
    answer = client.get("/api/sources/acme_descriptions").json()
    assert set(answer) == {"package", "license", "repository", "commit"}
    assert answer["package"] == "acme_descriptions"
    assert client.get("/api/sources/nothing_here").status_code == 404


def test_track_compares_a_posted_recording():
    """#330: the recording is read for the request; a document type is refused. Needs no ROS."""
    from test_tracking import MODEL, csv_text, mapping_data, record
    client = TestClient(create_app(Catalog([], [])))
    jrows, orows = record(tool=(0.0, 0.0, 0.015))
    body = {"urdf": MODEL, "mapping": mapping_data(), "joints_csv": csv_text(jrows),
            "observations_csv": csv_text(orows)}
    answer = client.post("/api/track", json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["schema"] == "rdsa.tcp-track"
    assert answer.json()["conclusion"]["position"] == "supported"
    bomb = '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]><robot name="&a;"/>'
    assert client.post("/api/track", json=body | {"urdf": bomb}).status_code == 422
    asked = dict(body, mapping=mapping_data() | {"origin": None})
    assert client.post("/api/track", json=asked).status_code == 422
    assert client.post("/api/track", json={"urdf": MODEL}).status_code == 400
    assert client.post("/api/track", json=body,
                       headers={"origin": "http://elsewhere.example"}).status_code == 403


def test_compare_gives_the_mechanical_difference_of_two_urdfs():
    """Needs no ROS: two texts in, a ModelDiff out."""
    client = TestClient(create_app(Catalog([], [])))
    base = ('<robot name="r"><link name="world"/><link name="a"/><link name="b"/>'
            '<joint name="j" type="revolute"><parent link="world"/><child link="a"/>'
            '<axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
            '<joint name="t" type="fixed"><parent link="a"/><child link="b"/>'
            '<origin xyz="0 0 {z}"/></joint></robot>')
    answer = client.post("/api/compare", json={
        "before": base.format(z=0.1), "after": base.format(z=0.115),
        "configurations": {"zero": {}, "turned": {"j": 0.5}}, "frames": ["b"]})
    assert answer.status_code == 200
    diff = answer.json()
    assert diff["schema"] == "rdsa.model-diff" and diff["status"] == "changed"
    assert [c["code"] for c in diff["changes"]] == ["JOINT_ORIGIN_MOVED"]
    assert diff["poses"][1]["distance_m"] == pytest.approx(0.015)
    bad = client.post("/api/compare", json={"before": "<robot", "after": base.format(z=0)})
    assert bad.status_code == 422
    assert client.post("/api/compare", json={"before": "", "after": "", "x": 1}).status_code \
        == 422
    bomb = ('<?xml version="1.0"?><!DOCTYPE robot [<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]><robot name="&b;"/>')
    refused = client.post("/api/compare", json={"before": bomb, "after": base.format(z=0)})
    assert refused.status_code == 422 and "document type" in refused.json()["detail"]
