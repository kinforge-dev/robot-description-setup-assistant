"""A recorded TCP path compared with the model (#330): residuals, their causes, and the evidence.

For each pair of joint state and observed pose that ``recording.align`` accepted, the model's
forward kinematics gives where the observed frame should be. The observation is brought into the
model's base with the declared calibration, and the difference is the residual: a position
vector, its length and direction, and the shortest rotation between the two orientations (q and
-q are the same turn, so they give zero).

One largest error cannot say why the wrist is off. So the residuals are also explained, if the
data allow it, by single causes, each fitted on one set of samples and judged on another:

- ``world_offset``: the observations are shifted by one vector in the base (a base or tracker
  calibration error). The residual is the same in the base frame at every pose.
- ``tool_offset``: the tool frame is off by one vector in its own frame (a TCP error). The
  residual turns with the tool.
- ``timing``: the observations are stamped late or early. The residual follows the velocity.
- ``tool_rotation`` and ``world_rotation``: the same for orientation.

A world and a tool offset can be told apart only where the tool turns: with one orientation, or
turns about a single axis, some directions are the same for both, and the result says that the
data cannot decide (``underdetermined``). A hypothesis is supported only if it is identifiable,
halves the residual on the holdout samples, and does at least twice as well there as the next.

A correction is only ever a draft: it says what to change and how it did on the holdout, and it
is not applied. Nothing here writes a model, a mapping or a controller, and nothing approves a
calibration. A recording whose frames are not aligned, or whose poses come from the model or the
controller itself, cannot earn the independent verification badge.
"""
from __future__ import annotations

import hashlib
import math
from collections.abc import Callable, Iterable, Sequence
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.applications.recording import (
    Alignment,
    Mapping,
    Pair,
    _Tally,
    align,
    joint_samples,
    observations,
    requirements,
)
from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import (
    ArtifactIdentity,
    Subject,
    VerificationReport,
    digest_of,
    producer,
    report,
)
from rdsa.contracts.model import ResolvedModel
from rdsa.export import kinematics as fk
from rdsa.export.kinematics import Pose
from rdsa.verify.parity import compose, joints_of

SCHEMA = "rdsa.tcp-track"
VERSION = "1.0"
REQUIRED = ("frames_aligned", "independent_evidence", "tcp_residuals")
# Below this, world and tool offsets are the same in some direction: 1 - the largest singular
# value of the mean tool rotation. 0 for one orientation, 0 for turns about one axis.
SEPARABLE = 0.05
# A hypothesis must leave at most this much of the holdout residual, and beat the next by this.
EXPLAINS = 0.5
CLEARLY = 2.0
# Slower than this (m/s, rms), a timing error does not show in position.
MOVING = 0.01
# An outlier: farther from the median than this many robust deviations, and than 3 tolerances.
OUTLIER_SPREAD = 6.0

Vector = tuple[float, float, float]
Set = Literal["fit", "holdout"]
Conclusion = Literal["within_tolerance", "supported", "ambiguous", "underdetermined",
                     "unexplained", "no_data", "unaligned"]


class Rec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class Frame(Rec):
    xyz: tuple[float, float, float] = (0.0, 0.0, 0.0)
    quat: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)


class Calibration(Rec):
    """How the observations meet the model. A frame left out is the same frame only where the
    mapping gives both the same name; otherwise the recording is not aligned."""
    revision: str | None = Field(default=None, description="Defaults to the mapping's")
    reference_in_base: Frame | None = Field(default=None, description="The reference frame of "
                                            "the observations in the model's base")
    observed_in_model: Frame | None = Field(default=None, description="The observed frame in "
                                            "the model frame, such as a marker on the tool")


class Tolerance(Rec):
    position_m: float = Field(default=1e-3, gt=0)
    angle_rad: float = Field(default=5e-3, gt=0)


class Sample(Rec):
    index: int
    t: float
    row: int = Field(description="Row of the observation in its recording")
    set: Set
    method: Literal["exact", "interpolated", "nearest"]
    skew_s: float
    q: tuple[float, ...]
    predicted: Frame
    observed: Frame = Field(description="In the model's base")
    has_orientation: bool
    residual: Vector = Field(description="observed - predicted, m, in the base")
    residual_tool: Vector = Field(description="The same in the predicted tool frame")
    position_m: float
    angle_rad: float | None
    outlier: bool = False


class Stat(Rec):
    n: int
    median: float
    median_ci95: tuple[float, float] = Field(description="From order statistics")
    p95: float
    max: float
    rms: float
    worst: int = Field(description="Index of the worst sample")


class Hypothesis(Rec):
    id: Literal["world_offset", "tool_offset", "world_and_tool", "timing", "tool_rotation",
                "world_rotation"]
    kind: Literal["position", "orientation"]
    estimate: dict[str, Any]
    ci95: dict[str, Any] = Field(description="Half widths, from the fit's residual spread")
    identifiable: bool
    why: str
    fit_rms: float | None
    holdout_before: float | None
    holdout_after: float | None
    supported: bool = False
    rank: int | None = None


class Draft(Rec):
    """A correction to review. Never applied, never approved here."""
    hypothesis: str
    target: Literal["model", "calibration", "mapping"]
    change: str
    values: dict[str, Any]
    holdout_before: float | None
    holdout_after: float | None
    status: Literal["draft"] = "draft"
    applied: Literal[False] = False
    needs_review: Literal[True] = True


class Binding(Rec):
    model_sha256: str
    recording_sha256: str
    calibration_revision: str | None
    mapping_sha256: str


