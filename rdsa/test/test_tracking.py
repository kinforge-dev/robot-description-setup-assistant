"""A recorded TCP path against the model (#330), on synthetic, independent ground truth.

The arm: six revolute joints (z, y, y, x, y, x) to tool0. The truth that made each recording is
the model plus one known fault: a 15 mm tool offset, a 12 mm base shift, observations stamped
20 ms late, or a joint whose zero is off. Fit and holdout recordings move differently. Noise:
0.1 mm and 0.5 mrad, seeded.
"""
from __future__ import annotations

import json
import math
import random
import re
from pathlib import Path

import pytest
from rdsa.applications.recording import Mapping, _Tally, align, joint_samples, observations
from rdsa.applications.tracking import Calibration, Frame, Tolerance, compare_track
from rdsa.export import kinematics as fk
from rdsa.export.kinematics import Pose
from rdsa.verify.parity import compose

JOINTS = ("j1", "j2", "j3", "j4", "j5", "j6")
AXES = ("0 0 1", "0 1 0", "0 1 0", "1 0 0", "0 1 0", "1 0 0")
ORIGINS = ("0 0 0.3", "0 0 0.1", "0 0 0.5", "0.4 0 0", "0.1 0 0", "0.08 0 0")
LINKS = ("base_link", "l1", "l2", "l3", "l4", "l5", "tool0")


def urdf(zero_of_j3=0.0):
    joints = "".join(
        f'<joint name="{j}" type="revolute"><parent link="{LINKS[i]}"/>'
        f'<child link="{LINKS[i + 1]}"/><origin xyz="{ORIGINS[i]}" '
        f'rpy="0 {zero_of_j3 if j == "j3" else 0} 0"/><axis xyz="{AXES[i]}"/>'
        f'<limit lower="-3" upper="3" effort="1" velocity="1"/></joint>'
        for i, j in enumerate(JOINTS))
    links = "".join(f'<link name="{name}"/>' for name in LINKS)
    return f'<robot name="arm">{links}{joints}</robot>'


MODEL = urdf()
TREE = fk.joints_of(MODEL)


def rich(t, phase=0.0, scale=1.0):
    return tuple(scale * a * math.sin(w * t + p + phase) + c for a, w, p, c in (
        (0.8, 0.9, 0.0, 0.0), (0.4, 1.3, 0.5, -0.3), (0.5, 0.7, 1.0, 0.8),
        (1.2, 1.1, 0.2, 0.0), (0.9, 1.7, 0.4, 0.3), (1.4, 0.6, 2.0, 0.0)))


def still(t, phase=0.0):
    return (0.2, -0.3, 0.8, 0.1, 0.4, 0.0)


def small_turn(rng, sigma):
    v = [rng.gauss(0, sigma) for _ in range(3)]
    angle = math.sqrt(sum(x * x for x in v)) or 1e-12
    s = math.sin(angle / 2) / angle
    return (v[0] * s, v[1] * s, v[2] * s, math.cos(angle / 2))


def record(path=rich, *, phase=0.0, seconds=12.0, tool=(0.0, 0.0, 0.0), world=(0.0, 0.0, 0.0),
           late_s=0.0, truth=TREE, seed=1, flip_sign=False, outlier=None, noise=(1e-4, 5e-4)):
    """Joint rows at 100 Hz and observation rows at 25 Hz, of the truth."""
    rng = random.Random(seed)
    jrows = [{"time": repr(round(i * 0.01, 6)), **{f"J{k + 1}": repr(v) for k, v in
                                                    enumerate(path(i * 0.01, phase))}}
             for i in range(int(seconds * 100) + 1)]
    orows = []
    for i in range(int(seconds * 25)):
        t = 0.1 + i * 0.04
        q = dict(zip(JOINTS, path(t - late_s, phase), strict=True))
        pose = compose(fk.link_pose(truth, "tool0", q), Pose(tool, (0.0, 0.0, 0.0, 1.0)))
        xyz = [p + w + rng.gauss(0, noise[0]) for p, w in zip(pose.xyz, world, strict=True)]
        if outlier is not None and i == outlier:
            xyz[2] += 0.05
        quat = compose(Pose((0, 0, 0), pose.quat), Pose((0, 0, 0), small_turn(rng, noise[1]))
                       ).quat
        if flip_sign and i % 2:
            quat = tuple(-v for v in quat)
        orows.append({"time": repr(round(t, 6)), "x": repr(xyz[0]), "y": repr(xyz[1]),
                      "z": repr(xyz[2]), "qx": repr(quat[0]), "qy": repr(quat[1]),
                      "qz": repr(quat[2]), "qw": repr(quat[3])})
    return jrows, orows


