"""The air-gapped path (#322): prepare on one side, preflight, install and build on the other.

The sources are synthetic git repositories on this disk (file:// URLs), so the "connected"
side needs no network either. Each holds a script that would leave a marker if anything ran it.
"""
from __future__ import annotations

import json
import shutil
import socket
import subprocess
from pathlib import Path

import pytest
from rdsa.offline import BundleError, install, preflight, prepare, rollback
from rdsa.offline.__main__ import main as cli
from rdsa.privacy import DisclosurePolicy

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


def _repo(root: Path, name: str, marker: Path) -> tuple[str, str]:
    folder = root / "upstream" / name
    (folder / "meshes").mkdir(parents=True)
    (folder / "package.xml").write_text(f"<package><name>{name}</name></package>\n")
    (folder / "meshes" / "link.stl").write_bytes(b"solid x\nendsolid x\n")
    (folder / "LICENSE").write_text("BSD-3-Clause\n")
    for script in ("setup.sh", "postinstall.sh"):  # nothing may run these
        (folder / script).write_text(f"#!/bin/sh\ntouch {marker}\n")
        (folder / script).chmod(0o755)
    (folder / ".gitattributes").write_text("*.stl filter=evil\n")  # an unconfigured filter
    _git("init", "-q", cwd=folder)
    _git("add", ".", cwd=folder)
    _git("commit", "-q", "-m", "first", cwd=folder)
    return folder.as_uri(), _git("rev-parse", "HEAD", cwd=folder)


def _repos(pins: dict[str, tuple[str, str]]) -> str:
    lines = ["repositories:"]
    for name, (url, commit) in pins.items():
        lines += [f"  {name}:", "    type: git", f"    url: {url}", f"    version: {commit}"]
    return "\n".join(lines) + "\n"


@pytest.fixture()
def side(tmp_path):
    """Two pinned repositories, their dependencies.repos and a prepared bundle."""
    marker = tmp_path / "SCRIPT_RAN"
    pins = {name: _repo(tmp_path, name, marker) for name in ("arm_description", "gripper")}
    repos = tmp_path / "dependencies.repos"
    repos.write_text(_repos(pins))
    bundle = tmp_path / "carry" / "bundle"
    manifest = prepare(bundle, [repos], allow_acquisition=True, tools=("colcon",))
    ros = tmp_path / "ros" / "jazzy"
    ros.mkdir(parents=True)
    (ros / "setup.bash").write_text("")
    return {"tmp": tmp_path, "pins": pins, "repos": repos, "bundle": bundle,
            "manifest": manifest, "marker": marker, "ros": tmp_path / "ros"}


def _have(_tool: str) -> str:
    return "/usr/bin/tool"


def _check(side, bundle=None, repos=None, **extra):
    return preflight(bundle or side["bundle"], repos=[repos or side["repos"].read_text()],
                     which=_have, ros_root=side["ros"], **extra)


def test_prepare_needs_permission_to_acquire_and_keeps_no_credentials(tmp_path):
    repos = tmp_path / "dependencies.repos"
    repos.write_text(_repos({"x": ("https://example.com/x.git", "a" * 40)}))
    with pytest.raises(BundleError) as refused:
        prepare(tmp_path / "b", [repos], allow_acquisition=False)
    assert refused.value.problem["code"] == "NETWORK_DISABLED"
    assert not (tmp_path / "b").exists()
    token = "https://user:ghp_abcdefghijklmnopqrstu@example.com/x"
    repos.write_text(_repos({"x": (token, "a" * 40)}))
    with pytest.raises(BundleError) as refused_token:
        prepare(tmp_path / "b", [repos], allow_acquisition=True)
    assert refused_token.value.problem["code"] == "BUNDLE_CREDENTIAL_IN_URL"
    assert "ghp_" not in json.dumps(refused_token.value.problem)
    repos.write_text(_repos({"x": ("https://example.com/x", "master")}))
    with pytest.raises(BundleError) as branch:
        prepare(tmp_path / "b", [repos], allow_acquisition=True)
    assert branch.value.problem["code"] == "BUNDLE_PIN_NOT_A_COMMIT"


def test_a_prepared_bundle_passes_preflight_and_ran_nothing(side):
    manifest = side["manifest"]
    assert [s["name"] for s in manifest.sources] == ["arm_description", "gripper"]
    assert all(s["tree_sha256"] and s["commit"] == side["pins"][s["name"]][1]
               for s in manifest.sources)
    assert not any("/.git/" in f or f.endswith("/.git") for f in manifest.files)
    assert "sources/gripper/LICENSE" in manifest.attribution
    found = _check(side)
    assert found.status == "PASS", [i.to_json() for i in found.missing]
    assert found.bundle == manifest.id
    assert not side["marker"].exists()


