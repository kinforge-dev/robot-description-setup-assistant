"""Export targets from installed adapter packages (#478): loaded only when the operator names
them, checked from metadata before import, refused deterministically, and held to the same
contract as a built-in target through MCP, the CLI and Python."""
from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from local_fixtures import stl
from rdsa.api import Client
from rdsa.targets import plugins
from rdsa.targets.builtin import default_registry
from test_drafts import ARM, CATALOG, UNIT, ZERO

ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "examples" / "target-adapter"
BUILTIN = default_registry().ids()
V1 = "rdsa.targets.protocol:v1"


def install(site: Path, dist: str, targets: dict[str, str], protocols: dict[str, str],
            version: str = "1.0.0") -> None:
    """What pip leaves for a package: its dist-info with the entry points."""
    info = site / f"{dist.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist}\nVersion: {version}\n")
    lines = ["[rdsa.targets]", *(f"{k} = {v}" for k, v in targets.items()), "",
             "[rdsa.target_protocols]", *(f"{k} = {v}" for k, v in protocols.items()), ""]
    (info / "entry_points.txt").write_text("\n".join(lines))


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A site folder with the reference adapter installed, first on sys.path."""
    folder = tmp_path / "site"
    install(folder, "rdsa-fixture-target",
            {"fixture_text": "rdsa_fixture_target:text_target",
             "fixture_sdk": "rdsa_fixture_target:sdk_target"},
            {"fixture_text": V1, "fixture_sdk": V1})
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.syspath_prepend(str(ADAPTER))
    importlib.invalidate_caches()
    return folder


@pytest.fixture
def folders(tmp_path):
    inputs, outputs = tmp_path / "in", tmp_path / "out"
    (inputs / "arm" / "meshes").mkdir(parents=True)
    (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
    (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
    outputs.mkdir()
    return inputs, outputs


def model_of(c: Client) -> str:
    """The two-link arm approved and resolved: a model handle."""
    assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
    c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "two_link_arm", "value": ARM}]})
    c.call("edit_draft", {"project": "cell", "expected_revision": 2, "edits": [
        {"op": "set", "path": UNIT, "value": "mm"}]})
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    resolved = c.call("resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": final.result.handle},
         "transform": ZERO}]}})
    assert resolved.status == "ok", resolved.diagnostics
    return resolved.result.handle


def test_an_installed_adapter_stays_off_until_the_operator_names_it(site):
    registry = default_registry()
    assert registry.ids() == BUILTIN
    assert {(a.id, a.state) for a in registry.adapters} == {
        ("fixture_text", "disabled"), ("fixture_sdk", "disabled")}
    assert "rdsa_fixture_target" not in sys.modules  # only its metadata was read


def test_an_enabled_adapter_exports_and_verifies_through_the_same_tools(site, folders):
    c = Client([CATALOG], *folders, target_plugins=["fixture_text"])
    found = c.call("get_capabilities", {})
    assert "fixture_text" in [t["id"] for t in found.result.targets]
    assert {a["id"]: a["state"] for a in found.result.adapters} == {
        "fixture_text": "enabled", "fixture_sdk": "disabled"}
    model = model_of(c)
    checked = c.call("check_export", {"model": model, "target": "fixture_text"})
    assert checked.status == "ok" and checked.result.exportable, checked.result
    exported = c.call("export_model", {"model": model, "target": "fixture_text"})
    assert exported.status == "ok", exported.diagnostics
    assert exported.result.producer["exporter"] == "rdsa_fixture_target/1.0.0"
    text = (folders[1] / exported.result.path / "model.txt").read_text()
    assert text.startswith("model ") and "link two_link_arm" in text
    verified = c.call("verify_artifact", {"artifact": exported.result.artifact,
                                          "level": "generated"})
    assert verified.status == "ok" and verified.result.status == "pass", verified.summary
    again = Client([CATALOG], *folders, target_plugins=["fixture_text"])
    second = again.call("export_model", {"model": model_of_again(again), "target":
                                         "fixture_text", "output_name": "second"})
    assert second.result.digest == exported.result.digest  # the same bytes, reproducibly


def model_of_again(c: Client) -> str:
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    return c.call("resolve_assembly", {"spec": {"id": "cell", "instances": [
        {"id": "arm", "source": {"kind": "local", "handle": final.result.handle},
         "transform": ZERO}]}}).result.handle


def test_a_missing_runtime_is_refused_before_anything_is_published(site, folders):
    c = Client([CATALOG], *folders, target_plugins=["fixture_sdk"])
    model = model_of(c)
    checked = c.call("check_export", {"model": model, "target": "fixture_sdk"})
    assert checked.result.export["available"] is False
    refused = c.call("export_model", {"model": model, "target": "fixture_sdk",
                                      "output_name": "sdk"})
    assert refused.status != "ok"
    assert "RUNTIME_MISSING" in {d.code for d in refused.diagnostics}
    assert not (folders[1] / "sdk").exists()


def test_an_unsupported_feature_is_refused_before_writing(site, tmp_path):
    sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
    from test_workflow_exports import CATALOG as DEMO
    from test_workflow_exports import demo_robot, record

    source, work, out = tmp_path / "s", tmp_path / "w", tmp_path / "o"
    demo_robot.write(source)
    work.mkdir()
    out.mkdir()
    recipe, _ = record(source, work)
    recipe["export"] = {"target": "fixture_text", "output_name": "jaws"}
    recipe.pop("verify")
    replayed = Client([DEMO], source, out, target_plugins=["fixture_text"]).replay(recipe)
    assert replayed.outcome != "ok"
    assert "TARGET_FEATURE_UNSUPPORTED" in json.dumps(replayed.model_dump(mode="json"))
    assert not (out / "jaws").exists()


@pytest.mark.parametrize("make,names,code", [
    (lambda site: install(site, "second-copy", {"fixture_text": "rdsa_fixture_target:"
                                                "text_target"}, {"fixture_text": V1}),
     ["fixture_text"], "PLUGIN_DUPLICATE_ID"),
    (lambda site: install(site, "shadow", {"urdf": "rdsa_fixture_target:text_target"},
                          {"urdf": V1}), ["urdf"], "PLUGIN_DUPLICATE_ID"),
    (lambda site: install(site, "future", {"fixture_future": "rdsa_fixture_target:"
                                           "text_target"},
                          {"fixture_future": "rdsa.targets.protocol:v9"}),
     ["fixture_future"], "PLUGIN_VERSION_MISMATCH"),
    (lambda site: install(site, "broken", {"fixture_broken": "rdsa_fixture_missing:target"},
                          {"fixture_broken": V1}), ["fixture_broken"], "PLUGIN_LOAD_FAILED"),
    (lambda site: install(site, "wrong", {"fixture_wrong": "rdsa_fixture_target:text_target"},
                          {"fixture_wrong": V1}), ["fixture_wrong"], "PLUGIN_INVALID"),
    (lambda site: None, ["fixture_nowhere"], "PLUGIN_NOT_INSTALLED"),
])
def test_a_bad_adapter_is_refused_and_the_built_ins_stay(site, make, names, code):
    make(site)
    importlib.invalidate_caches()
    registry = default_registry(plugins=[*names, "fixture_sdk"])
    states = {a.id: a for a in registry.adapters}
    refused = states[names[0]]
    assert refused.state == "refused" and refused.diagnostics[0].code == code, \
        refused.summary()
    assert states["fixture_sdk"].state == "enabled"  # one bad adapter disables no other
    assert set(BUILTIN) <= set(registry.ids())
    assert registry.get("urdf").format == "URDF"  # never replaced
    assert names[0] not in set(registry.ids()) - set(BUILTIN)


def test_malformed_output_is_refused_before_publication(site, folders, monkeypatch):
    import dataclasses

    import rdsa_fixture_target as adapter
    from rdsa.targets import ExportOutput

    def lying(job):
        return ExportOutput(files=("model.txt", "missing.txt"))

    def outside(job):
        (job.destination / "model.txt").write_text("x")
        return ExportOutput(files=("../escape.txt",))

    for name, export in (("lying", lying), ("outside", outside), ("untyped", lambda job: {})):
        monkeypatch.setattr(adapter, "text_target", lambda e=export: dataclasses.replace(
            adapter._target("fixture_text"), export=e))
        c = Client([CATALOG], *folders, target_plugins=["fixture_text"])
        model = model_of(c) if name == "lying" else model_of_again(c)
        refused = c.call("export_model", {"model": model, "target": "fixture_text",
                                          "output_name": name})
        assert [d.code for d in refused.diagnostics] == ["TARGET_OUTPUT_MALFORMED"], name
        assert not (folders[1] / name).exists()
    staging = folders[1] / ".rdsa-staging"
    assert not staging.exists() or list(staging.iterdir()) == []


def test_the_conformance_command_passes_the_reference_adapter(site):
    from rdsa.targets import conformance

    code = conformance.main(["--target-plugin", "fixture_text", "--target-plugin",
                             "fixture_sdk", "fixture_text", "fixture_sdk"])
    assert code == 0
    registry = default_registry(plugins=["fixture_text"])
    report = conformance.run(registry, "fixture_text")
    assert {c.id: c.status for c in report.checks} == {
        "metadata": "pass", "probe": "pass", "refusal": "pass", "export": "pass",
        "reproducible": "pass", "cancellation": "pass", "verifier": "pass"}


def test_the_conformance_suite_fails_a_broken_adapter(site, monkeypatch):
    import dataclasses

    import rdsa_fixture_target as adapter
    from rdsa.targets import conformance

    monkeypatch.setattr(adapter, "text_target", lambda: dataclasses.replace(
        adapter._target("fixture_text"), version="",
        export=lambda job: (_ for _ in ()).throw(RuntimeError("boom"))))
    report = conformance.run(default_registry(plugins=["fixture_text"]), "fixture_text")
    states = {c.id: c.status for c in report.checks}
    assert report.status == "fail"
    assert states["metadata"] == "fail" and states["export"] == "fail"


def test_the_cli_and_the_mcp_server_take_the_flag(site, tmp_path):
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(
        [str(site), str(ADAPTER), str(ROOT / "rdsa"), os.environ.get("PYTHONPATH", "")]))
    done = subprocess.run([sys.executable, "-m", "rdsa.cli", "--catalog-file", str(CATALOG),
                           "--target-plugin", "fixture_text", "capabilities"],
                          capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert "fixture_text" in [t["id"] for t in answer["result"]["targets"]]
    off = subprocess.run([sys.executable, "-m", "rdsa.cli", "--catalog-file", str(CATALOG),
                          "capabilities"], capture_output=True, text=True, env=env,
                         cwd=tmp_path, check=False)
    assert "fixture_text" not in [t["id"] for t in json.loads(off.stdout)["result"]["targets"]]
    pytest.importorskip("mcp")
    import anyio
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    async def main():
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "rdsa.mcp", "--catalog-file", str(CATALOG), "--target-plugin",
            "fixture_text"], cwd=str(tmp_path), env=env)
        async with McpClient(params) as session:
            return (await session.call_tool("get_capabilities", {})).structured_content

    found = anyio.run(main)
    assert "fixture_text" in [t["id"] for t in found["result"]["targets"]]
    assert plugins.PROTOCOL in [a["protocol"] for a in found["result"]["adapters"]]


def test_the_reference_adapter_declares_valid_entry_points():
    """pip refuses an entry point that names no object (module:attribute), so the reference
    adapter's metadata must pass the same check it would meet when installed."""
    tomllib = pytest.importorskip("tomllib")  # Python 3.11 and newer

    project = tomllib.loads((ADAPTER / "pyproject.toml").read_text())["project"]
    reference = re.compile(r"[\w.]+\s*:\s*[\w.]+")
    for group in (plugins.GROUP, plugins.PROTOCOL_GROUP):
        for name, value in project["entry-points"][group].items():
            assert reference.fullmatch(value), (group, name, value)
    declared = project["entry-points"][plugins.PROTOCOL_GROUP]
    assert {plugins.protocol_of(v) for v in declared.values()} == {plugins.PROTOCOL}
    assert plugins.protocol_of("1") == "1" and plugins.protocol_of("x:v2") == "x:v2"
