import io
import time
import zipfile

import pytest

pytest.importorskip("httpx")
from conftest import ARM  # noqa: E402
from fastapi import WebSocketDisconnect  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from rdsa.assembly import expand  # noqa: E402
from rdsa.catalog import Catalog  # noqa: E402
from rdsa.live import Relays  # noqa: E402
from rdsa.server import create_app  # noqa: E402


class FakeRelay:
    error = None
    running: list[str] = []
    urdf: str | None = None

    def __init__(self, topic):
        self.topic = topic

    def start(self):
        if self.error:
            raise self.error
        if self.topic not in self.running:
            self.running.append(self.topic)

    def stop(self):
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
    return TestClient(create_app(Catalog.installed(), page, meshes, Relays(FakeRelay)))


def test_lists_and_pages(client):
    everything = client.get("/api/robots")
    assert [r["id"] for r in everything.json()] == ["cobot", "hand", "m_10ia", "stand"]
    page = client.get("/api/robots", params={"offset": 1, "limit": 2})
    assert [r["id"] for r in page.json()] == ["hand", "m_10ia"]
    assert page.headers["X-Total-Count"] == "4"


def test_filter(client):
    answer = client.post("/api/robots/filter", json={"min_payload": 6, "type": "arm"})
    assert [r["id"] for r in answer.json()] == ["m_10ia"]
    assert answer.json()[0]["specifications"]["reach_mm"] == 1633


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


def test_shapes_without_a_file_and_file_addresses_are_fine(client, workspace, tmp_path):
    (tmp_path / "a b.stl").write_text("solid")
    give_mesh(workspace, "visual", f"file://{tmp_path}/a%20b.stl")
    assert client.get("/api/robots/cobot/package").status_code == 200
    path = workspace / "share/acme_descriptions/urdf/cobot_macro.xacro"
    path.write_text(path.read_text().replace(
        f'<mesh filename="file://{tmp_path}/a%20b.stl"/>', '<sphere radius="1"/>'))
    assert client.get("/api/robots/cobot/package").status_code == 200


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
