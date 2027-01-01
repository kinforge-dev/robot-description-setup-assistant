"""A robot made only of the user's own components, on a computer without ROS (#451, #452).

The two-link arm of test_drafts is finalized and resolved with no catalog at all (#451), and with
a catalog file while ament_index_python is importable but no ROS workspace is sourced (#452).
"""
from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest
from rdsa.api import Client
from test_drafts import ARM, CATALOG, UNIT, ZERO, folders  # noqa: F401  (fixture)

AMENT_ERROR = "Environment variable 'AMENT_PREFIX_PATH' is not set or empty"


def finalized(c: Client) -> str:
    assert c.call("create_draft", {"project": "cell", "id": "cell"}).status == "ok"
    created = c.call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
        {"op": "create", "path": "two_link_arm", "value": ARM}]})
    assert created.status == "ok", created.diagnostics
    answered = c.call("edit_draft", {"project": "cell", "expected_revision": 2,
                                     "edits": [{"op": "set", "path": UNIT, "value": "mm"}]})
    assert answered.status == "ok", answered.diagnostics
    final = c.call("finalize_draft", {"project": "cell", "component": "two_link_arm",
                                      "folder": "arm"})
    assert final.status == "ok", final.diagnostics
    return final.result.handle


def local_spec(handle: str) -> dict:
    return {"id": "cell", "instances": [{"id": "arm", "source": {"kind": "local",
                                                                 "handle": handle},
                                         "transform": ZERO}]}


def resolved_and_exported(c: Client, handle: str) -> tuple:
    answer = c.call("resolve_assembly", {"spec": local_spec(handle)})
    assert answer.status == "ok", answer.diagnostics
    flange = next(f for f in answer.result.frames if f.name == "arm.flange")
    assert flange.xyz_m == pytest.approx((0.2, 0.0, 0.1))
    written = c.call("export_model", {"model": answer.result.handle, "target": "urdf_bundle",
                                      "expected_revision": answer.result.model_revision})
    assert written.status == "ok", written.diagnostics
    urdf = next(p for p in (c.context.outputs / written.result.path).rglob("*.urdf"))
    assert "package://" not in urdf.read_text()  # portable mesh paths
    checked = c.call("verify_artifact", {"artifact": written.result.artifact,
                                         "level": "static"})
    assert checked.result.status == "pass", checked.result
    return answer, written


@pytest.fixture
def no_ament(monkeypatch):
    """This computer has no ament_index_python, whatever the test environment has."""
    monkeypatch.setitem(sys.modules, "ament_index_python", None)
    monkeypatch.setitem(sys.modules, "ament_index_python.packages", None)


@pytest.fixture
def unsourced_ament(monkeypatch):
    """ament_index_python is installed, but no ROS workspace is sourced: every lookup raises
    the EnvironmentError the real library raises."""
    package = types.ModuleType("ament_index_python")
    packages = types.ModuleType("ament_index_python.packages")

    class PackageNotFoundError(KeyError):
        pass

    def unsourced(*_args, **_kwargs):
        raise OSError(AMENT_ERROR)

    packages.PackageNotFoundError = PackageNotFoundError  # type: ignore[attr-defined]
    packages.get_package_share_directory = unsourced  # type: ignore[attr-defined]
    packages.get_packages_with_prefixes = unsourced  # type: ignore[attr-defined]
    package.packages = packages  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ament_index_python", package)
    monkeypatch.setitem(sys.modules, "ament_index_python.packages", packages)
    monkeypatch.delenv("AMENT_PREFIX_PATH", raising=False)


@pytest.mark.parametrize("capabilities_first", [False, True])
def test_a_local_robot_resolves_without_any_catalog(folders, no_ament,  # noqa: F811
                                                    capabilities_first):
    """#451: no ROS and no catalog file; only local sources. Asking get_capabilities first,
    which finds no catalog, must not keep local work from resolving."""
    c = Client([], *folders)
    if capabilities_first:
        assert c.get_capabilities().result.catalog.available is False
    first, written = resolved_and_exported(c, finalized(c))
    again = c.call("export_model", {"model": first.result.handle, "target": "urdf_bundle",
                                    "expected_revision": first.result.model_revision})
    assert again.result.reused and again.result.digest == written.result.digest


