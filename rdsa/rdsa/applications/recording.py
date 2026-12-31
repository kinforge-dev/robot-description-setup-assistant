"""Recorded joint and tool poses, read offline for comparison with a model (#329).

A recording is only comparable with a model once its clock, joint order, units and frames are
explicit. ``Mapping`` says them; nothing is inferred from column order or guessed from names.
The readers stream: a recording of millions of rows is never held in memory, only the pairs
that a comparison needs.

What it never does: connect to a robot or a driver, publish to ROS topics, play a bag back, or
send a command. The optional rosbag2 reader opens a bag file read-only with rosbag2_py and
deserializes messages; it does not initialise rclpy or create a node. Customer recordings stay
on this machine; ``summary`` gives counts and spans without values, for sharing.

Every normalized sample keeps its raw row. Rejected rows are counted by reason:

- ``duplicate``: the same timestamp again; the first is kept.
- ``out_of_order``: earlier than the last accepted sample; never re-sorted silently.
- ``missing_joint``: a mapped joint has no value in the row.
- ``not_a_number``: a value that does not parse, or is not finite.
- ``in_gap``: inside a declared gap.

Continuous joints are unwrapped, so a crossing of ±π follows the short way. Interpolation
between two samples happens only when they are at most ``max_interval_s`` apart and no
declared gap lies between them; an observation farther than ``max_skew_s`` from usable joint
samples is not paired, and is counted.
"""
from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rdsa.contracts.diagnostics import Check, Diagnostic

SCHEMA = "rdsa.recording-mapping"
VERSION = "1.0"
Origin = Literal["independent_measurement", "controller_derived", "model_derived"]
Reason = Literal["duplicate", "out_of_order", "missing_joint", "not_a_number", "in_gap"]
REASONS: tuple[Reason, ...] = ("duplicate", "out_of_order", "missing_joint", "not_a_number",
                               "in_gap")


class Rec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)


class Clock(Rec):
    column: str | None = Field(default=None, description="CSV column of the time stamps. "
                               "None: the only one of time, stamp, t, timestamp")
    source: Literal["controller", "recorder", "sensor", "ros"] = Field(
        description="Whose clock the stamps are")
    unit: Literal["s", "ms", "us", "ns"] = "s"
    offset_s: float = Field(default=0.0, description="Added to bring it to the joint clock")


class Gap(Rec):
    start_s: float
    end_s: float


