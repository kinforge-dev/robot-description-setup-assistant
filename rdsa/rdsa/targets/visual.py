"""The visualization target gltf_scene: one GLB, or a relocatable glTF folder (#261).

It starts from the URDF bundle of the model (rdsa.export.portable), as the simulator targets
do, so only files whose license allows it are read, and the licenses go with the scene. It is
for viewers: no joint, mass or collision model is written into the scene, and the capability,
the report and the file itself say so. rdsa.export.gltf writes it with the standard library;
the check that reopens it with an independent loader (trimesh) is optional.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError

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
from .simulators import _relocated, colors_of

GLTF_SUPPORT: dict[str, Support] = {
    "joint.revolute": "mapped", "joint.continuous": "mapped", "joint.prismatic": "mapped",
    "joint.fixed": "mapped", "joint.mimic": "mapped", "joint.floating": "mapped",
    "joint.planar": "mapped", "inertial": "mapped", "geometry.mesh.visual": "preserved",
    "geometry.box.visual": "preserved", "geometry.*.visual": "mapped",
    "geometry.*.collision": "mapped", "material": "mapped", "frame.tcp": "mapped",
    "extension.material": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
GLTF_NOTES = {
    "joint.*": "no joint is written: the child node is placed at the chosen pose, and the "
               "sidecar records type, axis, limits and the value used",
    "inertial": "not in the scene: the sidecar records mass and centre of mass as data, not "
                "as a physics model",
    "geometry.*.collision": "left out, or with collision: true drawn as a translucent overlay "
                            "of its own nodes; never a collision model",
    "geometry.*.visual": "cylinders and spheres are drawn with 48 segments; their bounds stay "
                         "exact",
    "material": "the base colour of the URDF material, or of a DAE with one colour; textures "
                "and DAEs of several colours lose them",
    "frame.tcp": "an empty node frame:<name> below its link",
    "extension.material": "the colour of a named material is used",
    "extension.*": "Gazebo, transmission and other extensions are not carried",
    "kinematic.closed_loop": "a scene is a tree",
}
LEVELS = {"generated": ("gltf_structure", "gltf_frames"), "reload": ("gltf_reload",)}


class GltfOptions(Options):
    container: Literal["glb", "gltf"] = Field(
        default="glb", description="glb: one self-contained file; gltf: .gltf and .bin")
    pose: dict[str, float] = Field(
        default_factory=dict, description="Joint name -> value in rad or m, within its "
                                          "limits; omitted joints are at zero (the reference)")
    collision: bool = Field(default=False, description="Add collision geometry as a separate, "
                                                       "translucent overlay")


def export_gltf(job: ExportJob) -> ExportOutput:
    from rdsa.export import gltf
    from rdsa.export.portable import portable_bundle

    options: GltfOptions = job.options  # type: ignore[assignment]
    gltf.check_pose(job.model, options.pose)  # before anything is read or written
    source = _source(job, "a glTF scene")
    name = _name(job, source)
    where = {key: getattr(source, key) for key in ("resolve", "licenses")
             if callable(getattr(source, key, None))}
    revision = getattr(source, "revision", None)
    bundle = portable_bundle(source.urdf, name, revision=revision, **where)
    # Textures are not drawn, and collision geometry only with the overlay: only what the scene
    # draws must be in the bundle. A file that may not be copied never enters it.
    needed = [a for a in bundle.assets if a.status != "bundled" and a.role != "texture"
              and (options.collision or a.role != "collision")]
    if needed:
        found = [d for d in bundle.diagnostics if d.entity in {a.address for a in needed}]
        raise DiagnosticError(found or [Diagnostic(
            code="ASSET_NOT_REDISTRIBUTABLE", category="policy",
            message="the bundle is not complete, so neither is the scene",
            next_action="Export urdf_bundle with allow_incomplete to see which files.")])
    missing_textures = [a.address for a in bundle.assets
                        if a.role == "texture" and a.status != "bundled"]
    with tempfile.TemporaryDirectory(prefix="rdsa-bundle-") as scratch:
        folder = bundle.write(Path(scratch) / "b")
        urdf = (folder / f"{name}.urdf").read_text(encoding="utf-8")
        paths = {asset.address: asset.path for asset in bundle.assets if asset.path}
        out = job.destination / name
        licenses = sorted(p.relative_to(folder).as_posix()
                          for p in (folder / "licenses").rglob("*") if p.is_file()) \
            if (folder / "licenses").is_dir() else []
        result = gltf.write(_relocated(job.model, paths), folder, out, name,
                            colors=colors_of(urdf), container=options.container,
                            pose=options.pose, collision=options.collision,
                            revision=revision or job.model.identity.model_revision,
                            licenses=licenses, missing_textures=missing_textures)
        if (folder / "licenses").is_dir():
            shutil.copytree(folder / "licenses", out / "licenses")
    files = [f"{name}/{path}" for path in result.files]
    files += [f"{name}/{path}" for path in licenses]
    losses = tuple(Loss(kind=loss["kind"], feature=loss["feature"],
                        source_entities=(loss["source_entity"],), count=1,
                        detail=loss.get("detail")) for loss in result.losses)
    return ExportOutput(files=tuple(sorted(files)), losses=losses,
                        assumptions=tuple(result.assumptions),
                        entry=f"{name}/{result.files[0]}")


def verify(path: Path, level: str, options: Options) -> list[Check]:
    from rdsa.verify import gltf_scene

    return gltf_scene.verify(path, level)


def probe_level(level: str) -> Probe:
    if level != "reload":
        return Probe(available=True)
    import importlib.util

    absent = [m for m in ("trimesh", "numpy") if importlib.util.find_spec(m) is None]
    return Probe(available=not absent, missing=tuple(Diagnostic(
        code="RUNTIME_MISSING", entity=m, category="environment",
        message=f"the Python module {m} is not installed: the scene is not reopened by an "
                "independent loader",
        next_action="pip install -r rdsa/requirements-sim.txt") for m in absent))


def runtime():
    from rdsa.verify import gltf_scene

    return gltf_scene.runtime()


def gltf_scene() -> Target:
    return Target(
        id="gltf_scene", format="glTF 2.0",
        title="glTF or GLB scene for viewers (visualization only: no joints, physics or "
              "collision model)",
        version="rdsa.gltf/1", target_version="gltf 2.0", options=GltfOptions,
        support=GLTF_SUPPORT, notes=GLTF_NOTES, export=export_gltf,
        verifier=Verifier(levels=LEVELS, verify=verify, probe=probe_level, runtime=runtime),
        sources=ANY_SOURCE)
