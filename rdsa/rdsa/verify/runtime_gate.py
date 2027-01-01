"""The paired-runtime gate (#316): models that two runtimes actually loaded, against poses worked
out without either exporter.

#252 (rdsa.verify.parity) compares a runtime with the model it was exported from, so two
exporters that read the same wrong number agree with each other and with the model. Here the
reference is an oracle: a frozen file of joint vectors and the frame poses, joint limits and
jaw openings that follow from the fixture's own engineering numbers, worked out by hand outside
rdsa (tests/runtime_gate/oracles.py). Each runtime gives an Observation: what it computed at
every vector of the oracle, the limits it holds, and the identity and versions of what ran.

Checks per runtime, each named so that a failure says what is wrong:

- ``<runtime>.ran``: the runtime ran on the artifact (not_run when it is not here; fail when
  the build or load failed);
- ``<runtime>.root``: the root frame at the neutral vector;
- ``<runtime>.frames``: every frame at every vector: translation norm and shortest turn;
  FRAME_POSITION_MISMATCH and FRAME_ORIENTATION_MISMATCH name the case and the first frame
  from the root that is wrong;
- ``<runtime>.joint_direction``: each joint moved alone both ways must move its frames the way
  the oracle does (JOINT_DIRECTION_REVERSED, JOINT_NOT_MOVING);
- ``<runtime>.limits``: types, limits and mimic couplings as the runtime holds them;
- ``<runtime>.jaw_opening``: the measured distance between the pads;
- other checks of the runtime, such as MuJoCo's bounded passive step, are recorded but are
  never required: they are no claim about dynamics or hardware.

``paired_runtime`` passes only if every required runtime passed. A runtime that did not run
makes it not_run, never pass; a failure of any makes it fail. ``verdict_sha256`` is the same
for the same inputs, oracle and runtime versions, so a restored input reproduces the passing
verdict, and History keeps every report, failed ones included.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic, overall
from rdsa.contracts.evidence import ArtifactIdentity, Runtime
from rdsa.export.kinematics import Pose, angle_between, distance

SCHEMA = "rdsa.runtime-gate"
VERSION = "1.0"
ORACLE_SCHEMA = "rdsa.runtime-oracle"
REQUIRED_RUNTIMES = ("tf", "mujoco")
LIMIT_TOLERANCE = 1e-9  # rad or m: limits are written with 12 digits or more
STILL_M = 1e-9  # a frame that moves less than this has not moved
REVERSED = 0.5  # cosine of the two motions: below -0.5 reversed, below 0.5 another direction
SCOPE = ("kinematics only: frame poses, joint directions, limits and jaw opening of the models "
         "the runtimes loaded, against an independent oracle. No claim about dynamics, contact, "
         "control or the physical robot.")


# The oracle ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    label: str
    joints: dict[str, float]
    frames: dict[str, dict[str, list[float]]]  # key -> {xyz_m, quat_xyzw?}
    jaw_opening_m: float | None = None


@dataclass(frozen=True)
class Oracle:
    data: dict[str, Any]

    @property
    def fixture(self) -> str:
        return str(self.data["fixture"])

    @property
    def digest(self) -> str:
        return str(self.data["digest"])

    @property
    def cases(self) -> list[Case]:
        return [Case(c["label"], dict(c["joints"]), dict(c["frames"]), c.get("jaw_opening_m"))
                for c in self.data["cases"]]

    @property
    def frames(self) -> dict[str, dict[str, str]]:
        return dict(self.data["frames"])

    @property
    def joints(self) -> dict[str, dict[str, Any]]:
        return dict(self.data["joints"])

    def tolerance(self, runtime: str) -> tuple[float, float]:
        found = self.data["tolerance"].get(runtime) or self.data["tolerance"]["default"]
        return float(found["position_m"]), float(found["angle_rad"])

    def frame_name(self, key: str, runtime: str) -> str:
        names = self.frames[key]
        return names.get(runtime) or next(iter(names.values()))


def oracle_digest(data: Mapping[str, Any]) -> str:
    body = {k: v for k, v in data.items() if k != "digest"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def load_oracle(path: Path) -> Oracle:
    """A frozen oracle. Refuses one whose content does not match its own digest: an oracle
    edited after it was frozen is not the one the evidence was planned against."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != ORACLE_SCHEMA:
        raise ValueError(f"{path.name} is not an {ORACLE_SCHEMA} file")
    if data.get("digest") != oracle_digest(data):
        raise ValueError(f"{path.name} changed after it was frozen: its digest does not match")
    return Oracle(data)


