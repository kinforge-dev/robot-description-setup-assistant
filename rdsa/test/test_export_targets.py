"""The targets urdf, urdf_bundle and xacro, and the verifier of ros2_description (#246, #247)."""
from __future__ import annotations

import io
import json
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from rdsa.assembly import Assembly
from rdsa.catalog import Catalog
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.export import package_zip
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob
from rdsa.targets.builtin import default_registry
from rdsa.verify import ROS_LEVELS, as_checks, ros2_package
from rdsa.verify.clean_workspace import Package, Settings

URDF = """<?xml version="1.0"?>
<robot name="acme">
  <link name="world"/>
  <link name="base">
    <visual><geometry><mesh filename="package://acme_descriptions/meshes/base.stl"/></geometry>
    </visual>
    <collision><geometry><mesh filename="package://acme_descriptions/meshes/base.stl"/>
    </geometry></collision>
  </link>
  <joint name="fixed" type="fixed"><parent link="world"/><child link="base"/></joint>
</robot>
"""


def job(target: str, destination: Path, source, options=None) -> ExportJob:
    registry = default_registry()
    return ExportJob(model=read_urdf(URDF, name="acme"), destination=destination,
                     options=registry.options(target, options), source=source)


def licensed(workspace: Path) -> None:
    share = workspace / "share" / "acme_descriptions"
    (share / "LICENSE").write_text("BSD")
    (share / "package.xml").write_text("<package/>")


def test_the_targets_are_registered_with_their_verifiers():
    registry = default_registry()
    assert {"ros2_description", "urdf", "urdf_bundle", "xacro"} <= set(registry.ids())
    verifier = registry.get("ros2_description").verifier
    assert verifier is not None and dict(verifier.levels) == ROS_LEVELS
    assert registry.get("urdf_bundle").verifier.levels == {
        "static": ("portable_bundle",),
        "pybullet": ("portable_bundle", "pybullet_load", "pybullet_joints", "pybullet_poses",
                     "pybullet_smoke")}
    assert registry.get("xacro").verifier is None


def test_a_bundle_is_exported_and_verified_where_it_was_moved(workspace, tmp_path):
    licensed(workspace)
    registry = default_registry()
    target = registry.get("urdf_bundle")
    source = SimpleNamespace(urdf=URDF, assembly=None, revision="r1")
    out = target.export(job("urdf_bundle", tmp_path / "out", source))
    assert out.entry == "acme/acme.urdf" and "acme/licenses/acme_descriptions/LICENSE" in out.files
    assert not [a for a in out.assumptions if a.startswith("INCOMPLETE")]
    moved = tmp_path / "elsewhere"
    (tmp_path / "out").rename(moved)
    checks = target.verifier.verify(moved, "static", registry.options("urdf_bundle", {}))
    assert [(c.id, c.status) for c in checks] == [("portable_bundle", "pass")]
    assert target.verifier.verify(tmp_path, "static", {})[0].diagnostics[0].code == \
        "ARTIFACT_NOT_FOUND"


def test_a_bundle_that_may_not_copy_a_file_stops_before_writing(workspace, tmp_path):
    # No license: the mesh may not be copied.
    target = default_registry().get("urdf_bundle")
    source = SimpleNamespace(urdf=URDF, assembly=None, revision="r1")
    with pytest.raises(DiagnosticError) as error:
        target.export(job("urdf_bundle", tmp_path / "strict", source))
    assert {d.code for d in error.value.diagnostics} == {"ASSET_NOT_REDISTRIBUTABLE"}
    assert "allow_incomplete" in error.value.diagnostics[0].next_action
    assert not (tmp_path / "strict").exists()
    out = target.export(job("urdf_bundle", tmp_path / "loose", source,
                            {"allow_incomplete": True}))
    assert any(a.startswith("INCOMPLETE") for a in out.assumptions)
    assert {(loss.kind, loss.source_entities) for loss in out.losses} == {
        ("unsupported", ("package://acme_descriptions/meshes/base.stl",))}


def test_the_urdf_keeps_its_references(workspace, tmp_path):
    tmp_path.joinpath("u").mkdir()
    out = default_registry().get("urdf").export(
        job("urdf", tmp_path / "u", SimpleNamespace(urdf=URDF, assembly=None)))
    assert out.files == ("acme.urdf", "packages.json")
    assert (tmp_path / "u/acme.urdf").read_text() == URDF
    assert list(json.loads((tmp_path / "u/packages.json").read_text())) == ["acme_descriptions"]


