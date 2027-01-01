"""Typed exporter inputs (#472): the simulator targets write from the resolved model and a
manifest of staged assets, not from a temporary URDF bundle they parse again.

The digests below were taken before the writers moved to rdsa.export.inputs and are the same
after: the move changes no byte. A change of a writer that changes them must bump its
exporter version and write the new digest here."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.evidence import identify
from rdsa.export import portable
from rdsa.export.inputs import ExportInputs, staged
from rdsa.export.portable import License
from rdsa.resolve import read_urdf
from rdsa.targets import ExportJob
from rdsa.targets.builtin import default_registry
from sim_fixture import URDF, cube_dae, cube_stl

DIGESTS = {
    "mjcf": "sha256:c5924e6fa2b21b6ecb1a21552a4c9cd1e5de53b45159ae827e096b2aae41b7fd",
    "usd_stage": "sha256:a07f256330b666ba56d920d935c194f2497c4df45a5d5d7efe9a9dd96e3b794f",
    "sdf": "sha256:96e686237f11683fc1313aaf0eed53a0d0a5206a99f3a27dd106681a9ae1fde3",
    "webots_proto": "sha256:f0e0100d7d84e0dc60aeaed96b5d5f10dc801a6fbcb5af2d215ab6dd57546194",
}
FIXTURE = URDF.replace('filename="meshes/', 'filename="package://fix/meshes/')
# The arm's collision mesh from another package, at the same relative path as its visual one.
_AT = FIXTURE.index("<collision><geometry><mesh filename=\"package://fix/meshes/cube_mm.stl")
TWO = FIXTURE[:_AT] + FIXTURE[_AT:].replace("package://fix/", "package://other/", 1)


class Source:
    """What the service gives an exporter: the URDF, where each package's files are, and the
    terms of each package."""

    def __init__(self, urdf: str, packages: dict[str, Path], free: bool = True) -> None:
        self.urdf, self.packages, self.free, self.revision = urdf, packages, free, "r1"

    def resolve(self, package: str, relative: str) -> Path | None:
        path = self.packages[package] / relative
        return path if path.is_file() else None

    def licenses(self, package: str, _file: Path) -> License:
        text = self.packages[package] / "LICENSE"
        if not self.free:
            return License(False, f"{package} may not be copied")
        return License(True, f"LICENSE of {package}",
                       ((f"licenses/{package}/LICENSE", text),))


def package(root: Path, name: str, mesh: bytes) -> Path:
    folder = root / name
    (folder / "meshes").mkdir(parents=True)
    (folder / "meshes" / "cube_mm.stl").write_bytes(mesh)
    (folder / "meshes" / "cube_mm.dae").write_text(cube_dae())
    (folder / "LICENSE").write_text(f"BSD-3-Clause, {name}")
    return folder


def export(target: str, source, destination: Path, model=None) -> Path:
    registry = default_registry()
    destination.mkdir()
    registry.get(target).export(ExportJob(
        model=model if model is not None else read_urdf(source.urdf),
        options=registry.options(target, {}), destination=destination, source=source))
    return destination


@pytest.mark.parametrize("target", sorted(DIGESTS))
def test_the_simulator_exports_are_byte_for_byte_what_they_were(target, tmp_path):
    if target == "usd_stage":
        pytest.importorskip("pxr")
    if target in ("mjcf", "usd_stage"):
        pytest.importorskip("trimesh")
    source = Source(FIXTURE, {"fix": package(tmp_path, "fix", cube_stl())})
    out = export(target, source, tmp_path / "out")
    assert identify(out).digest == DIGESTS[target]
    licenses = sorted(p.relative_to(out).as_posix() for p in out.rglob("LICENSE"))
    assert licenses == ["fixture/licenses/fix/LICENSE"]  # the terms go with the copies


def test_every_asset_is_mapped_to_its_owner_digest_terms_and_staged_path(tmp_path):
    two = TWO
    source = Source(two, {"fix": package(tmp_path, "fix", cube_stl()),
                          "other": package(tmp_path, "other", cube_stl(50.0))})
    with staged(source, read_urdf(two), "fixture", "a test model") as inputs:
        assert isinstance(inputs, ExportInputs)
        by_address = {a.address: a for a in inputs.assets}
        mine, theirs = (by_address["package://fix/meshes/cube_mm.stl"],
                        by_address["package://other/meshes/cube_mm.stl"])
        assert (mine.source, theirs.source) == ("fix", "other")
        assert mine.staged != theirs.staged and mine.sha256 != theirs.sha256
        assert mine.terms == ("licenses/fix/LICENSE",)
        assert theirs.terms == ("licenses/other/LICENSE",)
        uris = {g.uri for link in inputs.model.links for g in link.geometry if g.uri}
        assert {mine.staged, theirs.staged} <= uris  # the model names the staged copies
        assert inputs.reference_urdf is not None and inputs.materials


def test_a_changed_staged_copy_names_only_its_source_and_publishes_nothing(tmp_path,
                                                                          monkeypatch):
    """Two packages hold different meshes at the same relative path. A staged copy that is not
    the file read is ASSET_STAGED_CHANGED for that package's address only."""
    two = TWO
    source = Source(two, {"fix": package(tmp_path, "fix", cube_stl()),
                          "other": package(tmp_path, "other", cube_stl(50.0))})
    original = portable.Bundle.write

    def tampered(self, folder):
        written = original(self, folder)
        (written / "meshes" / "other" / "meshes" / "cube_mm.stl").write_bytes(b"not it")
        return written

    monkeypatch.setattr(portable.Bundle, "write", tampered)
    with pytest.raises(DiagnosticError) as refused:
        export("mjcf", source, tmp_path / "out")
    assert [(d.code, d.entity) for d in refused.value.diagnostics] == [
        ("ASSET_STAGED_CHANGED", "package://other/meshes/cube_mm.stl")]
    assert not any((tmp_path / "out").iterdir())