# What a runtime gives ------------------------------------------------------------------------


@dataclass(frozen=True)
class JointLimit:
    type: str
    lower: float | None
    upper: float | None
    mimic: str | None = None  # the joint this one follows


@dataclass
class Observation:
    """What one runtime computed. poses is None when it did not run."""

    runtime: str  # profile: tf, mujoco
    versions: tuple[Runtime, ...]
    artifact: ArtifactIdentity | None
    poses: dict[str, dict[str, Pose]] | None  # case label -> runtime frame name -> pose
    limits: dict[str, JointLimit] = field(default_factory=dict)
    diagnostics: tuple[Diagnostic, ...] = ()  # why it did not run, or failed to
    failed: bool = False  # it was there but the build or the load failed
    extra: tuple[Check, ...] = ()  # recorded, never required


def not_run(runtime: str, why: str, versions: tuple[Runtime, ...] = (),
            next_action: str | None = None) -> Observation:
    return Observation(runtime=runtime, versions=versions, artifact=None, poses=None,
                       diagnostics=(Diagnostic(
                           code="RUNTIME_NOT_RUN", severity="info", category="environment",
                           entity=runtime, message=why, next_action=next_action),))


# The checks ----------------------------------------------------------------------------------


def _r(value: float) -> float:
    return round(value, 12) + 0.0


def _pose_dict(pose: Pose) -> dict[str, list[float]]:
    return {"xyz_m": [_r(v) for v in pose.xyz], "quat_xyzw": [_r(v) for v in pose.quat]}


def _finite(pose: Any) -> bool:
    try:
        values = (*pose.xyz, *pose.quat)
        return all(math.isfinite(v) for v in values) and sum(v * v for v in pose.quat) > 0
    except (AttributeError, TypeError):
        return False


def _frames(oracle: Oracle, seen: Observation, rows: list[dict[str, Any]]) -> Check:
    runtime = seen.runtime
    position_m, angle_rad = oracle.tolerance(runtime)
    order = list(oracle.data.get("order") or oracle.frames)  # from the root out
    diagnostics: list[Diagnostic] = []
    assert seen.poses is not None
    for case in oracle.cases:
        observed = seen.poses.get(case.label)
        if observed is None:
            diagnostics.append(Diagnostic(
                code="CASE_NOT_OBSERVED", entity=case.label, evidence=runtime,
                message=f"{runtime} gave no poses for {case.label}",
                next_action="Evaluate every vector of the oracle."))
            continue
        first: dict[str, Any] | None = None
        for key in order:
            want = case.frames.get(key)
            if want is None:
                continue
            name = oracle.frame_name(key, runtime)
            got = observed.get(name)
            row: dict[str, Any] = {"runtime": runtime, "case": case.label, "frame": key,
                                   "runtime_frame": name}
            if got is None or not _finite(got):
                row.update(status="missing", position_m=None, angle_rad=None)
                rows.append(row)
                diagnostics.append(Diagnostic(
                    code="FRAME_MISSING" if got is None else "RUNTIME_POSE_NOT_FINITE",
                    entity=key, path=case.label, evidence=runtime,
                    message=f"{runtime} has no usable pose of {name} at {case.label}",
                    next_action="Map the frame to the body or link the runtime has."))
                continue
            off = distance(tuple(want["xyz_m"]), got.xyz)  # type: ignore[arg-type]
            turn = angle_between(tuple(want["quat_xyzw"]),  # type: ignore[arg-type]
                                 got.quat) if "quat_xyzw" in want else None
            bad_position = off > position_m
            bad_angle = turn is not None and turn > angle_rad
            row.update(position_m=_r(off), angle_rad=None if turn is None else _r(turn),
                       excess=_r(max(off / position_m, (turn or 0.0) / angle_rad)),
                       status="fail" if bad_position or bad_angle else "pass",
                       expected=want, observed=_pose_dict(got))
            rows.append(row)
            if (bad_position or bad_angle) and first is None:
                first = row
                if bad_position:
                    diagnostics.append(Diagnostic(
                        code="FRAME_POSITION_MISMATCH", entity=key, path=case.label,
                        evidence=runtime, unit="m", expected=want["xyz_m"],
                        observed=row["observed"]["xyz_m"],
                        message=f"at {case.label}, {key} ({name}) is {off * 1000:.3f} mm from "
                                f"the oracle in {runtime}, and every frame before it is right",
                        next_action=f"Compare the joint into {key} with the engineering "
                                    "numbers it came from."))
                if bad_angle:
                    diagnostics.append(Diagnostic(
                        code="FRAME_ORIENTATION_MISMATCH", entity=key, path=case.label,
                        evidence=runtime, unit="rad", expected=want["quat_xyzw"],
                        observed=row["observed"]["quat_xyzw"],
                        message=f"at {case.label}, {key} ({name}) is turned "
                                f"{math.degrees(turn or 0.0):.4f} deg from the oracle in "
                                f"{runtime}, and every frame before it is right",
                        next_action=f"Check the rpy (yaw first) of the joint into {key}."))
    compared = [r for r in rows if r["runtime"] == runtime and r["position_m"] is not None]
    worst_m = max((r["position_m"] for r in compared), default=0.0)
    worst_rad = max((r["angle_rad"] or 0.0 for r in compared), default=0.0)
    status: CheckStatus = "fail" if any(d.severity == "error" for d in diagnostics) else "pass"
    return Check(id=f"{runtime}.frames", status=status, diagnostics=tuple(diagnostics), summary=(
        f"{len(oracle.frames)} frames over {len(oracle.cases)} vectors: largest error "
        f"{worst_m:.2e} m and {worst_rad:.2e} rad, tolerance {position_m} m and {angle_rad} rad"))


