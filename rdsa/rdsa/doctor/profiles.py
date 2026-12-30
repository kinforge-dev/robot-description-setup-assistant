"""Execution profiles of Robot Doctor: checks that start a reviewed runtime (#311).

Doctor is static by default. A profile runs only when the caller names it, after the static
checks, on a copy in a staging folder of the output root, through the workspace Runner, which
starts only the declared operation. Nothing of the package runs: no xacro, launch file, script
or build step. A profile whose runtime is not installed reports not_run, and because a selected
profile is required, the report cannot pass without it.

mujoco: compile the URDF with MuJoCo (mujoco.MjModel.from_xml_path), with masses taken only from
the file (inertiafromgeom="false"), so a link without an inertial fails instead of getting a
mass MuJoCo invents. Proves that MuJoCo accepts the model; simulates nothing and compares no
poses (that is #252 and #316).
"""
from __future__ import annotations

import contextlib
import importlib.metadata
import importlib.util
import json
import posixpath
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.doctor.report import ProfileRun
from rdsa.inspection.report import InspectionReport
from rdsa.workspace.archives import extract_zip
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.roots import Workspace
from rdsa.workspace.runner import ExecutionPolicy, Operation, Param, Runner
from rdsa.workspace.safe_xml import parse_xml
from rdsa.workspace.staging import _staging_root

# The result of a profile: its check, what it ran on, the operations it started.
Result = tuple[Check, ProfileRun, list[str]]


@dataclass(frozen=True)
class Profile:
    id: str
    check: str
    title: str
    run: Callable[[Workspace, Any, InspectionReport], Result]


PROFILES: dict[str, Profile] = {}


def register(profile: Profile) -> Profile:
    if profile.id in PROFILES:
        raise ValueError(f"the profile {profile.id} is registered already")
    PROFILES[profile.id] = profile
    return profile


def select(names: Sequence[str], allowed: Sequence[str] | None = None) -> list[Profile]:
    """The profiles asked for, in order. allowed limits them further, such as to what a server
    was started with; None allows every registered profile."""
    chosen = []
    for name in dict.fromkeys(names):
        if name not in PROFILES or (allowed is not None and name not in allowed):
            known = sorted(PROFILES if allowed is None else set(PROFILES) & set(allowed))
            raise DiagnosticError([Diagnostic(
                code="OPERATION_NOT_ALLOWED", message=f"there is no execution profile {name} "
                "that may run here", entity=name, expected=known,
                next_action="Use one of the listed profiles, or none for static checks.")])
        chosen.append(PROFILES[name])
    return chosen


# Shared by profiles ----------------------------------------------------------------------------


def _check(check: str, status: Any, summary: str, *diagnostics: Diagnostic) -> Check:
    return Check(id=check, status=status, required=True, summary=summary,
                 diagnostics=diagnostics)


def _blocked(report: InspectionReport) -> list[str]:
    """Static checks without which a runtime cannot be asked anything sensible."""
    return [c.id for c in report.checks
            if c.id in ("discovery", "xml", "tree") and c.status != "pass"]


@contextlib.contextmanager
def _tree(workspace: Workspace, path: str) -> Iterator[tuple[Workspace, str]]:
    """The files of path as a workspace and the prefix inspection showed them with. A ZIP is
    unpacked again, as inspection kept nothing of it."""
    base = workspace.input_path(path)
    if base.is_file() and base.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory(prefix="rdsa-doctor-") as scratch:
            unpacked = Path(scratch, "in")
            extract_zip(base, unpacked, workspace.limits)
            yield Workspace(unpacked, workspace.output_root, workspace.limits), f"{path}!/"
        return
    yield workspace, ""


def _resolve(root: Workspace, prefix: str, urdf: str, uri: str,
             packages: dict[str, str]) -> Path | None:
    """The file a mesh URI names, inside the input root, as inspection resolves it."""
    scheme, colon, rest = uri.partition("://")
    try:
        if scheme == "package" and colon:
            package, _, relative = rest.partition("/")
            if package not in packages:
                return None
            shown = posixpath.normpath(posixpath.join(packages[package], unquote(relative)))
        elif colon:
            return None
        else:
            shown = posixpath.normpath(posixpath.join(posixpath.dirname(urdf), unquote(uri)))
        found = root.input_path(shown.removeprefix(prefix))
    except WorkspaceError:
        return None
    return found if found.is_file() else None


# mujoco ----------------------------------------------------------------------------------------

MUJOCO_FORMATS = {".stl", ".obj", ".msh"}
MUJOCO_SCRIPT = """\
import json, sys
import mujoco
try:
    model = mujoco.MjModel.from_xml_path(sys.argv[1])
except Exception as error:
    print("RDSA-MUJOCO-ERROR " + json.dumps(str(error)))
    sys.exit(1)
print("RDSA-MUJOCO " + json.dumps({"nbody": model.nbody, "njnt": model.njnt,
                                   "ngeom": model.ngeom, "nmesh": model.nmesh}))
"""
MUJOCO_OPERATION = Operation(
    id="mujoco.compile", params={"model": Param("path")},
    argv=lambda a: [sys.executable, "-I", "-c", MUJOCO_SCRIPT, a["model"]], timeout_s=120.0)