def test_a_spec_with_a_catalog_part_still_says_the_catalog_is_missing(folders, no_ament):  # noqa: F811
    c = Client([], *folders)
    handle = finalized(c)
    spec = local_spec(handle)
    spec["instances"].insert(0, {"id": "base", "source": {"kind": "catalog",
                                                          "part": "pedestal_large"},
                                 "transform": ZERO})
    refused = c.call("resolve_assembly", {"spec": spec})
    assert refused.status != "ok"
    assert refused.diagnostics[0].code == "RUNTIME_CATALOG_UNAVAILABLE"
    assert "--catalog-file" in refused.diagnostics[0].next_action
    # #469: which instance needs the catalog, and for which part; the local one is not named
    assert [(d.entity, d.path, d.observed) for d in refused.diagnostics] == [
        ("base", "instances[0].source", "pedestal_large")]
    assert "instance base is the catalog part pedestal_large" in refused.diagnostics[0].message
    sources = {s.kind: s for s in c.get_capabilities().result.sources}
    assert sources["local"].available and not sources["catalog"].available
    assert sources["catalog"].reason and "--catalog-file" in sources["catalog"].needs
    assert c.call("search_parts", {}).diagnostics[0].code == "RUNTIME_CATALOG_UNAVAILABLE"


def test_unsourced_ament_does_not_break_a_local_robot(folders, unsourced_ament):  # noqa: F811
    """#452: an explicit catalog file, ament importable, AMENT_PREFIX_PATH unset."""
    c = Client([CATALOG], *folders)
    answer, written = resolved_and_exported(c, finalized(c))
    # The handle is checked again on every use; that reads the session's copies, not ament.
    again = c.call("export_model", {"model": answer.result.handle, "target": "urdf_bundle",
                                    "output_name": "second"})
    assert again.status == "ok", again.diagnostics


def test_a_changed_local_copy_is_still_seen(folders, unsourced_ament):  # noqa: F811
    c = Client([CATALOG], *folders)
    handle = finalized(c)
    answer = c.call("resolve_assembly", {"spec": local_spec(handle)})
    assert answer.status == "ok", answer.diagnostics
    copies = [p for p in Path(c.context.local.root).rglob("*.stl")]
    assert copies
    copies[0].write_bytes(copies[0].read_bytes() + b"\0")
    stale = c.call("export_model", {"model": answer.result.handle, "target": "urdf_bundle"})
    assert stale.status != "ok"
    assert stale.diagnostics[0].code in ("HANDLE_STALE", "REVISION_CONFLICT",
                                         "LOCAL_PART_CHANGED")


def test_a_catalog_package_without_ros_is_a_diagnostic_not_a_crash(unsourced_ament):
    """#452: a real package:// reference still says that its package cannot be found."""
    from rdsa.resolve import fresh_digests

    found = fresh_digests('<robot name="r"><link name="a"><visual><geometry><mesh '
                          'filename="package://ur_description/meshes/base.stl"/></geometry>'
                          '</visual></link></robot>')
    assert found == {"package://ur_description/meshes/base.stl": None}


def test_a_local_robot_over_stdio_without_ros_or_catalog(folders, tmp_path):  # noqa: F811
    """#451 over a real stdio client, with a process that cannot import ament_index_python."""
    pytest.importorskip("mcp")
    import anyio
    from conftest import with_path
    from mcp import Client as McpClient
    from mcp.client.stdio import StdioServerParameters

    root = Path(__file__).resolve().parents[1]
    blocker = tmp_path / "no_ament"
    (blocker / "ament_index_python").mkdir(parents=True)
    (blocker / "ament_index_python" / "__init__.py").write_text(
        "raise ImportError('No module named ament_index_python')\n")
    env = with_path(root)
    env["PYTHONPATH"] = f"{blocker}:{env['PYTHONPATH']}"
    inputs, outputs = folders

    async def main():
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "rdsa.mcp", "--input", str(inputs),
                                          "--output", str(outputs)], cwd=str(root), env=env)
        async with McpClient(params) as session:
            async def call(name, arguments):
                return (await session.call_tool(name, arguments)).structured_content
            capabilities = await call("get_capabilities", {})
            await call("create_draft", {"project": "cell", "id": "cell"})
            await call("edit_draft", {"project": "cell", "expected_revision": 1, "edits": [
                {"op": "create", "path": "two_link_arm", "value": ARM}]})
            await call("edit_draft", {"project": "cell", "expected_revision": 2, "edits": [
                {"op": "set", "path": UNIT, "value": "mm"}]})
            final = await call("finalize_draft", {"project": "cell", "component":
                                                  "two_link_arm", "folder": "arm"})
            resolved = await call("resolve_assembly",
                                  {"spec": local_spec(final["result"]["handle"])})
            written = await call("export_model", {
                "model": resolved["result"]["handle"], "target": "urdf_bundle",
                "expected_revision": resolved["result"]["model_revision"]})
            checked = await call("verify_artifact", {"artifact": written["result"]["artifact"],
                                                     "level": "static"})
            return capabilities, resolved, written, checked

    capabilities, resolved, written, checked = anyio.run(main)
    assert capabilities["result"]["catalog"]["available"] is False
    assert resolved["status"] == "ok", resolved
    tcp = next(f for f in resolved["result"]["frames"] if f["name"] == "arm.flange")
    assert tcp["xyz_m"] == pytest.approx([0.2, 0.0, 0.1])
    assert written["status"] == "ok", written
    assert written["result"]["digest"].startswith("sha256:")
    assert checked["result"]["status"] == "pass", checked


