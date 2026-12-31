"""Verify a MuJoCo export from its own files, in a fresh folder (#253).

Levels:
- ``compile``: copy the folder somewhere else, load it with MuJoCo, and find every link, joint
  and mimic constraint of mujoco.json in the compiled model;
- ``kinematics``: and compare body poses with the reference URDF over the joint vectors of
  rdsa.verify.poses; mimic joints are set from the compiled equality constraints, so a lost or
  wrong coupling shows;
- ``simulation``: and step the passive model from rest for a bounded time, checking that the
  state stays finite and that a fixed root stays where it is (a floating root may move).

MuJoCo is optional (rdsa/requirements-sim.txt). Without it every check is not_run.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
from pathlib import Path

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.evidence import Runtime
from rdsa.export.kinematics import Pose

from .poses import compare

LEVELS: dict[str, tuple[str, ...]] = {
    "compile": ("mjcf_files", "mjcf_compile", "mjcf_mapping"),
    "kinematics": ("mjcf_files", "mjcf_compile", "mjcf_mapping", "mjcf_poses"),
    "simulation": ("mjcf_files", "mjcf_compile", "mjcf_mapping", "mjcf_poses",
                   "mjcf_simulation"),
}
STEPS = 500  # 1 s at the timestep of the export


def runtime() -> tuple[Runtime, ...]:
    try:
        import mujoco
    except ImportError:
        return (Runtime(name="mujoco", version=None, detail="pip install mujoco"),)
    return (Runtime(name="mujoco", version=mujoco.__version__),)


def missing() -> list[Diagnostic]:
    if runtime()[0].version is None:
        return [Diagnostic(code="RUNTIME_MISSING", entity="mujoco", category="environment",
                           message="MuJoCo is not installed here",
                           next_action="pip install -r rdsa/requirements-sim.txt")]
    return []


def folder_of(path: Path) -> Path:
    if (path / "mujoco.json").is_file():
        return path
    found = [child for child in path.iterdir() if (child / "mujoco.json").is_file()] \
        if path.is_dir() else []
    return found[0] if len(found) == 1 else path


def pose_function(model, data):
    """values -> {body name: Pose}, mimic joints set from the model's equality constraints."""
    import mujoco

    def poses(values: dict[str, float]) -> dict[str, Pose]:
        mujoco.mj_resetData(model, data)
        for name, value in values.items():
            joint = model.joint(name)
            data.qpos[model.jnt_qposadr[joint.id]] = value
        for _ in range(int(model.neq)):  # a chain of mimics settles in neq passes
            for eq in range(model.neq):
                if model.eq_type[eq] != mujoco.mjtEq.mjEQ_JOINT:
                    continue
                first, second = model.eq_obj1id[eq], model.eq_obj2id[eq]
                coefficients = model.eq_data[eq][:5]
                source = data.qpos[model.jnt_qposadr[second]] if second >= 0 else 0.0
                data.qpos[model.jnt_qposadr[first]] = sum(
                    c * source ** i for i, c in enumerate(coefficients))
        mujoco.mj_kinematics(model, data)
        found = {}
        for body in range(model.nbody):
            name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_BODY, body)
            if name:
                w, x, y, z = (float(v) for v in data.xquat[body])
                px, py, pz = (float(v) for v in data.xpos[body])
                found[name] = Pose((px, py, pz), (x, y, z, w))
        return found

    return poses


def verify(path: Path, level: str = "simulation", *,
           position_m: float | None = None, angle_rad: float | None = None) -> list[Check]:
    if level not in LEVELS:
        raise ValueError(f"a MuJoCo model has the levels {', '.join(LEVELS)}")
    wanted = LEVELS[level]
    absent = missing()
    if absent:
        return [Check(id=check, status="not_run", summary="MuJoCo is not installed",
                      diagnostics=tuple(absent)) for check in wanted]
    import mujoco

    checks: list[Check] = []
    folder = folder_of(path)
    manifest_file = folder / "mujoco.json"
    if not manifest_file.is_file():
        return [Check(id="mjcf_files", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=folder.name, category="artifact",
            message="no mujoco.json here", next_action="Give the folder of the export."),))]
    manifest = json.loads(manifest_file.read_text())
    with tempfile.TemporaryDirectory(prefix="rdsa-mujoco-") as fresh:
        moved = Path(fresh) / "moved here"
        shutil.copytree(folder, moved)
        xml = moved / manifest["model"]
        text = xml.read_text(encoding="utf-8")
        outside = [word for word in ("package://", "file://", str(folder.resolve()))
                   if word in text]
        checks.append(Check(
            id="mjcf_files", status="fail" if outside else "pass",
            summary="the model names only files beside it" if not outside else "",
            diagnostics=tuple(Diagnostic(code="ASSET_PATH_NOT_RELATIVE", entity=manifest["model"],
                                         category="artifact", observed=word,
                                         message=f"the model names {word}") for word in outside)))
        try:
            model = mujoco.MjModel.from_xml_path(str(xml))
        except Exception as error:  # MuJoCo names the element and the body
            named = re.search(r"Element name '([^']+)'", str(error))
            checks.append(Check(id="mjcf_compile", status="fail", diagnostics=(Diagnostic(
                code="MJCF_COMPILE_FAILED", category="artifact",
                entity=named.group(1) if named else manifest["model"],
                message=str(error).strip().splitlines()[0][:400],
                observed=str(error).strip()[:2000],
                next_action="Fix the named body or asset: a moving body needs mass and "
                            "inertia, and each mesh must be beside the model."),)))
            return checks + [Check(id=c, status="not_run", summary="the model did not compile")
                             for c in wanted if c not in ("mjcf_files", "mjcf_compile")]
        data = mujoco.MjData(model)
        checks.append(Check(id="mjcf_compile", status="pass", summary=(
            f"MuJoCo {mujoco.__version__} compiled it in a fresh folder: {model.nbody} bodies, "
            f"{model.njnt} joints, {model.neq} equality constraints, {model.ngeom} geoms")))
        checks.append(_mapping(model, manifest))
        if "mjcf_poses" in wanted:
            reference = manifest.get("reference")
            if not reference or not (moved / reference).is_file():
                checks.append(Check(id="mjcf_poses", status="fail", diagnostics=(Diagnostic(
                    code="REFERENCE_MISSING", category="artifact", entity=str(reference),
                    message="the reference URDF is not in the export"),)))
            else:
                tolerances = {k: v for k, v in (("position_m", position_m),
                                                ("angle_rad", angle_rad)) if v is not None}
                check, rows = compare((moved / reference).read_text(),
                    pose_function(model, data), runtime=f"MuJoCo {mujoco.__version__}",
                    check_id="mjcf_poses", **tolerances)  # type: ignore[arg-type]
                checks.append(check.model_copy(update={"summary": check.summary + "; " + "; ".join(
                    f"{r['vector']}: {r['position_m']:.1e} m at {r['frame']}"
                    for r in rows[:3])}))
        if "mjcf_simulation" in wanted:
            checks.append(simulate(model, mujoco.MjData(model), manifest)[0])
    return checks