def mapping(**extra):
    data = {"joints": {f"J{k + 1}": j for k, j in enumerate(JOINTS)}, "model_joints": JOINTS,
            "clock": {"column": "time", "source": "controller"},
            "observation_clock": {"column": "time", "source": "sensor", "offset_s": 0.0},
            "observed_frame": "tool0", "reference_frame": "base_link", "model_frame": "tool0",
            "calibration_revision": "cal-7", "origin": "independent_measurement"}
    data.update(extra)
    return Mapping.model_validate(data)


def aligned(rows, m=None):
    m = m or mapping()
    jrows, orows = rows
    t1, t2 = _Tally(), _Tally()
    return align(list(joint_samples(jrows, m, t1)), list(observations(orows, m, t2)), m)


def track(fit_rows, hold_rows=None, m=None, **kwargs):
    m = m or mapping()
    hold = aligned(hold_rows, m) if hold_rows else None
    return compare_track(MODEL, aligned(fit_rows, m), m, holdout=hold, **kwargs)


def hypothesis(result, hid):
    return next(h for h in result.hypotheses if h.id == hid)


def test_a_true_model_passes_and_earns_the_badge():
    result = track(record(), record(phase=1.3, seed=2))
    assert result.checks[2].status == "pass"
    assert result.position.median < 3e-4 and result.angle.median < 2e-3
    assert result.conclusion["position"] == "within_tolerance"
    assert result.independent and result.report.status == "pass"
    assert not result.drafts


def test_a_15_mm_tool_offset_is_recovered_and_told_from_a_base_shift():
    offset = (0.009, -0.012, 0.0)  # 15 mm
    result = track(record(tool=offset), record(tool=offset, phase=1.3, seed=2))
    assert result.conclusion["position"] == "supported"
    tool = hypothesis(result, "tool_offset")
    assert tool.supported and tool.rank == 1
    assert tool.estimate["norm_m"] == pytest.approx(0.015, abs=2e-4)
    assert all(abs(a - b) < 3 * max(tool.ci95["xyz_m"], 5e-5)
               for a, b in zip(tool.estimate["xyz_m"], offset, strict=True))
    world = hypothesis(result, "world_offset")
    assert not world.supported and world.holdout_after > 10 * tool.holdout_after
    assert result.separability > 0.2
    draft = next(d for d in result.drafts if d.hypothesis == "tool_offset")
    assert draft.target == "model" and draft.status == "draft" and not draft.applied
    assert draft.holdout_after < 0.1 * draft.holdout_before
    assert result.checks[2].status == "fail" and not result.independent


def test_a_base_shift_is_told_from_a_tool_offset():
    shift = (0.0, 0.012, 0.0)
    result = track(record(world=shift), record(world=shift, phase=1.3, seed=2))
    assert result.conclusion["position"] == "supported"
    world = hypothesis(result, "world_offset")
    assert world.supported and world.estimate["xyz_m"][1] == pytest.approx(0.012, abs=2e-4)
    assert not hypothesis(result, "tool_offset").supported
    assert next(d for d in result.drafts).target == "calibration"
    assert any(d.code == "TRACK_FRAME_SHIFT" for d in result.warnings["frames"])


def test_one_orientation_cannot_tell_a_tool_offset_from_a_base_shift():
    offset = (0.009, -0.012, 0.0)
    result = track(record(still, tool=offset), record(still, tool=offset, seed=2))
    assert result.position.median == pytest.approx(0.015, abs=3e-4)
    assert result.separability < 0.01
    assert result.conclusion["position"] == "underdetermined"
    assert "tell them apart" in result.explanation["position"]
    assert not hypothesis(result, "timing").identifiable
    assert not hypothesis(result, "world_and_tool").identifiable
    assert not result.drafts and not any(h.supported for h in result.hypotheses)


