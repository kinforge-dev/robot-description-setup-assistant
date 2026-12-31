"""Forward kinematics and joint semantics across exported runtimes (#252).

Every runtime adapter (an exported URDF read again, MuJoCo, USD, TF of a launched package) gives
a pose function: joint values in, the pose of each of its frames out. ``compare_runtime`` drives
it through deterministic joint vectors inside the declared limits and compares every frame with
the reference model's own forward kinematics, here, independently of the runtime:

- a reversed axis looks right at zero, so each moving joint is also moved alone, and a frame
  that is wrong only then is reported as a reversed joint where the opposite value matches;
- a wrong fixed transform, such as a spacer 600 mm too short, is localized to the first joint
  below which the frames go wrong;
- a runtime may fuse a fixed link into its parent body: a frame it lacks fails unless the caller
  maps it, and a mapping is accepted only where the reference joins the two by fixed joints, so
  the frame is rebuilt from the reference's own transform, never assumed;
- q and -q are the same rotation; the angle is the shortest turn between them.

The result is geometry only. Contact, friction and dynamics are not compared. A runtime that did
not run (no pose function) gives ``not_run``, and one that raised, or returned a value that is not
finite, cannot give a passing row. ``Parity.as_json()`` is the same for the same inputs.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic
from rdsa.contracts.model import ResolvedModel
from rdsa.export import kinematics as fk
from rdsa.export.kinematics import Joint, Pose

PoseFunction = Callable[[dict[str, float]], Mapping[str, Pose]]

# Per profile, the position (m) and angle (rad) tolerances. A looser one needs a reason measured
# on real output (``justification``); a tighter one needs none.
TOLERANCES: dict[str, tuple[float, float]] = {
    "default": (fk.POSITION_M, fk.ANGLE_RAD),
    "urdf": (fk.POSITION_M, fk.ANGLE_RAD),
    "mujoco": (fk.POSITION_M, fk.ANGLE_RAD),
    "usd": (fk.POSITION_M, fk.ANGLE_RAD),
    "tf": (fk.POSITION_M, fk.ANGLE_RAD),
}
FRACTIONS = (0.37, 0.61, 0.23, 0.79, 0.47, 0.13, 0.89, 0.31)  # of the way to a limit
UNBOUNDED = (1.0, 0.1)  # rad and m, for a joint without both limits
MOVING = ("revolute", "continuous", "prismatic")


@dataclass(frozen=True)
class Fused:
    """The runtime has no frame for this reference link: it merged it into ``into`` (a reference
    link that the runtime does have, named ``runtime`` there if that differs)."""

    into: str
    runtime: str | None = None


@dataclass(frozen=True)
class Vector:
    label: str
    values: dict[str, float]  # independent joints only; mimic joints follow


@dataclass
class Parity:
    runtime: str
    profile: str
    position_m: float
    angle_rad: float
    vectors: list[Vector]
    rows: list[dict[str, Any]]
    check: Check
    mapped: dict[str, str] = field(default_factory=dict)
    justification: str | None = None

    @property
    def status(self) -> CheckStatus:
        return self.check.status

    def worst(self) -> dict[str, Any] | None:
        rows = [r for r in self.rows if r["position_m"] is not None]
        if not rows:
            return None
        far = max(rows, key=lambda r: (r["position_m"], r["vector"], r["frame"]))
        turn = max(rows, key=lambda r: (r["angle_rad"], r["vector"], r["frame"]))
        return {"position_m": far["position_m"], "position_at": [far["vector"], far["frame"]],
                "angle_rad": turn["angle_rad"], "angle_at": [turn["vector"], turn["frame"]]}

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": "rdsa.parity", "version": "1.0", "runtime": self.runtime,
            "profile": self.profile, "scope": "geometry: frame poses only, no contact",
            "tolerance": {"position_m": self.position_m, "angle_rad": self.angle_rad,
                          "justification": self.justification},
            "status": self.check.status,
            "vectors": [{"label": v.label, "values": {k: _r(x) for k, x in
                                                      sorted(v.values.items())}}
                        for v in self.vectors],
            "mapped": dict(sorted(self.mapped.items())),
            "worst": self.worst(), "rows": self.rows,
            "check": self.check.model_dump(mode="json"),
        }

    def as_json(self) -> str:
        return json.dumps(self.as_dict(), sort_keys=True, indent=1) + "\n"


def _r(value: float) -> float:
    return round(value, 12) + 0.0


# The reference ------------------------------------------------------------------------------


def joints_of(reference: str | ResolvedModel | Mapping[str, Joint]) -> dict[str, Joint]:
    """The joints of a URDF or a ResolvedModel by child link, as rdsa.export.kinematics has
    them: the reference is worked out here, never by the runtime."""
    if isinstance(reference, str):
        return fk.joints_of(reference)
    if isinstance(reference, ResolvedModel):
        found = {}
        for joint in reference.joints:
            mimic = joint.mimic
            found[joint.child] = Joint(
                name=joint.name, type=joint.type, parent=joint.parent, child=joint.child,
                xyz=joint.origin.xyz, rpy=joint.origin.rpy,
                axis=joint.axis or (1.0, 0.0, 0.0),
                mimic=(mimic.joint, mimic.multiplier, mimic.offset) if mimic else None)
        return found
    return dict(reference)


def _limits(reference: str | ResolvedModel) -> dict[str, tuple[float | None, float | None]]:
    if isinstance(reference, ResolvedModel):
        return {j.name: ((j.limit.lower, j.limit.upper) if j.limit else (None, None))
                for j in reference.joints}
    import xml.etree.ElementTree as ET

    found: dict[str, tuple[float | None, float | None]] = {}
    for node in ET.fromstring(reference).findall("joint"):
        limit = node.find("limit")
        if limit is None or node.get("type") == "continuous":
            found[node.get("name") or ""] = (None, None)
            continue
        low, high = limit.get("lower"), limit.get("upper")
        found[node.get("name") or ""] = (float(low) if low is not None else None,
                                         float(high) if high is not None else None)
    return found


def joint_vectors(reference: str | ResolvedModel) -> list[Vector]:
    """Neutral, each independent moving joint alone, and all of them together; every value
    inside the declared limits and none at a limit. The same reference gives the same vectors.

    Neutral is 0 where 0 is inside the range, else the middle. Alone, a joint goes a fraction of
    the way from neutral to its farther limit (by joint order, from FRACTIONS), so that a
    reversed axis shows; a joint without both limits goes 1 rad or 0.1 m."""
    joints = sorted((j for j in joints_of(reference).values()
                     if j.type in MOVING and j.mimic is None), key=lambda j: j.name)
    limits = _limits(reference)
    neutral, moved = {}, {}
    for i, joint in enumerate(joints):
        low, high = limits.get(joint.name, (None, None))
        if low is None or high is None:  # continuous, or not given: a fixed reach
            reach = UNBOUNDED[1] if joint.type == "prismatic" else UNBOUNDED[0]
            low, high = -reach, reach
        zero = 0.0 if low <= 0.0 <= high else (low + high) / 2
        far = high if high - zero >= zero - low else low
        step = (far - zero) * FRACTIONS[i % len(FRACTIONS)]
        neutral[joint.name] = zero
        moved[joint.name] = zero + step
    vectors = [Vector("neutral", dict(neutral))]
    for joint in joints:
        vectors.append(Vector(f"only {joint.name}", {**neutral, joint.name: moved[joint.name]}))
    if len(joints) > 1:
        vectors.append(Vector("combined", dict(moved)))
    return vectors


def reference_poses(reference: str | ResolvedModel | Mapping[str, Joint],
                    values: Mapping[str, float], frames: list[str] | None = None
                    ) -> dict[str, Pose]:
    joints = joints_of(reference)  # type: ignore[arg-type]
    links = frames if frames is not None else _tree_order(joints)
    return {link: fk.link_pose(joints, link, dict(values)) for link in links}


def _tree_order(joints: Mapping[str, Joint]) -> list[str]:
    """Every link, parents before children, siblings by name; the root first."""
    children: dict[str, list[str]] = {}
    for joint in joints.values():
        children.setdefault(joint.parent, []).append(joint.child)
    roots = sorted({j.parent for j in joints.values()} - set(joints))
    order, todo = [], list(reversed(roots))
    while todo:
        link = todo.pop()
        order.append(link)
        todo.extend(sorted(children.get(link, []), reverse=True))
    return order


# Poses ----------------------------------------------------------------------------------------


def _matrix(q: tuple[float, float, float, float]) -> fk.Matrix:
    n = math.sqrt(sum(v * v for v in q))
    x, y, z, w = (v / n for v in q)
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def compose(a: Pose, b: Pose) -> Pose:
    """a then b: b expressed in a's frame."""
    ra, rb = _matrix(a.quat), _matrix(b.quat)
    moved = fk._apply(ra, b.xyz)
    return Pose(tuple(p + d for p, d in zip(a.xyz, moved, strict=True)),  # type: ignore
                fk.quaternion(fk._mul(ra, rb)))