class Mapping(Rec):
    """How a recording relates to the model. Everything a comparison depends on."""

    schema_: Literal["rdsa.recording-mapping"] = Field(default="rdsa.recording-mapping",
                                                       alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    joints: dict[str, str] = Field(description="Controller or column name -> model joint")
    model_joints: tuple[str, ...] = Field(description="The model's joints, in its order")
    joint_unit: Literal["rad", "deg"] = "rad"
    continuous: tuple[str, ...] = Field(default=(), description="Model joints that wrap")
    clock: Clock
    observation_clock: Clock | None = Field(default=None, description="Of the TCP "
                                            "observations, if they have their own")
    observed_frame: str | None = Field(default=None, description="Frame the observations "
                                       "give, such as the tool flange of the tracker")
    reference_frame: str | None = Field(default=None, description="Frame they are given in")
    model_frame: str | None = Field(default=None, description="The model's frame that "
                                    "observed_frame is aligned to")
    calibration_revision: str | None = None
    origin: Origin = Field(description="Where the observed poses come from")
    gaps: tuple[Gap, ...] = ()
    max_interval_s: float = Field(default=0.02, gt=0, description="Longest span interpolated")
    max_skew_s: float = Field(default=0.005, ge=0, description="Farthest an observation may be "
                              "from a usable joint sample")

    @model_validator(mode="after")
    def _consistent(self) -> Mapping:
        targets = list(self.joints.values())
        twice = sorted({j for j in targets if targets.count(j) > 1})
        if twice:
            raise ValueError(f"model joints mapped twice: {', '.join(twice)}")
        unknown = sorted(set(targets) - set(self.model_joints))
        if unknown:
            raise ValueError(f"not joints of the model: {', '.join(unknown)}")
        return self


class Sample(Rec):
    t: float = Field(description="Seconds on the joint clock")
    q: tuple[float, ...] = Field(description="rad or m, in model_joints order, unwrapped")
    raw: dict[str, str]
    row: int


class Observation(Rec):
    t: float
    xyz: tuple[float, float, float]
    quat: tuple[float, float, float, float] | None = None
    raw: dict[str, str]
    row: int


class Pair(Rec):
    t: float
    q: tuple[float, ...]
    observation: Observation
    method: Literal["exact", "interpolated", "nearest"]
    skew_s: float


class Intake(Rec):
    """What a reader made of one stream, with every row it did not use."""

    accepted: int
    rejected: dict[str, int]
    rejected_rows: tuple[tuple[int, str], ...] = Field(description="Row number and reason, "
                                                       "the first 1000")
    first_t: float | None
    last_t: float | None


class Alignment(Rec):
    pairs: tuple[Pair, ...]
    unpaired: dict[str, int] = Field(description="Observations by reason: skew, gap")
    checks: tuple[Check, ...]


# Questions before reading --------------------------------------------------------------------

def requirements(mapping_data: dict[str, Any] | None, columns: Sequence[str],
                 model_joints: Sequence[str]) -> list[Diagnostic]:
    """What must be answered before a CSV can be read against the model."""
    found: list[Diagnostic] = []
    data = mapping_data or {}
    mapped = set((data.get("joints") or {}).values())
    for joint in model_joints:
        if joint not in mapped:
            found.append(Diagnostic(
                code="CLARIFICATION_JOINT_MAPPING", path=f"joints[?] -> {joint}", entity=joint,
                message=f"no column is mapped to the model joint {joint}; column order is not "
                        "used", expected=joint, observed=list(columns),
                next_action=f"Name the column that holds {joint}."))
    clock = data.get("clock") or {}
    stamps = [c for c in columns if c.lower() in ("time", "stamp", "t", "timestamp", "time_s",
                                                  "header_stamp", "receipt_time")]
    if not clock.get("column") and len(stamps) != 1:
        found.append(Diagnostic(
            code="CLARIFICATION_CLOCK", path="clock.column",
            message="the time column is ambiguous" if stamps else "no time column is named",
            observed=stamps or list(columns),
            next_action="Name the column of the time stamps and whose clock it is."))
    if not clock.get("source"):
        found.append(Diagnostic(code="CLARIFICATION_CLOCK", path="clock.source",
                                message="whose clock the stamps are is not said",
                                next_action="Give controller, recorder, sensor or ros."))
    seen = data.get("observation_clock") or {}
    if seen and seen.get("source") != clock.get("source") and "offset_s" not in seen:
        found.append(Diagnostic(
            code="CLARIFICATION_CLOCK", path="observation_clock.offset_s",
            message=f"the observations are on the {seen.get('source')} clock and the joints on "
                    f"the {clock.get('source')} clock; their offset is not said",
            next_action="Give the offset in seconds, measured or 0 if the clocks are synced."))
    if not data.get("origin"):
        found.append(Diagnostic(
            code="CLARIFICATION_ORIGIN", path="origin", message="where the observed poses come "
            "from is not said", next_action="Give independent_measurement, controller_derived "
            "or model_derived."))
    return found


# Reading --------------------------------------------------------------------------------------

SCALE = {"s": 1.0, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}


def _time_column(clock: Clock, columns: Sequence[str]) -> str:
    if clock.column:
        if clock.column not in columns:
            raise ValueError(f"the time column {clock.column} is not in the file")
        return clock.column
    stamps = [c for c in columns if c.lower() in ("time", "stamp", "t", "timestamp")]
    if len(stamps) != 1:
        raise ValueError("name clock.column: the time column is ambiguous or missing")
    return stamps[0]


def _in_gap(mapping: Mapping, t: float) -> bool:
    return any(g.start_s <= t <= g.end_s for g in mapping.gaps)


def _unwrap(previous: float, value: float) -> float:
    """The value plus the whole turns that bring it nearest to previous."""
    return value + 2 * math.pi * round((previous - value) / (2 * math.pi))


class _Tally:
    def __init__(self) -> None:
        self.rejected = dict.fromkeys(REASONS, 0)
        self.rows: list[tuple[int, str]] = []
        self.accepted = 0
        self.first: float | None = None
        self.last: float | None = None

    def reject(self, row: int, reason: Reason) -> None:
        self.rejected[reason] += 1
        if len(self.rows) < 1000:
            self.rows.append((row, reason))

    def intake(self) -> Intake:
        rejected = {str(k): v for k, v in self.rejected.items()}
        return Intake(accepted=self.accepted, rejected=rejected,
                      rejected_rows=tuple(self.rows), first_t=self.first, last_t=self.last)


def joint_samples(rows: Iterable[dict[str, str]], mapping: Mapping, tally: _Tally | None = None
                  ) -> Iterator[Sample]:
    """Normalized samples of joint rows, streamed. Give a tally to read the rejections."""
    tally = tally or _Tally()
    by_model = {model: column for column, model in mapping.joints.items()}
    scale = math.pi / 180 if mapping.joint_unit == "deg" else 1.0
    last_t: float | None = None
    last_q: list[float] | None = None
    column: str | None = None
    for index, raw in enumerate(rows, start=1):
        if column is None:
            column = _time_column(mapping.clock, list(raw))
        try:
            t = float(raw[column]) * SCALE[mapping.clock.unit] + mapping.clock.offset_s
        except (TypeError, ValueError):
            tally.reject(index, "not_a_number")
            continue
        if not math.isfinite(t):
            tally.reject(index, "not_a_number")
            continue
        if last_t is not None and t == last_t:
            tally.reject(index, "duplicate")
            continue
        if last_t is not None and t < last_t:
            tally.reject(index, "out_of_order")
            continue
        if _in_gap(mapping, t):
            tally.reject(index, "in_gap")
            continue
        values: list[float] = []
        bad: Reason | None = None
        for joint in mapping.model_joints:
            text = raw.get(by_model[joint], "")
            if text is None or text.strip() == "":
                bad = "missing_joint"
                break
            try:
                v = float(text)
            except ValueError:
                bad = "not_a_number"
                break
            if not math.isfinite(v):
                bad = "not_a_number"
                break
            values.append(v * scale)
        if bad:
            tally.reject(index, bad)
            continue
        if last_q is not None:
            values = [_unwrap(p, v) if j in mapping.continuous else v
                      for j, p, v in zip(mapping.model_joints, last_q, values, strict=True)]
        last_t, last_q = t, values
        tally.accepted += 1
        tally.first = t if tally.first is None else tally.first
        tally.last = t
        yield Sample(t=t, q=tuple(values), raw=dict(raw), row=index)


def observations(rows: Iterable[dict[str, str]], mapping: Mapping,
                 tally: _Tally | None = None) -> Iterator[Observation]:
    """TCP observations: x, y, z in m and optionally qx, qy, qz, qw, on their own clock."""
    tally = tally or _Tally()
    clock = mapping.observation_clock or mapping.clock
    last: float | None = None
    column: str | None = None
    for index, raw in enumerate(rows, start=1):
        if column is None:
            column = _time_column(clock, list(raw))
        try:
            t = float(raw[column]) * SCALE[clock.unit] + clock.offset_s
            xyz = tuple(float(raw[k]) for k in ("x", "y", "z"))
            quat = tuple(float(raw[k]) for k in ("qx", "qy", "qz", "qw")) if all(
                raw.get(k) not in (None, "") for k in ("qx", "qy", "qz", "qw")) else None
        except (KeyError, TypeError, ValueError):
            tally.reject(index, "not_a_number")
            continue
        if not all(map(math.isfinite, (t, *xyz, *(quat or ())))):
            tally.reject(index, "not_a_number")
            continue
        if last is not None and t == last:
            tally.reject(index, "duplicate")
            continue
        if last is not None and t < last:
            tally.reject(index, "out_of_order")
            continue
        if _in_gap(mapping, t):
            tally.reject(index, "in_gap")
            continue
        last = t
        tally.accepted += 1
        tally.first = t if tally.first is None else tally.first
        tally.last = t
        yield Observation(t=t, xyz=xyz, quat=quat, raw=dict(raw), row=index)  # type: ignore[arg-type]


def read_csv(path: Path) -> Iterator[dict[str, str]]:
    """Rows of a CSV file, one at a time."""
    with path.open(newline="", encoding="utf-8") as handle:
        yield from csv.DictReader(handle)


# Pairing --------------------------------------------------------------------------------------

def align(samples: Iterable[Sample], observed: Iterable[Observation], mapping: Mapping
          ) -> Alignment:
    """Pairs of joint state and observation in time. Both streams in time order."""
    pairs: list[Pair] = []
    unpaired = {"skew": 0, "gap": 0}
    it = iter(samples)
    before: Sample | None = None
    after = next(it, None)
    for o in observed:
        while after is not None and after.t < o.t:
            before, after = after, next(it, None)
        if after is not None and after.t == o.t:
            pairs.append(Pair(t=o.t, q=after.q, observation=o, method="exact", skew_s=0.0))
            continue
        crossed = before is not None and after is not None and any(
            g.start_s <= after.t and g.end_s >= before.t for g in mapping.gaps)
        if before is not None and after is not None and not crossed and \
                after.t - before.t <= mapping.max_interval_s:
            f = (o.t - before.t) / (after.t - before.t)
            q = tuple(a + (b - a) * f for a, b in zip(before.q, after.q, strict=True))
            pairs.append(Pair(t=o.t, q=q, observation=o, method="interpolated",
                              skew_s=min(o.t - before.t, after.t - o.t)))
            continue
        near = [s for s in (before, after) if s is not None]
        best = min(near, key=lambda s: abs(s.t - o.t), default=None)
        if best is not None and abs(best.t - o.t) <= mapping.max_skew_s:
            pairs.append(Pair(t=o.t, q=best.q, observation=o, method="nearest",
                              skew_s=abs(best.t - o.t)))
        else:
            unpaired["gap" if crossed else "skew"] += 1
    checks = [
        Check(id="frames_aligned", status="pass" if mapping.observed_frame and
              mapping.reference_frame and mapping.model_frame else "unknown",
              summary="observed, reference and model frames are named" if
              mapping.observed_frame and mapping.reference_frame and mapping.model_frame
              else "the frames are not all named, so residuals cannot be computed",
              diagnostics=() if mapping.observed_frame and mapping.reference_frame and
              mapping.model_frame else (Diagnostic(
                  code="CLARIFICATION_FRAMES", path="observed_frame",
                  message="a comparison needs the observed frame, the frame it is given in "
                          "and the model frame it is aligned to",
                  next_action="Give observed_frame, reference_frame and model_frame, and "
                              "the calibration revision."),)),
        _evidence_check(mapping),
    ]
    return Alignment(pairs=tuple(pairs), unpaired=unpaired, checks=tuple(checks))


def _evidence_check(mapping: Mapping) -> Check:
    if mapping.origin == "model_derived":
        return Check(id="independent_evidence", status="fail", summary=(
            "the observed poses are computed from the model itself: circular evidence"),
            diagnostics=(Diagnostic(
                code="REPORT_CIRCULAR_EVIDENCE", severity="warning", path="origin",
                message="transforms derived from the candidate model agree with it by "
                        "construction; they cannot confirm it",
                next_action="Compare with an independent measurement, such as a tracker or "
                            "a calibrated probe."),))
    if mapping.origin == "controller_derived":
        return Check(id="independent_evidence", status="unknown", summary=(
            "the controller's own kinematics computed the poses; agreement may share its "
            "errors"))
    return Check(id="independent_evidence", status="pass", summary="independent measurement")


# Optional rosbag2 reader ----------------------------------------------------------------------

def bag_available() -> Check:
    try:
        import rosbag2_py  # type: ignore[import-not-found]  # noqa: F401
    except ImportError:
        return Check(id="rosbag_reader", status="not_run", required=False, summary=(
            "rosbag2_py is not installed here; CSV input still works"), diagnostics=(
                Diagnostic(code="RUNTIME_ROSBAG_UNAVAILABLE", severity="info",
                           message="rosbag2_py is not importable",
                           next_action="Source ROS 2 to read bags, or export the topics to "
                                       "CSV."),))
    return Check(id="rosbag_reader", status="pass", required=False, summary="rosbag2_py found")


def bag_joint_rows(path: Path, topic: str, storage: str = "") -> Iterator[dict[str, str]]:
    """sensor_msgs/JointState of one topic as rows: header stamp in s and one column per name.
    Read-only: no rclpy.init, no node, no publisher."""
    import rosbag2_py  # type: ignore[import-not-found]
    from rclpy.serialization import deserialize_message  # type: ignore[import-not-found]
    from sensor_msgs.msg import JointState  # type: ignore[import-not-found]

    reader = rosbag2_py.SequentialReader()
    reader.open(rosbag2_py.StorageOptions(uri=str(path), storage_id=storage),
                rosbag2_py.ConverterOptions("", ""))
    reader.set_filter(rosbag2_py.StorageFilter(topics=[topic]))
    while reader.has_next():
        _topic, data, receipt_ns = reader.read_next()
        msg = deserialize_message(data, JointState)
        row = {"stamp": repr(msg.header.stamp.sec + msg.header.stamp.nanosec * 1e-9),
               "receipt_time": repr(receipt_ns * 1e-9)}
        row.update({name: repr(v) for name, v in zip(msg.name, msg.position, strict=False)})
        yield row


# Summaries ------------------------------------------------------------------------------------

def summary(mapping: Mapping, joints: Intake, observed: Intake | None,
            alignment: Alignment | None) -> dict[str, Any]:
    """Counts, spans and settings without a single recorded value: safe to share."""
    return {
        "schema": "rdsa.recording-summary", "version": VERSION,
        "joints": {"model": list(mapping.model_joints), "unit": mapping.joint_unit,
                   "continuous": list(mapping.continuous)},
        "clock": {"source": mapping.clock.source, "offset_s": mapping.clock.offset_s},
        "origin": mapping.origin, "calibration_revision": mapping.calibration_revision,
        "joint_samples": {"accepted": joints.accepted, "rejected": joints.rejected,
                          "span_s": None if joints.first_t is None else
                          round((joints.last_t or 0) - joints.first_t, 6)},
        "observations": None if observed is None else {
            "accepted": observed.accepted, "rejected": observed.rejected},
        "pairs": None if alignment is None else {
            "paired": len(alignment.pairs), "unpaired": alignment.unpaired,
            "by_method": {m: sum(p.method == m for p in alignment.pairs)
                          for m in ("exact", "interpolated", "nearest")},
            "checks": {c.id: c.status for c in alignment.checks}},
    }
