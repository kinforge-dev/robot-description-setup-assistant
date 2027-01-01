"""MuJoCo as a runtime of the paired gate (#316): load the exported MJCF from a fresh folder and
evaluate the oracle's joint vectors in the compiled model.

The pose function is rdsa.verify.mujoco_model's (#253): only the oracle's independent joints
are set, and mimic joints follow the model's own equality constraints, so a lost coupling
shows. Limits, types and couplings are read from the compiled model, not from the export's
manifest. Recorded beside the checks, never required: the bounded passive step of #253, and
#252's comparison with the URDF the MJCF was written from (which a mistake in the common source
passes, because both exports carry it).
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.evidence import identify

from . import mujoco_model
from .runtime_gate import JointLimit, Observation, Oracle, not_run

TYPES = {0: "floating", 1: "ball", 2: "prismatic", 3: "revolute"}  # mjtJoint


def observe(folder: Path, oracle: Oracle, *, bounded_step: bool = True) -> Observation:
    versions = mujoco_model.runtime()
    if versions[0].version is None:
        return not_run("mujoco", "MuJoCo is not installed here", versions,
                       "pip install -r rdsa/requirements-sim.txt")
    import mujoco

    # The identity of what the caller gave, the export as it was published, so that it is
    # the digest the export and its reports name (#475); the model is in a folder below it.
    artifact = identify(folder)
    folder = mujoco_model.folder_of(folder)
    manifest = json.loads((folder / "mujoco.json").read_text())
    with tempfile.TemporaryDirectory(prefix="rdsa-gate-mujoco-") as fresh:
        moved = Path(fresh) / "moved here"
        shutil.copytree(folder, moved)
        try:
            model = mujoco.MjModel.from_xml_path(str(moved / manifest["model"]))
        except Exception as error:  # MuJoCo says which element
            return Observation(runtime="mujoco", versions=versions, artifact=artifact,
                               poses=None, failed=True, diagnostics=(Diagnostic(
                                   code="MJCF_COMPILE_FAILED", category="artifact",
                                   entity=manifest["model"],
                                   message=str(error).strip().splitlines()[0][:400]),))
    data = mujoco.MjData(model)
    poses = mujoco_model.pose_function(model, data)
    rename = {name: entry["mjcf"] for name, entry in manifest["joints"].items()
              if entry.get("mjcf")}
    bodies = dict(manifest.get("bodies", {}))
    observed = {}
    for case in oracle.cases:
        found = poses({rename.get(k, k): v for k, v in case.joints.items()})
        # The oracle names links; the manifest says which body holds each.
        observed[case.label] = {link: found[body] for link, body in bodies.items()
                                if body in found} | dict(found)
    back = {mjcf: name for name, mjcf in rename.items()}
    follows: dict[str, str] = {}
    for eq in range(model.neq):
        if model.eq_type[eq] == mujoco.mjtEq.mjEQ_JOINT and model.eq_obj2id[eq] >= 0:
            first = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, model.eq_obj1id[eq])
            second = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, model.eq_obj2id[eq])
            follows[back.get(first, first)] = back.get(second, second)
    limits = {}
    for j in range(model.njnt):
        name = mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, j)
        name = back.get(name, name)
        limited = bool(model.jnt_limited[j])
        kind = TYPES.get(int(model.jnt_type[j]), str(model.jnt_type[j]))
        if kind == "revolute" and not limited:
            kind = "continuous"
        low, high = (float(v) for v in model.jnt_range[j]) if limited else (None, None)
        limits[name] = JointLimit(type=kind, lower=low, upper=high, mimic=follows.get(name))
    extra: tuple = ()
    reference = manifest.get("reference")
    if reference and (folder / reference).is_file():
        # #252 against the URDF the MJCF was written from: two exports of one wrong source
        # agree here, so it is recorded, never required; the oracle decides.
        from .parity import compare_runtime

        agreement = compare_runtime((folder / reference).read_text(encoding="utf-8"),
                                    "mujoco", poses, joints=rename,
                                    check_id="mujoco.export_parity")
        extra += (agreement.check,)
    if bounded_step:
        check, _trace = mujoco_model.simulate(model, mujoco.MjData(model), manifest)
        extra += (check.model_copy(update={"id": "mujoco.bounded_step"}),)
    return Observation(runtime="mujoco", versions=versions, artifact=artifact, poses=observed,
                       limits=limits, extra=extra)