def test_a_missing_pin_or_damaged_asset_is_named_without_fetching(side, monkeypatch):
    def no_network(*_a, **_k):
        raise AssertionError("preflight tried the network")

    def no_programs(*_a, **_k):
        raise AssertionError("preflight started a program")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(subprocess, "Popen", no_programs)
    extra = dict(side["pins"], cell_fixture=("file:///nowhere/cell_fixture", "b" * 40))
    missing = _check(side, repos=_repos(extra))
    assert missing.status == "FAIL"
    [item] = missing.missing
    assert (item.kind, item.name) == ("source", "cell_fixture")
    assert item.expected == f"file:///nowhere/cell_fixture at {'b' * 40}"
    assert "prepare" in (item.supply or "")
    moved = dict(side["pins"], gripper=(side["pins"]["gripper"][0], "c" * 40))
    other = _check(side, repos=_repos(moved))
    assert [(i.name, i.observed) for i in other.missing] == [
        ("gripper", side["pins"]["gripper"][1])]
    (side["bundle"] / "sources" / "gripper" / "meshes" / "link.stl").write_bytes(b"changed")
    (side["bundle"] / "sources" / "arm_description" / "extra.py").write_text("print(1)")
    damaged = _check(side)
    names = {(i.kind, i.name): i for i in damaged.missing}
    assert names[("file", "sources/gripper/meshes/link.stl")].reason.startswith("its bytes")
    assert ("file", "sources/arm_description/extra.py") in names
    assert not side["marker"].exists()


def test_without_ros_or_tools_static_features_remain(side):
    bare = preflight(side["bundle"], repos=[side["repos"].read_text()], which=lambda _t: None,
                     ros_root=side["tmp"] / "no-ros")
    kinds = {i.kind for i in bare.missing}
    assert kinds == {"ros", "tool"}  # the bundle itself is fine
    assert all(i.supply for i in bare.missing)


def test_a_moved_bundle_still_passes_and_loose_permissions_fail(side, tmp_path):
    elsewhere = tmp_path / "usb" / "other" / "place"
    shutil.copytree(side["bundle"], elsewhere, symlinks=True)
    shutil.rmtree(side["bundle"])
    found = _check(side, bundle=elsewhere)
    assert found.status == "PASS" and found.bundle == side["manifest"].id
    (elsewhere / "sources").chmod(0o777)
    loose = _check(side, bundle=elsewhere)
    assert [i.kind for i in loose.missing] == ["permissions"]
    assert "chmod" in (loose.missing[0].supply or "")


def test_install_switches_and_rollback_restores(side, tmp_path):
    home = tmp_path / "home" / ".rdsa-offline"
    first, report = install(side["bundle"], home, repos=[side["repos"].read_text()],
                            which=_have)
    assert (home / "current").resolve() == first.resolve()
    # a second bundle with one more file
    repos = side["repos"]
    second_bundle = tmp_path / "second"
    prepare(second_bundle, [repos], allow_acquisition=True, tools=(),
            exclude=["sources/gripper/meshes/*"])
    manifest = json.loads((second_bundle / "manifest.json").read_text())
    assert manifest["excluded"] == ["sources/gripper/meshes/link.stl"]
    second, _ = install(second_bundle, home, which=_have)
    assert second != first and (home / "current").resolve() == second.resolve()
    assert rollback(home) == first.name
    assert (home / "current").resolve() == first.resolve()
    with pytest.raises(BundleError):
        rollback(home)
    (side["bundle"] / "manifest.json").write_text("{}")
    with pytest.raises(BundleError) as broken:
        install(side["bundle"], home)
    assert broken.value.problem["code"] == "BUNDLE_DAMAGED"
    assert not side["marker"].exists()


