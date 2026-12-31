"""Recorded joints and TCP observations, read offline (#329), with an owned synthetic trajectory.

The trajectory: joint a = 0.5 sin(t), joint b = t (a continuous joint that winds past ±π), joint
c = -0.2 t, sampled every 10 ms for 2 s. Observations every 25 ms, their own clock 3 ms behind.
"""
from __future__ import annotations

import csv
import io
import math
import random
import socket
import sys
import tracemalloc

import pytest
from pydantic import ValidationError
from rdsa.applications.recording import (
    Gap,
    Mapping,
    _Tally,
    align,
    bag_available,
    joint_samples,
    observations,
    read_csv,
    requirements,
    summary,
)

MODEL = ("a", "b", "c")


def q_at(t):
    return (0.5 * math.sin(t), t + 2.0, -0.2 * t)


def wrapped(v):
    return math.atan2(math.sin(v), math.cos(v))  # as a controller reports a continuous joint


def joint_rows(unit="rad", order=("J1", "J2", "J3"), n=201, wrap=True):
    rows = []
    for i in range(n):
        t = i * 0.01
        q = q_at(t)
        q = (q[0], wrapped(q[1]) if wrap else q[1], q[2])
        values = dict(zip(("J1", "J2", "J3"), q, strict=True))
        scale = 180 / math.pi if unit == "deg" else 1.0
        row = {"time": repr(t)}
        row.update({k: repr(values[k] * scale) for k in order})
        rows.append(row)
    return rows


def mapping(**extra):
    data = {"joints": {"J1": "a", "J2": "b", "J3": "c"}, "model_joints": list(MODEL),
            "continuous": ["b"], "clock": {"column": "time", "source": "controller"},
            "observation_clock": {"column": "time", "source": "sensor", "offset_s": 0.003},
            "observed_frame": "tracker_tool", "reference_frame": "tracker",
            "model_frame": "tool0", "calibration_revision": "cal-2026-12-01",
            "origin": "independent_measurement"}
    data.update(extra)
    return Mapping.model_validate(data)


def obs_rows(n=80):
    return [{"time": repr(i * 0.025), "x": repr(0.1 * i), "y": "0", "z": "1"}
            for i in range(n)]


def read(rows, m=None):
    tally = _Tally()
    return list(joint_samples(rows, m or mapping(), tally)), tally.intake()


def test_shuffled_columns_in_degrees_normalize_like_radians():
    rad, _ = read(joint_rows())
    deg, _ = read(joint_rows(unit="deg", order=("J3", "J1", "J2")), mapping(joint_unit="deg"))
    assert len(rad) == len(deg) == 201
    for a, b in zip(rad, deg, strict=True):
        assert a.t == b.t
        assert a.q == pytest.approx(b.q, abs=1e-12)


def test_crossing_pi_takes_the_continuous_path():
    samples, _ = read(joint_rows())
    b = [s.q[1] for s in samples]
    assert max(abs(y - x) for x, y in zip(b, b[1:], strict=False)) < 0.011  # no 2π jumps
    assert b[-1] == pytest.approx(q_at(2.0)[1], abs=1e-9)  # 4 rad, past π
    assert samples[-1].raw["J2"] == repr(wrapped(4.0))  # the raw value is kept


def test_missing_mappings_and_an_ambiguous_clock_ask():
    asks = requirements({"joints": {"J1": "a"}}, ["time", "stamp", "J1", "J2"], MODEL)
    codes = [(d.code, d.path) for d in asks]
    assert ("CLARIFICATION_JOINT_MAPPING", "joints[?] -> b") in codes
    assert ("CLARIFICATION_JOINT_MAPPING", "joints[?] -> c") in codes
    assert ("CLARIFICATION_CLOCK", "clock.column") in codes
    assert ("CLARIFICATION_ORIGIN", "origin") in codes
    clocks = requirements({"joints": {"J1": "a", "J2": "b", "J3": "c"}, "origin": "x",
                           "clock": {"column": "time", "source": "controller"},
                           "observation_clock": {"source": "sensor"}}, ["time"], MODEL)
    assert [d.path for d in clocks] == ["observation_clock.offset_s"]
    with pytest.raises(ValidationError, match="mapped twice"):
        mapping(joints={"J1": "a", "J2": "a", "J3": "c"})
    with pytest.raises(ValidationError, match="not joints of the model"):
        mapping(joints={"J1": "a", "J2": "b", "J3": "z"})