def test_observations_stamped_late_are_a_clock_problem():
    result = track(record(late_s=0.02), record(late_s=0.02, phase=1.3, seed=2))
    timing = hypothesis(result, "timing")
    assert timing.supported and timing.rank == 1
    assert timing.estimate["delay_s"] == pytest.approx(0.02, abs=1e-3)
    assert any(d.code == "TRACK_CLOCK_OFFSET" for d in result.warnings["timing"])
    turning = next(h for h in result.hypotheses if h.id == "timing" and h.kind == "orientation")
    assert turning.supported and turning.estimate["delay_s"] == pytest.approx(0.02, abs=2e-3)
    assert result.conclusion == {"position": "supported", "orientation": "supported"}
    assert [d.hypothesis for d in result.drafts] == ["timing"]
    draft = next(d for d in result.drafts if d.hypothesis == "timing")
    assert draft.target == "mapping"
    assert draft.values["observation_clock.offset_s"] == pytest.approx(-0.02, abs=1e-3)
    # With the draft's offset, the same files agree with the model.
    fixed = mapping(observation_clock={"column": "time", "source": "sensor",
                                       "offset_s": draft.values["observation_clock.offset_s"]})
    again = track(record(late_s=0.02), record(late_s=0.02, phase=1.3, seed=2), fixed)
    assert again.checks[2].status == "pass"


def test_a_wrong_joint_zero_is_not_explained_by_a_single_offset():
    truth = fk.joints_of(urdf(zero_of_j3=0.03))
    result = track(record(truth=truth), record(truth=truth, phase=1.3, seed=2))
    assert result.checks[2].status == "fail"
    assert result.conclusion["position"] == "unexplained"
    assert not result.drafts


def test_the_tolerance_is_declared_and_bound():
    offset = (0.009, -0.012, 0.0)
    loose = Tolerance(position_m=0.02, angle_rad=0.01)
    result = track(record(tool=offset), record(tool=offset, phase=1.3, seed=2), tolerance=loose)
    assert result.checks[2].status == "pass" and result.independent
    assert result.conclusion["position"] == "within_tolerance" and not result.drafts
    assert result.report.producer.options["tolerance"]["position_m"] == 0.02
    assert result.report.binding != track(record(tool=offset)).report.binding


def test_quaternion_signs_do_not_count_as_turns():
    result = track(record(flip_sign=True, noise=(1e-4, 0.0)))
    assert result.angle.max < 1e-6


def test_one_outlier_is_traced_and_leaves_the_median():
    offset = (0.009, -0.012, 0.0)
    clean = track(record(tool=offset), record(tool=offset, phase=1.3, seed=2))
    dirty = track(record(tool=offset, outlier=40), record(tool=offset, phase=1.3, seed=2))
    worst = dirty.samples[dirty.position.worst]
    assert worst.outlier and worst.row == 41
    assert [o["row"] for o in dirty.exclusions["outliers"]] == [41]
    assert dirty.position.median == pytest.approx(clean.position.median, abs=2e-4)
    assert hypothesis(dirty, "tool_offset").estimate["norm_m"] == pytest.approx(0.015, abs=2e-4)


def test_without_a_holdout_recording_the_last_third_is_held_out():
    result = track(record(tool=(0.0, 0.0, 0.015)))
    sets = [s.set for s in result.samples]
    assert sets.count("holdout") == round(len(sets) / 3)
    assert sets.index("holdout") == len(sets) - sets.count("holdout")
    assert hypothesis(result, "tool_offset").supported


