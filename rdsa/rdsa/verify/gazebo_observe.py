"""Gazebo as a runtime of the paired gate (#316, #495): load the exported SDF model in a fresh,
headless Gazebo Harmonic world and read every link and frame at the oracle's joint vectors.

The run is rdsa.verify.gazebo_model's (#254): a scratch folder that holds only the model, found
through GZ_SIM_RESOURCE_PATH, in its own process with a time limit. Only the oracle's independent
joints are given; each mimic joint takes its value from the <mimic> of the loaded model, so a
lost coupling shows. Types, limits and couplings are read from the model Gazebo loaded, not from
the export's manifest. Recorded beside the checks, never required: #254's comparison with the
URDF the SDF was written from, which a mistake in the common source passes.

Gazebo joins the gate only when asked for (tests/runtime_gate/run_gate.py --with gazebo); it is
then required like TF and MuJoCo. Without Gazebo its checks are not_run, never a pass.
"""
from __future__ import annotations

import json
from pathlib import Path

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.evidence import identify

from . import gazebo_model
from .runtime_gate import JointLimit, Observation, Oracle, not_run

# SDF joint types as sdformat's Python bindings name them, and their URDF names.
TYPES = {"revolute": "revolute", "prismatic": "prismatic", "continuous": "continuous",
         "fixed": "fixed", "ball": "ball", "revolute2": "revolute2", "screw": "screw",
         "universal": "universal"}
UNBOUNDED = 1e15  # SDF writes an unlimited revolute joint as +-1e16


def observe(folder: Path, oracle: Oracle, *, timeout_s: float = gazebo_model.TIMEOUT_S
            ) -> Observation:
    versions = gazebo_model.runtime()
    absent = gazebo_model.missing()
    if absent:
        return not_run("gazebo", "Gazebo Harmonic is not installed here", versions,
                       absent[0].next_action)
    artifact = identify(folder)
    model = gazebo_model.folder_of(folder)
    manifest = json.loads((model / "gazebo.json").read_text())
    requested = [{"label": case.label, "values": dict(case.joints)} for case in oracle.cases]
    result, log, problem = gazebo_model.run(model, manifest["name"], requested, None,
                                            timeout_s=timeout_s, steps=1)
    loaded = result.get("inventory", {}) if result else {}
    if result is None or not loaded.get("links"):
        errors = list(loaded.get("errors") or []) or [problem or "Gazebo loaded no link"]
        tail = " | ".join(log.strip().splitlines()[-3:])
        return Observation(runtime="gazebo", versions=versions, artifact=artifact, poses=None,
                           failed=True, diagnostics=(Diagnostic(
                               code="SDF_LOAD_FAILED", category="artifact",
                               entity=manifest["name"],
                               message=(f"{errors[0]}" + (f" ({tail})" if tail else ""))[:400]),))
    rows = result.get("kinematics", {}).get("rows", [])
    for row, asked in zip(rows, requested, strict=False):
        row["values"] = asked["values"]
    poses = gazebo_model.pose_function(result)
    observed = {}
    for case in oracle.cases:
        try:
            observed[case.label] = poses(dict(case.joints))
        except LookupError:
            observed[case.label] = {}
    limits = {}
    for name, joint in loaded.get("joints", {}).items():
        kind = TYPES.get(joint.get("type", ""), joint.get("type", ""))
        low, high = joint.get("lower"), joint.get("upper")
        if kind == "revolute" and (low is None or high is None or
                                   (abs(low) > UNBOUNDED and abs(high) > UNBOUNDED)):
            kind, low, high = "continuous", None, None
        mimic = (joint.get("mimic") or {}).get("joint")
        limits[name] = JointLimit(type=kind, lower=low, upper=high, mimic=mimic or None)
    extra: tuple = ()
    reference = manifest.get("reference")
    if reference and (model / reference).is_file():
        from .parity import compare_runtime

        agreement = compare_runtime((model / reference).read_text(encoding="utf-8"),
                                    "gazebo", poses, vectors=_vectors(oracle),
                                    check_id="gazebo.export_parity")
        extra += (agreement.check,)
    diagnostics = tuple(Diagnostic(code="SDF_LOAD_WARNING", severity="warning",
                                   category="artifact", entity=manifest["name"],
                                   message=str(e)[:400]) for e in loaded.get("errors") or [])
    return Observation(runtime="gazebo", versions=versions, artifact=artifact, poses=observed,
                       limits=limits, diagnostics=diagnostics, extra=extra)


def _vectors(oracle: Oracle) -> list:
    from .parity import Vector

    return [Vector(label=case.label, values=dict(case.joints)) for case in oracle.cases]