def _mapping(model, manifest) -> Check:
    import mujoco

    problems = []
    for link, body in manifest["bodies"].items():
        if body != "world" and mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_BODY, body) < 0:
            problems.append(Diagnostic(code="BODY_MISSING", entity=link, category="artifact",
                                       message=f"the link {link} has no body {body}"))
    for joint, entry in manifest["joints"].items():
        if entry.get("mjcf") and mujoco.mj_name2id(
                model, mujoco.mjtObj.mjOBJ_JOINT, entry["mjcf"]) < 0:
            problems.append(Diagnostic(code="JOINT_MISSING", entity=joint, category="artifact",
                                       message=f"the joint {joint} has no MuJoCo joint"))
        mimic = entry.get("mimic")
        if mimic and mujoco.mj_name2id(model, mujoco.mjtObj.mjOBJ_EQUALITY,
                                       mimic["mjcf"]) < 0:
            problems.append(Diagnostic(
                code="MIMIC_MISSING", entity=joint, category="artifact",
                message=f"the coupling of {joint} to {mimic['joint']} is not in the model",
                next_action="A mimic joint needs its equality constraint."))
    mimics = sum(1 for entry in manifest["joints"].values() if entry.get("mimic"))
    return Check(id="mjcf_mapping", status="fail" if problems else "pass",
                 summary=f"{len(manifest['bodies'])} links, {len(manifest['joints'])} joints, "
                         f"{mimics} mimic couplings found", diagnostics=tuple(problems))


def simulate(model, data, manifest, every: int = 100) -> tuple[Check, list[dict]]:
    """The bounded passive run, and a sample of its state every ``every`` steps."""
    import mujoco

    mujoco.mj_resetData(model, data)
    mujoco.mj_forward(model, data)
    start = data.xpos.copy()
    fixed_root = manifest.get("root") == "fixed"
    problems = []
    largest_speed = 0.0
    trace: list[dict] = []
    roots = [body for body in range(1, model.nbody) if model.body_parentid[body] == 0]
    for step in range(STEPS):
        mujoco.mj_step(model, data)
        if (step + 1) % every == 0:
            trace.append({"step": step + 1, "time_s": round(float(data.time), 6),
                          "root_xyz": [round(float(v), 6) for v in data.xpos[roots[0]]]
                          if roots else None,
                          "largest_joint_speed": round(max((abs(float(v)) for v in data.qvel),
                                                           default=0.0), 6)})
        if not (all(map(math.isfinite, data.qpos)) and all(map(math.isfinite, data.qvel))):
            problems.append(Diagnostic(
                code="SIMULATION_NOT_FINITE", category="artifact", observed=step,
                message=f"the state is not finite after {step + 1} steps",
                next_action="Check the inertials and the joint limits."))
            break
        largest_speed = max(largest_speed, max((abs(v) for v in data.qvel), default=0.0))
    warnings = {mujoco.mjtWarning(i).name: int(data.warning[i].number)
                for i in range(len(data.warning)) if data.warning[i].number}
    for name, count in warnings.items():
        problems.append(Diagnostic(code="SIMULATION_WARNING", severity="warning",
                                   category="artifact", entity=name, observed=count,
                                   message=f"MuJoCo warned {name} {count} times"))
    root_moved = 0.0
    for body in roots:
        root_moved = max(root_moved, math.dist(start[body], data.xpos[body]))
    if fixed_root and root_moved > 1e-9:
        problems.append(Diagnostic(code="FIXED_ROOT_MOVED", category="artifact",
                                   observed=root_moved, unit="m",
                                   message=f"the fixed root moved {root_moved:.3g} m"))
    if not fixed_root and root_moved == 0.0:
        problems.append(Diagnostic(code="FLOATING_ROOT_STILL", category="artifact",
                                   message="the floating root did not move under gravity"))
    errors = [p for p in problems if p.severity == "error"]
    return Check(id="mjcf_simulation", status="fail" if errors else "pass", summary=(
        f"{STEPS} steps of {model.opt.timestep} s, passive, from zero with zero velocity: "
        f"largest joint speed {largest_speed:.3g}, root moved {root_moved:.3g} m "
        f"({manifest.get('root')} root). Only a numerical check: nothing is calibrated."),
        diagnostics=tuple(problems)), trace
