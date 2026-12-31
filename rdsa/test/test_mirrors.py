"""Private mirrors of components (#323): namespaces without fallback, publish permission,
staged sync that keeps the prior index, rollback and disconnected snapshots."""
from __future__ import annotations

import json
import shutil
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from rdsa.components import ComponentError, DirectoryProvider, Registry, Workcell, seal
from rdsa.components.mirror import (
    INDEX,
    STAGING,
    HttpTransport,
    LocalTransport,
    Mirror,
    MirrorProvider,
    Source,
    read_sources,
    snapshot_provider,
)
from rdsa.components.workcell import LOCK, WORKCELL

FIXTURE = Path(__file__).parent / "fixtures" / "components"
REGISTRY = FIXTURE / "registry"
TOKEN = "inert-test-token-0000"


def publisher(name: str, folder: Path, namespaces: tuple[str, ...]) -> Mirror:
    Mirror.create(folder, namespaces)
    return Mirror(folder, Source(name, str(folder), namespaces, access="publish"))


def acme_mirror(folder: Path) -> Mirror:
    mirror = publisher("acme-internal", folder, ("acme",))
    mirror.publish(sorted(p.parent for p in REGISTRY.glob("acme/*/*/component.json")))
    return mirror


def beta_release(where: Path) -> Path:
    folder = where / "beta" / "gripper" / "3.0.0"
    folder.mkdir(parents=True)
    (folder / "gripper.stl").write_text("solid beta\nendsolid beta\n")
    (folder / "component.json").write_text(json.dumps({
        "schema": "rdsa.component", "version": "1.0", "namespace": "beta", "name": "gripper",
        "release": "3.0.0", "type": "end_effector",
        "redistribution": {"policy": "blocked", "license": "sample, internal only"}}))
    seal(folder)
    return folder


def cell(folder: Path, requires: dict[str, str]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / WORKCELL).write_text(json.dumps({"schema": "rdsa.workcell", "version": "1.0",
                                               "requires": requires}))
    return folder


class Recording:
    """A transport that records every path asked for, and can refuse or break."""

    def __init__(self, root: Path, where: str) -> None:
        self.inner = LocalTransport(root, where)
        self.where = where
        self.asked: list[str] = []
        self.revoked = False
        self.break_after: int | None = None

    def fetch(self, path: str) -> bytes:
        self.asked.append(path)
        if self.revoked:
            from rdsa.components.manifest import problem
            from rdsa.components.mirror import SourceError

            raise SourceError([problem("COMPONENT_SOURCE_DENIED", f"{self.where} answered "
                                       "HTTP 403", "policy", entity=self.where)])
        if self.break_after is not None and len(self.asked) > self.break_after:
            raise ConnectionResetError("transfer interrupted")
        return self.inner.fetch(path)


def test_two_registries_reuse_a_short_name(tmp_path):
    acme_mirror(tmp_path / "acme")
    beta = publisher("beta-internal", tmp_path / "beta", ("beta",))
    beta.publish([beta_release(tmp_path / "src")])
    registry = Registry([
        MirrorProvider(Source("acme-internal", "", ("acme",)), LocalTransport(tmp_path / "acme")),
        MirrorProvider(Source("beta-internal", "", ("beta",)), LocalTransport(tmp_path / "beta"))])
    assert not registry.collisions
    plan = Workcell(cell(tmp_path / "cell", {"acme/gripper": "^1", "beta/gripper": "^3"}),
                    registry).resolve()
    packages = {p["id"]: (p["release"], p["provider"]) for p in plan.lock["packages"]}
    assert packages["acme/gripper"] == ("1.1.0", "acme-internal")
    assert packages["beta/gripper"] == ("3.0.0", "beta-internal")


