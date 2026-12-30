"""Simulator targets: MuJoCo MJCF (#253) and OpenUSD stages (#255).

Both start from the URDF bundle of the model (rdsa.export.portable), so that only files whose
license allows it are copied, and convert from there: the licenses of the bundle go with the
export. MuJoCo, usd-core and the mesh readers are optional (rdsa/requirements-sim.txt); without
them a target is listed as unavailable and its verifier answers not_run.
"""
from __future__ import annotations

import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.model import ResolvedModel

from . import ExportJob, ExportOutput, Loss, Options, Probe, Support, Target, Verifier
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
        result = convert(_relocated(job.model, paths), folder, out, name, urdf)
        if (folder / "licenses").is_dir():
            shutil.copytree(folder / "licenses", out / "licenses")
    files = [f"{name}/{path}" for path in result.files]
    files += sorted(f"{name}/{p.relative_to(out).as_posix()}"
                    for p in (out / "licenses").rglob("*") if p.is_file()) \
        if (out / "licenses").is_dir() else []
    losses = tuple(Loss(kind=loss["kind"], feature=loss["feature"],
                        source_entities=(loss["source_entity"],), count=1,
                        detail=loss.get("detail")) for loss in result.losses)
    entry = next(path for path in result.files
                 if "/" not in path and path.endswith((".usda", ".xml")))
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
                          runtime=mujoco_model.runtime))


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
                          runtime=check.runtime))


