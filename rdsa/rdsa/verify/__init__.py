"""Verifiers of exported artifacts: what the targets of rdsa.targets.builtin run (#246, #247).

- ``ros2_package``: a ROS 2 package in a clean workspace of its own (clean_workspace.py), at the
  level generated (its files, read), build (its pinned sources fetched and built) or runtime
  (launched, with its frames, poses and meshes checked by check_package.py);
- ``urdf_bundle``: a URDF with its meshes beside it, wherever it was moved
  (rdsa.export.portable.check_bundle).

clean_workspace.py and check_package.py use only the standard library and ROS, so that they run
in a container with nothing of RDSA installed. This module turns their results into Check.

The levels build and runtime fetch the repositories of dependencies.repos from the network and
run rosdep, colcon and the package's launch file. They run only what RDSA wrote, never commands
of the package, but the caller decides whether a verification may use the network at all.
"""
from __future__ import annotations

import os
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime

ROS_LEVELS: dict[str, tuple[str, ...]] = {
    "generated": ("unpack", "pins", "readme"),
    "build": ("unpack", "base", "pins", "readme", "acquire", "rosdep", "build", "resolved"),
    "runtime": ("unpack", "base", "pins", "readme", "acquire", "rosdep", "build", "resolved",
                "check", "again"),
}
TOOLS = ("vcs", "colcon", "rosdep")
OFFLINE_TOOLS = ("colcon", "rosdep")  # sources come from the bundle, not vcs (#322)
_FIELDS = set(Diagnostic.model_fields)


def _diagnostic(found: dict) -> Diagnostic:
    return Diagnostic(**{key: value for key, value in found.items() if key in _FIELDS})


def as_checks(report: dict) -> list[Check]:
    """The steps of a clean_workspace.py report, and the checks of check_package.py in the step
    check, as Check objects: check.<id> for the latter."""
    checks = []
    for step in report["checks"]:
        checks.append(Check(id=step["id"], status=step["status"], required=step["required"],
                            summary=step.get("summary", ""),
                            diagnostics=tuple(map(_diagnostic, step["diagnostics"]))))
        for inner in step.get("checks", []):
            checks.append(Check(id=f"check.{inner['id']}", status=inner["status"],
                                required=False, summary=inner.get("summary", ""),
                                diagnostics=tuple(map(_diagnostic, inner["diagnostics"]))))
    return checks


def ros_distros() -> list[str]:
    root = Path(os.environ.get("RDSA_ROS_ROOT", "/opt/ros"))
    return sorted(p.name for p in root.iterdir() if (p / "setup.bash").is_file()) \
        if root.is_dir() else []


def ros_missing(distro: str, offline: Offline | None = None) -> list[Diagnostic]:
    """What a build or runtime verification in distro would need and is not here."""
    found = []
    if distro not in ros_distros():
        found.append(Diagnostic(
            code="RUNTIME_MISSING", category="environment", entity=f"ros2 {distro}",
            message=f"ROS 2 {distro} is not installed in /opt/ros",
            next_action=f"Verify on a computer or in a container with ROS 2 {distro}, such as "
                        f"the image ros:{distro}; the level generated needs no ROS."))
    for tool in (*OFFLINE_TOOLS, *(("unshare",) if offline.isolate else ())) if offline \
            else TOOLS:  # isolate None never needs unshare: without it, the system isolates
        if shutil.which(tool) is None:
            found.append(Diagnostic(
                code="RUNTIME_MISSING", category="environment", entity=tool,
                message=f"{tool} is not installed",
                next_action="Install python3-vcstool, python3-colcon-common-extensions and "
                            "python3-rosdep."))
    return found


def ros_runtimes(distro: str) -> tuple[Runtime, ...]:
    return (Runtime(name="ros2", version=distro if distro in ros_distros() else None),
            *(Runtime(name=tool, version="installed" if shutil.which(tool) else None)
              for tool in TOOLS))


@dataclass(frozen=True)
class Offline:
    """Build and runtime from a checked offline bundle, with no network (#322)."""

    sources: Path  # the bundle folder of rdsa.offline
    # Each command in a network namespace of its own (unshare -rn). None: where the system
    # allows it; a container started with --network none is isolated already.
    isolate: bool | None = None

    def isolating(self) -> bool:
        if self.isolate is not None:
            return self.isolate
        import subprocess

        try:
            return subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=10,
                                  check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


def ros2_package(path: Path, level: str, distro: str = "jazzy", *,
                 expect: list[str] | None = None, stop: threading.Event | None = None,
                 workspace: Path | None = None, offline: Offline | None = None) -> list[Check]:
    """Verify the package at path, a ZIP or its folder, at level, in a workspace of its own.

    A missing ROS or tool makes the required checks above generated not_run, never pass.
    """
    from rdsa.verify.clean_workspace import Package, Settings

    if level not in ROS_LEVELS:
        raise ValueError(f"no level {level}: one of {', '.join(ROS_LEVELS)}")
    if level != "generated":
        missing = ros_missing(distro, offline)
        if missing:
            checks = as_checks(_run(path, "generated", distro, expect, stop, workspace,
                                    Package, Settings, offline))
            ran = {check.id for check in checks}
            return checks + [Check(id=step, status="not_run", summary="the runtime is missing",
                                   diagnostics=tuple(missing))
                             for step in ROS_LEVELS[level] if step not in ran]
    return as_checks(_run(path, level, distro, expect, stop, workspace, Package, Settings,
                          offline))


def _run(path, level, distro, expect, stop, workspace, package_class, settings_class,
         offline=None) -> dict:
    extra = {"sources": str(offline.sources), "isolate": offline.isolating()} if offline else {}
    with tempfile.TemporaryDirectory(prefix="rdsa-verify-", dir=workspace) as root:
        package = package_class(Path(path), Path(root), _domain(), distro, settings_class(
            expect=list(expect or []), stop=stop, **extra))
        return package.go(level)


def _domain() -> int:
    """A ROS_DOMAIN_ID of its own for this process: 1 to 101, by process id."""
    return 1 + os.getpid() % 101


def urdf_bundle(path: Path, level: str = "static") -> list[Check]:
    from rdsa.export.portable import check_bundle

    if level != "static":
        raise ValueError("a URDF bundle has the level static")
    return [check_bundle(path)]
