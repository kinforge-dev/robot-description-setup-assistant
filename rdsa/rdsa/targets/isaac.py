"""The Isaac Sim USD target and its verifier (#256). EXPERIMENTAL until a real run exists.

``isaac_sim_usd`` writes the articulated USD stage of ``usd_stage`` (#255) and adds one layer
over it, ``<name>.isaac.usda``, that never edits the files below it:

- joint drives, only with the gains the caller gave, per group of joints, in SI units (N m/rad,
  N m s/rad, N/m, N s/m) converted to the per-degree units of USD angular drives. A joint that
  no group names, or that two groups name, stops the export: nothing takes a plausible default.
  ``passive`` is a deliberate choice, recorded as such;
- PhysX mimic joints from the mimic of the model (``rdsa:mimic:*`` of usd_stage), written as the
  Isaac Sim URDF importer writes them, marked unverified until a runtime run moves the source
  joint and measures the follower;
- ``isaac.json``: what was chosen (version pair, articulation root, world attachment, drives,
  mimics, collision approximations, the joint map) and ``reference_poses.json``: where each link
  is, relative to the root link, at a few joint vectors, worked out from the URDF of the model
  (rdsa.export.kinematics), so that the runner has something independent to be compared with.

Verification has two levels, and a report names which one ran:

- ``stage``: CPU only, with usd-core. The composed stage opens, every layer and asset resolves,
  there is one articulation root, the world attachment is what isaac.json says (a fixed base has
  its fixed joint to the world, a floating one none), every joint of the map is a prim of the
  right type, and the drives are the ones recorded. This never says that Isaac Sim works.
- ``runtime``: ``stage`` plus a headless run in the pinned Isaac Sim (rdsa.verify.isaac). Only a
  completed run on bytes with the same digest passes it. No Isaac Sim, no GPU or another
  version: ``not_run``.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import Runtime

from . import ANY_SOURCE, ExportJob, ExportOutput, Loss, Options, Probe, Support, Target, Verifier

# The pair this target is written for. Isaac Sim 6.2.0 is the release of 2026-10; Isaac Lab
# 3.0 is the release that NVIDIA pairs with it. Another version is not_run, never "probably".
ISAAC_SIM_VERSION = "6.2.0"
ISAAC_LAB_VERSION = "3.0"
NAMES_SCHEMA = "rdsa.usd-names/1"
ISAAC_SCHEMA = "rdsa.isaac-sim/1"
POSES_SCHEMA = "rdsa.reference-poses/1"
LEVELS: dict[str, tuple[str, ...]] = {
    "stage": ("isaac_stage",),
    "runtime": ("isaac_stage", "isaac_runtime"),
}
ACTIVE = ("revolute", "continuous", "prismatic")
DEG = math.pi / 180.0

SUPPORT: dict[str, Support] = {
    "joint.fixed": "mapped", "joint.revolute": "mapped", "joint.continuous": "mapped",
    "joint.prismatic": "mapped", "joint.mimic": "mapped",
    "joint.floating": "unsupported", "joint.planar": "unsupported",
    "inertial": "mapped", "geometry.mesh.collision": "approximated", "geometry.*": "mapped",
    "material": "mapped",
    "frame.tcp": "mapped", "extension.*": "unsupported",
    "kinematic.closed_loop": "unsupported",
}
NOTES = {
    "geometry.mesh.collision": "usd_stage makes convex hulls of collision meshes",
    "joint.mimic": "a PhysX mimic joint; unverified until a runtime run measures it",
    "extension.*": "Gazebo and ros2_control blocks have no meaning in Isaac Sim",
    "joint.floating": "a floating joint inside the tree; use root=floating for a free base",
    "kinematic.closed_loop": "an articulation is a tree",
}


class Drive(Options):
    """Gains of one group, in SI units. Angular gains are per rad, linear per m."""

    joints: tuple[str, ...] = Field(min_length=1,
                                    description="Regular expressions, each matching whole "
                                                "joint names of the model")
    mode: Literal["position", "velocity", "passive"]
    stiffness: float | None = Field(default=None, ge=0)
    damping: float | None = Field(default=None, ge=0)
    max_force: float | None = Field(default=None, gt=0, description="N m or N; None: the "
                                    "effort limit of each joint, which must then be known")

    @model_validator(mode="after")
    def _gains(self) -> Drive:
        if self.mode == "passive":
            if self.stiffness is not None or self.damping is not None:
                raise ValueError("a passive group has no gains")
        elif self.stiffness is None or self.damping is None:
            raise ValueError(f"a {self.mode} drive needs stiffness and damping: "
                             "no default is made up")
        return self

    @field_validator("joints")
    @classmethod
    def _patterns(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in value:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f"{pattern!r} is not a regular expression: {error}") from error
        return value


class IsaacOptions(Options):
    root: Literal["fixed", "floating"] = "fixed"
    drives: dict[str, Drive] = Field(
        default_factory=dict, description="Group name -> joints and gains. Every moving joint "
                                          "that is not a mimic follower is in exactly one group")
    isaac_sim_version: Literal["6.2.0"] = "6.2.0"  # ISAAC_SIM_VERSION
    runner: Literal["local"] = Field(
        default="local", description="Only the local Isaac Sim. A remote runner needs the job "
                                     "interface of #269 and the user's approval per artifact")
    timeout_s: float = Field(default=600, gt=0, le=3600)
    steps: int = Field(default=240, ge=1, le=10000)


# Export ----------------------------------------------------------------------------------------


def joint_groups(model, drives: dict[str, Drive]) -> tuple[dict[str, str], list[Diagnostic]]:
    """Which group drives each joint, and what is wrong with the groups: a pattern that matches
    nothing, a joint in two groups, a moving joint in none, a driven joint without effort."""
    active = [j for j in model.joints if j.type in ACTIVE and j.mimic is None]
    names = [j.name for j in model.joints]
    owner: dict[str, str] = {}
    problems: list[Diagnostic] = []
    for group, drive in sorted(drives.items()):
        for pattern in drive.joints:
            matched = [n for n in names if re.fullmatch(pattern, n)]
            if not matched:
                problems.append(Diagnostic(
                    code="TARGET_DRIVE_UNMATCHED", path=f"options.drives.{group}.joints",
                    entity=group, observed=pattern, expected=names[:20],
                    message=f"{pattern!r} of group {group} matches no joint of the model",
                    next_action="Correct the expression; it must match whole joint names."))
            for name in matched:
                joint = model.joint(name)
                if joint.type not in ACTIVE or joint.mimic is not None:
                    problems.append(Diagnostic(
                        code="TARGET_DRIVE_NOT_ACTIVE", entity=name, observed=joint.type,
                        path=f"options.drives.{group}.joints",
                        message=f"{name} is {'a mimic follower' if joint.mimic else joint.type}"
                                " and cannot be driven",
                        next_action="Leave it out of the group."))
                    continue
                if owner.get(name, group) != group:
                    problems.append(Diagnostic(
                        code="TARGET_DRIVE_OVERLAP", entity=name, path=f"options.drives.{group}",
                        observed=[owner[name], group],
                        message=f"{name} is in groups {owner[name]} and {group}",
                        next_action="Put each joint in one group only."))
                    continue
                owner[name] = group
                if drive.mode != "passive" and drive.max_force is None and (
                        joint.limit is None or joint.limit.effort in (None, 0)):
                    problems.append(Diagnostic(
                        code="TARGET_DRIVE_EFFORT_UNKNOWN", entity=name,
                        path=f"options.drives.{group}.max_force",
                        message=f"{name} has no effort limit and group {group} gives no "
                                "max_force",
                        next_action="Give max_force for the group."))
    for joint in active:
        if joint.name not in owner:
            problems.append(Diagnostic(
                code="TARGET_DRIVE_MISSING", entity=joint.name, path="options.drives",
                message=f"the moving joint {joint.name} is in no drive group",
                next_action="Add it to a group, with mode passive if it is not driven."))
    return owner, problems


def drive_record(model, drives: dict[str, Drive], owner: dict[str, str]) -> dict[str, dict]:
    """Per joint, the drive as authored: USD units beside the SI units it came from."""
    found = {}
    for name, group in sorted(owner.items()):
        drive, joint = drives[group], model.joint(name)
        angular = joint.type in ("revolute", "continuous")
        scale = DEG if angular else 1.0  # USD angular drives are per degree
        max_force = drive.max_force if drive.max_force is not None else (
            joint.limit.effort if joint.limit else None)
        found[name] = {
            "group": group, "mode": drive.mode, "kind": "angular" if angular else "linear",
            "si": {"stiffness": drive.stiffness, "damping": drive.damping,
                   "max_force": max_force if drive.mode != "passive" else None},
            "usd": None if drive.mode == "passive" else {
                "stiffness": (drive.stiffness or 0.0) * scale if drive.mode == "position" else 0.0,
                "damping": (drive.damping or 0.0) * scale,
                "maxForce": max_force},
        }
    return found


def reference_vectors(model) -> list[dict[str, float]]:
    """Zero, and two vectors inside the limits of every source joint; mimics follow."""
    vectors: list[dict[str, float]] = [{}]
    for fraction in (0.25, -0.4):
        vector = {}
        for joint in model.joints:
            if joint.type not in ACTIVE or joint.mimic is not None:
                continue
            lower = joint.limit.lower if joint.limit and joint.limit.lower is not None else -1.0
            upper = joint.limit.upper if joint.limit and joint.limit.upper is not None else 1.0
            middle, half = (lower + upper) / 2, (upper - lower) / 2
            vector[joint.name] = round(middle + fraction * half, 6)
        vectors.append(vector)
    return vectors


def reference_poses(urdf: str, model, root_link: str) -> dict[str, Any]:
    """Each link relative to the root link, from the URDF, at the reference vectors."""
    from rdsa.export.kinematics import joints_of, link_pose

    joints = joints_of(urdf)
    links = [link.name for link in model.links if link.name != model.root]
    cases = []
    for vector in reference_vectors(model):
        poses = {link: link_pose(joints, link, vector, base=root_link).as_dict()
                 for link in links if _below(joints, link, root_link)}
        cases.append({"joints": vector, "poses": poses})
    return {"schema": POSES_SCHEMA, "base": root_link, "unit": {"position": "m"},
            "source": "URDF of the model, rdsa.export.kinematics", "cases": cases}


def _below(joints, link: str, base: str) -> bool:
    while link != base:
        if link not in joints:
            return False
        link = joints[link].parent
    return True


def _usd_stage(job: ExportJob, destination: Path) -> ExportOutput:
    try:
        from rdsa.targets.simulators import UsdOptions, export_usd  # #255
    except ImportError as error:
        raise DiagnosticError([Diagnostic(
            code="TARGET_DEPENDENCY_MISSING", category="environment", entity="usd_stage",
            message="the articulated USD stage of usd_stage (#255) is not in this RDSA",
            next_action="Update RDSA to a version with the usd_stage target.")]) from error
    options = UsdOptions.model_validate({"profile": "articulated",
                                         "root": job.options.root})  # type: ignore[attr-defined]
    return export_usd(ExportJob(model=job.model, options=options, destination=destination,
                                source=job.source))


def find_stage(path: Path) -> Path:
    """The folder with names.json: path itself, or the one folder in it that has it."""
    if (path / "names.json").is_file():
        return path
    found = [c for c in path.iterdir() if (c / "names.json").is_file()] if path.is_dir() else []
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=path.name,
            message="no single folder with names.json of a USD stage here",
            next_action="Give the folder that usd_stage or isaac_sim_usd wrote.")])
    return found[0]


def export_isaac(job: ExportJob) -> ExportOutput:
    options: IsaacOptions = job.options  # type: ignore[assignment]
    owner, problems = joint_groups(job.model, options.drives)
    if problems:
        raise DiagnosticError(problems)
    base = _usd_stage(job, job.destination)
    folder = find_stage(job.destination)
    names = json.loads((folder / "names.json").read_text(encoding="utf-8"))
    record = author_isaac_layer(folder, names, job.model, options, owner)
    urdf = getattr(job.source, "urdf", None)
    files = list(base.files)
    prefix = folder.relative_to(job.destination).as_posix()
    prefix = "" if prefix == "." else prefix + "/"
    if urdf:
        poses = reference_poses(urdf, job.model, record["root_link"])
        (folder / "reference_poses.json").write_text(json.dumps(poses, indent=1) + "\n",
                                                    encoding="utf-8")
        files.append(prefix + "reference_poses.json")
    files += [prefix + record["layer"], prefix + "isaac.json"]
    losses = list(base.losses) + [Loss(
        kind="unchecked", feature="joint.mimic", count=len(record["mimics"]),
        source_entities=tuple(record["mimics"]), target_entity="PhysxMimicJointAPI",
        detail="authored; unverified until a runtime run")] if record["mimics"] else list(
        base.losses)
    return ExportOutput(
        files=tuple(sorted(set(files))), entry=prefix + record["layer"], losses=tuple(losses),
        assumptions=tuple(base.assumptions) + (
            f"Written for Isaac Sim {ISAAC_SIM_VERSION}; EXPERIMENTAL until a runtime "
            "verification of this target has passed on a real Isaac Sim.",
            "Drive gains are the caller's, converted from SI to the per-degree units of USD "
            "angular drives; isaac.json keeps both.",
        ) + (() if urdf else ("No URDF came with the model: there are no reference poses, "
                              "so a runtime run can only report, not compare.",)))


def author_isaac_layer(folder: Path, names: dict, model, options: IsaacOptions,
                       owner: dict[str, str]) -> dict[str, Any]:
    """Write <stage>.isaac.usda over the stage of usd_stage, and isaac.json beside it."""
    from pxr import Sdf, Usd, UsdPhysics

    if names.get("schema") != NAMES_SCHEMA:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_SCHEMA_UNKNOWN", entity="names.json", expected=NAMES_SCHEMA,
            observed=names.get("schema"), message="names.json is not a usd_stage name map")])
    root_layer = _root_layer(folder, names)
    layer_name = Path(root_layer).stem + ".isaac.usda"
    layer = Sdf.Layer.CreateNew(str(folder / layer_name))
    layer.subLayerPaths.append("./" + root_layer)
    # Isaac Sim reads units, up axis and default prim from the layer it opens: this one.
    base = Sdf.Layer.FindOrOpen(str(folder / root_layer))
    for key in ("metersPerUnit", "upAxis", "kilogramsPerUnit"):
        if base.pseudoRoot.HasInfo(key):
            layer.pseudoRoot.SetInfo(key, base.pseudoRoot.GetInfo(key))
    if base.defaultPrim:
        layer.defaultPrim = base.defaultPrim
    stage = Usd.Stage.Open(layer)
    stage.SetEditTarget(Usd.EditTarget(layer))
    drives = drive_record(model, options.drives, owner)
    for name, drive in drives.items():
        if drive["usd"] is None:
            continue
        prim = stage.GetPrimAtPath(names["joints"][name]["prim"])
        api = UsdPhysics.DriveAPI.Apply(prim, drive["kind"])
        api.CreateTypeAttr("force")
        api.CreateStiffnessAttr(drive["usd"]["stiffness"])
        api.CreateDampingAttr(drive["usd"]["damping"])
        if drive["usd"]["maxForce"] is not None:
            api.CreateMaxForceAttr(drive["usd"]["maxForce"])
    mimics = []
    for name, joint in sorted(names["joints"].items()):
        mimic = joint.get("mimic")
        if not mimic or not joint.get("prim"):
            continue
        prim = stage.GetPrimAtPath(joint["prim"])
        # As the Isaac Sim URDF importer writes it (isaac-sim/urdf-importer-extension,
        # UrdfImporter.cpp configureMimicAPI): the instance is rotX/rotY/rotZ for revolute and
        # prismatic joints alike, gearing = -multiplier (PhysX: q + gearing q_ref + offset = 0),
        # offset = the URDF offset unchanged, in rad or m. naturalFrequency and dampingRatio
        # stay unauthored: the schema's hard constraint, no made-up compliance.
        axis = "rot" + (joint.get("axis_token") or "X")
        prim.AddAppliedSchema(f"PhysxMimicJointAPI:{axis}")
        prim.CreateRelationship(f"physxMimicJoint:{axis}:referenceJoint").SetTargets(
            [Sdf.Path(names["joints"][mimic["joint"]]["prim"])])
        prim.CreateAttribute(f"physxMimicJoint:{axis}:gearing", Sdf.ValueTypeNames.Float).Set(
            -float(mimic.get("multiplier", 1.0)))
        prim.CreateAttribute(f"physxMimicJoint:{axis}:offset", Sdf.ValueTypeNames.Float).Set(
            float(mimic.get("offset", 0.0)))
        mimics.append(name)
    layer.Save()
    attachment = _attachment(names)
    record = {
        "schema": ISAAC_SCHEMA, "experimental": True,
        "versions": {"isaac_sim": ISAAC_SIM_VERSION, "isaac_lab": ISAAC_LAB_VERSION},
        "layer": layer_name, "base_layer": root_layer,
        "authoring": "rdsa: usd_stage (UsdPhysics) + this layer; not the Isaac URDF importer",
        "articulation_root": names["articulation_root"],
        "root_link": _root_link(names),
        "root_attachment": attachment,
        "drives": drives, "mimics": mimics,
        "joints": {n: j.get("prim") for n, j in sorted(names["joints"].items())},
        "links": link_prims(names),
        "collision_approximations": names.get("collision_approximations", {}),
        "runner": options.runner, "steps": options.steps, "timeout_s": options.timeout_s,
    }
    (folder / "isaac.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n",
                                       encoding="utf-8")
    return record


def _root_layer(folder: Path, names: dict) -> str:
    if names.get("stage"):
        return str(names["stage"])
    found = [p.name for p in folder.glob("*.usda")
             if p.name not in ("geometry.usda", "physics.usda") and ".isaac." not in p.name]
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=folder.name, observed=found,
            message="no single root layer beside names.json")])
    return found[0]


def _attachment(names: dict) -> dict[str, Any]:
    found = names.get("root_attachment")
    if isinstance(found, str):
        return {"kind": found, "joint": names.get("world_joint")}
    return dict(found or {"kind": "floating"})


def link_prims(names: dict) -> dict[str, str]:
    """Link name -> prim path. usd_stage writes {"prim", "kind"} per link; a plain path is
    accepted too."""
    return {link: entry["prim"] if isinstance(entry, dict) else entry
            for link, entry in names["links"].items()
            if (entry["prim"] if isinstance(entry, dict) else entry)}


def _root_link(names: dict) -> str:
    links = link_prims(names)
    given = names.get("root_link")
    if given:  # a link name, or the prim path of the topmost body (usd_stage writes this)
        if given in links:
            return str(given)
        found = [link for link, prim in links.items() if prim == given]
        if found:
            return found[0]
    root = names["articulation_root"]
    for link, prim in links.items():
        if prim == root:
            return link
    # The root API may sit on the default prim above the bodies: the first body then.
    bodies = sorted(links.items(), key=lambda item: item[1].count("/"))
    return bodies[0][0]


# Verification ---------------------------------------------------------------------------------


def stage_check(folder: Path) -> Check:
    """The CPU check of the composed stage. Says nothing about Isaac Sim itself."""
    try:
        from pxr import Usd, UsdPhysics, UsdUtils
    except ImportError:
        return Check(id="isaac_stage", status="not_run", summary="usd-core is not installed",
                     diagnostics=(Diagnostic(
                         code="RUNTIME_USD_MISSING", category="environment",
                         message="the stage check needs usd-core",
                         next_action="pip install usd-core"),))
    problems: list[Diagnostic] = []

    def fail(code: str, message: str, **more) -> None:
        problems.append(Diagnostic(code=code, message=message, **more))

    record_path = folder / "isaac.json"
    if not record_path.is_file():
        return Check(id="isaac_stage", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity="isaac.json",
            message="isaac.json is not beside the stage"),))
    record = json.loads(record_path.read_text(encoding="utf-8"))
    layer = folder / record["layer"]
    if not layer.is_file():
        fail("ARTIFACT_NOT_FOUND", f"{record['layer']} is missing", entity=record["layer"])
        return Check(id="isaac_stage", status="fail", diagnostics=tuple(problems))
    _, assets, unresolved = UsdUtils.ComputeAllDependencies(str(layer))
    for path in unresolved:
        fail("ARTIFACT_REFERENCE_UNRESOLVED", f"{path} does not resolve from the stage folder",
             entity=str(path), next_action="Deliver the file, or export again.")
    stage = Usd.Stage.Open(str(layer))
    if stage is None:
        fail("ARTIFACT_STAGE_UNREADABLE", f"{record['layer']} does not open")
        return Check(id="isaac_stage", status="fail", diagnostics=tuple(problems))
    if abs(stage.GetMetadata("metersPerUnit") - 1.0) > 1e-12 or stage.GetMetadata(
            "upAxis") != "Z":
        fail("ARTIFACT_STAGE_UNITS", "the stage is not in metres with Z up",
             expected={"metersPerUnit": 1.0, "upAxis": "Z"},
             observed={"metersPerUnit": stage.GetMetadata("metersPerUnit"),
                       "upAxis": stage.GetMetadata("upAxis")})
    roots = [p for p in stage.Traverse() if p.HasAPI(UsdPhysics.ArticulationRootAPI)]
    if [str(p.GetPath()) for p in roots] != [record["articulation_root"]]:
        fail("ARTIFACT_ARTICULATION_ROOT", "there must be exactly the one articulation root "
             "that isaac.json names", expected=[record["articulation_root"]],
             observed=[str(p.GetPath()) for p in roots])
    root_body = record["links"].get(record["root_link"])
    world_joints = []
    for prim in stage.Traverse():
        if not prim.IsA(UsdPhysics.Joint):
            continue
        joint = UsdPhysics.Joint(prim)
        body0, body1 = joint.GetBody0Rel().GetTargets(), joint.GetBody1Rel().GetTargets()
        if not body0 or not body1:
            world_joints.append((prim, [str(t) for t in body0 + body1]))
    attachment = record["root_attachment"]
    if attachment["kind"] == "fixed":
        fixed = [p for p, bodies in world_joints if p.IsA(UsdPhysics.FixedJoint)
                 and bodies == [root_body] and not _excluded(p)]
        if len(fixed) != 1:
            fail("ARTIFACT_ROOT_CONSTRAINT_MISSING",
                 f"a fixed base needs one fixed joint from the world to {root_body}",
                 entity=root_body, observed=[str(p.GetPath()) for p, _ in world_joints],
                 next_action="Export again with root=fixed; without it the robot falls.")
    elif world_joints:
        fail("ARTIFACT_ROOT_CONSTRAINT_UNEXPECTED", "a floating base has a joint to the world",
             observed=[str(p.GetPath()) for p, _ in world_joints])
    types = {"revolute": UsdPhysics.RevoluteJoint, "continuous": UsdPhysics.RevoluteJoint,
             "prismatic": UsdPhysics.PrismaticJoint, "fixed": UsdPhysics.FixedJoint}
    names = json.loads((folder / "names.json").read_text(encoding="utf-8"))
    for name, joint in sorted(names["joints"].items()):
        if not joint.get("prim"):
            continue  # merged into a body by usd_stage
        prim = stage.GetPrimAtPath(joint["prim"])
        want = types.get(joint["type"])
        if not prim.IsValid():
            fail("JOINT_PRIM_MISSING", f"the prim of {name} is not in the stage", entity=name,
                 expected=joint["prim"])
        elif want is not None and not prim.IsA(want):
            fail("JOINT_PRIM_TYPE", f"{name} is {prim.GetTypeName()}, not {joint['type']}",
                 entity=name, expected=joint["type"], observed=prim.GetTypeName())
    for name, drive in record["drives"].items():
        prim = stage.GetPrimAtPath(record["joints"][name] or "/")
        authored = prim.HasAPI(UsdPhysics.DriveAPI, drive["kind"])
        if (drive["usd"] is None) == authored:
            fail("JOINT_DRIVE_MISMATCH", f"the drive of {name} is not the one recorded",
                 entity=name, expected=drive["usd"], observed="authored" if authored else None)
        elif authored:
            api = UsdPhysics.DriveAPI(prim, drive["kind"])
            for key, attr in (("stiffness", api.GetStiffnessAttr()),
                              ("damping", api.GetDampingAttr())):
                if not math.isclose(attr.Get(), drive["usd"][key], rel_tol=1e-6, abs_tol=1e-9):
                    fail("JOINT_DRIVE_MISMATCH", f"{key} of {name} differs from isaac.json",
                         entity=name, expected=drive["usd"][key], observed=attr.Get())
    summary = (f"{len(names['joints'])} joints, {len(record['drives'])} drives, "
               f"{len(assets)} assets, root {attachment['kind']}; CPU stage check only, "
               "not an Isaac Sim result")
    return Check(id="isaac_stage", status="fail" if problems else "pass", summary=summary,
                 diagnostics=tuple(problems))


def _excluded(prim) -> bool:
    attr = prim.GetAttribute("physics:excludeFromArticulation")
    return bool(attr and attr.Get())


def isaac_verify(path: Path, level: str, options: Options) -> list[Check]:
    if level not in LEVELS:
        raise ValueError(f"no level {level}: one of {', '.join(LEVELS)}")
    folder = find_stage(path)
    checks = [stage_check(folder)]
    if level == "runtime":
        from rdsa.verify.isaac import runtime_check

        if checks[0].status != "pass":
            checks.append(Check(id="isaac_runtime", status="not_run",
                                summary="the stage check did not pass"))
        else:
            checks.append(runtime_check(folder, options))  # type: ignore[arg-type]
    return checks


def isaac_probe(level: str) -> Probe:
    from rdsa.verify.isaac import probe

    return probe(level)


def isaac_runtimes() -> tuple[Runtime, ...]:
    from rdsa.verify.isaac import probe

    return probe("runtime").runtimes


def usd_probe() -> Probe:
    try:
        import pxr  # noqa: F401
    except ImportError:
        return Probe(available=False, missing=(Diagnostic(
            code="RUNTIME_USD_MISSING", category="environment",
            message="writing USD needs usd-core", next_action="pip install usd-core"),))
    try:
        import rdsa.targets.simulators  # noqa: F401
    except ImportError:
        return Probe(available=False, missing=(Diagnostic(
            code="RUNTIME_USD_TARGET_MISSING", category="environment",
            message="the usd_stage target (#255) is not in this RDSA"),))
    return Probe(available=True)


def isaac_sim_usd() -> Target:
    return Target(
        id="isaac_sim_usd", format="OpenUSD for Isaac Sim",
        title="Isaac Sim articulation (experimental)", version="rdsa.isaac-sim/1",
        target_version=ISAAC_SIM_VERSION, options=IsaacOptions, support=SUPPORT,
        export=export_isaac, probe=usd_probe,
        verifier=Verifier(levels=LEVELS, verify=isaac_verify, probe=isaac_probe,
                          runtime=isaac_runtimes),
        notes=NOTES, sources=ANY_SOURCE)  # usd_stage copies every mesh it needs