def test_the_xacro_of_a_catalog_assembly_and_none_of_a_urdf(workspace, tmp_path):
    target = default_registry().get("xacro")
    with pytest.raises(DiagnosticError) as error:
        target.export(job("xacro", tmp_path, SimpleNamespace(urdf=URDF, assembly=None)))
    assert error.value.diagnostics[0].code == "EDITABLE_XACRO_UNAVAILABLE"
    assembly = Assembly.of(Catalog.installed().get("m_10ia"))
    out = target.export(job("xacro", tmp_path, SimpleNamespace(urdf="", assembly=assembly)))
    assert out.files == ("dependencies.repos", "m_10ia.urdf.xacro")
    assert "$(find acme_descriptions)" in (tmp_path / "m_10ia.urdf.xacro").read_text()


@pytest.fixture
def package(workspace, tmp_path) -> Path:
    assembly = Assembly.of(Catalog.installed().get("m_10ia"))
    data = package_zip(assembly, assembly.urdf())
    zipfile.ZipFile(io.BytesIO(data)).extractall(tmp_path / "exported")
    return tmp_path / "exported"


@pytest.fixture
def no_ros(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "ros"
    root.mkdir()
    monkeypatch.setenv("RDSA_ROS_ROOT", str(root))
    return root


def test_without_ros_only_the_generated_level_runs(package, no_ros):
    registry = default_registry()
    target = registry.get("ros2_description")
    assert target.verifier.probe("generated").available
    probe = target.verifier.probe("build")
    assert not probe.available and probe.missing[0].code == "RUNTIME_MISSING"
    options = registry.options("ros2_description", {})
    generated = {c.id: c for c in target.verifier.verify(package, "generated", options)}
    assert generated["unpack"].status == "pass" and generated["readme"].status == "pass"
    # The source of the fake package is not known, so its pin is missing.
    assert generated["pins"].status == "fail"
    assert generated["pins"].diagnostics[0].code == "DEPENDENCY_SOURCE_UNKNOWN"
    built = {c.id: c for c in target.verifier.verify(package, "runtime", options)}
    assert built["build"].status == "not_run" and built["check"].status == "not_run"
    assert {d.code for d in built["build"].diagnostics} == {"RUNTIME_MISSING"}
    assert set(ROS_LEVELS["runtime"]) <= set(built)


def test_a_folder_with_no_package_is_named(no_ros, tmp_path):
    target = default_registry().get("ros2_description")
    with pytest.raises(DiagnosticError) as error:
        target.verifier.verify(tmp_path, "generated", {})
    assert error.value.diagnostics[0].code == "ARTIFACT_NOT_FOUND"
    with pytest.raises(ValueError, match="no level"):
        ros2_package(tmp_path, "everything")


def test_a_stop_ends_the_running_step_and_says_so(package, tmp_path, monkeypatch):
    """As an MCP cancel does: the step's processes are killed, and it is not_run."""
    root = tmp_path / "ros"
    (root / "jazzy").mkdir(parents=True)
    (root / "jazzy/setup.bash").write_text("sleep 30\n")
    monkeypatch.setenv("RDSA_ROS_ROOT", str(root))
    stop = threading.Event()
    timer = threading.Timer(1.0, stop.set)
    timer.start()
    found = Package(next(package.iterdir()), tmp_path / "ws", 7, "jazzy",
                    Settings(stop=stop)).go("build")
    timer.cancel()
    last = found["checks"][-1]
    assert last["id"] == "base" and last["status"] == "not_run"
    assert last["diagnostics"][0]["code"] == "VERIFICATION_CANCELLED"
    assert found["status"] == "not_run" or found["status"] == "fail"
    assert found["seconds"] < 20


def test_reports_become_checks():
    report = {"checks": [
        {"id": "build", "status": "pass", "required": True, "summary": "", "diagnostics": []},
        {"id": "check", "status": "fail", "required": True, "summary": "1 failed",
         "diagnostics": [{"code": "FRAME_POSE_MISMATCH", "severity": "error",
                          "message": "tool0 is off", "entity": "tool0", "extra": 1}],
         "checks": [{"id": "tf_pose", "status": "fail", "summary": "off",
                     "diagnostics": [{"code": "FRAME_POSE_MISMATCH", "severity": "error",
                                      "message": "tool0 is off"}]}]}]}
    checks = as_checks(report)
    assert [(c.id, c.status, c.required) for c in checks] == [
        ("build", "pass", True), ("check", "fail", True), ("check.tf_pose", "fail", False)]
    assert checks[1].diagnostics[0].entity == "tool0"