def _root(oracle: Oracle, seen: Observation) -> Check:
    runtime = seen.runtime
    position_m, angle_rad = oracle.tolerance(runtime)
    key = oracle.data["root"]
    neutral = oracle.cases[0]
    want = neutral.frames[key]
    got = (seen.poses or {}).get(neutral.label, {}).get(oracle.frame_name(key, runtime))
    if got is None or not _finite(got):
        return Check(id=f"{runtime}.root", status="fail", diagnostics=(Diagnostic(
            code="ROOT_MISSING", entity=key, evidence=runtime,
            message=f"{runtime} has no pose of the root {key}"),))
    off = distance(tuple(want["xyz_m"]), got.xyz)  # type: ignore[arg-type]
    turn = angle_between(tuple(want["quat_xyzw"]), got.quat)  # type: ignore[arg-type]
    bad = off > position_m or turn > angle_rad
    return Check(id=f"{runtime}.root", status="fail" if bad else "pass", summary=(
        f"{key} in {oracle.data['root_frame']} at {neutral.label}: {off:.2e} m, {turn:.2e} rad"),
        diagnostics=(Diagnostic(
            code="ROOT_POSE_MISMATCH", entity=key, evidence=runtime, expected=want,
            observed=_pose_dict(got),
            message=f"the root {key} is {off:.6f} m and {turn:.6f} rad from where the oracle "
                    f"puts it in {runtime}",
            next_action="Check how the model is attached to the world."),) if bad else ())


def _turn(a: tuple[float, ...], b: tuple[float, ...]) -> tuple[float, float, float]:
    """The vector part of a conj(b), w >= 0: the world-frame turn from b to a, times
    sin(angle / 2)."""
    ax, ay, az, aw = a
    bx, by, bz, bw = -b[0], -b[1], -b[2], b[3]
    x = aw * bx + ax * bw + ay * bz - az * by
    y = aw * by - ax * bz + ay * bw + az * bx
    z = aw * bz + ax * by - ay * bx + az * bw
    w = aw * bw - ax * bx - ay * by - az * bz
    sign = -1.0 if w < 0 else 1.0
    return (sign * x, sign * y, sign * z)


def _motion(case_a: Mapping[str, Any], case_b: Mapping[str, Any]) -> tuple[list[float], str]:
    if "quat_xyzw" in case_a:
        return list(_turn(tuple(case_a["quat_xyzw"]), tuple(case_b["quat_xyzw"]))), "turn"
    return [p - m for p, m in zip(case_a["xyz_m"], case_b["xyz_m"], strict=True)], "move"


