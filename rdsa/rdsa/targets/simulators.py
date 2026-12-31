"""Simulator targets: MuJoCo MJCF (#253), OpenUSD stages (#255), Gazebo SDF model
directories (#254) and, experimental, Webots PROTOs (#262).

Both start from the URDF bundle of the model (rdsa.export.portable), so that only files whose
license allows it are copied, and convert from there: the licenses of the bundle go with the
export. Each export carries physical.json, #251's record of where every inertial came from,
because none of these formats can say it. MuJoCo, usd-core and the mesh readers are optional
(rdsa/requirements-sim.txt); without them a target is listed as unavailable and its verifier
answers not_run. The SDF and Webots writers need nothing beyond rdsa; their verifiers need
Gazebo Harmonic and Webots R2025a.
"""
from __future__ import annotations

import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.model import ResolvedModel

from . import (
    ANY_SOURCE,
    ExportJob,
    ExportOutput,
    Loss,
    Options,
    Probe,
    Support,
    Target,
    Verifier,
)
from .portable import _name, _source

MJCF_SUPPORT: dict[str, Support] = {
    "joint.revolute": "preserved", "joint.continuous": "preserved",
    "joint.prismatic": "preserved", "joint.fixed": "mapped",
    "joint.mimic": "mapped", "joint.floating": "unsupported", "joint.planar": "unsupported",
    "inertial": "preserved", "geometry.mesh.collision": "approximated",
    "geometry.mesh.*": "mapped", "geometry.*": "preserved", "material": "mapped",
    "frame.tcp": "mapped", "extension.material": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
USD_SUPPORT: dict[str, Support] = {
    "joint.revolute": "mapped", "joint.continuous": "mapped", "joint.prismatic": "mapped",
    "joint.fixed": "mapped", "joint.mimic": "mapped", "joint.floating": "unsupported",
    "joint.planar": "unsupported", "inertial": "mapped",
    "geometry.mesh.collision": "approximated", "geometry.mesh.*": "mapped",
    "geometry.*": "preserved", "material": "mapped", "frame.tcp": "mapped",
    "extension.material": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
SDF_SUPPORT: dict[str, Support] = {
    "joint.revolute": "preserved", "joint.continuous": "preserved",
    "joint.prismatic": "preserved", "joint.fixed": "mapped",
    "joint.mimic": "approximated", "joint.floating": "unsupported",
    "joint.planar": "unsupported", "inertial": "preserved",
    "geometry.mesh.*": "preserved", "geometry.*": "preserved", "material": "mapped",
    "frame.tcp": "mapped", "extension.material": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
SDF_NOTES = {
    "joint.fixed": "a link without an inertial becomes an SDF frame on its body, its geometry "
                   "posed from the frame; a link with one keeps its fixed joint",
    "joint.mimic": "written as SDFormat 1.11 <mimic>; Gazebo Harmonic's DART engine does not "
                   "hold it",
    "geometry.mesh.*": "the mesh files are copied as they are; Gazebo reads STL, DAE and OBJ",
    "material": "the colour of a named material, as ambient and diffuse",
    "frame.tcp": "an SDF frame on the body of its link",
    "extension.*": "Gazebo, transmission and other URDF extensions are not carried",
    "kinematic.closed_loop": "written as a tree",
}
# Webots (#262), experimental: the supported subset of docs/simulators.md.
WEBOTS_SUPPORT: dict[str, Support] = {
    "joint.revolute": "mapped", "joint.continuous": "mapped", "joint.prismatic": "mapped",
    "joint.fixed": "mapped", "joint.mimic": "unsupported", "joint.floating": "unsupported",
    "joint.planar": "unsupported", "inertial": "mapped", "geometry.mesh.collision": "mapped",
    "geometry.mesh.visual": "mapped", "geometry.*": "preserved", "material": "mapped",
    "frame.tcp": "mapped", "extension.material": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
WEBOTS_NOTES = {
    "joint.revolute": "a HingeJoint, axis and anchor in the parent's frame, with a "
                      "RotationalMotor (URDF limits, effort, velocity) and a PositionSensor",
    "joint.continuous": "a HingeJoint without position limits",
    "joint.prismatic": "a SliderJoint with a LinearMotor and a PositionSensor",
    "joint.fixed": "the child Solid is nested in its parent",
    "joint.mimic": "Webots has no joint coupling: strict export stops; non-strict export "
                   "makes the joint independent",
    "inertial": "Physics in the Solid's axes; links fixed to the root are static, without "
                "Physics (physical.json keeps their mass)",
    "geometry.mesh.collision": "a Mesh in the bounding object; a scaled STL is written as a "
                               "scaled copy, other scaled formats are refused",
    "geometry.mesh.visual": "a Mesh in a Shape, or a CadShape for DAE and OBJ without a URDF "
                            "colour",
    "material": "the base colour as a PBRAppearance",
    "frame.tcp": "a Pose node on its link",
    "extension.*": "Gazebo, transmission and other URDF extensions are not carried",
    "kinematic.closed_loop": "not written",
}
NOTES = {
    "geometry.mesh.collision": "MuJoCo and PhysX collide with the convex hull of each mesh",
    "extension.material": "the colour of a named material is used",
    "joint.fixed": "the child is nested in its parent (MuJoCo) or merged into its body (USD)",
    "joint.mimic": "MuJoCo: an equality constraint; USD: rdsa:mimic attributes, which no USD "
                   "runtime enforces yet",
    "geometry.mesh.*": "DAE and OBJ parts are converted; textures are not carried",
    "material": "the base colour only",
    "frame.tcp": "a site (MuJoCo) or the link prim of the TCP",
    "extension.*": "Gazebo, transmission and other extensions are not carried",
    "kinematic.closed_loop": "both are written as trees here",
    "joint.revolute": "USD: about X, Y or Z of an aligned joint frame, limits in degrees",
}


class MjcfOptions(Options):
    root: Literal["fixed", "floating"] = "fixed"


class SdfOptions(Options):
    root: Literal["fixed", "floating"] = "fixed"


class WebotsOptions(Options):
    root: Literal["fixed"] = "fixed"  # a floating base is not in the supported subset


class UsdOptions(Options):
    profile: Literal["visual", "articulated"] = "articulated"
    root: Literal["fixed", "floating"] = "fixed"


def colors_of(urdf: str) -> dict[str, tuple[float, ...]]:
    """The rgba of each named material of a URDF."""
    found: dict[str, tuple[float, ...]] = {}
    for material in ET.fromstring(urdf).iter("material"):
        color = material.find("color")
        name, rgba = material.get("name"), color.get("rgba") if color is not None else None
        if name and rgba:
            found[name] = tuple(float(v) for v in rgba.split())
    return found


def _relocated(model: ResolvedModel, paths: dict[str, str]) -> ResolvedModel:
    links = []
    for link in model.links:
        geometry = tuple(g.model_copy(update={"uri": paths.get(g.uri, g.uri)}) if g.uri else g
                         for g in link.geometry)
        links.append(link.model_copy(update={"geometry": geometry}))
    return model.model_copy(update={"links": tuple(links)})


def _physical(out: Path, model: ResolvedModel, manifest: str, files: list[str]) -> None:
    """physical.json beside the export (#251), named in the export's manifest."""
    import json

    from rdsa.rules.physical import record

    (out / "physical.json").write_text(json.dumps(record(model), indent=2) + "\n",
                                       encoding="utf-8")
    if "physical.json" not in files:
        files.append("physical.json")
    path = out / manifest
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        data["physical"] = "physical.json"
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


MANIFESTS = {".xml": "mujoco.json", ".usda": "names.json", ".sdf": "gazebo.json",
             ".wbt": "webots.json"}


def _bundled(job: ExportJob, what: str, convert) -> ExportOutput:
    """Make the URDF bundle in a scratch folder, convert it into the destination."""
    from rdsa.export.portable import portable_bundle

    source = _source(job, what)
    name = _name(job, source)
    where = {key: getattr(source, key) for key in ("resolve", "licenses")
             if callable(getattr(source, key, None))}  # a model with parts of the user's own
    bundle = portable_bundle(source.urdf, name, revision=getattr(source, "revision", None),
                             **where)
    if not bundle.complete:
        raise DiagnosticError(list(bundle.diagnostics) or [Diagnostic(
            code="ASSET_NOT_REDISTRIBUTABLE", category="policy",
            message="the bundle is not complete, so neither is a simulator model",
            next_action="Export urdf_bundle with allow_incomplete to see which files.")])
    with tempfile.TemporaryDirectory(prefix="rdsa-bundle-") as scratch:
        folder = bundle.write(Path(scratch) / "b")
        urdf = (folder / f"{name}.urdf").read_text(encoding="utf-8")
        paths = {asset.address: asset.path for asset in bundle.assets if asset.path}
        out = job.destination / name
        relocated = _relocated(job.model, paths)
        result = convert(relocated, folder, out, name, urdf)
        entry = getattr(result, "entry", None) or next(
            path for path in result.files
            if "/" not in path and path.endswith(tuple(MANIFESTS)))
        _physical(out, relocated, MANIFESTS[Path(entry).suffix], result.files)
        if (folder / "licenses").is_dir():
            shutil.copytree(folder / "licenses", out / "licenses")
    files = [f"{name}/{path}" for path in result.files]
    files += sorted(f"{name}/{p.relative_to(out).as_posix()}"
                    for p in (out / "licenses").rglob("*") if p.is_file()) \
        if (out / "licenses").is_dir() else []
    losses = tuple(Loss(kind=loss["kind"], feature=loss["feature"],
                        source_entities=(loss["source_entity"],), count=1,
                        detail=loss.get("detail")) for loss in result.losses)
    return ExportOutput(files=tuple(sorted(files)), losses=losses,
                        assumptions=tuple(result.assumptions), entry=f"{name}/{entry}")


def export_mjcf(job: ExportJob) -> ExportOutput:
    from rdsa.export import mjcf

    def convert(model, folder, out, name, urdf):
        return mjcf.write(model, folder, out, name, colors=colors_of(urdf),
                          root=job.options.root, reference=urdf)  # type: ignore[attr-defined]

    return _bundled(job, "a MuJoCo model", convert)


def export_usd(job: ExportJob) -> ExportOutput:
    from rdsa.export import usd

    def convert(model, folder, out, name, urdf):
        options = job.options
        return usd.write(model, folder, out, name, colors=colors_of(urdf),
                         profile=options.profile, root=options.root,  # type: ignore[attr-defined]
                         reference=urdf)

    return _bundled(job, "a USD stage", convert)


def export_sdf(job: ExportJob) -> ExportOutput:
    from rdsa.export import sdf

    def convert(model, folder, out, name, urdf):
        return sdf.write(model, folder, out, name, colors=colors_of(urdf),
                         root=job.options.root, reference=urdf)  # type: ignore[attr-defined]

    return _bundled(job, "a Gazebo model", convert)


def export_webots(job: ExportJob) -> ExportOutput:
    from rdsa.export import webots

    def convert(model, folder, out, name, urdf):
        # The registry's preflight has already stopped a strict export of a mimic joint.
        return webots.write(model, folder, out, name, colors=colors_of(urdf), reference=urdf,
                            strict=False)

    return _bundled(job, "a Webots PROTO", convert)


def _probe(modules: tuple[str, ...]) -> Probe:
    import importlib.util

    absent = [m for m in modules if importlib.util.find_spec(m) is None]
    return Probe(available=not absent, missing=tuple(Diagnostic(
        code="RUNTIME_MISSING", entity=m, category="environment",
        message=f"the Python module {m} is not installed",
        next_action="pip install -r rdsa/requirements-sim.txt") for m in absent))


MESH_MODULES = ("trimesh", "collada", "numpy")


def mjcf() -> Target:
    from rdsa.verify import mujoco_model

    def verify(path: Path, level: str, options: Options) -> list[Check]:
        return mujoco_model.verify(path, level)

    return Target(
        id="mjcf", format="MuJoCo MJCF", title="MuJoCo model with its meshes",
        version="rdsa.mujoco/1", target_version="mujoco 4.2", options=MjcfOptions,
        support=MJCF_SUPPORT, notes=NOTES, export=export_mjcf,
        probe=lambda: _probe(MESH_MODULES),
        verifier=Verifier(levels=mujoco_model.LEVELS, verify=verify,
                          probe=lambda _level: _probe(("mujoco",)),
                          runtime=mujoco_model.runtime),
        sources=ANY_SOURCE)


def usd_stage() -> Target:
    from rdsa.verify import usd_stage as check

    def verify(path: Path, level: str, options: Options) -> list[Check]:
        return check.verify(path, level)

    return Target(
        id="usd_stage", format="OpenUSD", title="OpenUSD stage, visual or articulated",
        version="rdsa.usd/1", target_version="usd 0.26", options=UsdOptions,
        support=USD_SUPPORT, notes=NOTES, export=export_usd,
        probe=lambda: _probe(MESH_MODULES + ("pxr",)),
        verifier=Verifier(levels=check.LEVELS, verify=verify,
                          probe=lambda _level: _probe(("pxr", "numpy")),
                          runtime=check.runtime),
        sources=ANY_SOURCE)




def gazebo_sdf() -> Target:
    from rdsa.verify import gazebo_model

    def verify(path: Path, level: str, options: Options) -> list[Check]:
        return gazebo_model.verify(path, level)

    def probe(_level: str) -> Probe:
        absent = gazebo_model.missing()
        return Probe(available=not absent, runtimes=gazebo_model.runtime(),
                     missing=tuple(absent))

    return Target(
        id="sdf", format="SDFormat 1.11", title="Gazebo model directory (SDF)",
        version="rdsa.gazebo/1", target_version="gazebo harmonic", options=SdfOptions,
        support=SDF_SUPPORT, notes=SDF_NOTES, export=export_sdf,
        verifier=Verifier(levels=gazebo_model.LEVELS, verify=verify, probe=probe,
                          runtime=gazebo_model.runtime),
        sources=ANY_SOURCE)


def webots_proto() -> Target:
    from rdsa.verify import webots_model

    def verify(path: Path, level: str, options: Options) -> list[Check]:
        return webots_model.verify(path, level)

    def probe(_level: str) -> Probe:
        absent = webots_model.missing()
        return Probe(available=not absent, runtimes=webots_model.runtime(),
                     missing=tuple(absent))

    return Target(
        id="webots_proto", format="Webots PROTO (experimental)",
        title="Webots PROTO and test world, experimental: fixed base, no mimic joints",
        version="rdsa.webots/0", target_version="webots R2025a", options=WebotsOptions,
        support=WEBOTS_SUPPORT, notes=WEBOTS_NOTES, export=export_webots,
        verifier=Verifier(levels=webots_model.LEVELS, verify=verify, probe=probe,
                          runtime=webots_model.runtime),
        sources=ANY_SOURCE)
