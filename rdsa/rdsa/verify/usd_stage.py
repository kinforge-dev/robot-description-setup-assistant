"""Verify an OpenUSD export from its own files, in a fresh folder (#255).

Levels:
- ``stage``: copy the folder elsewhere, resolve every layer and asset the root layer needs
  (UsdUtils.ComputeAllDependencies), open it, check units, up axis and default prim, find every
  prim of names.json, measure the bounds, and compare where the link prims are at zero with the
  reference URDF;
- ``articulation``: and read the UsdPhysics joints, masses and the articulation root, and
  compare forward kinematics of those joints (localPos/Rot, axis, rdsa:mimic) with the URDF
  over the joint vectors of rdsa.verify.poses.

A visual stage has no physics, so its articulation level is not_run: it cannot be claimed to
work in a simulator. Isaac Sim itself is the verifier of #256, which this module never starts.
usd-core is optional (rdsa/requirements-sim.txt).
"""
from __future__ import annotations

import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose, axis_matrix, quaternion
from rdsa.export.simtree import ONE, Transform, inverse, mul

from .parity import Vector, compare_runtime

LEVELS: dict[str, tuple[str, ...]] = {
    "stage": ("usd_dependencies", "usd_stage", "usd_poses_zero"),
    "articulation": ("usd_dependencies", "usd_stage", "usd_poses_zero", "usd_physics",
                     "usd_poses"),
}
AXES = {"X": (1.0, 0.0, 0.0), "Y": (0.0, 1.0, 0.0), "Z": (0.0, 0.0, 1.0)}


def runtime() -> tuple[Runtime, ...]:
    try:
        from pxr import Usd
    except ImportError:
        return (Runtime(name="usd-core", version=None, detail="pip install usd-core"),)
    return (Runtime(name="usd-core", version=".".join(map(str, Usd.GetVersion()))),
            Runtime(name="isaac-sim", version=None,
                    detail="not run here: Isaac Sim is the verifier of #256"))


def missing() -> list[Diagnostic]:
    if runtime()[0].version is None:
        return [Diagnostic(code="RUNTIME_MISSING", entity="usd-core", category="environment",
                           message="usd-core is not installed here",
                           next_action="pip install -r rdsa/requirements-sim.txt")]
    return []


def folder_of(path: Path) -> Path:
    if (path / "names.json").is_file():
        return path
    found = [child for child in path.iterdir() if (child / "names.json").is_file()] \
        if path.is_dir() else []
    return found[0] if len(found) == 1 else path


def _inside(path: str, folder: Path) -> str:
    """A path as the export names it: relative to its folder, wherever that was copied."""
    try:
        return Path(path).resolve().relative_to(folder.resolve()).as_posix()
    except ValueError:
        return str(path)


def _transform(matrix) -> Transform:
    """A Gf.Matrix4d (row vectors, translation in the last row) as (R, p) for column vectors."""
    rotation = tuple(tuple(float(matrix[j][i]) for j in range(3)) for i in range(3))
    return rotation, tuple(float(matrix[3][i]) for i in range(3))  # type: ignore[return-value]


def _quat(q) -> tuple:
    """A Gf.Quatf or Quatd as a rotation matrix."""
    w, (x, y, z) = q.GetReal(), q.GetImaginary()
    n = math.sqrt(w * w + x * x + y * y + z * z)
    w, x, y, z = w / n, x / n, y / n, z / n
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def _local(rotation, position) -> Transform:
    x, y, z = (float(v) for v in position)
    return _quat(rotation), (x, y, z)  # type: ignore[return-value]


def _pose(transform: Transform) -> Pose:
    return Pose(tuple(transform[1]), quaternion(transform[0]))  # type: ignore[arg-type]


