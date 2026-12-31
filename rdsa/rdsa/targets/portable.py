"""URDF targets without ROS, and the verifier of the ROS 2 package (#246, #247).

- ``urdf``: the expanded URDF with its package:// references, and the packages it needs;
- ``urdf_bundle``: the URDF with its meshes, textures and licenses beside it
  (rdsa.export.portable). A file that may not be copied is never copied: in strict mode the
  export stops before writing, otherwise it writes the bundle marked incomplete and lists it;
- ``xacro``: the editable xacro of a catalog assembly with dependencies.repos. A model that
  came as a URDF has no macros, and none are made up.
"""
from __future__ import annotations

import json
from functools import partial
from pathlib import Path
from typing import Any, Literal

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

# A URDF keeps every feature of the model; only closed loops have no place in its tree.
URDF_SUPPORT: dict[str, Support] = {
    "joint.*": "preserved", "inertial": "preserved", "geometry.*": "preserved",
    "material": "preserved", "frame.tcp": "preserved", "extension.*": "preserved",
    "kinematic.closed_loop": "unsupported",
}


def _source(job: ExportJob, what: str):
    source = job.source
    if source is None or not hasattr(source, "urdf"):
        raise DiagnosticError([Diagnostic(
            code="TARGET_SOURCE_MISSING", category="internal",
            message=f"{what} is written from the expanded URDF of the model",
            next_action="Export a model that the service resolved.")])
    return source


def _name(job: ExportJob, source) -> str:
    assembly = getattr(source, "assembly", None)
    return assembly.id if assembly is not None else job.model.name


class UrdfOptions(Options):
    pass


def export_urdf(job: ExportJob) -> ExportOutput:
    from rdsa.export import used_packages
    from rdsa.sources import source_of

    source = _source(job, "a URDF")
    name = _name(job, source)
    assembly = getattr(source, "assembly", None)
    packages = used_packages(assembly, source.urdf) if assembly is not None else sorted({
        g.uri.removeprefix("package://").split("/", 1)[0] for link in job.model.links
        for g in link.geometry if g.uri and g.uri.startswith("package://")})
    sources = {package: source_of(package) for package in packages}
    (job.destination / f"{name}.urdf").write_text(source.urdf, encoding="utf-8")
    (job.destination / "packages.json").write_text(json.dumps({
        package: found.__dict__ if found else None for package, found in sources.items()},
        indent=2) + "\n", encoding="utf-8")
    return ExportOutput(files=(f"{name}.urdf", "packages.json"), entry=f"{name}.urdf",
                        assumptions=(
        "Meshes stay package:// references: a ROS workspace with the packages of "
        "packages.json, at those commits, resolves them.",))


def urdf() -> Target:
    return Target(id="urdf", format="URDF", title="URDF with package:// meshes",
                  version="rdsa.urdf/1", target_version="1.0", options=UrdfOptions,
                  support=URDF_SUPPORT, export=export_urdf,
                  notes={"kinematic.closed_loop": "URDF is a tree"})


class BundleOptions(Options):
    # Write the bundle even when some files may not be copied: they stay package://, the
    # bundle is marked incomplete and each is listed with what the user must supply.
    allow_incomplete: bool = False


def export_bundle(job: ExportJob) -> ExportOutput:
    from rdsa.export.portable import portable_bundle

    source = _source(job, "a URDF bundle")
    name = _name(job, source)
    where = {key: getattr(source, key) for key in ("resolve", "licenses")
             if callable(getattr(source, key, None))}  # a model with parts of the user's own
    bundle = portable_bundle(source.urdf, name, revision=getattr(source, "revision", None),
                             **where)
    if not bundle.complete and not job.options.allow_incomplete:  # type: ignore[attr-defined]
        raise DiagnosticError([d.model_copy(update={"next_action": (
            d.next_action or "") + " Or allow an incomplete bundle with allow_incomplete."})
            for d in bundle.diagnostics])
    bundle.write(job.destination)
    losses = tuple(Loss(kind=loss["kind"], feature=loss["feature"],
                        source_entities=(loss["source_entity"],), count=1,
                        target_entity=loss["target_entity"], detail=loss["detail"])
                   for loss in bundle.losses)
    return ExportOutput(
        files=tuple(sorted(bundle.files)), entry=f"{name}/{name}.urdf", losses=losses,
        staged={a.address: f"{name}/{a.path}" for a in bundle.assets
                if a.status == "bundled" and a.path},
        assumptions=(
            "Mesh paths are relative to the URDF; a tool that resolves them from the folder "
            "of the URDF opens it without ROS.",
            "Files are copied only where the license of their package covers them; "
            "licenses/ holds those texts.",
        ) + (() if bundle.complete else (
            "INCOMPLETE: some files stay package:// references, see bundle.json.",)))


def bundle_verify(path: Path, level: str, options: Options) -> list[Check]:
    from rdsa.verify import pybullet_bundle, urdf_bundle

    folder = path
    if not (folder / "bundle.json").is_file():
        found = [child for child in path.iterdir() if (child / "bundle.json").is_file()] \
            if path.is_dir() else []
        if len(found) != 1:
            return [Check(id="portable_bundle", status="fail", diagnostics=(Diagnostic(
                code="ARTIFACT_NOT_FOUND", entity=str(path.name),
                message="no single folder with bundle.json here",
                next_action="Give the folder of the bundle."),))]
        folder = found[0]
    if level == "pybullet":
        return pybullet_bundle.verify(folder, level)
    return urdf_bundle(folder, level)