def test_an_unaligned_recording_gets_no_residuals_and_no_badge():
    m = mapping(reference_frame="tracker", observed_frame="marker")
    result = track(record(), m=m)
    assert not result.samples and result.conclusion["position"] == "unaligned"
    assert result.checks[0].status == "unknown"
    assert {d.code for d in result.warnings["frames"]} == {"CALIBRATION_MISSING"}
    assert not result.independent and result.report.status == "unknown"
    # The calibration makes it comparable.
    cal = Calibration(revision="cal-8", reference_in_base=Frame(), observed_in_model=Frame())
    again = track(record(), m=m, calibration=cal)
    assert again.independent and again.binding.calibration_revision == "cal-8"


def test_poses_from_the_model_or_the_controller_earn_no_badge():
    circular = track(record(), m=mapping(origin="model_derived"))
    assert circular.checks[2].status == "pass" and not circular.independent
    assert circular.checks[1].status == "fail"
    assert circular.warnings["evidence"][0].code == "REPORT_CIRCULAR_EVIDENCE"
    controller = track(record(), m=mapping(origin="controller_derived"))
    assert not controller.independent
    assert any(d.code == "TRACK_CONTROLLER_DERIVED" for d in controller.warnings["evidence"])


def test_the_report_is_bound_to_model_recording_and_calibration():
    a = track(record())
    assert a.report.producer.options["calibration_revision"] == "cal-7"
    other_cal = track(record(), m=mapping(calibration_revision="cal-9"))
    other_rec = track(record(seed=5))
    other_model = compare_track(urdf(zero_of_j3=1e-6), aligned(record()), mapping())
    bindings = {a.report.binding, other_cal.report.binding, other_rec.report.binding,
                other_model.report.binding}
    assert len(bindings) == 4
    assert a.report.binding == track(record()).report.binding


def test_the_redacted_report_holds_no_recorded_value():
    result = track(record(tool=(0.0, 0.0, 0.015)))
    shared = json.dumps(result.redacted())
    first = result.samples[0]
    assert not result.redacted()["samples"]
    assert repr(first.observed.xyz[0])[:10] not in shared
    assert '"raw"' not in shared