class Track(Rec):
    schema_: Literal["rdsa.tcp-track"] = Field(default="rdsa.tcp-track", alias="schema")
    version: str = VERSION
    binding: Binding
    base: str
    model_frame: str
    joints: tuple[str, ...] = Field(description="The model joints, in the order of each q")
    tolerance: Tolerance
    samples: tuple[Sample, ...]
    position: Stat | None
    angle: Stat | None
    by_set: dict[str, dict[str, Stat | None]]
    direction: dict[str, Any] | None = Field(description="Mean residual vector in the base and "
                                             "in the tool frame, with its length")
    exclusions: dict[str, Any]
    separability: float | None = Field(description="0: world and tool offsets look the same; 1: "
                                       "fully separable")
    hypotheses: tuple[Hypothesis, ...]
    conclusion: dict[str, Conclusion]
    explanation: dict[str, str]
    drafts: tuple[Draft, ...]
    warnings: dict[str, tuple[Diagnostic, ...]] = Field(description="timing, frames and "
                                                        "evidence, kept apart from model errors")
    checks: tuple[Check, ...]
    report: VerificationReport
    independent: bool = Field(description="The independent verification badge")

    def as_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True)

    def redacted(self) -> dict[str, Any]:
        """For sharing: statistics, hypotheses and checks, without a recorded value or pose."""
        data = self.as_dict()
        data["samples"] = []
        data["redacted"] = True
        return data


# Small linear algebra --------------------------------------------------------------------------

def _sub(a: Sequence[float], b: Sequence[float]) -> Vector:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _add(a: Sequence[float], b: Sequence[float]) -> Vector:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _scale(a: Sequence[float], s: float) -> Vector:
    return (a[0] * s, a[1] * s, a[2] * s)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a: Sequence[float]) -> float:
    return math.sqrt(_dot(a, a))


def _t(m: fk.Matrix) -> fk.Matrix:
    return tuple(tuple(m[j][i] for j in range(3)) for i in range(3))  # type: ignore[return-value]


def _matrix(q: Sequence[float]) -> fk.Matrix:
    n = math.sqrt(sum(v * v for v in q))
    x, y, z, w = (v / n for v in q)
    return ((1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)),
            (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)),
            (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)))