def test_an_asset_that_may_not_be_copied_is_never_silently_left_out(tmp_path):
    source = Source(FIXTURE, {"fix": package(tmp_path, "fix", cube_stl())}, free=False)
    with pytest.raises(DiagnosticError) as refused:
        export("sdf", source, tmp_path / "out")
    assert refused.value.diagnostics
    assert not any((tmp_path / "out").iterdir())


PRIMITIVES = """<robot name="blocks">
  <link name="base"><visual><geometry><box size="0.2 0.2 0.1"/></geometry></visual>
    <inertial><mass value="2"/><inertia ixx="0.01" iyy="0.01" izz="0.01" ixy="0" ixz="0"
      iyz="0"/></inertial></link>
  <link name="arm"><visual><geometry><cylinder radius="0.03" length="0.4"/></geometry></visual>
    <inertial><mass value="1"/><inertia ixx="0.01" iyy="0.01" izz="0.001" ixy="0" ixz="0"
      iyz="0"/></inertial></link>
  <joint name="j1" type="revolute"><parent link="base"/><child link="arm"/>
    <origin xyz="0 0 0.1"/><axis xyz="0 0 1"/>
    <limit lower="-1" upper="1" effort="10" velocity="1"/></joint>
</robot>"""


def test_a_model_without_a_source_document_reaches_the_exporter(tmp_path):
    """A model built in code, with primitive geometry only, needs nothing staged: the MJCF is
    written from the model alone, and its manifest says it has no reference URDF."""
    out = export("mjcf", None, tmp_path / "out", model=read_urdf(PRIMITIVES))
    manifest = json.loads((out / "blocks" / "mujoco.json").read_text())
    assert manifest["reference"] is None
    assert (out / "blocks" / "blocks.xml").is_file()


def test_a_mesh_without_a_source_is_a_documented_diagnostic(tmp_path):
    with pytest.raises(DiagnosticError) as refused:
        export("mjcf", None, tmp_path / "out", model=read_urdf(FIXTURE))
    found = refused.value.diagnostics
    assert {d.code for d in found} == {"TARGET_ASSETS_UNAVAILABLE"}
    model = read_urdf(FIXTURE)
    assert {d.entity for d in found} == {g.uri for link in model.links for g in link.geometry
                                         if g.uri}