def mujoco_version() -> str | None:
    """The installed MuJoCo, found without importing it."""
    if importlib.util.find_spec("mujoco") is None:
        return None
    try:
        return importlib.metadata.version("mujoco")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _mujoco(workspace: Workspace, args: Any, report: InspectionReport) -> Result:
    check = "runtime.mujoco"
    version = mujoco_version()
    run = ProfileRun(id="mujoco", check=check, status="not_run",
                     runtime={"mujoco": version} if version else {})
    if version is None:
        return _check(check, "not_run", "MuJoCo is not installed here", Diagnostic(
            code="RUNTIME_MUJOCO_UNAVAILABLE", severity="warning", entity="mujoco",
            message="MuJoCo is not installed, so the model was not compiled",
            next_action="pip install mujoco, or run Doctor where MuJoCo is installed. The "
                        "check stays not_run and the report cannot pass.")), run, []
    blocked = _blocked(report)
    if blocked or report.entry is None or not report.entry.endswith(".urdf"):
        why = ("the static checks " + ", ".join(blocked) + " did not pass") if blocked else \
            "there is no expanded URDF to give MuJoCo"
        return _check(check, "not_run", why, Diagnostic(
            code="PROFILE_BLOCKED", severity="info", category="artifact", entity="mujoco",
            message=f"MuJoCo was not started: {why}",
            next_action="Fix the static findings first.")), run, []
    with _tree(workspace, args.path) as (root, prefix):
        urdf_path = root.input_path(report.entry.removeprefix(prefix))
        robot = parse_xml(urdf_path.read_bytes(), root.limits, report.entry)
        packages = {p.name: p.path for p in report.packages}
        stage = Path(tempfile.mkdtemp(prefix="doctor-", dir=_staging_root(workspace)))
        try:
            problems: list[Diagnostic] = []
            copied: dict[Path, str] = {}
            for link in robot.iter("link"):
                for mesh in link.iter("mesh"):
                    uri = mesh.get("filename") or ""
                    found = _resolve(root, prefix, report.entry, uri, packages)
                    suffix = Path(urlsplit(uri).path).suffix.lower()
                    if suffix not in MUJOCO_FORMATS:
                        problems.append(Diagnostic(
                            code="MESH_FORMAT_UNSUPPORTED_BY_TARGET", entity=f"link:"
                            f"{link.get('name')}", path=report.entry, observed=uri,
                            expected=sorted(MUJOCO_FORMATS),
                            message=f"MuJoCo does not read {suffix or 'this'} meshes",
                            next_action="Convert the mesh to STL or OBJ for MuJoCo."))
                        continue
                    if found is None:
                        problems.append(Diagnostic(
                            code="MESH_NOT_RESOLVED", severity="warning",
                            entity=f"link:{link.get('name')}", path=report.entry, observed=uri,
                            message="the mesh could not be found for MuJoCo",
                            next_action="See the static resource findings."))
                        continue
                    if found not in copied:
                        copied[found] = f"mesh_{len(copied):04d}{suffix}"
                        shutil.copyfile(found, stage / copied[found])
                    mesh.set("filename", copied[found])
            if any(p.severity == "error" for p in problems):
                return _check(check, "fail", "MuJoCo cannot read every mesh", *problems), \
                    run.model_copy(update={"status": "fail"}), []
            if problems:
                return _check(check, "unknown", "some meshes could not be given to MuJoCo",
                              *problems), run.model_copy(update={"status": "unknown"}), []
            for old in robot.findall("mujoco"):
                robot.remove(old)
            settings = ET.SubElement(robot, "mujoco")
            ET.SubElement(settings, "compiler", meshdir=".", strippath="false",
                          discardvisual="false", inertiafromgeom="false",
                          balanceinertia="false")
            (stage / "model.urdf").write_bytes(ET.tostring(robot))
            runner = Runner(workspace, {MUJOCO_OPERATION.id: MUJOCO_OPERATION},
                            ExecutionPolicy(allowed=frozenset({MUJOCO_OPERATION.id})))
            job = runner.run(MUJOCO_OPERATION.id, {"model": "model.urdf"}, stage)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    started = [MUJOCO_OPERATION.id]
    run = run.model_copy(update={"runtime": {"mujoco": version, "python": sys.version.split()[0]}})
    for line in job.log.splitlines():
        if line.startswith("RDSA-MUJOCO "):
            counts = json.loads(line.split(" ", 1)[1])
            scope = (f"MuJoCo {version} compiled {report.entry} with masses from the file only: "
                     f"{counts['nbody']} bodies, {counts['njnt']} joints, {counts['ngeom']} "
                     "geoms. Nothing was simulated and no pose was compared.")
            return _check(check, "pass", scope), run.model_copy(
                update={"status": "pass", "scope": scope}), started
        if line.startswith("RDSA-MUJOCO-ERROR "):
            text = json.loads(line.split(" ", 1)[1])
            entity = _entity_in(text, robot)
            return _check(check, "fail", "MuJoCo refused the model", Diagnostic(
                code="MUJOCO_COMPILE_FAILED", category="artifact", path=report.entry,
                entity=entity, observed=text[:500], evidence=f"mujoco {version}",
                message="MuJoCo did not compile the model",
                next_action="Read observed: MuJoCo names the element. A moving link needs a "
                            "positive mass and inertia.")), \
                run.model_copy(update={"status": "fail"}), started
    return _check(check, "fail", "MuJoCo ended without an answer", *job.diagnostics, Diagnostic(
        code="JOB_FAILED", entity=MUJOCO_OPERATION.id, observed=job.log[-500:],
        message="the MuJoCo job gave no result",
        next_action="Read observed for its output.")), run.model_copy(
        update={"status": "fail"}), started


def _entity_in(text: str, robot: ET.Element) -> str | None:
    """The link or joint a MuJoCo message names, if it names exactly one."""
    named = [f"{kind}:{node.get('name')}" for kind in ("link", "joint")
             for node in robot.iter(kind) if node.get("name") and
             f"'{node.get('name')}'" in text]
    return named[0] if len(named) == 1 else None


register(Profile(id="mujoco", check="runtime.mujoco", title="Compile the model with MuJoCo",
                 run=_mujoco))