def test_failed_private_lookup_discloses_no_name(tmp_path):
    """The private source refuses: the answer is a refusal, and the public source was asked
    for nothing but its own index."""
    acme_mirror(tmp_path / "acme")
    public = publisher("public", tmp_path / "public", ("beta",))
    public.publish([beta_release(tmp_path / "src")])
    private = Recording(tmp_path / "acme", "acme-internal")
    open_one = Recording(tmp_path / "public", "public")
    registry = Registry([MirrorProvider(Source("acme-internal", "", ("acme",)), private),
                         MirrorProvider(Source("public", "", ("beta",)), open_one)])
    work = Workcell(cell(tmp_path / "cell", {"acme/gripper": "^1", "beta/gripper": "*"}),
                    registry)
    plan = work.resolve()
    assert private.asked[0] == INDEX
    private.revoked = True  # access revoked: a new process reads it again
    registry = Registry([MirrorProvider(Source("acme-internal", "", ("acme",)), private),
                         MirrorProvider(Source("public", "", ("beta",)), open_one)])
    work = Workcell(work.folder, registry)
    with pytest.raises(ComponentError) as error:
        work.resolve()
    assert (error.value.diagnostics[0].code, error.value.diagnostics[0].entity) == (
        "COMPONENT_SOURCE_DENIED", "acme/gripper")
    with pytest.raises(ComponentError) as error:
        work.restore()
    assert {d.code for d in error.value.diagnostics} == {"COMPONENT_SOURCE_DENIED"}
    assert not [p for p in open_one.asked if "acme" in p or p.startswith("releases/acme")]
    assert all(p == INDEX or p.startswith("releases/beta/") for p in open_one.asked)
    assert plan.lock["packages"]  # the lock written before is untouched
    assert json.loads((work.folder / LOCK).read_text())["digest"] == plan.lock["digest"]


class Served(BaseHTTPRequestHandler):
    root: Path
    seen: list[tuple[str, str | None]]

    def do_GET(self) -> None:
        self.seen.append((self.path, self.headers.get("Authorization")))
        if self.headers.get("Authorization") != f"Bearer {TOKEN}":
            self.send_response(403)
            self.end_headers()
            return
        target = self.root / self.path.lstrip("/")
        if not target.is_file():
            self.send_response(404)
            self.end_headers()
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args) -> None:
        pass