def verify(path: Path, level: str = "articulation", *,
           position_m: float | None = None, angle_rad: float | None = None) -> list[Check]:
    if level not in LEVELS:
        raise ValueError(f"a USD stage has the levels {', '.join(LEVELS)}")
    wanted = LEVELS[level]
    absent = missing()
    if absent:
        return [Check(id=check, status="not_run", summary="usd-core is not installed",
                      diagnostics=tuple(absent)) for check in wanted]
    from pxr import Usd, UsdGeom, UsdUtils

    pose_tolerances: dict[str, Any] = {"position_m": position_m, "angle_rad": angle_rad}
    folder = folder_of(path)
    if not (folder / "names.json").is_file():
        return [Check(id="usd_dependencies", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=folder.name, category="artifact",
            message="no names.json here", next_action="Give the folder of the export."),))]
    names = json.loads((folder / "names.json").read_text())
    checks: list[Check] = []
    with tempfile.TemporaryDirectory(prefix="rdsa-usd-") as fresh:
        moved = Path(fresh) / "moved here"
        shutil.copytree(folder, moved)
        root = moved / names["stage"]
        layers, assets, unresolved = UsdUtils.ComputeAllDependencies(str(root))
        outside = [layer.realPath for layer in layers
                   if layer.realPath and not Path(layer.realPath).resolve().is_relative_to(
                       moved.resolve())]
        problems = [Diagnostic(code="USD_DEPENDENCY_UNRESOLVED", entity=_inside(p, moved),
                               category="artifact",
                               message=f"{_inside(p, moved)} does not resolve",
                               next_action="Put the file back, or export again.")
                    for p in unresolved]
        problems += [Diagnostic(code="USD_DEPENDENCY_OUTSIDE", entity=p, category="artifact",
                                message=f"{p} is outside the folder of the stage")
                     for p in outside]
        checks.append(Check(id="usd_dependencies", status="fail" if problems else "pass",
                            summary=f"{len(layers)} layers and {len(assets)} assets resolve "
                                    "from a moved copy" if not problems else "",
                            diagnostics=tuple(problems)))
        if problems:
            return checks + [Check(id=c, status="not_run", summary="a dependency is missing")
                             for c in wanted if c != "usd_dependencies"]
        stage = Usd.Stage.Open(str(root))
        checks.append(_stage(stage, names))
        cache = UsdGeom.XformCache(Usd.TimeCode.Default())
        reference = (moved / names["reference"]).read_text() if names.get("reference") \
            and (moved / names["reference"]).is_file() else None
        if reference is None:
            checks.append(Check(id="usd_poses_zero", status="fail", diagnostics=(Diagnostic(
                code="REFERENCE_MISSING", category="artifact", entity=str(names.get("reference")),
                message="the reference URDF is not in the export"),)))
        else:
            def at_zero(values):
                return {link: _pose(_transform(cache.GetLocalToWorldTransform(
                    stage.GetPrimAtPath(entry["prim"]))))
                    for link, entry in names["links"].items()
                    if stage.GetPrimAtPath(entry["prim"])}

            checks.append(compare_runtime(reference, "usd", at_zero,
                                          vectors=[Vector("zero", {})],
                                          check_id="usd_poses_zero",
                                          **pose_tolerances).check)
        if "usd_physics" in wanted:
            if names.get("profile") != "articulated":
                reason = Diagnostic(code="PHYSICS_NOT_AUTHORED", severity="info",
                                    category="artifact", message="a visual stage has no "
                                    "physics: no simulator can be claimed to run it",
                                    next_action="Export the articulated profile.")
                checks += [Check(id=c, status="not_run", summary="visual profile",
                                 diagnostics=(reason,)) for c in ("usd_physics", "usd_poses")]
            else:
                physics = _physics(stage, names)
                checks.append(physics)
                if reference is None or physics.status == "fail":
                    checks.append(Check(id="usd_poses", status="not_run",
                                        summary="the physics or the reference is missing"))
                else:
                    parity = compare_runtime(reference, "usd", joint_poses(stage, names),
                                             check_id="usd_poses", **pose_tolerances)
                    checks.append(parity.check.model_copy(update={
                        "summary": f"USD {runtime()[0].version} joints: "
                                   + parity.check.summary}))
    return checks


def _stage(stage, names) -> Check:
    from pxr import Usd, UsdGeom

    problems = []
    units = UsdGeom.GetStageMetersPerUnit(stage)
    if units != 1.0:
        problems.append(Diagnostic(code="USD_UNITS", category="artifact", observed=units,
                                   expected=1.0, message=f"metersPerUnit is {units}"))
    if UsdGeom.GetStageUpAxis(stage) != UsdGeom.Tokens.z:
        problems.append(Diagnostic(code="USD_UP_AXIS", category="artifact",
                                   observed=str(UsdGeom.GetStageUpAxis(stage)), expected="Z",
                                   message="the up axis is not Z"))
    default = stage.GetDefaultPrim()
    if not default or str(default.GetPath()) != names["default_prim"]:
        problems.append(Diagnostic(code="USD_DEFAULT_PRIM", category="artifact",
                                   observed=str(default.GetPath()) if default else None,
                                   expected=names["default_prim"],
                                   message="the default prim is not the robot"))
    for link, entry in names["links"].items():
        if not stage.GetPrimAtPath(entry["prim"]):
            problems.append(Diagnostic(code="PRIM_MISSING", entity=link, category="artifact",
                                       message=f"the link {link} has no prim {entry['prim']}"))
    size = "no geometry"
    if default:
        box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_]
                                ).ComputeWorldBound(default).ComputeAlignedRange()
        if not box.IsEmpty():
            low, high = box.GetMin(), box.GetMax()
            size = (f"visual bounds {', '.join(f'{high[i] - low[i]:.3f}' for i in range(3))} m "
                    f"from z {low[2]:.3f} to {high[2]:.3f}")
    return Check(id="usd_stage", status="fail" if problems else "pass", diagnostics=tuple(
        problems), summary=f"metres, Z up, default prim {names['default_prim']}, "
                           f"{len(names['links'])} links; {size}")