def _solve(a: list[list[float]], b: list[float]) -> list[float] | None:
    """Gauss-Jordan with partial pivoting; None if singular."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        for r in range(n):
            if r != col:
                f = m[r][col] / m[col][col]
                m[r] = [x - f * y for x, y in zip(m[r], m[col], strict=True)]
    return [m[i][n] / m[i][i] for i in range(n)]


def _inverse(a: list[list[float]]) -> list[list[float]] | None:
    n = len(a)
    cols = []
    for j in range(n):
        x = _solve(a, [1.0 if i == j else 0.0 for i in range(n)])
        if x is None:
            return None
        cols.append(x)
    return [[cols[j][i] for j in range(n)] for i in range(n)]


def _largest_singular(m: fk.Matrix) -> tuple[float, Vector]:
    """Largest singular value of m and its right singular vector, by power iteration on m^T m."""
    mtm = fk._mul(_t(m), m)
    v: Vector = (0.577, 0.578, 0.579)
    value = 0.0
    for _ in range(200):
        w = fk._apply(mtm, v)
        n = _norm(w)
        if n < 1e-15:
            return 0.0, (1.0, 0.0, 0.0)
        v = _scale(w, 1 / n)
        value = n
    return math.sqrt(value), v


def _mean_rotation(rotations: Sequence[fk.Matrix]) -> fk.Quaternion:
    """Quaternion mean, each sign aligned with the first."""
    quats = [fk.quaternion(r) for r in rotations]
    first = quats[0]
    total = [0.0, 0.0, 0.0, 0.0]
    for q in quats:
        sign = 1.0 if sum(a * b for a, b in zip(q, first, strict=True)) >= 0 else -1.0
        total = [t + sign * v for t, v in zip(total, q, strict=True)]
    n = math.sqrt(sum(v * v for v in total))
    return tuple(v / n for v in total)  # type: ignore[return-value]


# Statistics ------------------------------------------------------------------------------------

def _percentile(sorted_values: Sequence[float], p: float) -> float:
    """Nearest rank."""
    k = max(1, math.ceil(p * len(sorted_values)))
    return sorted_values[k - 1]


def _median(values: Sequence[float]) -> float:
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _stat(values: Sequence[tuple[int, float]]) -> Stat | None:
    if not values:
        return None
    s = sorted(v for _, v in values)
    n = len(s)
    half = 0.98 * math.sqrt(n)  # 1.96 sqrt(n) / 2
    lo = max(0, math.floor(n / 2 - half) - 1 if n > 1 else 0)
    hi = min(n - 1, math.ceil(n / 2 + half))
    worst = max(values, key=lambda iv: iv[1])[0]
    return Stat(n=n, median=_median(s), median_ci95=(s[lo], s[hi]), p95=_percentile(s, 0.95),
                max=s[-1], rms=math.sqrt(sum(v * v for v in s) / n), worst=worst)


def _outliers(values: Sequence[float], floor: float) -> list[bool]:
    if len(values) < 5:
        return [False] * len(values)
    med = _median(values)
    mad = _median([abs(v - med) for v in values]) * 1.4826
    limit = med + max(OUTLIER_SPREAD * mad, floor)
    return [v > limit for v in values]


def _rms(values: Iterable[float]) -> float | None:
    values = list(values)
    return math.sqrt(sum(v * v for v in values) / len(values)) if values else None


# The comparison --------------------------------------------------------------------------------

def _digest_pairs(pairs: Iterable[Pair]) -> str:
    h = hashlib.sha256()
    for p in pairs:
        o = p.observation
        h.update(repr((p.t, p.q, o.xyz, o.quat)).encode())
    return "sha256:" + h.hexdigest()


def _frames(mapping: Mapping, calibration: Calibration, base: str) -> tuple[Check, Frame | None,
                                                                            Frame | None]:
    missing = [name for name in ("observed_frame", "reference_frame", "model_frame")
               if not getattr(mapping, name)]
    found: list[Diagnostic] = []
    if missing:
        found.append(Diagnostic(
            code="CLARIFICATION_FRAMES", path=missing[0],
            message="a comparison needs the observed frame, the frame it is given in and the "
                    "model frame it is aligned to",
            next_action="Give observed_frame, reference_frame and model_frame."))
    reference = calibration.reference_in_base
    if reference is None and mapping.reference_frame and mapping.reference_frame == base:
        reference = Frame()
    if reference is None and not missing:
        found.append(Diagnostic(
            code="CALIBRATION_MISSING", path="calibration.reference_in_base",
            entity=mapping.reference_frame,
            message=f"where {mapping.reference_frame} is in {base} is not given",
            next_action="Give the calibrated pose of the reference frame in the model's base, "
                        "with its revision."))
    marker = calibration.observed_in_model
    if marker is None and mapping.observed_frame and \
            mapping.observed_frame == mapping.model_frame:
        marker = Frame()
    if marker is None and not missing:
        found.append(Diagnostic(
            code="CALIBRATION_MISSING", path="calibration.observed_in_model",
            entity=mapping.observed_frame,
            message=f"where {mapping.observed_frame} is on {mapping.model_frame} is not given",
            next_action="Give the pose of the observed frame in the model frame, or observe "
                        "the model frame itself."))
    if found:
        return (Check(id="frames_aligned", status="unknown", summary="the recording is not "
                      "aligned with the model, so its residuals are not computed",
                      diagnostics=tuple(found)), None, None)
    return (Check(id="frames_aligned", status="pass", summary=(
        f"{mapping.observed_frame} in {mapping.reference_frame} brought to {mapping.model_frame}"
        f" in {base}")), reference, marker)


def _samples(joints: dict[str, fk.Joint], pairs: Sequence[tuple[Pair, Set]], mapping: Mapping,
             base: str, reference: Frame, marker: Frame) -> list[Sample]:
    ref = Pose(reference.xyz, reference.quat)
    mark = Pose(marker.xyz, marker.quat)
    out = []
    for i, (pair, which) in enumerate(pairs):
        values = dict(zip(mapping.model_joints, pair.q, strict=True))
        tool = fk.link_pose(joints, mapping.model_frame or "", values, base)
        predicted = compose(tool, mark)
        o = pair.observation
        observed = compose(ref, Pose(o.xyz, o.quat or (0.0, 0.0, 0.0, 1.0)))
        e = _sub(observed.xyz, predicted.xyz)
        rp = _matrix(predicted.quat)
        out.append(Sample(
            index=i, t=pair.t, row=o.row, set=which, method=pair.method, skew_s=pair.skew_s,
            q=pair.q, predicted=Frame(xyz=predicted.xyz, quat=predicted.quat),
            observed=Frame(xyz=observed.xyz, quat=observed.quat),
            has_orientation=o.quat is not None,
            residual=e, residual_tool=fk._apply(_t(rp), e), position_m=_norm(e),
            angle_rad=fk.angle_between(predicted.quat, observed.quat) if o.quat else None))
    return out


def _rotvec(q: Sequence[float]) -> Vector:
    """The rotation vector of a quaternion, the short way round."""
    x, y, z, w = q
    if w < 0:
        x, y, z, w = -x, -y, -z, -w
    s = math.sqrt(x * x + y * y + z * z)
    if s < 1e-15:
        return (0.0, 0.0, 0.0)
    angle = 2 * math.atan2(s, w)
    return (x / s * angle, y / s * angle, z / s * angle)


def _turn(a: Sequence[float], b: Sequence[float]) -> Vector:
    """The rotation vector, in the base, that takes orientation a to b."""
    return _rotvec(fk.quaternion(fk._mul(_matrix(b), _t(_matrix(a)))))


def _velocities(samples: Sequence[Sample]) -> list[tuple[Vector, Vector] | None]:
    """Linear and angular velocity of the predicted frame, by central differences within a set;
    None where the neighbours are too far apart in time to say."""
    out: list[tuple[Vector, Vector] | None] = []
    for i, s in enumerate(samples):
        before = samples[i - 1] if i > 0 and samples[i - 1].set == s.set else None
        after = samples[i + 1] if i + 1 < len(samples) and samples[i + 1].set == s.set else None
        a, b = before or s, after or s
        dt = b.t - a.t
        if dt <= 0 or dt > 0.25:
            out.append(None)
            continue
        out.append((_scale(_sub(b.predicted.xyz, a.predicted.xyz), 1 / dt),
                    _scale(_turn(a.predicted.quat, b.predicted.quat), 1 / dt)))
    return out


Predict = Callable[[Sample, Vector | None], Vector]


def _evaluate(rows: Sequence[tuple[Sample, Vector | None]], predict: Predict) -> float | None:
    return _rms(_norm(_sub(s.residual, predict(s, v))) for s, v in rows)


def _position_hypotheses(fit: list[tuple[Sample, Vector | None]],
                         hold: list[tuple[Sample, Vector | None]]
                         ) -> tuple[list[Hypothesis], float]:
    n = len(fit)
    rots = [_matrix(s.predicted.quat) for s, _ in fit]
    mean_r = tuple(tuple(sum(r[i][j] for r in rots) / n for j in range(3))
                   for i in range(3))  # type: ignore[assignment]
    top, direction = _largest_singular(mean_r)  # type: ignore[arg-type]
    separability = max(0.0, 1.0 - top)
    before = _rms(s.position_m for s, _ in hold)
    found = []

    def done(hid: Any, estimate: dict[str, Any], ci: dict[str, Any], identifiable: bool,
             why: str, predict: Predict | None) -> None:
        found.append(Hypothesis(
            id=hid, kind="position", estimate=estimate, ci95=ci, identifiable=identifiable,
            why=why, fit_rms=_evaluate(fit, predict) if predict else None,
            holdout_before=before, holdout_after=_evaluate(hold, predict) if predict else None))

    w = _scale(tuple(sum(s.residual[k] for s, _ in fit) for k in range(3)), 1 / n)
    spread_w = _rms(_norm(_sub(s.residual, w)) for s, _ in fit) or 0.0
    se = 1.96 * spread_w / math.sqrt(3 * n)
    done("world_offset", {"xyz_m": list(w), "norm_m": _norm(w)}, {"xyz_m": se},
         True, "one shift of all observations in the base", lambda s, v: w)

    d = _scale(tuple(sum(s.residual_tool[k] for s, _ in fit) for k in range(3)), 1 / n)

    def tool(s: Sample, v: Vector | None) -> Vector:
        return fk._apply(_matrix(s.predicted.quat), d)

    spread_d = _rms(_norm(_sub(s.residual, tool(s, None))) for s, _ in fit) or 0.0
    done("tool_offset", {"xyz_m": list(d), "norm_m": _norm(d)},
         {"xyz_m": 1.96 * spread_d / math.sqrt(3 * n)}, True,
         "one offset of the observed point in the tool frame", tool)

    # Both at once: [I R_i] [w; d] = e_i, by the normal equations.
    if separability >= SEPARABLE:
        ata = [[0.0] * 6 for _ in range(6)]
        atb = [0.0] * 6
        for (s, _), r in zip(fit, rots, strict=True):
            a = [[1.0 if i == j else 0.0 for j in range(3)] + list(r[i]) for i in range(3)]
            for i in range(6):
                for j in range(6):
                    ata[i][j] += sum(a[k][i] * a[k][j] for k in range(3))
                atb[i] += sum(a[k][i] * s.residual[k] for k in range(3))
        x = _solve(ata, atb)
        inv = _inverse(ata)
        if x is not None and inv is not None:
            w2: Vector = (x[0], x[1], x[2])
            d2: Vector = (x[3], x[4], x[5])

            def both(s: Sample, v: Vector | None) -> Vector:
                return _add(w2, fk._apply(_matrix(s.predicted.quat), d2))

            sigma = (_rms(_norm(_sub(s.residual, both(s, None))) for s, _ in fit) or 0.0) / \
                math.sqrt(3)
            half = [1.96 * sigma * math.sqrt(max(inv[i][i], 0.0)) for i in range(6)]
            done("world_and_tool", {"world_xyz_m": list(w2), "tool_xyz_m": list(d2)},
                 {"world_xyz_m": half[:3], "tool_xyz_m": half[3:]}, True,
                 "a base shift and a tool offset together", both)
    else:
        done("world_and_tool", {}, {}, False, (
            "the tool hardly turns: in the tool direction "
            f"{[round(v, 3) for v in direction]} a base shift and a tool offset look the same"),
            None)

    moving = [(s, v) for s, v in fit if v is not None]
    vv = sum(_dot(v, v) for _, v in moving if v is not None)
    speed = math.sqrt(vv / len(moving)) if moving else 0.0
    if speed >= MOVING:
        # Observed at label t is where the tool was at t - delay: e = -v delay.
        delay = -sum(_dot(v, s.residual) for s, v in moving if v is not None) / vv

        def late(s: Sample, v: Vector | None) -> Vector:
            return _scale(v, -delay) if v is not None else (0.0, 0.0, 0.0)

        sigma = (_rms(_norm(_sub(s.residual, late(s, v))) for s, v in moving) or 0.0) / \
            math.sqrt(3)
        done("timing", {"delay_s": delay}, {"delay_s": 1.96 * sigma / math.sqrt(vv)}, True,
             "the observations are stamped later than the joints (negative: earlier)", late)
    else:
        done("timing", {}, {}, False, f"the tool moves at {speed:.4f} m/s rms; a clock offset "
             "does not show", None)
    return found, separability


def _orientation_hypotheses(fit: list[tuple[Sample, Vector | None]],
                            hold: list[tuple[Sample, Vector | None]]) -> list[Hypothesis]:
    """fit and hold: samples with orientation, and the angular velocity of the predicted frame."""
    before = _rms(s.angle_rad or 0.0 for s, _ in hold)
    n = len(fit)
    found = []
    for hid, side in (("tool_rotation", "tool"), ("world_rotation", "world")):
        turns = [fk._mul(_t(_matrix(s.predicted.quat)), _matrix(s.observed.quat))
                 if side == "tool" else
                 fk._mul(_matrix(s.observed.quat), _t(_matrix(s.predicted.quat))) for s, _ in fit]
        c = _mean_rotation(turns)

        def corrected(s: Sample, c: fk.Quaternion = c, side: str = side) -> float:
            p = _matrix(s.predicted.quat)
            moved = fk._mul(p, _matrix(c)) if side == "tool" else fk._mul(_matrix(c), p)
            return fk.angle_between(fk.quaternion(moved), s.observed.quat)

        fit_after = _rms(corrected(s) for s, _ in fit) or 0.0
        found.append(Hypothesis(
            id=hid, kind="orientation",  # type: ignore[arg-type]
            estimate={"quat": list(c), "angle_rad": fk.angle_between((0, 0, 0, 1), c)},
            ci95={"angle_rad": 1.96 * fit_after / math.sqrt(3 * n)}, identifiable=True,
            why="one turn of the observed frame in the tool frame" if side == "tool" else
            "one turn of all observations in the base",
            fit_rms=fit_after, holdout_before=before,
            holdout_after=_rms(corrected(s) for s, _ in hold)))

    # Stamped late by delay: the observed turn lags the predicted one by -w delay.
    turning = [(s, w) for s, w in fit if w is not None]
    ww = sum(_dot(w, w) for _, w in turning if w is not None)
    rate = math.sqrt(ww / len(turning)) if turning else 0.0
    if rate >= MOVING:
        delay = -sum(_dot(w, _turn(s.predicted.quat, s.observed.quat))
                     for s, w in turning if w is not None) / ww

        def late(s: Sample, w: Vector | None) -> float:
            r = _turn(s.predicted.quat, s.observed.quat)
            return _norm(_add(r, _scale(w, delay)) if w is not None else r)

        after = _rms(late(s, w) for s, w in turning) or 0.0
        found.append(Hypothesis(
            id="timing", kind="orientation", estimate={"delay_s": delay},
            ci95={"delay_s": 1.96 * after / math.sqrt(3 * ww)}, identifiable=True,
            why="the observed orientation lags the joints (negative: leads)", fit_rms=after,
            holdout_before=before, holdout_after=_rms(late(s, w) for s, w in hold)))
    else:
        found.append(Hypothesis(id="timing", kind="orientation", estimate={}, ci95={},
                                identifiable=False, why=f"the tool turns at {rate:.4f} rad/s "
                                "rms; a clock offset does not show", fit_rms=None,
                                holdout_before=before, holdout_after=None))
    return found


def _rank(hypotheses: list[Hypothesis], kind: str, separability: float | None,
          tolerance: float) -> tuple[list[Hypothesis], Conclusion, str]:
    mine = [h for h in hypotheses if h.kind == kind]

    def unit(v: float | None) -> str:
        v = v or 0.0
        return f"{v * 1000:.3f} mm" if kind == "position" else f"{v * 1000:.3f} mrad"

    before = next((h.holdout_before for h in mine if h.holdout_before is not None), None)
    if before is None:
        return mine, "no_data", "no samples to judge on"
    if before <= tolerance:
        return mine, "within_tolerance", (
            f"the holdout residual, {unit(before)} rms, is already within {unit(tolerance)}")
    candidates = sorted((h for h in mine if h.identifiable and h.holdout_after is not None and
                         h.holdout_after <= EXPLAINS * before),
                        key=lambda h: h.holdout_after or 0.0)
    simple = [h for h in candidates if h.id != "world_and_tool"]
    both = next((h for h in candidates if h.id == "world_and_tool"), None)
    ordered = simple + ([both] if both else [])
    if both and simple and (both.holdout_after or 0) * CLEARLY < (simple[0].holdout_after or 0):
        ordered = [both, *simple]
    ranked = {h.id: i + 1 for i, h in enumerate(ordered)}
    out = [h.model_copy(update={"rank": ranked.get(h.id)}) for h in mine]
    if not ordered:
        return out, "unexplained", ("no single cause halves the holdout residual: look at joint "
                                    "conventions, link lengths or the recording itself")
    first = ordered[0]
    second = ordered[1] if len(ordered) > 1 else None
    pair = {first.id, second.id} if second else set()
    if kind == "position" and separability is not None and separability < SEPARABLE and \
            {"world_offset", "tool_offset"} <= {h.id for h in candidates}:
        return out, "underdetermined", (
            "a base shift and a tool offset explain the data equally: the tool does not turn "
            "enough to tell them apart. Record more orientations")
    if kind == "orientation" and pair == {"tool_rotation", "world_rotation"} and \
            (second.holdout_after or 0) <= CLEARLY * (first.holdout_after or 0):  # type: ignore
        return out, "underdetermined", (
            "a turn in the tool and a turn in the base explain the data equally. Record more "
            "orientations")
    if second is not None and (second.holdout_after or 0) <= CLEARLY * (first.holdout_after or 0) \
            and not (first.id == "world_and_tool" or second.id == "world_and_tool"):
        return out, "ambiguous", (f"{first.id} and {second.id} explain the holdout about as well")
    out = [h.model_copy(update={"supported": h.id == first.id}) for h in out]
    return out, "supported", (f"{first.id} leaves {unit(first.holdout_after)} of "
                              f"{unit(before)} rms on the holdout")


def _draft(h: Hypothesis, mapping: Mapping) -> Draft:
    if h.id == "tool_offset":
        return Draft(hypothesis=h.id, target="model", change=(
            f"move {mapping.model_frame} by xyz in its own frame, in the description's source"),
            values={"frame": mapping.model_frame, "xyz_m": h.estimate["xyz_m"]},
            holdout_before=h.holdout_before, holdout_after=h.holdout_after)
    if h.id == "world_offset":
        return Draft(hypothesis=h.id, target="calibration", change=(
            f"the reference {mapping.reference_frame} is off by xyz in the base: calibrate it "
            "again; the model is not changed"), values={"xyz_m": h.estimate["xyz_m"]},
            holdout_before=h.holdout_before, holdout_after=h.holdout_after)
    if h.id == "timing":
        clock = mapping.observation_clock or mapping.clock
        return Draft(hypothesis=h.id, target="mapping", change=(
            "the observation clock offset of the mapping"), values={
                "observation_clock.offset_s": clock.offset_s - h.estimate["delay_s"]},
            holdout_before=h.holdout_before, holdout_after=h.holdout_after)
    if h.id == "world_and_tool":
        return Draft(hypothesis=h.id, target="model", change=(
            f"move {mapping.model_frame} by tool_xyz in its own frame, and calibrate the "
            "reference again for world_xyz"), values=dict(h.estimate),
            holdout_before=h.holdout_before, holdout_after=h.holdout_after)
    return Draft(hypothesis=h.id, target="model" if h.id == "tool_rotation" else "calibration",
                 change=(f"turn {mapping.model_frame} by quat in its own frame" if
                         h.id == "tool_rotation" else "the reference is turned: calibrate it "
                         "again"), values=dict(h.estimate),
                 holdout_before=h.holdout_before, holdout_after=h.holdout_after)


def _timing_warnings(samples: Sequence[Sample], alignment: Alignment,
                     hypotheses: Sequence[Hypothesis]) -> list[Diagnostic]:
    found = []
    nearest = sum(s.method == "nearest" for s in samples)
    if nearest:
        found.append(Diagnostic(
            code="TRACK_NEAREST_SAMPLES", severity="info", observed=nearest,
            message=f"{nearest} observations were paired with the nearest joint state, up to "
                    f"{max(s.skew_s for s in samples):.4f} s away, not interpolated",
            next_action="Record joints faster, or lower max_skew_s to leave them out."))
    if alignment.unpaired.get("skew") or alignment.unpaired.get("gap"):
        found.append(Diagnostic(
            code="TRACK_UNPAIRED", severity="info", observed=dict(alignment.unpaired),
            message="some observations had no joint state close enough in time"))
    timing = next((h for h in hypotheses if h.id == "timing"), None)
    if timing is not None and timing.identifiable and "delay_s" in timing.estimate:
        delay = timing.estimate["delay_s"]
        if abs(delay) > 3 * timing.ci95.get("delay_s", 0.0) and abs(delay) > 1e-3:
            found.append(Diagnostic(
                code="TRACK_CLOCK_OFFSET", severity="warning", observed=round(delay, 6),
                message=f"the residuals follow the velocity, as if the observations were "
                        f"stamped {delay * 1000:.1f} ms late: a clock problem, not the model",
                next_action="Check the clock offset of the observations before reading the "
                            "residuals as a model error."))
    return found


def compare_track(urdf: str | ResolvedModel, alignment: Alignment, mapping: Mapping, *,
                  holdout: Alignment | None = None, base: str | None = None,
                  calibration: Calibration | None = None, tolerance: Tolerance | None = None,
                  recording_sha256: str | None = None, rejected: dict[str, int] | None = None,
                  holdout_share: float = 1 / 3) -> Track:
    """The recorded path against the model.

    holdout: a separate recording to judge hypotheses on. Without it, the last holdout_share of
    the samples in time are held out. rejected: the rows the readers refused, by reason.
    """
    calibration = calibration or Calibration()
    tolerance = tolerance or Tolerance()
    joints = joints_of(urdf)
    if isinstance(urdf, ResolvedModel):
        model_sha256, model_bytes = "sha256:" + urdf.identity.urdf_sha256, None
    else:
        model_sha256 = "sha256:" + hashlib.sha256(urdf.encode()).hexdigest()
        model_bytes = len(urdf.encode())
    roots = {j.parent for j in joints.values()} - set(joints)
    base = base or (sorted(roots)[0] if roots else "")
    model_frame = mapping.model_frame or ""

    pairs: list[tuple[Pair, Set]] = []
    if holdout is not None:
        pairs = [(p, "fit") for p in alignment.pairs] + [(p, "holdout") for p in holdout.pairs]
    else:
        cut = len(alignment.pairs) - round(len(alignment.pairs) * holdout_share)
        pairs = [(p, "fit" if i < cut else "holdout") for i, p in enumerate(alignment.pairs)]
    recording = recording_sha256 or _digest_pairs(p for p, _ in pairs)
    revision = calibration.revision or mapping.calibration_revision
    binding = Binding(model_sha256=model_sha256,
                      recording_sha256=recording, calibration_revision=revision,
                      mapping_sha256=digest_of(mapping.model_dump(mode="json", by_alias=True)))

    frames, reference, marker = _frames(mapping, calibration, base)
    evidence = next((c for c in alignment.checks if c.id == "independent_evidence"),
                    Check(id="independent_evidence", status="unknown",
                          summary="the origin of the poses is not known"))
    if model_frame and model_frame not in joints and model_frame != base:
        frames = Check(id="frames_aligned", status="fail", summary="not a link of the model",
                       diagnostics=(Diagnostic(code="TRACK_UNKNOWN_FRAME", entity=model_frame,
                                               message=f"{model_frame} is not a link of the "
                                                       "model"),))
        reference = marker = None

    samples: list[Sample] = []
    if reference is not None and marker is not None:
        samples = _samples(joints, pairs, mapping, base, reference, marker)
    flags = _outliers([s.position_m for s in samples], 3 * tolerance.position_m)
    samples = [s.model_copy(update={"outlier": f}) for s, f in zip(samples, flags, strict=True)]

    def stats(chosen: Sequence[Sample]) -> dict[str, Stat | None]:
        return {"position": _stat([(s.index, s.position_m) for s in chosen]),
                "angle": _stat([(s.index, s.angle_rad) for s in chosen
                                if s.angle_rad is not None])}

    overall = stats(samples)
    by_set = {name: stats([s for s in samples if s.set == name]) for name in ("fit", "holdout")}

    hypotheses: list[Hypothesis] = []
    separability: float | None = None
    conclusion: dict[str, Conclusion] = {}
    explanation: dict[str, str] = {}
    drafts: list[Draft] = []
    direction = None
    if samples:
        mean = _scale(tuple(sum(s.residual[k] for s in samples) for k in range(3)),
                      1 / len(samples))
        mean_tool = _scale(tuple(sum(s.residual_tool[k] for s in samples) for k in range(3)),
                           1 / len(samples))
        direction = {"base_m": list(mean), "tool_m": list(mean_tool), "base_norm_m": _norm(mean),
                     "tool_norm_m": _norm(mean_tool)}
        velocity = _velocities(samples)
        rows = [(s, v) for s, v in zip(samples, velocity, strict=True) if not s.outlier]
        fit = [(s, v[0] if v else None) for s, v in rows if s.set == "fit"]
        hold = [(s, v[0] if v else None) for s, v in rows if s.set == "holdout"]
        if fit and hold:
            found, separability = _position_hypotheses(fit, hold)
            hypotheses.extend(found)
            ofit = [(s, v[1] if v else None) for s, v in rows
                    if s.set == "fit" and s.angle_rad is not None]
            ohold = [(s, v[1] if v else None) for s, v in rows
                     if s.set == "holdout" and s.angle_rad is not None]
            if ofit and ohold:
                hypotheses.extend(_orientation_hypotheses(ofit, ohold))
        for kind, tol in (("position", tolerance.position_m), ("orientation", tolerance.angle_rad)):
            if not any(h.kind == kind for h in hypotheses):
                if kind == "position" or any(s.angle_rad is not None for s in samples):
                    conclusion[kind] = "no_data"
                    explanation[kind] = "a hypothesis needs fit and holdout samples"
                continue
            ranked, said, why = _rank(hypotheses, kind, separability, tol)
            hypotheses = [h for h in hypotheses if h.kind != kind] + ranked
            conclusion[kind], explanation[kind] = said, why
            if said == "supported":
                drafts.extend(_draft(h, mapping) for h in ranked if h.supported and not any(
                    d.hypothesis == h.id for d in drafts))
    else:
        conclusion["position"] = "unaligned" if frames.status != "pass" else "no_data"
        explanation["position"] = frames.summary if frames.status != "pass" else "no samples"

    pos, ang = overall["position"], overall["angle"]
    if not samples:
        residual = Check(id="tcp_residuals", status="unknown" if frames.status != "pass" else
                         "not_run", summary="no residuals: " + explanation["position"])
    else:
        bad = []
        if pos and pos.p95 > tolerance.position_m:
            bad.append(Diagnostic(
                code="TRACK_POSITION_RESIDUAL", entity=model_frame, expected=tolerance.position_m,
                observed=pos.p95, message=f"p95 position residual {pos.p95 * 1000:.3f} mm is over "
                f"{tolerance.position_m * 1000:.3f} mm; worst at sample {pos.worst}",
                next_action="Read the hypotheses before changing the model."))
        if ang and ang.p95 > tolerance.angle_rad:
            bad.append(Diagnostic(
                code="TRACK_ANGLE_RESIDUAL", entity=model_frame, expected=tolerance.angle_rad,
                observed=ang.p95, message=f"p95 angle residual {ang.p95:.5f} rad is over "
                f"{tolerance.angle_rad:.5f} rad; worst at sample {ang.worst}"))
        residual = Check(id="tcp_residuals", status="fail" if bad else "pass", summary=(
            f"p95 {pos.p95 * 1000:.3f} mm" if pos else "no positions") + (
            f", {ang.p95:.5f} rad" if ang else ", no orientations"), diagnostics=tuple(bad))
    checks = (frames, evidence, residual)

    model_identity = ArtifactIdentity(kind="file", digest=binding.model_sha256, files=1,
                                      bytes=model_bytes if model_bytes is not None else 0)
    made = producer("tcp_track", VERSION, f"rdsa.applications.tracking {VERSION}", {
        "recording_sha256": recording, "calibration_revision": revision,
        "mapping_sha256": binding.mapping_sha256, "base": base, "model_frame": model_frame,
        "tolerance": tolerance.model_dump(mode="json")})
    verdict = report("recording", Subject(artifact=model_identity), made, checks, REQUIRED)

    frame_warnings = list(frames.diagnostics)
    if any(h.supported and h.id == "world_offset" for h in hypotheses):
        frame_warnings.append(Diagnostic(
            code="TRACK_FRAME_SHIFT", severity="warning", message=(
                "the residual is one shift in the base: a calibration of the reference, not the "
                "model"), next_action="Calibrate the reference frame again."))
    evidence_warnings = list(evidence.diagnostics)
    if mapping.origin == "controller_derived":
        evidence_warnings.append(Diagnostic(
            code="TRACK_CONTROLLER_DERIVED", severity="warning", path="origin", message=(
                "the controller's own kinematics computed these poses; agreement may share its "
                "errors"), next_action="Measure the TCP independently for a verification."))
    exclusions = {
        "unpaired": dict(alignment.unpaired) | ({f"holdout_{k}": v for k, v in
                                                 holdout.unpaired.items()} if holdout else {}),
        "rejected_rows": dict(rejected or {}),
        "outliers": [{"index": s.index, "row": s.row, "set": s.set, "position_m": s.position_m}
                     for s in samples if s.outlier],
        "without_orientation": sum(not s.has_orientation for s in samples),
    }
    return Track(binding=binding, base=base, model_frame=model_frame,
                 joints=mapping.model_joints, tolerance=tolerance,
                 samples=tuple(samples), position=pos, angle=ang, by_set=by_set,
                 direction=direction, exclusions=exclusions, separability=separability,
                 hypotheses=tuple(hypotheses), conclusion=conclusion, explanation=explanation,
                 drafts=tuple(drafts), warnings={
                     "timing": tuple(_timing_warnings(samples, alignment, hypotheses)),
                     "frames": tuple(frame_warnings), "evidence": tuple(evidence_warnings)},
                 checks=checks, report=verdict, independent=verdict.status == "pass")


# From recorded text, for the CLI and the server -------------------------------------------------

def _rows(text: str) -> list[dict[str, str]]:
    import csv
    import io
    return list(csv.DictReader(io.StringIO(text)))


def track_text(model: str | ResolvedModel, mapping_data: dict[str, Any], joints_csv: str,
               observations_csv: str, *, holdout_joints_csv: str | None = None,
               holdout_observations_csv: str | None = None,
               calibration: dict[str, Any] | None = None,
               tolerance: dict[str, Any] | None = None) -> Track:
    """Read, pair and compare CSV text. Raises DiagnosticError for what must be answered first
    (an unmapped joint, a clock, the origin) or for a mapping that does not validate."""
    joint_rows = _rows(joints_csv)
    model_joints = list(mapping_data.get("model_joints") or ())
    asked = requirements(mapping_data, list(joint_rows[0]) if joint_rows else [], model_joints)
    if asked:
        raise DiagnosticError(asked)
    try:
        mapping = Mapping.model_validate(mapping_data)
        cal = Calibration.model_validate(calibration or {})
        tol = Tolerance.model_validate(tolerance or {})
    except ValueError as error:
        raise DiagnosticError([Diagnostic(code="TRACK_INPUT_INVALID", message=str(error)[:500],
                                          next_action="Correct the mapping, calibration or "
                                                      "tolerance.")]) from error
    rejected: dict[str, int] = {}

    def paired(jtext: str, otext: str) -> Alignment:
        jt, ot = _Tally(), _Tally()
        found = align(list(joint_samples(_rows(jtext), mapping, jt)),
                      list(observations(_rows(otext), mapping, ot)), mapping)
        for prefix, tally in (("joints", jt), ("observations", ot)):
            for reason, count in tally.intake().rejected.items():
                if count:
                    key = f"{prefix}_{reason}"
                    rejected[key] = rejected.get(key, 0) + count
        return found

    fit = paired(joints_csv, observations_csv)
    hold = paired(holdout_joints_csv, holdout_observations_csv) if holdout_joints_csv and \
        holdout_observations_csv else None
    digest = hashlib.sha256()
    for text in (joints_csv, observations_csv, holdout_joints_csv or "",
                 holdout_observations_csv or ""):
        digest.update(hashlib.sha256(text.encode()).digest())
    return compare_track(model, fit, mapping, holdout=hold, calibration=cal, tolerance=tol,
                         recording_sha256="sha256:" + digest.hexdigest(), rejected=rejected)


def main(argv: Sequence[str] | None = None) -> int:
    """python3 -m rdsa.applications.tracking: exit 0 pass, 1 fail, 2 unknown or not run, 3 bad
    input. Writes only the --out file, if one is named."""
    import argparse
    import json
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(prog="python3 -m rdsa.applications.tracking",
                                     description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("--urdf", type=Path, required=True)
    parser.add_argument("--mapping", type=Path, required=True, help="rdsa.recording-mapping")
    parser.add_argument("--joints", type=Path, required=True, help="joint CSV")
    parser.add_argument("--observations", type=Path, required=True, help="TCP CSV")
    parser.add_argument("--holdout-joints", type=Path)
    parser.add_argument("--holdout-observations", type=Path)
    parser.add_argument("--calibration", type=Path, help="JSON: revision, reference_in_base, "
                        "observed_in_model")
    parser.add_argument("--position-mm", type=float, default=1.0)
    parser.add_argument("--angle-mrad", type=float, default=5.0)
    parser.add_argument("--redacted", action="store_true", help="no recorded value in --out")
    parser.add_argument("--out", type=Path, help="write the full result as JSON here")
    args = parser.parse_args(argv)

    def read(path: Path | None) -> str | None:
        return path.read_text(encoding="utf-8") if path else None

    try:
        result = track_text(
            args.urdf.read_text(encoding="utf-8"),
            json.loads(args.mapping.read_text(encoding="utf-8")),
            args.joints.read_text(encoding="utf-8"),
            args.observations.read_text(encoding="utf-8"),
            holdout_joints_csv=read(args.holdout_joints),
            holdout_observations_csv=read(args.holdout_observations),
            calibration=json.loads(args.calibration.read_text(encoding="utf-8"))
            if args.calibration else None,
            tolerance={"position_m": args.position_mm / 1000, "angle_rad": args.angle_mrad / 1000})
    except (OSError, ValueError, DiagnosticError, fk.KinematicsError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 3
    if args.out:
        data = result.redacted() if args.redacted else result.as_dict()
        args.out.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    for check in result.checks:
        print(f"{check.status.upper():8} {check.id}: {check.summary}")
    for kind, said in result.conclusion.items():
        print(f"{kind}: {said}: {result.explanation.get(kind, '')}")
    for group, found in result.warnings.items():
        for d in found:
            print(f"warning ({group}) {d.code}: {d.message}")
    print("independent verification: " + ("yes" if result.independent else "no"))
    return {"pass": 0, "fail": 1}.get(result.report.status, 2)


if __name__ == "__main__":
    raise SystemExit(main())