def fake_ament(monkeypatch, share: Path | None = None) -> list[str]:
    """ament_index_python that records each lookup: with share, every package is found there
    (an overlay with a package of every name); without, none is (an empty overlay)."""
    from importlib.machinery import ModuleSpec

    calls: list[str] = []
    package = types.ModuleType("ament_index_python")
    packages = types.ModuleType("ament_index_python.packages")
    package.__spec__ = ModuleSpec("ament_index_python", None)  # as find_spec sees it
    packages.__spec__ = ModuleSpec("ament_index_python.packages", None)

    class PackageNotFoundError(KeyError):
        pass

    def share_of(name, *_args, **_kwargs):
        calls.append(name)
        if share is None:
            raise PackageNotFoundError(name)
        return str(share / name)

    def prefixes(*_args, **_kwargs):
        calls.append("*")
        return {}

    packages.PackageNotFoundError = PackageNotFoundError  # type: ignore[attr-defined]
    packages.get_package_share_directory = share_of  # type: ignore[attr-defined]
    packages.get_packages_with_prefixes = prefixes  # type: ignore[attr-defined]
    package.packages = packages  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ament_index_python", package)
    monkeypatch.setitem(sys.modules, "ament_index_python.packages", packages)
    return calls


def test_the_same_local_inputs_give_the_same_model_in_every_environment(tmp_path, monkeypatch):
    """#469: no ROS, ament unsourced, an empty overlay: the same frames, model revision and
    artifact digest, and a fully local request never asks ament for anything."""
    from test_drafts import stl

    seen = {}
    for environment in ("no_ament", "unsourced", "empty_overlay"):
        with monkeypatch.context() as patch:
            calls: list[str] = []
            if environment == "no_ament":
                patch.setitem(sys.modules, "ament_index_python", None)
                patch.setitem(sys.modules, "ament_index_python.packages", None)
            elif environment == "unsourced":
                calls = fake_ament(patch)
                patch.delenv("AMENT_PREFIX_PATH", raising=False)
            else:
                calls = fake_ament(patch)
            inputs, outputs = tmp_path / environment / "in", tmp_path / environment / "out"
            (inputs / "arm" / "meshes").mkdir(parents=True)
            (inputs / "arm" / "meshes" / "base.stl").write_bytes(stl(100, 100, 100))
            (inputs / "arm" / "meshes" / "link1.stl").write_bytes(stl(200, 40, 40))
            outputs.mkdir()
            c = Client([], inputs, outputs)
            assert c.get_capabilities().status == "ok"  # asked first: changes nothing
            calls.clear()  # capabilities looks for a catalog; the local work below never does
            answer, written = resolved_and_exported(c, finalized(c))
            seen[environment] = (
                sorted((f.name, tuple(f.xyz_m)) for f in answer.result.frames),
                answer.result.model_revision, written.result.digest)
            assert calls == [], (environment, calls)
    assert seen["no_ament"] == seen["unsourced"] == seen["empty_overlay"]


def test_a_missing_local_copy_is_never_replaced_by_a_package_of_the_same_name(
        folders, tmp_path, monkeypatch):  # noqa: F811
    """#469: with an overlay that has a package named like the session's own (rdsa_custom)
    holding a file at the same path, a removed local copy stays missing: the model is stale,
    and nothing is read from the package."""
    from rdsa.local.parts import CUSTOM_PACKAGE

    c = Client([], *folders)
    handle = finalized(c)
    answer = c.call("resolve_assembly", {"spec": local_spec(handle)})
    assert answer.status == "ok", answer.diagnostics
    copies = sorted(Path(c.context.local.root).rglob("*.stl"))
    impostor = tmp_path / "overlay"
    for copy in copies:
        twin = impostor / CUSTOM_PACKAGE / copy.relative_to(Path(c.context.local.root))
        twin.parent.mkdir(parents=True, exist_ok=True)
        twin.write_bytes(copy.read_bytes())  # the very same bytes, under the package
    calls = fake_ament(monkeypatch, share=impostor)
    copies[0].unlink()
    stale = c.call("export_model", {"model": answer.result.handle, "target": "urdf_bundle"})
    assert stale.status != "ok"
    assert stale.diagnostics[0].code in ("HANDLE_STALE", "REVISION_CONFLICT",
                                         "LOCAL_PART_CHANGED", "LOCAL_PART_MISSING")
    assert CUSTOM_PACKAGE not in calls