def bundle_probe(level: str) -> Probe:
    if level != "pybullet":
        return Probe(available=True)
    from rdsa.verify import pybullet_bundle

    absent = pybullet_bundle.missing()
    return Probe(available=not absent, runtimes=pybullet_bundle.runtime(),
                 missing=tuple(absent))


# The PyBullet profile (#260) loads the same bundle: no other generator. pybullet_dynamics is
# reported but not required: kinematics stand without it.
BUNDLE_LEVELS = {"static": ("portable_bundle",),
                 "pybullet": ("portable_bundle", "pybullet_load", "pybullet_joints",
                              "pybullet_poses", "pybullet_smoke")}


def urdf_bundle() -> Target:
    return Target(
        id="urdf_bundle", format="URDF with relative assets",
        title="URDF with its meshes beside it", version="rdsa.portable/1",
        target_version="1.0", options=BundleOptions, support=URDF_SUPPORT,
        export=export_bundle,
        verifier=Verifier(levels=BUNDLE_LEVELS, verify=bundle_verify, probe=bundle_probe),
        notes={"kinematic.closed_loop": "URDF is a tree"}, sources=ANY_SOURCE)


class XacroOptions(Options):
    pass


def export_xacro(job: ExportJob) -> ExportOutput:
    from rdsa.export.portable import editable_xacro

    assembly = getattr(job.source, "assembly", None)
    files, problems = editable_xacro(assembly)
    if problems:
        raise DiagnosticError(problems)
    for path, content in files.items():
        file = job.destination / Path(path).name
        file.write_text(content, encoding="utf-8")
    return ExportOutput(files=tuple(sorted(Path(p).name for p in files)),
                        entry=next(Path(p).name for p in files if p.endswith(".xacro")),
                        assumptions=("The macros come from the packages of "
                                     "dependencies.repos, at those commits.",))


def xacro() -> Target:
    return Target(id="xacro", format="xacro", title="Editable xacro of the catalog parts",
                  version="rdsa.xacro/1", target_version="1.0", options=XacroOptions,
                  support=URDF_SUPPORT, export=export_xacro,
                  notes={"kinematic.closed_loop": "URDF is a tree"})


# The verifier of ros2_description ------------------------------------------------------------


def _package(path: Path) -> Path:
    """The package in path: path itself, a ZIP, or the one folder in it with a package.xml."""
    if path.suffix == ".zip" or (path / "package.xml").is_file():
        return path
    found = [child for child in path.iterdir() if (child / "package.xml").is_file()] \
        if path.is_dir() else []
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=path.name,
            message="no single ROS package here", next_action="Give the package folder.")])
    return found[0]


def _stop():
    try:
        from rdsa.cancel import stop_requested  # type: ignore[import-not-found]
    except ImportError:
        return None
    return stop_requested()


def ros_verify(path: Path, level: str, options: Options, offline: Any = None) -> list[Check]:
    from rdsa.verify import ros2_package

    distro: Literal["jazzy", "humble"] = getattr(options, "ros_distro", "jazzy")
    checks = ros2_package(_package(path), level, distro, stop=_stop(), offline=offline)
    derived = derived_check(_package(path))
    return [*checks, derived] if derived is not None else checks


def derived_check(package: Path) -> Check | None:
    """The derived geometry of a package of authored components (#268), with its provenance,
    and whether each file is the one that was measured. Not required: it reports, and fails
    only when a derived file is missing or has other bytes."""
    import hashlib

    file = package / "provenance.json"
    if not file.is_file():
        return None
    try:
        components = json.loads(file.read_text(encoding="utf-8")).get("components", {})
    except ValueError:
        return None
    items = [(cid, item) for cid, value in sorted(components.items())
             for item in value.get("derived", ())]
    if not items:
        return None
    problems, lines = [], []
    for cid, item in items:
        mesh = package / item["path"]
        observed = hashlib.sha256(mesh.read_bytes()).hexdigest() if mesh.is_file() else None
        lines.append(f"{cid}/{item['link']}/{item['geometry']} {item['role']} derived from "
                     f"{item['source']} by {item['formula']}")
        if observed != item.get("sha256"):
            problems.append(Diagnostic(
                code="DERIVED_GEOMETRY_CHANGED" if observed else "DERIVED_GEOMETRY_MISSING",
                entity=item["path"], role=item["role"], category="artifact",
                expected=item.get("sha256"), observed=observed,
                message=f"{item['path']} is not the derived file that was measured",
                next_action="Write the package again from the approved definition."))
    return Check(id="derived_geometry", status="fail" if problems else "pass", required=False,
                 summary="; ".join(lines)[:1000], diagnostics=tuple(problems))


def ros_probe(level: str, distro: str = "jazzy", offline: Any = None) -> Probe:
    from rdsa.verify import ros_missing, ros_runtimes

    if level == "generated":
        return Probe(available=True)
    missing = ros_missing(distro, offline)
    return Probe(available=not missing, runtimes=ros_runtimes(distro), missing=tuple(missing))


def ros_verifier(offline: Any = None) -> Verifier:
    """offline: rdsa.verify.Offline, to build from a bundle instead of the network (#322)."""
    from rdsa.verify import ROS_LEVELS

    if offline is not None:
        return Verifier(levels=ROS_LEVELS, verify=partial(ros_verify, offline=offline),
                        probe=partial(ros_probe, offline=offline),
                        runtime=lambda: __import__("rdsa.verify", fromlist=["ros_runtimes"])
                        .ros_runtimes("jazzy"))
    return Verifier(levels=ROS_LEVELS, verify=ros_verify, probe=ros_probe,
                    runtime=lambda: __import__("rdsa.verify", fromlist=["ros_runtimes"])
                    .ros_runtimes("jazzy"))
