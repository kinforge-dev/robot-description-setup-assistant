"""The targets RDSA has itself. Each imports what it needs only when it runs."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from . import CATALOG_OR_AUTHORED, ExportJob, ExportOutput, Options, Registry, Support, Target
from .isaac import isaac_sim_usd
from .isaac_lab import isaac_lab_cfg
from .planning import moveit_config, ros2_control_mock
from .portable import ros_verifier, urdf, urdf_bundle, xacro
from .simulators import gazebo_sdf, mjcf, usd_stage, webots_proto
from .visual import gltf_scene

# URDF holds all of these as they are: a ROS 2 package writes the model's own URDF and xacro.
URDF_SUPPORT: dict[str, Support] = {
    "joint.*": "preserved",
    "inertial": "preserved",
    "geometry.*": "preserved",
    "material": "preserved",
    "frame.tcp": "preserved",
    "extension.*": "preserved",
    "kinematic.closed_loop": "unsupported",
}


class Ros2Options(Options):
    ros_distro: Literal["jazzy", "humble"] = "jazzy"


def export_ros2(job: ExportJob) -> ExportOutput:
    """The package the app downloads, as files: rdsa.export.package_files, unchanged."""
    from rdsa.export import package_files, package_name

    source = job.source
    if getattr(source, "parts", None):
        return _export_authored(job)
    if source is None or not hasattr(source, "assembly"):
        raise DiagnosticError([Diagnostic(
            code="TARGET_SOURCE_MISSING", category="internal",
            message="a ROS 2 package is written from the catalog assembly and its URDF",
            next_action="Export a model resolved from catalog parts.")])
    name = package_name(source.assembly)
    written = []
    for path, content in package_files(source.assembly, source.urdf).items():
        file = job.destination / name / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")
        written.append(f"{name}/{path}")
    return ExportOutput(files=tuple(sorted(written)), entry=name, assumptions=(
        "The xacro and URDF print the placement joints with 6 significant digits "
        "(1.5708 for pi/2); the model keeps full precision.",
        "Package sources are pinned in dependencies.repos where their commit is known.",
        f"Built for ROS 2 {job.options.ros_distro}"  # type: ignore[attr-defined]
        " only when a build check says so."))


def _export_authored(job: ExportJob) -> ExportOutput:
    """A package of xacro source: one macro per authored component (#299)."""
    from rdsa.authoring.package import files

    source = job.source
    name = f"{source.spec.id}_description"  # type: ignore[union-attr]
    written = []
    for path, content in files(source.spec, source.parts, name=name).items():  # type: ignore
        file = job.destination / name / path
        file.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            file.write_bytes(content)
        else:
            file.write_text(content, encoding="utf-8")
        written.append(f"{name}/{path}")
    return ExportOutput(files=tuple(sorted(written)), entry=name, assumptions=(
        "Each component is one xacro macro written from its approved definition; numbers are "
        "written at full precision.",
        "urdf/<assembly>.urdf is RDSA's own expansion; xacro's is compared with it by tests.",
        f"Built for ROS 2 {job.options.ros_distro}"  # type: ignore[attr-defined]
        " only when a build check says so."))


def ros2_description(offline: Any = None) -> Target:
    return Target(
        id="ros2_description", format="ROS 2 package", title="ROS 2 description package",
        version="rdsa.export/1", target_version="jazzy", options=Ros2Options,
        support=URDF_SUPPORT, export=export_ros2, verifier=ros_verifier(offline),
        notes={"kinematic.closed_loop": "URDF is a tree"}, sources=CATALOG_OR_AUTHORED)


def default_registry(offline: Any = None, plugins: Iterable[str] = ()) -> Registry:
    """offline: rdsa.verify.Offline, when build and runtime use a bundle (#322). plugins: the
    adapter targets the operator enabled, by id (#478, rdsa.targets.plugins); each installed
    adapter is listed in registry.adapters, enabled or not."""
    registry = Registry()
    registry.register(ros2_description(offline))
    registry.register(urdf())
    registry.register(urdf_bundle())
    registry.register(xacro())
    registry.register(mjcf())
    registry.register(usd_stage())
    registry.register(gazebo_sdf())
    registry.register(webots_proto())
    registry.register(gltf_scene())
    registry.register(moveit_config())
    registry.register(ros2_control_mock())
    registry.register(isaac_sim_usd())
    registry.register(isaac_lab_cfg())
    from rdsa.targets.plugins import load

    registry.adapters = load(registry, plugins)
    return registry
