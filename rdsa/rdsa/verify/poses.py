"""Compare the poses of a simulator model with those of its URDF over a fixed set of joint
vectors (#253, #255).

A runtime gives a pose function, values -> {link: Pose}, and this compares it with
rdsa.export.kinematics.link_pose of the reference URDF delivered beside the model. The shared
verifier of #252 (rdsa.verify.parity) will replace ``compare``; the pose functions stay.

The joint vectors are deterministic and inside the limits: all joints at zero, each independent
joint alone, and one with all of them moved. Mimic joints follow their joint, in the reference
as in the runtime, so they are never set on their own.
"""
from __future__ import annotations

import math
from collections.abc import Callable

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.export.kinematics import (
    ANGLE_RAD,
    POSITION_M,
    Joint,
    Pose,
    angle_between,
    joints_of,
    link_pose,
)

PoseFunction = Callable[[dict[str, float]], dict[str, Pose]]
MOVING = ("revolute", "continuous", "prismatic")


def _value(joint: Joint, limits: tuple[float | None, float | None], sign: int) -> float:
    lower, upper = limits
    want = 0.4 * sign if joint.type != "prismatic" else 0.02 * sign
    if lower is not None and upper is not None and upper > lower:
        low, high = lower + 0.1 * (upper - lower), upper - 0.1 * (upper - lower)
        if not low <= want <= high:
            want = low + (0.6 if sign > 0 else 0.3) * (high - low)
    return want


def joint_vectors(urdf: str) -> dict[str, dict[str, float]]:
    """Named joint vectors: zero, one per independent moving joint, and combined."""
    import xml.etree.ElementTree as ET

    limits: dict[str, tuple[float | None, float | None]] = {}
    for node in ET.fromstring(urdf).findall("joint"):
        limit = node.find("limit")
        if limit is not None and node.get("type") != "continuous":
            low, high = limit.get("lower"), limit.get("upper")
            limits[node.get("name") or ""] = (float(low) if low is not None else None,
                                              float(high) if high is not None else None)
    moving = [j for j in joints_of(urdf).values() if j.type in MOVING and j.mimic is None]
    vectors: dict[str, dict[str, float]] = {"zero": {}}
    for joint in moving:
        vectors[f"only_{joint.name}"] = {joint.name: _value(joint,
                                                             limits.get(joint.name, (None,) * 2),
                                                             1)}
    if moving:
        vectors["combined"] = {joint.name: _value(joint, limits.get(joint.name, (None,) * 2),
                                                  1 if i % 2 == 0 else -1)
                               for i, joint in enumerate(moving)}
    return vectors


def links(urdf: str) -> list[str]:
    joints = joints_of(urdf)
    found = set(joints) | {joint.parent for joint in joints.values()}
    return sorted(found)


def compare(urdf: str, poses: PoseFunction | None, *, runtime: str,
            vectors: dict[str, dict[str, float]] | None = None, frames: list[str] | None = None,
            position_m: float = POSITION_M, angle_rad: float = ANGLE_RAD,
            check_id: str = "poses") -> tuple[Check, list[dict]]:
    """One check over every vector and frame, and a row per vector: its worst frame."""
    if poses is None:
        return Check(id=check_id, status="not_run",
                     summary=f"{runtime} did not run, so no pose was compared"), []
    vectors = vectors if vectors is not None else joint_vectors(urdf)
    frames = frames or links(urdf)
    joints = joints_of(urdf)
    diagnostics: list[Diagnostic] = []
    rows: list[dict] = []
    for name, values in vectors.items():
        try:
            got = poses(values)
        except Exception as error:  # a runtime that breaks cannot pass
            return Check(id=check_id, status="fail", summary=f"{runtime} failed at {name}",
                         diagnostics=(Diagnostic(
                             code="RUNTIME_POSE_FAILED", entity=name, category="artifact",
                             message=f"{runtime} could not give poses at {name}: "
                                     f"{type(error).__name__}: {error}"),)), rows
        worst: dict = {"vector": name, "joints": values, "position_m": 0.0,
                       "angle_rad": 0.0, "frame": None}
        for frame in frames:
            want = link_pose(joints, frame, values)
            have = got.get(frame)
            if have is None:
                diagnostics.append(Diagnostic(
                    code="FRAME_MISSING", entity=frame, category="artifact",
                    evidence=runtime, observed=name,
                    message=f"{frame} is not in the {runtime} model",
                    next_action="Map the frame, or export it as a body of its own."))
                continue
            off = math.dist(want.xyz, have.xyz)
            turn = angle_between(want.quat, have.quat)
            if max(off / position_m, turn / angle_rad) > max(
                    worst["position_m"] / position_m, worst["angle_rad"] / angle_rad):
                worst |= {"position_m": off, "angle_rad": turn, "frame": frame}
            if off > position_m or turn > angle_rad:
                diagnostics.append(Diagnostic(
                    code="FRAME_POSITION_MISMATCH" if off > position_m
                    else "FRAME_ORIENTATION_MISMATCH",
                    entity=frame, category="artifact", evidence=f"{runtime} at {name}",
                    unit="m" if off > position_m else "rad",
                    expected={"xyz": list(want.xyz), "quat": list(want.quat)},
                    observed={"xyz": list(have.xyz), "quat": list(have.quat), "joints": values},
                    message=f"in {runtime} at {name}, {frame} is {off:.6f} m and "
                            f"{turn:.6f} rad from the URDF (tolerance {position_m} m, "
                            f"{angle_rad} rad)",
                    next_action="Compare the joints and fixed transforms on the way to it."))
        rows.append(worst)
    largest = (max((r["position_m"] for r in rows), default=0.0),
               max((r["angle_rad"] for r in rows), default=0.0))
    summary = (f"{runtime}: {len(vectors)} joint vectors x {len(frames)} frames, largest error "
               f"{largest[0]:.2e} m and {largest[1]:.2e} rad, tolerance {position_m} m and "
               f"{angle_rad} rad")
    return Check(id=check_id, status="fail" if diagnostics else "pass", summary=summary,
                 diagnostics=tuple(diagnostics[:50])), rows