def inverse(a: Pose) -> Pose:
    r = _matrix(a.quat)
    t = tuple(tuple(r[j][i] for j in range(3)) for i in range(3))
    back = fk._apply(t, a.xyz)  # type: ignore[arg-type]
    return Pose(tuple(-v for v in back), fk.quaternion(t))  # type: ignore[arg-type]


def relative(a: Pose, b: Pose) -> Pose:
    """b in a's frame."""
    return compose(inverse(a), b)


def _finite(pose: Any) -> bool:
    try:
        return all(math.isfinite(v) for v in (*pose.xyz, *pose.quat)) and \
            sum(v * v for v in pose.quat) > 0
    except (AttributeError, TypeError):
        return False


# The comparison ------------------------------------------------------------------------------


def _fixed_path(joints: Mapping[str, Joint], link: str, into: str) -> bool:
    """Whether link hangs from into by fixed joints only."""
    current = link
    while current != into:
        joint = joints.get(current)
        if joint is None or joint.type != "fixed":
            return False
        current = joint.parent
    return True


def compare_runtime(reference: str | ResolvedModel, runtime: str,
                    poses: PoseFunction | None, *, vectors: list[Vector] | None = None,
                    frames: list[str] | None = None,
                    mapping: Mapping[str, str | Fused] | None = None,
                    joints: Mapping[str, str] | None = None,
                    pairs: tuple[tuple[str, str], ...] = (),
                    profile: str | None = None, position_m: float | None = None,
                    angle_rad: float | None = None, justification: str | None = None,
                    check_id: str = "kinematic_parity") -> Parity:
    """Compare a runtime's frames with the reference over joint vectors.

    reference: URDF text or a ResolvedModel. poses: the runtime's pose function, taking joint
    values by runtime joint name and giving poses by runtime frame name, in the reference's root
    frame (m); None when the runtime did not run. frames: the reference links that must match
    (every link but the root by default). mapping: reference link to runtime frame name, or
    Fused. joints: reference joint name to runtime joint name. pairs: (a, b) reference links
    whose relative transform is compared too, such as base to flange and flange to TCP.
    """
    profile = profile or runtime
    default = TOLERANCES.get(profile, TOLERANCES["default"])
    position_m = default[0] if position_m is None else position_m
    angle_rad = default[1] if angle_rad is None else angle_rad
    tree = joints_of(reference)
    order = _tree_order(tree)
    vectors = vectors if vectors is not None else joint_vectors(reference)
    wanted = frames if frames is not None else [link for link in order if link in tree]
    mapping = dict(mapping or {})
    rename = dict(joints or {})
    diagnostics: list[Diagnostic] = []
    rows: list[dict[str, Any]] = []
    shown: dict[str, str] = {}

    def done(status: CheckStatus, summary: str) -> Parity:
        return Parity(runtime=runtime, profile=profile, position_m=position_m,
                      angle_rad=angle_rad, vectors=vectors, rows=rows, mapped=shown,
                      justification=justification,
                      check=Check(id=check_id, status=status, summary=summary,
                                  diagnostics=tuple(diagnostics)))

    if position_m > default[0] or angle_rad > default[1]:
        if not (justification and justification.strip()):
            diagnostics.append(Diagnostic(
                code="VERIFIER_TOLERANCE_UNJUSTIFIED", category="input", entity=profile,
                expected=list(default), observed=[position_m, angle_rad],
                message=f"the tolerance is looser than {profile}'s {default[0]} m and "
                        f"{default[1]} rad without a measured reason",
                next_action="Give the measured evidence for the looser tolerance."))
            return done("fail", "a looser tolerance needs a justification")
    if poses is None:
        diagnostics.append(Diagnostic(
            code="RUNTIME_NOT_RUN", severity="info", entity=runtime,
            message=f"{runtime} did not run, so nothing of it is compared",
            next_action=f"Install {runtime} or run the comparison where it is."))
        return done("not_run", f"{runtime} did not run")

    # Which runtime frame stands for each wanted reference frame.
    source: dict[str, tuple[str, str]] = {}  # reference link -> (reference anchor, runtime name)
    for link in wanted:
        how = mapping.get(link, link)
        if isinstance(how, Fused):
            if how.into not in order or not _fixed_path(tree, link, how.into):
                diagnostics.append(Diagnostic(
                    code="FRAME_MAPPING_INVALID", entity=link, observed=how.into,
                    message=f"{link} cannot be rebuilt from {how.into}: the reference does not "
                            "join them by fixed joints only",
                    next_action="Map it to the body the runtime merged it into."))
                continue
            source[link] = (how.into, how.runtime or how.into)
            shown[link] = f"fused into {how.runtime or how.into}"
        else:
            source[link] = (link, how)
            if how != link:
                shown[link] = how

    failures: dict[str, list[tuple[str, str, float, float]]] = {}
    ran_ok = True
    for vector in vectors:
        given = {rename.get(k, k): v for k, v in vector.values.items()}
        try:
            observed = dict(poses(dict(given)))
        except Exception as error:  # a runtime that broke contributes no passing row
            ran_ok = False
            diagnostics.append(Diagnostic(
                code="RUNTIME_POSES_FAILED", entity=runtime, path=vector.label,
                message=f"{runtime} raised at {vector.label}: {type(error).__name__}: {error}",
                next_action="Fix the adapter or the exported model; no row of it passes."))
            rows += [{"vector": vector.label, "frame": link, "position_m": None,
                      "angle_rad": None, "status": "not_run"} for link in wanted]
            continue
        want = reference_poses(tree, vector.values, list(dict.fromkeys(
            [*wanted, *(a for a, _ in source.values())])))
        got: dict[str, Pose | None] = {}
        for link in wanted:
            if link not in source:
                got[link] = None
                continue
            anchor, name = source[link]
            seen = observed.get(name)
            if seen is not None and not _finite(seen):
                diagnostics.append(Diagnostic(
                    code="RUNTIME_POSE_NOT_FINITE", entity=name, path=vector.label,
                    message=f"{runtime} gave {name} a pose that is not finite at "
                            f"{vector.label}"))
                ran_ok = False
                seen = None
            if seen is not None and anchor != link:
                seen = compose(seen, relative(want[anchor], want[link]))
            got[link] = seen
        for link in wanted:
            pose = got[link]
            if pose is None:
                rows.append({"vector": vector.label, "frame": link, "position_m": None,
                             "angle_rad": None, "status": "missing"})
                continue
            off = fk.distance(want[link].xyz, pose.xyz)
            turn = fk.angle_between(want[link].quat, pose.quat)
            bad = off > position_m or turn > angle_rad
            rows.append({"vector": vector.label, "frame": link, "position_m": _r(off),
                         "angle_rad": _r(turn), "status": "fail" if bad else "pass"})
            if bad:
                failures.setdefault(vector.label, []).append((link, "", off, turn))
        for a, b in pairs:
            if got.get(a) is None or got.get(b) is None:
                continue
            expect, have = relative(want[a], want[b]), relative(got[a], got[b])  # type: ignore
            off = fk.distance(expect.xyz, have.xyz)
            turn = fk.angle_between(expect.quat, have.quat)
            bad = off > position_m or turn > angle_rad
            rows.append({"vector": vector.label, "frame": f"{a}->{b}", "position_m": _r(off),
                         "angle_rad": _r(turn), "status": "fail" if bad else "pass"})
            if bad:
                diagnostics.append(Diagnostic(
                    code="FRAME_RELATIVE_MISMATCH", entity=f"{a}->{b}", path=vector.label,
                    unit="m", observed=_r(off),
                    message=f"{b} in {a} is {off:.6f} m and {turn:.6f} rad off at "
                            f"{vector.label}"))

    missing = sorted({r["frame"] for r in rows if r["status"] == "missing"})
    for link in missing:
        diagnostics.append(Diagnostic(
            code="FRAME_MISSING", entity=link, evidence=runtime,
            message=f"{runtime} has no frame for {link}",
            next_action="Map it to a runtime frame, or as Fused into the body that holds it."))
    diagnostics += _localize(tree, order, failures, vectors, position_m, angle_rad, runtime)
    diagnostics += _directions(tree, failures, vectors, poses, rename, source, wanted,
                               position_m, angle_rad, runtime)
    status: CheckStatus = "pass"
    if any(d.severity == "error" for d in diagnostics) or not ran_ok:
        status = "fail"
    worst = max((r["position_m"] for r in rows if r["position_m"] is not None), default=0.0)
    turn = max((r["angle_rad"] for r in rows if r["angle_rad"] is not None), default=0.0)
    return done(status, f"{len(wanted)} frames over {len(vectors)} joint vectors: largest "
                        f"error {worst:.2e} m and {turn:.2e} rad, tolerance {position_m} m and "
                        f"{angle_rad} rad; geometry only, contact not compared")