def _directions(oracle: Oracle, seen: Observation) -> Check:
    """For each joint with a + and a - vector: the frame the oracle moves most must move the
    same way, judged by the sign of the dot product of the two displacements. Where no frame
    moves, such as a wrist joint whose axis runs through every frame below it, the frame the
    oracle turns most must turn the same way."""
    runtime = seen.runtime
    cases = {c.label: c for c in oracle.cases}
    diagnostics: list[Diagnostic] = []
    judged = 0
    for joint in oracle.joints:
        plus, minus = cases.get(f"only {joint} +"), cases.get(f"only {joint} -")
        if plus is None or minus is None:
            plus, minus = cases.get(f"only {joint} +"), cases.get(f"only {joint} half")
        if plus is None or minus is None:
            continue
        best: tuple[float, str, str] | None = None
        for kind in ("xyz_m", "quat_xyzw"):
            for key, want in plus.frames.items():
                if kind not in want:
                    continue
                expected, _how = _motion({kind: want[kind]}, {kind: minus.frames[key][kind]})
                size = math.sqrt(sum(v * v for v in expected))
                if best is None or size > best[0]:
                    best = (size, key, kind)
            if best is not None and best[0] >= STILL_M:
                break
        if best is None or best[0] < STILL_M:
            continue
        _size, key, kind = best
        name = oracle.frame_name(key, runtime)
        a = (seen.poses or {}).get(plus.label, {}).get(name)
        b = (seen.poses or {}).get(minus.label, {}).get(name)
        if a is None or b is None:
            continue  # the frames check names the missing frame
        judged += 1
        expected, how = _motion({kind: plus.frames[key][kind]}, {kind: minus.frames[key][kind]})
        field_a = list(a.xyz) if kind == "xyz_m" else list(a.quat)
        field_b = list(b.xyz) if kind == "xyz_m" else list(b.quat)
        observed, _how = _motion({kind: field_a}, {kind: field_b})
        norm = math.sqrt(sum(v * v for v in observed))
        if norm < STILL_M:
            diagnostics.append(Diagnostic(
                code="JOINT_NOT_MOVING", entity=joint, evidence=runtime, observed=_r(norm),
                message=f"moving {joint} alone does not {how} {key} in {runtime}",
                next_action=f"Check that {joint} is a moving joint and that its coupling, if "
                            "any, is in the model."))
            continue
        cosine = sum(e * o for e, o in zip(expected, observed, strict=True)) / (
            norm * math.sqrt(sum(v * v for v in expected)))
        if cosine < -REVERSED:
            diagnostics.append(Diagnostic(
                code="JOINT_DIRECTION_REVERSED", entity=joint, evidence=runtime,
                observed=_r(cosine), expected=1.0,
                message=f"{joint} makes {key} {how} the other way in {runtime}",
                next_action=f"Check the sign of the axis of {joint}."))
        elif cosine < REVERSED:
            diagnostics.append(Diagnostic(
                code="JOINT_MOTION_MISMATCH", entity=joint, evidence=runtime,
                observed=_r(cosine), expected=1.0,
                message=f"{joint} makes {key} {how} in another direction in {runtime} "
                        f"(cosine {cosine:.3f} with the oracle's)",
                next_action=f"Check the axis of {joint} and the frames above it."))
    return Check(id=f"{runtime}.joint_direction",
                 status="fail" if diagnostics else "pass", diagnostics=tuple(diagnostics),
                 summary=f"{judged} joints moved alone both ways")