def test_the_clean_workspace_takes_sources_from_the_bundle(side, tmp_path, monkeypatch):
    from rdsa.verify.clean_workspace import Package, Settings

    package = tmp_path / "pkgs" / "cell_description"
    package.mkdir(parents=True)
    (package / "dependencies.repos").write_text(side["repos"].read_text())
    work = tmp_path / "ws"
    work.mkdir()
    runner = Package(package, work, 7, "jazzy", Settings(sources=str(side["bundle"])))
    shutil.copytree(package, runner.workspace / "src" / "cell_description")

    def no_programs(*_a, **_k):
        raise AssertionError("acquire started a program")

    monkeypatch.setattr(subprocess, "Popen", no_programs)
    assert runner.acquire()
    staged = runner.workspace / "src" / "gripper"
    assert (staged / "meshes" / "link.stl").read_bytes() == b"solid x\nendsolid x\n"
    assert runner.commits() == {n: c for n, (_u, c) in side["pins"].items()}
    assert runner.again_offline()
    assert [r["status"] for r in runner.results] == ["pass", "pass"]
    (staged / "package.xml").write_text("built over")
    assert not runner.again_offline()
    assert runner.results[-1]["diagnostics"][0]["code"] == "COMMIT_CHANGED"
    # a pin the bundle lacks: named, and nothing fetched
    (runner.workspace / "src" / "cell_description" / "dependencies.repos").write_text(
        _repos({"cell_fixture": ("https://example.com/cell_fixture", "d" * 40)}))
    assert not runner.stage_offline("acquire")
    assert runner.results[-1]["diagnostics"][0]["code"] == "OFFLINE_SOURCE_MISSING"
    assert not side["marker"].exists()


def test_isolated_commands_have_no_route_out(side, tmp_path):
    if shutil.which("unshare") is None or subprocess.run(
            ["unshare", "-rn", "true"], check=False, capture_output=True).returncode != 0:
        pytest.skip("unshare -rn is not allowed here")
    from rdsa.verify.clean_workspace import Package, Settings

    ros = tmp_path / "ros" / "jazzy"
    monkey = {"RDSA_ROS_ROOT": str(tmp_path / "ros")}
    runner = Package(tmp_path, tmp_path / "ws", 7, "jazzy", Settings(isolate=True))
    runner.workspace.mkdir(parents=True)
    import os

    old = {k: os.environ.get(k) for k in monkey}
    os.environ.update(monkey)
    try:
        assert ros.joinpath("setup.bash").is_file()
        ok, output, _ = runner.run("acquire", "python3 -c \"import socket; "
                                   "socket.create_connection(('192.0.2.1', 9), timeout=2)\"")
    finally:
        for key, value in old.items():
            os.environ.pop(key) if value is None else os.environ.__setitem__(key, value)
    assert not ok and "unreachable" in output.lower()


def test_execution_never_authorizes_downloads():
    from rdsa.contracts.diagnostics import DiagnosticError

    build_only = DisclosurePolicy.configured(execution=True)
    build_only.authorize_execution("verify_artifact build")
    with pytest.raises(DiagnosticError) as network:
        build_only.authorize_network("verify_artifact build")
    assert network.value.diagnostics[0].code == "NETWORK_DISABLED"
    download_only = DisclosurePolicy.configured(network=True)
    with pytest.raises(DiagnosticError) as build:
        download_only.authorize_execution("verify_artifact build")
    assert build.value.diagnostics[0].code == "OPERATION_NOT_ALLOWED"


def test_mcp_preflight_and_offline_gate(side, tmp_path):
    from rdsa.contracts.diagnostics import DiagnosticError
    from rdsa.mcp.server import call
    from rdsa.mcp.tools import TOOLS, Context, _offline_ready

    context = Context(load_catalog=lambda: None, offline=side["bundle"])
    answer = call(context, TOOLS["preflight_offline"], {})
    assert answer.status == "ok" and answer.result.bundle == side["manifest"].id
    package = tmp_path / "export"
    package.mkdir()
    (package / "dependencies.repos").write_text(_repos(
        dict(side["pins"], cell_fixture=("https://example.com/cell_fixture", "e" * 40))))
    with pytest.raises(DiagnosticError) as refused:
        _offline_ready(context, package)
    codes = {(d.code, d.entity) for d in refused.value.diagnostics}
    assert ("OFFLINE_PREFLIGHT_FAILED", "cell_fixture") in codes
    none = call(Context(load_catalog=lambda: None), TOOLS["preflight_offline"], {})
    assert none.status == "error" and none.diagnostics[0].code == "OFFLINE_BUNDLE_MISSING"


def test_the_command_line(side, tmp_path, capsys):
    assert cli(["prepare", str(tmp_path / "new"), "--repos", str(side["repos"])]) == 2
    assert "NETWORK_DISABLED" in capsys.readouterr().err
    code = cli(["preflight", str(side["bundle"]), "--repos", str(side["repos"]), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["bundle"] == side["manifest"].id
    assert code == (0 if report["status"] == "PASS" else 1)
    assert cli(["install", str(side["bundle"]), "--home", str(tmp_path / "h")]) in (0, 1)
    assert "current:" in capsys.readouterr().out
    assert cli(["rollback", "--home", str(tmp_path / "h")]) == 2