def _localize(tree: Mapping[str, Joint], order: list[str],
              failures: Mapping[str, list[tuple[str, str, float, float]]],
              vectors: list[Vector], position_m: float, angle_rad: float,
              runtime: str) -> list[Diagnostic]:
    """Per failing vector, the frames nearest the root that are wrong while their parent is
    right: the joint into such a frame is where the runtime differs."""
    found = []
    for vector in vectors:
        wrong = {link: (off, turn) for link, _, off, turn in failures.get(vector.label, [])}
        if not wrong:
            continue
        for link in order:
            if link not in wrong or link not in tree:
                continue
            parent = tree[link].parent if link in tree else None
            ancestor = parent
            while ancestor is not None and ancestor not in wrong and ancestor in tree:
                ancestor = tree[ancestor].parent
            if ancestor in wrong:
                continue  # it is wrong because something above it is
            off, turn = wrong[link]
            joint = tree[link]
            found.append(Diagnostic(
                code="KINEMATIC_DIVERGENCE", entity=joint.name, path=vector.label, unit="m",
                evidence=runtime, observed={"frame": link, "position_m": _r(off),
                                            "angle_rad": _r(turn)},
                expected={"position_m": position_m, "angle_rad": angle_rad},
                message=f"at {vector.label}, {link} is {off:.6f} m and {turn:.6f} rad off in "
                        f"{runtime} while {parent} is right: the {joint.type} joint "
                        f"{joint.name} differs",
                next_action=f"Compare the origin, axis and type of {joint.name} in the export."))
    return found