def _physics(stage, names) -> Check:
    from pxr import UsdPhysics

    problems = []
    robot = stage.GetPrimAtPath(names["articulation_root"] or "/")
    if not robot or not robot.HasAPI(UsdPhysics.ArticulationRootAPI):
        problems.append(Diagnostic(code="ARTICULATION_ROOT_MISSING", category="artifact",
                                   entity=names["articulation_root"],
                                   message="no ArticulationRootAPI on the robot prim"))
    bodies = [link for link, e in names["links"].items() if e["kind"] == "body"]
    for link in bodies:
        prim = stage.GetPrimAtPath(names["links"][link]["prim"])
        if not prim.HasAPI(UsdPhysics.RigidBodyAPI):
            problems.append(Diagnostic(code="RIGID_BODY_MISSING", entity=link,
                                       category="artifact", message=f"{link} is no rigid body"))
            continue
        mass = UsdPhysics.MassAPI(prim).GetMassAttr().Get() if prim.HasAPI(
            UsdPhysics.MassAPI) else None
        if not mass or mass <= 0:
            problems.append(Diagnostic(code="INERTIAL_MASS_NOT_POSITIVE", entity=link,
                                       category="artifact", observed=mass, unit="kg",
                                       message=f"{link} has no positive mass"))
    joints = [e for e in names["joints"].values() if e.get("prim")]
    for name, entry in names["joints"].items():
        if entry.get("prim") and not stage.GetPrimAtPath(entry["prim"]):
            problems.append(Diagnostic(code="JOINT_MISSING", entity=name, category="artifact",
                                       message=f"the joint {name} has no prim"))
    mimics = sum(1 for e in joints if e.get("mimic"))
    return Check(id="usd_physics", status="fail" if problems else "pass",
                 diagnostics=tuple(problems), summary=(
                     f"{len(bodies)} rigid bodies with mass, {len(joints)} joints, {mimics} "
                     "mimic couplings as rdsa:mimic attributes (no USD runtime enforces them)"))


def joint_poses(stage, names):
    """values -> {link: Pose}, from the UsdPhysics joints alone, as a simulator reads them."""
    from pxr import UsdGeom, UsdPhysics

    joints = []
    for entry in names["joints"].values():
        if entry.get("prim"):
            joints.append(UsdPhysics.Joint(stage.GetPrimAtPath(entry["prim"])))
    cache = UsdGeom.XformCache()

    def poses(values: dict[str, float]) -> dict[str, Pose]:
        place: dict[str, Transform] = {}
        pending = list(joints)
        sources = {}
        for joint in joints:
            prim = joint.GetPrim()
            source = prim.GetAttribute("rdsa:sourceJoint").Get()
            mimic = prim.GetAttribute("rdsa:mimic:joint")
            if mimic and mimic.Get():
                q = values.get(mimic.Get(), 0.0) * prim.GetAttribute(
                    "rdsa:mimic:multiplier").Get() + prim.GetAttribute("rdsa:mimic:offset").Get()
            else:
                q = values.get(source, 0.0)
            sources[str(prim.GetPath())] = q
        for _ in range(len(joints) + 1):
            left = []
            for joint in pending:
                body0 = joint.GetBody0Rel().GetTargets()
                body1 = str(joint.GetBody1Rel().GetTargets()[0])
                if body0 and str(body0[0]) not in place:
                    left.append(joint)
                    continue
                start = place[str(body0[0])] if body0 else ONE
                local0 = _local(joint.GetLocalRot0Attr().Get(), joint.GetLocalPos0Attr().Get())
                local1 = _local(joint.GetLocalRot1Attr().Get(), joint.GetLocalPos1Attr().Get())
                q = sources[str(joint.GetPrim().GetPath())]
                moved: Transform = ONE
                if joint.GetPrim().IsA(UsdPhysics.RevoluteJoint):
                    axis = AXES[UsdPhysics.RevoluteJoint(joint.GetPrim()).GetAxisAttr().Get()]
                    moved = (axis_matrix(axis, q), (0.0, 0.0, 0.0))
                elif joint.GetPrim().IsA(UsdPhysics.PrismaticJoint):
                    axis = AXES[UsdPhysics.PrismaticJoint(joint.GetPrim()).GetAxisAttr().Get()]
                    moved = (ONE[0], (axis[0] * q, axis[1] * q, axis[2] * q))
                place[body1] = mul(mul(mul(start, local0), moved), inverse(local1))
            pending = left
            if not pending:
                break
        found = {}
        for link, entry in names["links"].items():
            if entry["kind"] == "body" and entry["prim"] in place:
                found[link] = _pose(place[entry["prim"]])
            elif entry["kind"] == "merged" and entry["merged_into"] in place:
                inside = _transform(cache.ComputeRelativeTransform(
                    stage.GetPrimAtPath(entry["prim"]),
                    stage.GetPrimAtPath(entry["merged_into"]))[0])
                found[link] = _pose(mul(place[entry["merged_into"]], inside))
            elif entry["kind"] == "static":
                found[link] = _pose(_transform(cache.GetLocalToWorldTransform(
                    stage.GetPrimAtPath(entry["prim"]))))
        return found

    return poses