@pytest.fixture
def served(tmp_path):
    acme_mirror(tmp_path / "served")
    handler = type("Handler", (Served,), {"root": tmp_path / "served", "seen": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/", handler.seen
    server.shutdown()


def test_authenticated_transport(tmp_path, served, monkeypatch):
    url, seen = served
    source = Source("acme-internal", url, ("acme",), credential="env:RDSA_TEST_MIRROR_TOKEN")
    off = MirrorProvider(source, source.transport())  # network is off by default
    assert off.releases("acme/gripper") == []
    assert off.unavailable().code == "COMPONENT_NETWORK_DISABLED" and not seen

    monkeypatch.setenv("RDSA_TEST_MIRROR_TOKEN", "wrong")
    denied = MirrorProvider(source, source.transport(allow_network=True))
    assert denied.unavailable().code == "COMPONENT_SOURCE_DENIED"

    monkeypatch.setenv("RDSA_TEST_MIRROR_TOKEN", TOKEN)
    allowed = MirrorProvider(source, source.transport(allow_network=True))
    work = Workcell(cell(tmp_path / "cell", {"acme/gripper": "=1.0.0"}), Registry([allowed]))
    plan = work.resolve()
    assert {p["id"] for p in plan.lock["packages"]} == {"acme/gripper", "acme/adapter"}
    lock_text = (work.folder / LOCK).read_text()
    assert TOKEN not in lock_text and "127.0.0.1" not in lock_text
    assert seen[-1][1] == f"Bearer {TOKEN}"
    assert all(p == "/index.json" or p.startswith("/releases/acme/") for p, _ in seen)
    with pytest.raises(ComponentError) as error:
        HttpTransport("http://user:pw@127.0.0.1/", "x")
    assert error.value.diagnostics[0].code == "COMPONENT_CREDENTIAL_INVALID"
    with pytest.raises(ComponentError):
        HttpTransport("http://mirror.example/", "x")  # not https, not loopback


def test_read_only_cannot_publish(tmp_path):
    acme_mirror(tmp_path / "acme")
    reader = Mirror(tmp_path / "acme", Source("acme-internal", str(tmp_path / "acme"),
                                              ("acme",), access="read"))
    before = (tmp_path / "acme" / INDEX).read_bytes()
    for attempt in (lambda: reader.publish([beta_release(tmp_path / "src")]),
                    lambda: reader.sync(LocalTransport(tmp_path / "acme")),
                    lambda: reader.rollback(1)):
        with pytest.raises(ComponentError) as error:
            attempt()
        assert error.value.diagnostics[0].code == "COMPONENT_PUBLISH_DENIED"
    assert (tmp_path / "acme" / INDEX).read_bytes() == before


def test_bad_transfers_keep_the_prior_index(tmp_path):
    upstream = acme_mirror(tmp_path / "upstream")
    local = publisher("acme-local", tmp_path / "local", ("acme",))
    before = (tmp_path / "local" / INDEX).read_bytes()

    broken = Recording(tmp_path / "upstream", "upstream")
    broken.break_after = 5
    with pytest.raises(ConnectionResetError):
        local.sync(broken)
    assert (tmp_path / "local" / INDEX).read_bytes() == before
    assert local.index()["releases"] == []
    assert not any((tmp_path / "local" / STAGING).iterdir())
    assert not (tmp_path / "local" / "releases").exists()

    mesh = tmp_path / "upstream/releases/acme/gripper/1.1.0/meshes/gripper.stl"
    mesh.write_text(mesh.read_text() + "tampered\n")
    with pytest.raises(ComponentError) as error:
        local.sync(LocalTransport(tmp_path / "upstream", "upstream"))
    assert error.value.diagnostics[0].code == "COMPONENT_ASSET_CHANGED"
    assert (tmp_path / "local" / INDEX).read_bytes() == before

    shutil.rmtree(tmp_path / "upstream")
    upstream = acme_mirror(tmp_path / "upstream")
    synced = local.sync(LocalTransport(tmp_path / "upstream", "upstream"))
    assert synced.serial == 1 and len(synced.added) == 6
    assert local.sync(LocalTransport(tmp_path / "upstream", "upstream")).added == []

    other = tmp_path / "republished"
    shutil.copytree(REGISTRY / "acme/pedestal/1.0.0", other)
    data = json.loads((other / "component.json").read_text())
    data["description"] = "different content under the same number"
    (other / "component.json").write_text(json.dumps(data))
    seal(other)
    good = (tmp_path / "local" / INDEX).read_bytes()
    for target in (local, upstream):
        with pytest.raises(ComponentError) as error:
            target.publish([other])
        assert error.value.diagnostics[0].code == "COMPONENT_VERSION_EXISTS"
    assert (tmp_path / "local" / INDEX).read_bytes() == good
    with pytest.raises(ComponentError) as error:
        local.publish([beta_release(tmp_path / "src")])
    assert error.value.diagnostics[0].code == "COMPONENT_NAMESPACE_NOT_MIRRORED"


def test_rollback_serves_the_earlier_index(tmp_path):
    mirror = publisher("acme-internal", tmp_path / "acme", ("acme",))
    first = sorted(p.parent for p in REGISTRY.glob("acme/*/1.0.0/component.json"))
    mirror.publish(first + [REGISTRY / "acme/screwdriver/2.0.0"])
    mirror.publish([REGISTRY / "acme/gripper/1.1.0", REGISTRY / "acme/adapter/1.1.0"])
    provider = MirrorProvider(Source("acme-internal", "", ("acme",)),
                              LocalTransport(tmp_path / "acme"))
    assert provider.releases("acme/gripper") == ["1.1.0", "1.0.0"]
    mirror.rollback(1)
    assert mirror.history() == [0, 1, 2, 3]
    provider = MirrorProvider(Source("acme-internal", "", ("acme",)),
                              LocalTransport(tmp_path / "acme"))
    assert provider.releases("acme/gripper") == ["1.0.0"]
    audit = [json.loads(line)["op"] for line in (tmp_path / "acme/audit.jsonl").open()]
    assert audit == ["create", "publish", "publish", "rollback"]


def test_disconnected_workstation_restores_from_a_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("RDSA_TEST_MIRROR_TOKEN", TOKEN)
    acme_mirror(tmp_path / "acme")
    sources = tmp_path / "config" / "sources.json"  # outside project data
    sources.parent.mkdir()
    sources.write_text(json.dumps({"schema": "rdsa.component-sources", "version": "1.0",
                                   "sources": [{"name": "acme-internal",
                                                "url": str(tmp_path / "acme"),
                                                "namespaces": ["acme"],
                                                "credential": "env:RDSA_TEST_MIRROR_TOKEN"}]}))
    [source] = read_sources(sources)
    work = Workcell(cell(tmp_path / "cell", {"acme/gripper": "=1.0.0", "acme/pedestal": "^1"}),
                    Registry([MirrorProvider(source, source.transport())]))
    work.resolve()
    lock = json.loads((work.folder / LOCK).read_text())
    snap = Mirror(tmp_path / "acme").snapshot(tmp_path / "usb", lock, expires="2027-06-30")
    assert sorted(r["id"] for r in snap["releases"]) == ["acme/adapter", "acme/gripper",
                                                         "acme/pedestal"]
    # Only what the lock names: no screwdriver, no newer gripper, no sources, no secret.
    files = [p for p in (tmp_path / "usb").rglob("*") if p.is_file()]
    assert not [p for p in files if "screwdriver" in str(p) or "gripper/1.1.0" in str(p)
                or "adapter/1.0.0" in str(p)]
    assert not any(TOKEN in p.read_text(errors="ignore") or "RDSA_TEST_MIRROR_TOKEN"
                   in p.read_text(errors="ignore") for p in files)

    second = tmp_path / "second"  # another computer, no network, no credential
    shutil.copytree(work.folder, second / "cell", ignore=shutil.ignore_patterns(".rdsa-*"))
    shutil.copytree(tmp_path / "usb", second / "usb")
    monkeypatch.delenv("RDSA_TEST_MIRROR_TOKEN")
    provider = snapshot_provider(second / "usb", "acme-internal", today=date(2027, 1, 15))
    restored = Workcell(second / "cell", Registry([provider])).restore()
    assert {i["id"]: i["release"] for i in restored} == {
        "acme/adapter": "1.1.0", "acme/gripper": "1.0.0", "acme/pedestal": "1.0.0"}
    with pytest.raises(ComponentError) as error:
        snapshot_provider(second / "usb", "acme-internal", today=date(2027, 7, 1))
    assert error.value.diagnostics[0].code == "COMPONENT_SNAPSHOT_EXPIRED"


def test_sources_file_refuses_secrets(tmp_path):
    path = tmp_path / "sources.json"
    for entry in ({"name": "a", "url": "x", "namespaces": ["a"], "token": "abc"},
                  {"name": "a", "url": "x", "namespaces": ["a"], "credential": "abc"}):
        path.write_text(json.dumps({"schema": "rdsa.component-sources", "version": "1.0",
                                    "sources": [entry]}))
        with pytest.raises(ComponentError) as error:
            read_sources(path)
        assert error.value.diagnostics[0].code == "COMPONENT_CREDENTIAL_INVALID"


def test_index_lists_only_configured_namespaces(tmp_path):
    mirror = publisher("mixed", tmp_path / "mixed", ("acme", "beta"))
    mirror.publish([REGISTRY / "acme/pedestal/1.0.0", beta_release(tmp_path / "src")])
    provider = MirrorProvider(Source("mixed", "", ("beta",)), LocalTransport(tmp_path / "mixed"))
    assert provider.components() == ["beta/gripper"]
    assert "COMPONENT_INDEX_FOREIGN" in {d.code for d in provider.problems}
    both = Registry([provider, DirectoryProvider("acme", REGISTRY)])
    assert not both.collisions


def test_cli_publish_needs_publish_access(tmp_path, capsys):
    from rdsa.components.__main__ import main

    sources = tmp_path / "config" / "sources.json"
    sources.parent.mkdir()
    sources.write_text(json.dumps({"schema": "rdsa.component-sources", "version": "1.0",
                                   "sources": [
                                       {"name": "acme-rw", "url": "../acme",
                                        "namespaces": ["acme"], "access": "publish"},
                                       {"name": "acme-ro", "url": "../acme",
                                        "namespaces": ["acme"]}]}))
    base = ["--no-catalog", "--sources", str(sources)]
    assert main(["mirror", "init", str(tmp_path / "acme"), "--namespace", "acme"]) == 0
    capsys.readouterr()
    release = str(REGISTRY / "acme/pedestal/1.0.0")
    assert main(base + ["mirror", "publish", "--to", "acme-ro", release]) == 1
    denied = json.loads(capsys.readouterr().out)
    assert denied["diagnostics"][0]["code"] == "COMPONENT_PUBLISH_DENIED"
    assert main(base + ["mirror", "publish", "--to", "acme-rw", release]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"]["added"] == [{"id": "acme/pedestal", "release": "1.0.0"}]
    work = cell(tmp_path / "cell", {"acme/pedestal": "*"})
    assert main(base + ["--workcell", str(work), "lock"]) == 1  # two sources own acme
    assert json.loads(capsys.readouterr().out)["diagnostics"][0]["code"] == \
        "COMPONENT_NAMESPACE_COLLISION"
    reader = tmp_path / "config" / "reader.json"
    reader.write_text(json.dumps({"schema": "rdsa.component-sources", "version": "1.0",
                                  "sources": [{"name": "acme-ro", "url": "../acme",
                                               "namespaces": ["acme"]}]}))
    assert main(["--no-catalog", "--sources", str(reader), "--workcell", str(work),
                 "lock"]) == 0
    capsys.readouterr()
    assert main(["--workcell", str(work), "mirror", "snapshot", str(tmp_path / "acme"),
                 str(tmp_path / "usb")]) == 0
    capsys.readouterr()
    assert main(["--no-catalog", "--snapshot", f"acme-rw={tmp_path / 'usb'}",
                 "--workcell", str(work), "restore"]) == 0
    assert main(base + ["mirror", "publish", "--to", "nobody", release]) == 2