def test_bad_rows_are_counted_and_the_rest_kept():
    rows = joint_rows()
    rows.insert(10, dict(rows[9]))  # duplicate
    rows.insert(20, {**rows[5]})  # out of order
    rows[30] = {**rows[30], "J2": ""}  # missing
    rows[40] = {**rows[40], "J3": "nan"}  # not finite
    samples, intake = read(rows, mapping(gaps=[{"start_s": 1.0, "end_s": 1.1}]))
    assert intake.rejected == {"duplicate": 1, "out_of_order": 1, "missing_joint": 1,
                               "not_a_number": 1, "in_gap": 11}
    assert intake.accepted == len(samples) == len(rows) - 15
    assert {r for _row, r in intake.rejected_rows} == set(intake.rejected)


def test_a_gap_or_skew_removes_only_the_invalid_pairs():
    m = mapping(gaps=[{"start_s": 1.0, "end_s": 1.1}])
    samples, _ = read(joint_rows(), m)
    tally = _Tally()
    observed = list(observations(obs_rows(), m, tally))
    result = align(samples, observed, m)
    # Observations at 1.003, 1.028, 1.053 and 1.078 s fall in the gap and are not read at all;
    # the one at 1.103 s would need joints from both sides of the gap and is not paired.
    assert tally.intake().rejected["in_gap"] == 4
    assert result.unpaired == {"skew": 0, "gap": 1}
    assert len(result.pairs) == 80 - 4 - 1
    assert all(not (1.0 <= p.t <= 1.11) for p in result.pairs)
    # Observations are 3 ms behind and land between samples: interpolated, never across the gap.
    assert {p.method for p in result.pairs} == {"interpolated"}
    p = next(p for p in result.pairs if abs(p.t - 0.503) < 1e-9)
    assert p.q == pytest.approx(q_at(0.503), abs=1e-4)
    # Joint samples thinned to 50 ms: farther than allowed, not paired, counted.
    sparse = [s for i, s in enumerate(samples) if i % 5 == 0]
    thin = align(sparse, observed, m)
    assert thin.unpaired["skew"] > 0
    assert len(thin.pairs) + sum(thin.unpaired.values()) == len(observed)


def test_model_derived_poses_are_circular_evidence():
    samples, _ = read(joint_rows())
    result = align(samples, [], mapping(origin="model_derived"))
    check = next(c for c in result.checks if c.id == "independent_evidence")
    assert check.status == "fail"
    assert check.diagnostics[0].code == "REPORT_CIRCULAR_EVIDENCE"
    derived = align(samples, [], mapping(origin="controller_derived"))
    assert next(c for c in derived.checks if c.id == "independent_evidence").status == "unknown"
    unaligned = align(samples, [], mapping(model_frame=None))
    assert next(c for c in unaligned.checks if c.id == "frames_aligned").status == "unknown"


def test_without_rosbag_csv_still_works(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "rosbag2_py", None)  # import fails
    check = bag_available()
    assert (check.status, check.required) == ("not_run", False)
    assert check.diagnostics[0].code == "RUNTIME_ROSBAG_UNAVAILABLE"
    path = tmp_path / "joints.csv"
    rows = joint_rows()
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    samples, intake = read(read_csv(path))
    assert intake.accepted == 201