def _limits(oracle: Oracle, seen: Observation) -> Check:
    runtime = seen.runtime
    diagnostics: list[Diagnostic] = []
    for joint, want in oracle.joints.items():
        got = seen.limits.get(joint)
        if got is None:
            diagnostics.append(Diagnostic(
                code="JOINT_MISSING", entity=joint, evidence=runtime,
                message=f"{runtime} has no joint {joint}"))
            continue
        if got.type != want["type"]:
            diagnostics.append(Diagnostic(
                code="JOINT_TYPE_MISMATCH", entity=joint, evidence=runtime,
                expected=want["type"], observed=got.type,
                message=f"{joint} is {got.type} in {runtime}, {want['type']} in the oracle"))
        for side in ("lower", "upper"):
            value = getattr(got, side)
            if value is None or abs(value - want[side]) > LIMIT_TOLERANCE:
                diagnostics.append(Diagnostic(
                    code="JOINT_LIMIT_MISMATCH", entity=joint, path=side, evidence=runtime,
                    expected=want[side], observed=value,
                    message=f"the {side} limit of {joint} is {value} in {runtime}, "
                            f"{want[side]} in the oracle"))
        if want.get("mimic") and got.mimic != want["mimic"]:
            diagnostics.append(Diagnostic(
                code="MIMIC_MISSING" if got.mimic is None else "MIMIC_MISMATCH",
                entity=joint, evidence=runtime, expected=want["mimic"], observed=got.mimic,
                message=f"{joint} must follow {want['mimic']}; in {runtime} it follows "
                        f"{got.mimic or 'nothing'}",
                next_action="Give the finger its coupling to the driving joint."))
    return Check(id=f"{runtime}.limits", status="fail" if diagnostics else "pass",
                 diagnostics=tuple(diagnostics),
                 summary=f"{len(oracle.joints)} joints: type, limits and coupling")


def _jaw(oracle: Oracle, seen: Observation) -> Check | None:
    jaw = oracle.data.get("jaw")
    if not jaw:
        return None
    runtime = seen.runtime
    left, right = (oracle.frame_name(k, runtime) for k in jaw["pads"])
    diagnostics: list[Diagnostic] = []
    worst = 0.0
    for case in oracle.cases:
        if case.jaw_opening_m is None:
            continue
        found = (seen.poses or {}).get(case.label, {})
        a, b = found.get(left), found.get(right)
        if a is None or b is None:
            diagnostics.append(Diagnostic(
                code="JAW_NOT_MEASURED", entity=case.label, evidence=runtime,
                message=f"{runtime} has no pose of {left} or {right} at {case.label}"))
            continue
        measured = distance(a.xyz, b.xyz)
        off = abs(measured - case.jaw_opening_m)
        worst = max(worst, off)
        if off > jaw["tolerance_m"]:
            diagnostics.append(Diagnostic(
                code="JAW_OPENING_MISMATCH", entity=case.label, evidence=runtime, unit="m",
                expected=case.jaw_opening_m, observed=_r(measured),
                message=f"at {case.label} the pads are {measured * 1000:.3f} mm apart in "
                        f"{runtime}, {case.jaw_opening_m * 1000:.3f} mm in the oracle",
                next_action="Check the finger joints and their coupling."))
    return Check(id=f"{runtime}.jaw_opening", status="fail" if diagnostics else "pass",
                 diagnostics=tuple(diagnostics),
                 summary=f"pad distance at every vector, largest error {worst:.2e} m")


def runtime_checks(oracle: Oracle, seen: Observation,
                   rows: list[dict[str, Any]]) -> list[Check]:
    runtime = seen.runtime
    names = [f"{runtime}.{n}" for n in ("ran", "root", "frames", "joint_direction", "limits")]
    if oracle.data.get("jaw"):
        names.append(f"{runtime}.jaw_opening")
    if seen.poses is None:
        status: CheckStatus = "fail" if seen.failed else "not_run"
        first = Check(id=names[0], status=status, diagnostics=seen.diagnostics,
                      summary=seen.diagnostics[0].message if seen.diagnostics else "")
        rest = [Check(id=n, status="not_run", summary=f"{runtime} gave nothing to compare")
                for n in names[1:]]
        return [first, *rest, *seen.extra]
    found = [Check(id=names[0], status="pass", diagnostics=seen.diagnostics,
                   summary=", ".join(f"{r.name} {r.version}" for r in seen.versions)),
             _root(oracle, seen), _frames(oracle, seen, rows), _directions(oracle, seen),
             _limits(oracle, seen)]
    jaw = _jaw(oracle, seen)
    if jaw is not None:
        found.append(jaw)
    return found + [c.model_copy(update={"required": False}) for c in seen.extra]