def _directions(tree: Mapping[str, Joint], failures: Mapping[str, list],
                vectors: list[Vector], poses: PoseFunction, rename: Mapping[str, str],
                source: Mapping[str, tuple[str, str]], wanted: list[str],
                position_m: float, angle_rad: float, runtime: str) -> list[Diagnostic]:
    """A joint that is right at neutral but wrong alone, and right at its opposite value, turns
    or slides the other way in the runtime."""
    neutral = vectors[0] if vectors else None
    if neutral is None or failures.get(neutral.label):
        return []
    found = []
    by_name = {j.name: j for j in tree.values()}
    for vector in vectors[1:]:
        if not vector.label.startswith("only ") or not failures.get(vector.label):
            continue
        name = vector.label[5:]
        joint = by_name.get(name)
        if joint is None:
            continue
        mirrored = {**vector.values, name: 2 * neutral.values[name] - vector.values[name]}
        try:
            observed = dict(poses({rename.get(k, k): v for k, v in mirrored.items()}))
        except Exception:
            continue
        frames = [link for link, *_ in failures[vector.label]]
        want = reference_poses(tree, vector.values, list(dict.fromkeys(
            [*frames, *(source[f][0] for f in frames if f in source)])))
        agree = True
        for link in frames:
            if link not in source:
                agree = False
                break
            anchor, runtime_name = source[link]
            seen = observed.get(runtime_name)
            if seen is None or not _finite(seen):
                agree = False
                break
            if anchor != link:
                seen = compose(seen, relative(want[anchor], want[link]))
            if (fk.distance(want[link].xyz, seen.xyz) > position_m
                    or fk.angle_between(want[link].quat, seen.quat) > angle_rad):
                agree = False
                break
        if agree:
            found.append(Diagnostic(
                code="JOINT_DIRECTION_REVERSED", entity=name, evidence=runtime,
                path=vector.label, observed=list(joint.axis),
                message=f"{name} moves the other way in {runtime}: its frames match the "
                        "reference only at the opposite value",
                next_action=f"Check the sign of the axis of {name} in the export."))
    return found