def test_nothing_is_written(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    track(record(tool=(0.0, 0.0, 0.015)))
    assert not list(tmp_path.iterdir())


def rounded(value):
    if isinstance(value, float):
        return round(value, 7)
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [rounded(v) for v in value]
    return value


NUMBER = re.compile(r"-?\d+(?:\.\d+)?(?:e-?\d+)?")


def close(a, b, path="$"):
    """Equal, but for the last digits of floats, which another libm rounds otherwise (Humble's
    glibc gives other last bits of sin and cos). So digests of computed poses differ there:
    a digest is compared by its form only. Raises with the path of the first difference."""
    if isinstance(a, float) or isinstance(b, float):
        ok = isinstance(a, int | float) and isinstance(b, int | float) and \
            abs(a - b) <= 1e-6 * max(1.0, abs(b))
    elif isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        return all(close(a[k], b[k], f"{path}.{k}") for k in a)
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        return all(close(x, y, f"{path}[{i}]") for i, (x, y) in enumerate(zip(a, b, strict=True)))
    elif isinstance(a, str) and isinstance(b, str) and a != b:
        if a.startswith("sha256:") and b.startswith("sha256:"):
            ok = len(a) == len(b)
        else:
            ok = NUMBER.split(a) == NUMBER.split(b) and all(
                abs(float(x) - float(y)) <= 2e-3 * max(1.0, abs(float(y)))
                for x, y in zip(NUMBER.findall(a), NUMBER.findall(b), strict=True))
    else:
        ok = a == b
    assert ok, f"{path}: {a!r} != {b!r}"
    return True


def test_the_example_of_the_track_view_is_current():
    """frontend/src/trackExample is this module's result for a 15 mm tool offset."""
    import os
    folder = Path(__file__).resolve().parents[2] / "frontend" / "src" / "trackExample"
    offset = (0.009, -0.012, 0.0)
    result = track(record(tool=offset, seconds=4.0),
                   record(tool=offset, phase=1.3, seed=2, seconds=2.4, outlier=30))
    text = json.dumps(rounded(result.as_dict()), sort_keys=True, separators=(",", ":")) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        folder.mkdir(exist_ok=True)
        (folder / "track.json").write_text(text)
        (folder / "arm.urdf").write_text(MODEL + "\n")
    assert (folder / "arm.urdf").read_text() == MODEL + "\n"
    assert close(json.loads((folder / "track.json").read_text()), json.loads(text))


# From text: the CLI and the server --------------------------------------------------------------

def csv_text(rows):
    import csv
    import io
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def mapping_data(**extra):
    return mapping(**extra).model_dump(mode="json", by_alias=True)


def test_text_and_a_resolved_model_give_the_same_binding():
    from rdsa.applications.tracking import track_text
    from rdsa.resolve import read_urdf
    jrows, orows = record(tool=(0.0, 0.0, 0.015))
    a = track_text(MODEL, mapping_data(), csv_text(jrows), csv_text(orows))
    b = track_text(read_urdf(MODEL), mapping_data(), csv_text(jrows), csv_text(orows))
    assert a.binding == b.binding
    assert a.report.subject.artifact.digest == b.report.subject.artifact.digest
    assert hypothesis(a, "tool_offset").estimate == hypothesis(b, "tool_offset").estimate


def test_what_must_be_answered_first_is_asked():
    from rdsa.applications.tracking import track_text
    from rdsa.contracts.diagnostics import DiagnosticError
    jrows, orows = record()
    data = mapping_data()
    data["joints"].pop("J3")
    with pytest.raises(DiagnosticError) as error:
        track_text(MODEL, data, csv_text(jrows), csv_text(orows))
    assert error.value.diagnostics[0].code == "CLARIFICATION_JOINT_MAPPING"


def test_rejected_rows_are_counted_by_reason():
    from rdsa.applications.tracking import track_text
    jrows, orows = record()
    orows.insert(5, dict(orows[4]))  # the same stamp again
    orows[9]["x"] = "nan"
    result = track_text(MODEL, mapping_data(), csv_text(jrows), csv_text(orows))
    assert result.exclusions["rejected_rows"] == {"observations_duplicate": 1,
                                                  "observations_not_a_number": 1}


def test_the_command_line_writes_only_its_out_file(tmp_path, capsys):
    from rdsa.applications.tracking import main
    offset = (0.009, -0.012, 0.0)
    fit, hold = record(tool=offset), record(tool=offset, phase=1.3, seed=2)
    files = {"arm.urdf": MODEL, "map.json": json.dumps(mapping_data()),
             "j.csv": csv_text(fit[0]), "o.csv": csv_text(fit[1]),
             "hj.csv": csv_text(hold[0]), "ho.csv": csv_text(hold[1])}
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    before = {p: p.read_text() for p in tmp_path.iterdir()}
    code = main(["--urdf", str(tmp_path / "arm.urdf"), "--mapping", str(tmp_path / "map.json"),
                 "--joints", str(tmp_path / "j.csv"), "--observations", str(tmp_path / "o.csv"),
                 "--holdout-joints", str(tmp_path / "hj.csv"),
                 "--holdout-observations", str(tmp_path / "ho.csv"),
                 "--redacted", "--out", str(tmp_path / "track.json")])
    assert code == 1
    said = capsys.readouterr().out
    assert "position: supported: tool_offset" in said and "independent verification: no" in said
    assert {p: p.read_text() for p in tmp_path.iterdir() if p.name != "track.json"} == before
    shared = json.loads((tmp_path / "track.json").read_text())
    assert shared["redacted"] and not shared["samples"]
    assert main(["--urdf", str(tmp_path / "missing.urdf"), "--mapping", "x", "--joints", "x",
                 "--observations", "x"]) == 3


def test_the_schema_file_is_current_and_a_result_round_trips():
    import os

    from rdsa.applications.tracking import Track
    path = Path(__file__).resolve().parents[2] / "schemas" / "tcp-track-1.schema.json"
    text = json.dumps(Track.model_json_schema(by_alias=True), indent=2) + "\n"
    if os.environ.get("RDSA_WRITE_CASES"):
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text
    result = track(record(tool=(0.0, 0.0, 0.015)))
    assert Track.model_validate_json(result.model_dump_json(by_alias=True)) == result
