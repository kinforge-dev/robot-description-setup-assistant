"""Verify a portable URDF bundle in PyBullet, headless and without ROS (#260).

The bundle (rdsa.export.portable, target urdf_bundle) is the artifact: nothing is generated for
PyBullet. It is copied into a scratch folder that holds nothing else and loaded there by
pybullet_runner.py, in the Python that has PyBullet (pybullet 3.2.7 has wheels up to Python
3.11; RDSA_PYBULLET_PYTHON names it, else this Python if it has pybullet), in a process of its
own with a time limit and one DIRECT connection that is always closed.

Level ``pybullet`` of the urdf_bundle verifier:
- ``portable_bundle``: the static check of the bundle (every file there, with its digest);
- ``pybullet_load``: PyBullet loads the URDF from the moved copy with the recorded flags, its
  base is the URDF's root, fixed or floating as asked, and every URDF joint is there by name;
  a mesh PyBullet could not read is an error. What PyBullet does differently is reported as
  losses: a link without an inertial gets PyBullet's 1 kg, mimic is not read, collision meshes
  of moving bodies are convex hulls;
- ``pybullet_joints``: the joint table PyBullet built (type, axis, limits, effort, velocity)
  against the URDF;
- ``pybullet_poses``: every link frame against the URDF over the joint vectors of #252
  (rdsa.verify.parity), mimic joints set from the URDF's own <mimic>;
- ``pybullet_smoke``: 240 steps of 1/240 s with gravity, the first joint driven: the state stays
  finite, a fixed base stays, the joint moves. Numerical only, nothing calibrated;
- ``pybullet_dynamics`` (not required): fails where PyBullet put a mass nobody chose on a link
  that moves, because the dynamics of that body are then PyBullet's, not the robot's.

Without PyBullet every runtime check is not_run, never a pass.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Literal

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose

CHECKS = ("portable_bundle", "pybullet_load", "pybullet_joints", "pybullet_poses",
          "pybullet_smoke", "pybullet_dynamics")
RUNNER = Path(__file__).with_name("pybullet_runner.py")
FLAGS = ("URDF_USE_INERTIA_FROM_FILE", "URDF_MAINTAIN_LINK_ORDER")
TIMEOUT_S = 120.0
DEFAULT_MASS_KG = 1.0  # what PyBullet gives a link without an inertial (BulletUrdfImporter)
LIMIT = 1e-9
ANSI = re.compile(r"\x1b\[[0-9;]*m")
Base = Literal["auto", "fixed", "floating"]


def python() -> str | None:
    """RDSA_PYBULLET_PYTHON, else this Python if it can import pybullet. Files only: a probe
    starts no program."""
    wanted = os.environ.get("RDSA_PYBULLET_PYTHON")
    if wanted:
        return wanted if Path(wanted).is_file() else None
    return sys.executable if importlib.util.find_spec("pybullet") is not None else None


def runtime() -> tuple[Runtime, ...]:
    where = python()
    if where is None:
        return (Runtime(name="pybullet", version=None,
                        detail="pip install pybullet==3.2.7 (Python 3.11 or older)"),)
    version = None
    if where == sys.executable:
        from importlib import metadata

        try:
            version = metadata.version("pybullet")
        except metadata.PackageNotFoundError:
            version = None
    return (Runtime(name="pybullet", version=version or "installed",
                    detail=None if where == sys.executable else where),)


def missing() -> list[Diagnostic]:
    if python() is None:
        return [Diagnostic(code="RUNTIME_MISSING", entity="pybullet", category="environment",
                           message="PyBullet is not installed here",
                           next_action="pip install pybullet==3.2.7 into a Python 3.11 and set "
                                       "RDSA_PYBULLET_PYTHON to it")]
    return []


def sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def run(folder: Path, urdf_name: str, request: dict,
        timeout_s: float = TIMEOUT_S) -> tuple[dict | None, str, str]:
    executable = python()
    if executable is None:
        return None, "", "PyBullet is not installed"
    with tempfile.TemporaryDirectory(prefix="rdsa-pybullet-") as scratch:
        moved = Path(scratch) / "moved here"
        shutil.copytree(folder, moved)
        request = dict(request, urdf=str(moved / urdf_name))
        (Path(scratch) / "request.json").write_text(json.dumps(request))
        out = Path(scratch) / "result.json"
        env = {"PATH": "/usr/bin:/bin", "HOME": scratch, "LANG": "C.UTF-8"}
        process = subprocess.Popen([executable, str(RUNNER), str(Path(scratch) /
                                                                  "request.json"), str(out)],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                   cwd=moved, start_new_session=True, text=True,
                                   errors="replace")
        try:
            log, _ = process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            log, _ = process.communicate()
            return None, ANSI.sub("", log or ""), f"PyBullet did not finish in {timeout_s:g} s"
        log = ANSI.sub("", log or "")
        if not out.is_file():
            return None, log, f"PyBullet stopped with exit code {process.returncode}"
        return json.loads(out.read_text()), log, ""


def _urdf_facts(urdf: str) -> dict[str, Any]:
    root = ET.fromstring(urdf)
    links = {node.get("name"): node for node in root.findall("link")}
    joints = {node.get("name"): node for node in root.findall("joint")}
    children = {node.find("child").get("link") for node in joints.values()}  # type: ignore
    roots = [name for name in links if name not in children]
    return {"links": links, "joints": joints, "root": roots[0] if len(roots) == 1 else None}


def _moving_links(urdf: str) -> set[str]:
    """Links below a moving joint, which a substituted mass changes the dynamics of."""
    from rdsa.export.kinematics import joints_of

    joints = joints_of(urdf)
    moving: set[str] = set()
    for link in joints:
        node: str | None = link
        while node in joints:
            if joints[node].type in ("revolute", "continuous", "prismatic"):
                moving.add(link)
                break
            node = joints[node].parent
    return moving


def verify(path: Path, level: str = "pybullet", *, base: Base = "auto",
           position_m: float | None = None, angle_rad: float | None = None,
           timeout_s: float = TIMEOUT_S, report: dict | None = None,
           extra_vectors: list[dict] | None = None) -> list[Check]:
    """The checks of level pybullet. base: auto (fixed when the URDF's root is a world link
    or the bundle is a mounted assembly, which it always is here), fixed or floating. report
    receives versions, flags, the digest of the URDF, the joint table, the losses, the pose rows
    and the log."""
    from rdsa.export.portable import check_bundle

    if level != "pybullet":
        raise ValueError("PyBullet verifies a URDF bundle at the level pybullet")
    folder = path
    checks = [check_bundle(folder)]
    manifest_file = folder / "bundle.json"
    if not manifest_file.is_file():
        return checks + [Check(id=c, status="not_run", summary="no bundle here")
                         for c in CHECKS[1:]]
    manifest = json.loads(manifest_file.read_text())
    urdf_path = folder / manifest["urdf"]
    urdf = urdf_path.read_text(encoding="utf-8")
    digest = sha256(urdf_path)
    if report is not None:
        report |= {"urdf": manifest["urdf"], "urdf_digest": digest,
                   "bundle_digest": sha256(manifest_file), "revision": manifest.get("revision")}
    absent = missing()
    if absent:
        return checks + [Check(id=c, status="not_run", summary="PyBullet is not installed",
                               diagnostics=tuple(absent)) for c in CHECKS[1:]]
    facts = _urdf_facts(urdf)
    fixed = base == "fixed" or base == "auto"
    from .parity import joint_vectors

    vectors = joint_vectors(urdf)
    requested = [{"label": v.label, "values": v.values} for v in vectors]
    neutral = vectors[0].values if vectors else {}
    for vector in vectors[1:]:
        if vector.label.startswith("only "):
            name = vector.label[5:]
            requested.append({"label": f"mirror {name}", "values": {
                **vector.values, name: 2 * neutral[name] - vector.values[name]}})
    requested += list(extra_vectors or [])
    from rdsa.export.kinematics import joints_of

    reference_joints = joints_of(urdf)
    mimic = {j.name: {"joint": j.mimic[0], "multiplier": j.mimic[1], "offset": j.mimic[2]}
             for j in reference_joints.values() if j.mimic is not None}
    independent = sorted(j.name for j in reference_joints.values()
                         if j.type in ("revolute", "continuous", "prismatic") and j.mimic is None)
    request = {"fixed_base": fixed, "flags": list(FLAGS), "vectors": requested,
               "mimic": mimic, "steps": 240, "drive": independent[0] if independent else None}
    result, log, problem = run(folder, manifest["urdf"], request, timeout_s=timeout_s)
    if report is not None:
        report |= {"versions": (result or {}).get("versions"), "flags": (result or {}).get(
            "flags"), "log": log[-20000:], "result": result}
    if result is None or "inventory" not in result:
        diagnostic = Diagnostic(code="PYBULLET_RUN_FAILED", category="artifact",
                                entity="pybullet",
                                message=problem or (result or {}).get("error", "no result"),
                                observed="\n".join(log.strip().splitlines()[-15:])[-2000:],
                                next_action="Read the log of the run.")
        return checks + [Check(id="pybullet_load", status="fail", diagnostics=(diagnostic,))] \
            + [Check(id=c, status="not_run", summary="PyBullet did not load the bundle")
               for c in CHECKS[2:]]
    losses: list[dict] = []
    load = _load(result, log, facts, fixed, digest, losses, urdf)
    checks.append(load)
    checks.append(_joints(result, reference_joints, facts))
    from .parity import compare_runtime

    poses = pose_function(result)
    parity = compare_runtime(urdf, "pybullet", poses, vectors=vectors,
                             position_m=position_m, angle_rad=angle_rad,
                             check_id="pybullet_poses")
    checks.append(_held(parity.check, result))
    checks.append(_smoke(result, fixed))
    checks.append(_dynamics(result, urdf, losses))
    if report is not None:
        report |= {"inventory": result["inventory"], "losses": losses,
                   "parity": parity.as_dict(), "simulation": result.get("simulation")}
    return checks


def _load(result: dict, log: str, facts: dict, fixed: bool, digest: str, losses: list[dict],
          urdf: str) -> Check:
    inventory = result["inventory"]
    problems: list[Diagnostic] = []
    if facts["root"] is not None and inventory["base"] != facts["root"]:
        problems.append(Diagnostic(code="ROOT_MISMATCH", category="artifact",
                                   entity=inventory["base"], expected=facts["root"],
                                   message=f"PyBullet's base is {inventory['base']}, the URDF's "
                                           f"root is {facts['root']}"))
    for name in facts["joints"]:
        if name not in inventory["joints"]:
            problems.append(Diagnostic(code="JOINT_MISSING", category="artifact", entity=name,
                                       message=f"{name} is not a joint in PyBullet"))
    for name in facts["links"]:
        if name not in inventory["links"]:
            problems.append(Diagnostic(code="FRAME_MISSING", category="artifact", entity=name,
                                       message=f"{name} is not a link in PyBullet"))
    for line in log.splitlines():
        if re.search(r"(failed|cannot|could not|Unable).*(mesh|load|file|find)", line, re.I):
            problems.append(Diagnostic(code="MESH_NOT_LOADED", category="artifact",
                                       entity="pybullet", message=line.strip()[:400],
                                       next_action="Check that the mesh is in the bundle and "
                                                   "in a format PyBullet reads (STL, OBJ)."))
    # What PyBullet does differently, as losses.
    for name, node in facts["joints"].items():
        if node.find("mimic") is not None:
            losses.append({"kind": "unsupported", "feature": "joint.mimic",
                           "source_entity": name,
                           "detail": "PyBullet does not read <mimic>: the joint moves on its "
                                     "own unless a gear constraint is added; the verifier set "
                                     "it from the URDF's coupling"})
        if node.get("type") == "continuous":
            losses.append({"kind": "mapped", "feature": "joint.continuous",
                           "source_entity": name,
                           "detail": "a revolute joint with no limit (lower > upper)"})
    for name, node in facts["links"].items():
        if node.find("inertial") is None and name != inventory["base"]:
            losses.append({"kind": "approximated", "feature": "inertial.default",
                           "source_entity": name,
                           "detail": f"PyBullet gives a link without an inertial "
                                     f"{inventory['links'].get(name, {}).get('mass_kg')} kg and "
                                     "a unit inertia"})
    moving = _moving_links(urdf)
    for name, entry in inventory["links"].items():
        if name in moving and any(s["type"] == "mesh" for s in entry.get("collision", [])):
            losses.append({"kind": "approximated", "feature": "geometry.mesh.collision",
                           "source_entity": name,
                           "detail": "PyBullet collides a mesh of a moving body as its convex "
                                     "hull"})
    mimics = sum(1 for loss in losses if loss["feature"] == "joint.mimic")
    if mimics:
        problems.append(Diagnostic(
            code="MIMIC_NOT_SUPPORTED", severity="warning", category="artifact",
            entity=next(loss["source_entity"] for loss in losses
                        if loss["feature"] == "joint.mimic"),
            observed=mimics, message=f"PyBullet does not read <mimic>: {mimics} coupled joints "
                                     "move on their own in simulation",
            next_action="Add a gear constraint per coupling (createConstraint JOINT_GEAR) in "
                        "the program that runs the robot."))
    errors = [p for p in problems if p.severity == "error"]
    flags = result.get("flags", {})
    return Check(id="pybullet_load", status="fail" if errors else "pass", summary=(
        f"PyBullet {result['versions'].get('pybullet')} loaded {digest[:19]}... from a moved "
        f"copy, DIRECT, flags {'|'.join(flags.get('names', []))}, "
        f"{'fixed' if fixed else 'floating'} base {inventory['base']}: "
        f"{len(inventory['links'])} links, {len(inventory['joints'])} joints; "
        f"{len(losses)} importer differences in the loss report"),
        diagnostics=tuple(problems[:50]))


def _joints(result: dict, reference, facts: dict) -> Check:
    table = result["inventory"]["joints"]
    problems: list[Diagnostic] = []
    for joint in reference.values():
        loaded = table.get(joint.name)
        if loaded is None:
            continue
        want_type = {"continuous": "revolute"}.get(joint.type, joint.type)
        if loaded["type"] != want_type:
            problems.append(Diagnostic(code="JOINT_TYPE_MISMATCH", category="artifact",
                                       entity=joint.name, expected=joint.type,
                                       observed=loaded["type"],
                                       message=f"{joint.name} is {loaded['type']} in PyBullet"))
            continue
        if joint.type in ("revolute", "continuous", "prismatic"):
            axis = joint.axis
            norm = math.sqrt(sum(v * v for v in axis)) or 1.0
            if any(abs(a / norm - b) > 1e-6 for a, b in zip(axis, loaded["axis"], strict=True)):
                problems.append(Diagnostic(code="JOINT_AXIS_MISMATCH", category="artifact",
                                           entity=joint.name, expected=list(axis),
                                           observed=loaded["axis"],
                                           message=f"the axis of {joint.name} is "
                                                   f"{loaded['axis']} in PyBullet"))
        node = facts["joints"][joint.name].find("limit")
        if node is not None and joint.type in ("revolute", "prismatic"):
            for key, index in (("lower", "lower"), ("upper", "upper"), ("effort", "effort"),
                               ("velocity", "velocity")):
                text = node.get(key)
                if text is None:
                    continue
                if abs(float(text) - loaded[index]) > LIMIT * max(1.0, abs(float(text))):
                    problems.append(Diagnostic(
                        code="JOINT_LIMIT_MISMATCH", category="artifact", entity=joint.name,
                        expected=float(text), observed=loaded[index],
                        message=f"the {key} of {joint.name} is {loaded[index]} in PyBullet"))
    return Check(id="pybullet_joints", status="fail" if problems else "pass", summary=(
        f"{len(table)} joints by name: type, axis, limits, effort and velocity as the URDF "
        "has them" if not problems else f"{len(problems)} joints differ"),
        diagnostics=tuple(problems[:50]))


def pose_function(result: dict):
    rows = result.get("kinematics", {}).get("rows", [])

    def poses(values: dict[str, float]) -> dict[str, Pose]:
        key = _key(values)
        row = next((r for r in rows if _key(r["values"]) == key), None)
        if row is None:
            raise LookupError("PyBullet was not run at these joint values")
        return {name: Pose(tuple(v[:3]), tuple(v[3:])) for name, v in row["links"].items()}

    return poses


def _key(values: dict[str, float]) -> tuple:
    return tuple(sorted((k, round(float(v), 12)) for k, v in values.items()))


def _held(check: Check, result: dict) -> Check:
    extra = []
    for row in result.get("kinematics", {}).get("rows", []):
        if row["label"].startswith("mirror "):
            continue
        for name, want in row["commanded"].items():
            have = row["positions"].get(name)
            if have is not None and abs(have - want) > 1e-9:
                extra.append(Diagnostic(code="JOINT_NOT_AT_VALUE", category="artifact",
                                        entity=name, expected=want, observed=have,
                                        path=row["label"],
                                        message=f"at {row['label']}, {name} was reset to "
                                                f"{want:.6g} but PyBullet has {have:.6g}"))
    if not extra:
        return check
    return check.model_copy(update={"status": "fail",
                                    "diagnostics": tuple(extra[:10]) + check.diagnostics})


def _smoke(result: dict, fixed: bool) -> Check:
    sim = result.get("simulation")
    if not sim:
        return Check(id="pybullet_smoke", status="fail", diagnostics=(Diagnostic(
            code="PYBULLET_RUN_FAILED", category="artifact", entity="pybullet",
            message=result.get("error") or "PyBullet gave no simulation result"),))
    problems = []
    base = result["inventory"]["base"]
    moved = math.dist(sim["start"]["links"][base][:3], sim["end"]["links"][base][:3])
    if not sim["finite"]:
        problems.append(Diagnostic(code="SIMULATION_NOT_FINITE", category="artifact",
                                   message="the state is not finite"))
    if fixed and moved > 1e-9:
        problems.append(Diagnostic(code="MOUNT_MOVED", category="artifact", entity=base,
                                   observed=moved, unit="m",
                                   message=f"the fixed base moved {moved:.3g} m"))
    if not fixed and moved == 0.0:
        problems.append(Diagnostic(code="FLOATING_ROOT_STILL", category="artifact",
                                   entity=base, message="the floating base did not fall"))
    drive, travel = sim.get("drive"), 0.0
    if drive:
        travel = abs(sim["end"]["positions"][drive] - sim["start"]["positions"][drive])
        if travel < 0.01:
            problems.append(Diagnostic(code="JOINT_DID_NOT_MOVE", category="artifact",
                                       entity=drive, observed=travel,
                                       message=f"{drive} moved {travel:.3g} when driven"))
    return Check(id="pybullet_smoke", status="fail" if problems else "pass", summary=(
        f"{sim['steps']} steps of {sim['step_s']:.5f} s with gravity, {drive} driven at "
        f"{sim['speed']} per s: it moved {travel:.3g}, the base {moved:.2e} m. Numerical only: "
        "nothing is calibrated."), diagnostics=tuple(problems))


def _dynamics(result: dict, urdf: str, losses: list[dict]) -> Check:
    moving = _moving_links(urdf)
    links = result["inventory"]["links"]
    defaulted = sorted(loss["source_entity"] for loss in losses
                       if loss["feature"] == "inertial.default"
                       and loss["source_entity"] in moving)
    added = sum(links.get(name, {}).get("mass_kg", 0.0) for name in defaulted)
    problems = tuple(Diagnostic(
        code="PHYSICS_DEFAULT_SUBSTITUTED", category="artifact", entity=name,
        observed=links.get(name, {}).get("mass_kg"), unit="kg",
        message=f"{name} has no inertial, so PyBullet gives it "
                f"{links.get(name, {}).get('mass_kg')} kg and a unit inertia, which move with "
                "the robot",
        next_action="Load with URDF_MERGE_FIXED_LINKS, or give the link its mass properties.")
        for name in defaulted)
    return Check(id="pybullet_dynamics", status="fail" if problems else "pass", required=False,
                 summary=(f"PyBullet adds {added:g} kg that nobody chose to "
                          f"{len(defaulted)} moving links; kinematics are unaffected"
                          if problems else "every moving link has the URDF's own inertial"),
                 diagnostics=problems[:50])
