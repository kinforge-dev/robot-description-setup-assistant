"""The measurement harness of #333 (tools/perf): its fixtures are deterministic, every scenario
runs, and the leak detector fails an injected leak without any timing assertion."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools" / "perf"), str(ROOT / "tools")]
import measure  # noqa: E402
import perf_fixtures as fixtures  # noqa: E402


def test_a_level_always_writes_the_same_bytes(tmp_path):
    first = fixtures.write("small", tmp_path / "a")
    second = fixtures.write("small", tmp_path / "b")
    assert first == second
    files = first["files"]
    assert files["extra/repeated/copy_00.stl"] == files["extra/repeated/copy_01.stl"]
    assert files["extra/unique/unique_00.stl"] != files["extra/unique/unique_01.stl"]
    assert {"extra/textured/panel.mtl", "extra/textured/panel.png"} <= set(files)
    whole = (tmp_path / "a" / "arm" / "meshes" / "base.stl").stat().st_size
    assert (tmp_path / "a" / "interrupted" / "base.stl").stat().st_size == whole // 2


def test_subdivided_boxes_keep_their_size_and_count(tmp_path):
    from rdsa.geometry.decode import decode

    found = fixtures.write("medium", tmp_path / "m")
    n = fixtures.LEVELS["medium"]["subdivide"]
    assert found["triangles"]["arm/meshes/base.stl"] == 12 * n * n
    mesh = decode(tmp_path / "m" / "arm" / "meshes" / "base.stl", "base")
    xs = [p[0] for p in mesh.points]
    assert len(mesh.triangles) == 12 * n * n
    assert min(xs) == pytest.approx(-100.0) and max(xs) == pytest.approx(100.0)  # 0.2 m in mm


def test_an_existing_folder_is_refused(tmp_path):
    with pytest.raises(SystemExit):
        fixtures.write("small", tmp_path)


def test_the_interrupted_import_is_refused_and_reported(tmp_path):
    fixtures.write("small", tmp_path / "f")
    (tmp_path / "w").mkdir()
    out = measure.scenario("decode", tmp_path / "f", tmp_path / "w", 0, False)
    assert out["interrupted"] == "MESH_MALFORMED"
    assert out["triangles"] > 0 and out["peak_rss_kib"] >= out["baseline_rss_kib"] > 0


def test_growth_takes_a_steady_leak_and_ignores_one_step():
    assert measure.growth([100, 200, 300, 400, 500]) == 100
    assert measure.growth([100, 101, 5000, 5001, 5002]) == 1
    assert measure.growth([7]) == 0


@pytest.mark.parametrize("leak", [False, True])
def test_the_leak_detector_fails_only_the_injected_leak(tmp_path, leak):
    report = measure.run("small", samples=1, cycles=6, inject_leak=leak, out=tmp_path,
                         scenarios=("cycles",))
    growth = report["scenarios"]["cycles"]["measures"]["growth_bytes_per_cycle"]["max"]
    if leak:
        assert growth >= 256 * 1024 and report["failures"]
    else:
        assert growth < measure.LEAK_TOLERANCE and not report["failures"]
    saved = json.loads((tmp_path / "perf-report.json").read_text())
    assert saved["schema_version"] == "rdsa.perf-report/1" and saved["machine"]["cpus"]
    assert (tmp_path / "perf-report.md").read_text().startswith("# RDSA performance")


def test_every_scenario_runs_and_a_budget_is_checked(tmp_path):
    report = measure.run("small", samples=1, cycles=2, inject_leak=False, out=tmp_path,
                         budget={"inventory": {"wall_s": 0.0}})
    assert set(report["scenarios"]) == set(measure.SCENARIOS)
    author = report["scenarios"]["author"]["samples"][0]
    assert author["exports"]["urdf_bundle"] == "pass" and author["first_model_s"] > 0
    assert len(report["failures"]) == 1
    assert report["failures"][0].startswith("inventory: median wall_s")