def evaluate(oracle: Oracle, observations: Iterable[Observation], *,
             subject: Mapping[str, Any] | None = None,
             required: tuple[str, ...] = REQUIRED_RUNTIMES) -> dict[str, Any]:
    """The gate report: per runtime its checks, then the paired verdict."""
    seen = {o.runtime: o for o in observations}
    rows: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    statuses: dict[str, CheckStatus] = {}
    for name in [*required, *sorted(set(seen) - set(required))]:
        observation = seen.get(name) or not_run(
            name, f"{name} was not given to the gate", next_action=f"Run {name} on the artifact.")
        checks = runtime_checks(oracle, observation, rows)
        statuses[name] = overall(checks)
        sections.append({
            "runtime": name, "required": name in required, "status": statuses[name],
            "versions": [r.model_dump(mode="json") for r in observation.versions],
            "artifact": observation.artifact.model_dump(mode="json")
            if observation.artifact else None,
            "checks": [c.model_dump(mode="json") for c in checks]})
    diagnostics: list[Diagnostic] = []
    for name in required:
        if statuses[name] == "fail":
            failing = next(c for s in sections if s["runtime"] == name for c in s["checks"]
                           if c["status"] == "fail" and c["required"])
            diagnostics.append(Diagnostic(
                code="PAIRED_RUNTIME_FAILED", entity=name, evidence=failing["id"],
                message=f"{name} failed {failing['id']}"))
        elif statuses[name] != "pass":
            diagnostics.append(Diagnostic(
                code="PAIRED_RUNTIME_INCOMPLETE", severity="info", category="environment",
                entity=name, message=f"{name} is {statuses[name]}: a missing runtime cannot "
                                     "give paired verification",
                next_action=f"Run the gate where {name} is installed."))
    paired = Check(id="paired_runtime", status=overall([
        Check(id=n, status=statuses[n]) for n in required]),
        diagnostics=tuple(diagnostics),
        summary=f"{', '.join(required)} each against the oracle {oracle.digest[:19]}…")
    failed = [r for r in rows if r["status"] in ("fail", "missing")]
    # The worst failing row: a missing frame first, then the largest error in tolerances.
    worst = max(failed, key=lambda r: (r["position_m"] is None, r.get("excess") or 0.0,
                                       r["runtime"], r["case"], r["frame"]), default=None)
    report = {
        "schema": SCHEMA, "version": VERSION, "scope": SCOPE,
        "oracle": {"fixture": oracle.fixture, "digest": oracle.digest,
                   "source": oracle.data.get("source")},
        # How the comparison was set up, from the frozen oracle alone (#475). Outside the
        # verdict: it follows from the oracle's digest, which the verdict names.
        "conventions": conventions(oracle, required),
        "subject": dict(subject or {}),
        "runtimes": sections, "paired": paired.model_dump(mode="json"),
        "status": paired.status, "worst_failing": worst,
        "rows": rows,
    }
    report["verdict_sha256"] = verdict_digest(report)
    return report


def conventions(oracle: Oracle, required: Iterable[str] = REQUIRED_RUNTIMES
                ) -> dict[str, Any]:
    """What the comparison is, fixed before any runtime ran (#475): frames and their names in
    each runtime, units and conventions, the joints and which one each coupled joint follows,
    the tolerances and every sampled vector. Read from the frozen oracle only."""
    runtimes = sorted({*required, *(r for names in oracle.frames.values() for r in names)})
    cases = oracle.cases
    moving = [j for j, d in oracle.joints.items() if not d.get("mimic")]
    asymmetric = [c.label for c in cases
                  if sum(abs(v) > 0 for v in c.joints.values()) >= 2 and
                  len({round(abs(v), 12) for v in c.joints.values() if v}) >= 2]
    jaw = oracle.data.get("jaw") or None
    return {
        "oracle": oracle.digest, "fixture": oracle.fixture, "root": oracle.data["root"],
        "root_frame": oracle.data.get("root_frame"),
        "units": {"length": "m", "angle": "rad", "orientation": "quaternion x y z w, in the "
                  "root frame", "position": "translation norm", "turn": "shortest angle "
                  "between orientations (q and -q are the same)"},
        "frames": {key: {r: oracle.frame_name(key, r) for r in runtimes}
                   for key in oracle.data.get("order") or oracle.frames},
        "joints": {name: {"type": d["type"], "lower": d.get("lower"), "upper": d.get("upper"),
                          "follows": d.get("mimic")} for name, d in oracle.joints.items()},
        "driven": moving,
        "coupled": sorted(j for j, d in oracle.joints.items() if d.get("mimic")),
        "tolerance": {r: dict(zip(("position_m", "angle_rad"), oracle.tolerance(r),
                                  strict=True)) for r in runtimes},
        "limit_tolerance": LIMIT_TOLERANCE, "direction_cosine_min": REVERSED,
        "jaw": {"pads": list(jaw["pads"]), "tolerance_m": jaw["tolerance_m"]} if jaw else None,
        "samples": [c.label for c in cases], "asymmetric": asymmetric,
        "required": list(required),
    }


