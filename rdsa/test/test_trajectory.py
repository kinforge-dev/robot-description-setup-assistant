"""Trajectories of the debugging playground (#305), checked against hand-derived values.

The planar sample (frontend/src/samples/planar_two_link*.json) has links of 0.40 m and a TCP
0.35 m past the elbow; its elbow axis is turned around on purpose (about -z), while the motion
was recorded on an arm whose elbow turns about +z. In the plane, with a = 0.40 and b = 0.35:

    tcp = (a cos q1 + b cos(q1 + s q2), a sin q1 + b sin(q1 + s q2)),  s = -1 in the definition

and the planar Jacobian's determinant is s * a * b * sin q2: zero when stretched out (q2 = 0),
largest at q2 = 90 degrees.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path

import pytest
from rdsa.authoring import trajectory as T
from rdsa.contracts.definition import RobotDefinition
from rdsa.contracts.diagnostics import DiagnosticError

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "frontend" / "src" / "samples"
A, B, Z = 0.40, 0.35, 0.05
ROWS = ["vx", "vy"]
LENGTH_M = 0.5


@pytest.fixture(scope="module")
def definition() -> RobotDefinition:
    data = json.loads((SAMPLES / "planar_two_link.json").read_text(encoding="utf-8"))
    return RobotDefinition.model_validate(data)


@pytest.fixture(scope="module")
def file() -> dict:
    return json.loads((SAMPLES / "planar_two_link.trajectory.json").read_text(encoding="utf-8"))


def analytic_tcp(q1: float, q2: float, sign: float = -1.0) -> tuple[float, float, float]:
    return (A * math.cos(q1) + B * math.cos(q1 + sign * q2),
            A * math.sin(q1) + B * math.sin(q1 + sign * q2), Z)


def analytic_inverse_condition(q2: float) -> float:
    """sigma_min / sigma_max of the 2 x 2 planar Jacobian, from its trace and determinant."""
    # J^T J does not depend on q1; take q1 = 0.
    j = [[-B * math.sin(-q2), B * math.sin(-q2)],
         [A + B * math.cos(-q2), -B * math.cos(-q2)]]
    g = [[sum(j[k][r] * j[k][c] for k in range(2)) for c in range(2)] for r in range(2)]
    tr, det = g[0][0] + g[1][1], g[0][0] * g[1][1] - g[0][1] * g[1][0]
    root = math.sqrt(max(0.0, tr * tr / 4 - det))
    big, small = tr / 2 + root, max(0.0, tr / 2 - root)
    return math.sqrt(small / big)


@pytest.mark.parametrize("q1,q2", [(0.0, 0.0), (0.3, 0.7), (-0.4, 1.9), (0.9, -1.2)])
def test_forward_kinematics_at_bookmarks(definition: RobotDefinition, q1: float, q2: float):
    tr = T.Trajectory(name="b", joints=["j1", "j2"], interpolation="linear", frame="base_link",
                      t=[0.0, 1.0], q=[[q1, q2], [q1, q2]])
    analysis = T.analyse(definition, tr, "tcp", ROWS, LENGTH_M)
    assert analysis.tcp[0] == pytest.approx(analytic_tcp(q1, q2), abs=1e-12)


def test_rank_drops_when_stretched_and_not_when_bent(definition: RobotDefinition):
    stretched = T.jacobian(definition, "tcp", {"j1": 0.4, "j2": 0.0})
    bent = T.jacobian(definition, "tcp", {"j1": 0.4, "j2": math.pi / 2})
    assert T.inverse_condition(stretched, ROWS, LENGTH_M) < 1e-6
    good = T.inverse_condition(bent, ROWS, LENGTH_M)
    assert good == pytest.approx(analytic_inverse_condition(math.pi / 2), abs=1e-6)
    assert good > 0.3
    # Three rows of a planar task with two joints: never full rank.
    assert T.inverse_condition(bent, ["vx", "vy", "wz"], LENGTH_M) == 0.0


def test_sample_points_to_the_exact_samples(definition: RobotDefinition, file: dict):
    tr = T.read(definition, file)
    found = [(f.code, f.sample, f.span, f.joint) for f in T.analyse(definition, tr, "tcp", ROWS,
                                                                    LENGTH_M).findings]
    # Stretched for the first second: singular from sample 0 until the elbow has bent enough.
    assert found[0][:2] == ("TRAJECTORY_NEAR_SINGULAR", 0)
    # The elbow starts to bend after sample 50: the recorded TCP leaves the model's at 51, and
    # only turning j2's axis around explains every sample.
    assert ("TRAJECTORY_TCP_MISMATCH", 51, 1, "j2") in found
    # j1 = 0.2 + 0.85 sin(pi t / 4) is over its 1.0 limit from sin > 0.941: t in (1.56, 2.44).
    first = next(i for i, p in enumerate(file["points"]) if p["positions"][0] > 1.0)
    last = max(i for i, p in enumerate(file["points"]) if p["positions"][0] > 1.0)
    assert ("TRAJECTORY_LIMIT", first, last - first + 1, "j1") in found
    assert first == 79


def test_the_flipped_elbow_follows_the_recording(definition: RobotDefinition, file: dict):
    fixed = T._flipped(definition, "j2")
    tr = T.read(fixed, file)
    codes = {f.code for f in T.analyse(fixed, tr, "tcp", ROWS, LENGTH_M).findings}
    assert "TRAJECTORY_TCP_MISMATCH" not in codes


def broken(file: dict, change) -> dict:
    out = copy.deepcopy(file)
    change(out)
    return out


def cases(file: dict) -> dict[str, dict]:
    def swap_time(f):
        f["points"][7]["t"] = f["points"][6]["t"]

    def text_time(f):
        f["points"][3]["t"] = "0.06s"

    def unknown(f):
        f["joint_names"] = ["j1", "elbow"]

    def no_units(f):
        del f["units"]["angle"]

    def frame(f):
        f["frame"] = "link1"

    def fixed(f):
        f["joint_names"] = ["j1", "j2"]
        f["interpolation"] = "spline"

    return {"repeated_timestamp": broken(file, swap_time),
            "text_timestamp": broken(file, text_time),
            "unknown_joint": broken(file, unknown), "missing_unit": broken(file, no_units),
            "wrong_frame": broken(file, frame), "unknown_interpolation": broken(file, fixed)}


def test_malformed_files_are_refused_with_the_sample(definition: RobotDefinition, file: dict):
    expected = {"repeated_timestamp": ("TRAJECTORY_TIMESTAMP", "points[7]"),
                "text_timestamp": ("TRAJECTORY_TIMESTAMP", "points[3]"),
                "unknown_joint": ("TRAJECTORY_UNKNOWN_JOINT", None),
                "missing_unit": ("TRAJECTORY_UNITS", None),
                "wrong_frame": ("TRAJECTORY_FRAME", None),
                "unknown_interpolation": ("TRAJECTORY_INTERPOLATION", None)}
    for name, data in cases(file).items():
        with pytest.raises(DiagnosticError) as error:
            T.read(definition, data)
        first = error.value.diagnostics[0]
        assert (first.code, first.path) == expected[name], name


def test_long_trajectories_are_checked_on_a_bounded_spread():
    samples, stride = T.analysed_samples(50_001)
    assert stride == 26 and samples[0] == 0 and samples[-1] == 50_000
    assert len(samples) <= T.MAX_ANALYSED + 1


def test_schema_and_shared_cases_are_current(definition: RobotDefinition, file: dict):
    """The page checks the same files and must find the same codes at the same samples."""
    tr = T.read(definition, file)
    analysis = T.analyse(definition, tr, "tcp", ROWS, LENGTH_M)
    refused = {}
    for name, data in cases(file).items():
        with pytest.raises(DiagnosticError) as error:
            T.read(definition, data)
        first = error.value.diagnostics[0]
        # The page makes the same one change to the sample (cases() here, CHANGES there).
        refused[name] = {"code": first.code,
                         "sample": int(first.path[7:-1]) if first.path else None}
    shared = {
        "comment": "Written by rdsa/test/test_trajectory.py (RDSA_WRITE_CASES=1); read by "
                   "frontend/src/__tests__/trajectory.test.ts.",
        "settings": {"target": "tcp", "rows": ROWS, "characteristic_length_m": LENGTH_M,
                     "threshold": T.NEAR_SINGULAR},
        "findings": [{"code": f.code, "sample": f.sample, "span": f.span, "joint": f.joint}
                     for f in analysis.findings],
        "inverse_condition": {str(i): round(c, 9) for i, c in zip(analysis.samples,
                                                                  analysis.inverse_condition,
                                                                  strict=True)
                              if i % 25 == 0 and c is not None},
        "refused": refused,
    }
    files = {
        ROOT / "schemas" / "trajectory-1.schema.json":
            json.dumps(T.TrajectoryFile.model_json_schema(by_alias=True), indent=2) + "\n",
        ROOT / "frontend" / "src" / "__tests__" / "trajectoryCases.json":
            json.dumps(shared, indent=2) + "\n",
    }
    for path, text in files.items():
        if os.environ.get("RDSA_WRITE_CASES"):
            path.write_text(text, encoding="utf-8")
        assert path.read_text(encoding="utf-8") == text, path.name