def test_reading_opens_no_connection_and_creates_no_publisher(monkeypatch, tmp_path):
    """The import and a whole read with sockets refused and no rclpy."""
    def refuse(*_a, **_k):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setitem(sys.modules, "rclpy", None)
    import importlib

    import rdsa.applications.recording as module
    importlib.reload(module)
    samples = list(module.joint_samples(joint_rows(), module.Mapping.model_validate(
        mapping().model_dump(by_alias=True))))
    assert len(samples) == 201
    import ast

    tree = ast.parse(open(module.__file__, encoding="utf-8").read())
    called = {n.func.attr if isinstance(n.func, ast.Attribute) else getattr(n.func, "id", "")
              for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not called & {"create_publisher", "create_node", "init", "Player", "play",
                         "create_client", "publish", "connect"}


def test_memory_stays_bounded_while_streaming():
    """200,000 rows counted without keeping them: the peak is far below the rows' size."""
    def rows():
        for i in range(200_000):
            t = i * 0.001
            yield {"time": repr(t), "J1": "0.1", "J2": repr(wrapped(t)), "J3": "0"}

    tally = _Tally()
    tracemalloc.start()
    count = sum(1 for _ in joint_samples(rows(), mapping(), tally))
    _current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert count == 200_000
    assert peak < 5_000_000  # bytes; the rows alone would be about 100 MB as samples


def test_the_summary_has_no_recorded_values():
    m = mapping()
    tally, otally = _Tally(), _Tally()
    samples = list(joint_samples(joint_rows(), m, tally))
    observed = list(observations(obs_rows(), m, otally))
    data = summary(m, tally.intake(), otally.intake(), align(samples, observed, m))
    text = repr(data)
    assert data["joint_samples"]["accepted"] == 201
    assert data["pairs"]["paired"] > 0
    for row in joint_rows()[1:5]:
        assert row["J1"] not in text and row["J2"] not in text


def test_a_shuffled_file_is_not_silently_reordered():
    rows = joint_rows()
    random.Random(1).shuffle(rows)
    samples, intake = read(rows)
    assert intake.rejected["out_of_order"] > 0
    assert all(a.t < b.t for a, b in zip(samples, samples[1:], strict=False))
    assert intake.accepted + intake.rejected["out_of_order"] == 201
    _ = io, Gap


def test_the_bag_reader_reads_what_the_csv_reader_reads(tmp_path):
    """Only where ROS 2 is sourced: a bag written here, read back offline."""
    rosbag2_py = pytest.importorskip("rosbag2_py")
    serialization = pytest.importorskip("rclpy.serialization")
    msgs = pytest.importorskip("sensor_msgs.msg")
    from builtin_interfaces.msg import Time
    from rdsa.applications.recording import bag_joint_rows

    uri = str(tmp_path / "bag")
    writer = rosbag2_py.SequentialWriter()
    writer.open(rosbag2_py.StorageOptions(uri=uri, storage_id="sqlite3"),
                rosbag2_py.ConverterOptions("", ""))
    meta = {"name": "/joint_states", "type": "sensor_msgs/msg/JointState",
            "serialization_format": "cdr"}
    try:  # Jazzy wants an id; Humble has none
        topic = rosbag2_py.TopicMetadata(id=0, **meta)
    except TypeError:
        topic = rosbag2_py.TopicMetadata(**meta)
    writer.create_topic(topic)
    rows = joint_rows(n=50)
    for row in rows:
        t = float(row["time"])
        msg = msgs.JointState(name=["J1", "J2", "J3"],
                              position=[float(row[k]) for k in ("J1", "J2", "J3")])
        msg.header.stamp = Time(sec=int(t), nanosec=round((t - int(t)) * 1e9))
        writer.write("/joint_states", serialization.serialize_message(msg), int(t * 1e9) + 1)
    del writer
    m = mapping(clock={"column": "stamp", "source": "ros"})
    from_bag, _ = read(bag_joint_rows(tmp_path / "bag", "/joint_states", "sqlite3"), m)
    from_csv, _ = read(rows)
    assert len(from_bag) == len(from_csv) == 50
    for a, b in zip(from_bag, from_csv, strict=True):
        assert a.t == pytest.approx(b.t, abs=1e-9)
        assert a.q == pytest.approx(b.q, abs=1e-12)