def verdict_digest(report: Mapping[str, Any]) -> str:
    """The digest of what was found, without the identities of the bytes it was found on.

    An export names the session that made it (an MJCF records the digest of its recipe, whose
    local parts are session handles), so the same input exported again gives other bytes. The
    verdict is the same: the oracle, the inputs and model revision, and every check, row and
    version."""
    subject = {k: v for k, v in report["subject"].items() if k != "artifacts"}
    runtimes = [{k: v for k, v in s.items() if k != "artifact"} for s in report["runtimes"]]
    body = {"oracle": report["oracle"], "subject": subject, "runtimes": runtimes,
            "paired": report["paired"], "rows": report["rows"], "status": report["status"]}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def as_json(report: Mapping[str, Any]) -> str:
    return json.dumps(report, sort_keys=True, indent=1) + "\n"


def named_failures(report: Mapping[str, Any]) -> dict[str, set[str]]:
    """Check id -> the diagnostic codes of each failing required check."""
    found: dict[str, set[str]] = {}
    for section in report["runtimes"]:
        for check in section["checks"]:
            if check["status"] == "fail" and check["required"]:
                found[check["id"]] = {d["code"] for d in check["diagnostics"]}
    return found


# History -------------------------------------------------------------------------------------


class History:
    """Every report of a fixture, in order. Nothing is overwritten or removed, so a failure
    stays visible after the input is restored and the gate passes again."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def entries(self) -> list[dict[str, Any]]:
        index = self.folder / "index.jsonl"
        if not index.is_file():
            return []
        return [json.loads(line) for line in index.read_text().splitlines() if line.strip()]

    def record(self, report: Mapping[str, Any], label: str) -> dict[str, Any]:
        self.folder.mkdir(parents=True, exist_ok=True)
        number = len(self.entries()) + 1
        text = as_json(report)
        name = f"{number:04d}-{report['status']}.json"
        path = self.folder / name
        if path.exists():
            raise FileExistsError(f"{path} exists: the history is never overwritten")
        path.write_text(text, encoding="utf-8")
        entry = {"number": number, "label": label, "status": report["status"], "file": name,
                 "report_sha256": hashlib.sha256(text.encode()).hexdigest(),
                 "verdict_sha256": report.get("verdict_sha256"),
                 "oracle": report["oracle"]["digest"],
                 "model_revision": report["subject"].get("model_revision"),
                 "failing": sorted(named_failures(report))}
        with (self.folder / "index.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry


# Captured TF ---------------------------------------------------------------------------------


def tf_observation(capture: Mapping[str, Any], artifact: ArtifactIdentity | None) -> Observation:
    """The JSON that rdsa/rdsa/verify/tf_capture.py wrote in the Python of ROS."""
    versions = tuple(Runtime(name=r["name"], version=r.get("version"), detail=r.get("detail"))
                     for r in capture.get("runtimes", []))
    if capture.get("status") != "ran":
        failed = capture.get("status") == "failed"
        return Observation(runtime="tf", versions=versions, artifact=artifact, poses=None,
                           failed=failed, diagnostics=(Diagnostic(
                               code="TF_BUILD_FAILED" if failed else "RUNTIME_NOT_RUN",
                               severity="error" if failed else "info",
                               category="artifact" if failed else "environment", entity="tf",
                               message=capture.get("reason", "TF was not captured"),
                               observed=capture.get("log")),))
    poses = {label: {name: Pose(tuple(p["xyz"]), tuple(p["quat"]))  # type: ignore[arg-type]
                     for name, p in frames.items()}
             for label, frames in capture["cases"].items()}
    limits = {name: JointLimit(type=j["type"], lower=j.get("lower"), upper=j.get("upper"),
                               mimic=j.get("mimic")) for name, j in capture["joints"].items()}
    return Observation(runtime="tf", versions=versions, artifact=artifact, poses=poses,
                       limits=limits)
