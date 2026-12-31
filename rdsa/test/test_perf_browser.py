"""The browser half of the #333 harness (tools/perf/browser.py), without a browser: the project
it opens holds every mesh it names, the view's expected counts are right, and the report reads
process memory and fails a leak without any timing assertion."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools" / "perf"), str(ROOT / "tools")]
import browser  # noqa: E402


@pytest.fixture(scope="module")
def small(tmp_path_factory):
    return browser.project("small", tmp_path_factory.mktemp("small"))


def test_the_project_embeds_every_mesh_of_both_components(small):
    archive, manifest, drawable = small
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
    blobs = [n for n in names if n.startswith("blobs/sha256/")]
    # Arm: base, link_1..6; jaws: palm, finger. Each its own file, so nine blobs.
    assert len(blobs) == 9
    assert manifest["level"] == "small"
    # The arm's visual meshes: base and link_1..4 (STL and OBJ) the view draws, link_5 and
    # link_6 (DAE) it lists as unreadable.
    assert drawable == [5, 2, 60]  # and 12 triangles in each drawn box


def test_the_project_reopens_with_every_mesh_embedded(small, tmp_path):
    from rdsa.project.archive import describe, import_archive
    from rdsa.project.store import ProjectStore
    from rdsa.workspace.roots import Workspace

    archive, _, _ = small
    (tmp_path / "in").mkdir()
    (tmp_path / "out").mkdir()
    (tmp_path / "in" / "demo.zip").write_bytes(archive.read_bytes())
    opened = import_archive(ProjectStore(Workspace(tmp_path / "in", tmp_path / "out")),
                            "demo.zip", "again")
    found = describe(opened)
    assert sorted(found["content"]["components"]) == ["demo_arm", "demo_jaws"]
    assert {a["mode"] for a in found["assets"]} == {"embedded"}
    assert {a["path"] for a in found["assets"]} >= {"meshes/base.stl", "meshes/palm.stl"}


class System:
    def __init__(self, processes):
        self.processes = processes

    def send(self, method):
        assert method == "SystemInfo.getProcessInfo"
        return {"processInfo": self.processes}


def test_process_memory_is_read_from_proc_and_missing_processes_are_none():
    import os

    me = os.getpid()
    found = browser.processes(System([{"type": "renderer", "id": me, "cpuTime": 0},
                                      {"type": "renderer", "id": me, "cpuTime": 0},
                                      {"type": "utility", "id": me, "cpuTime": 0}]))
    if not Path(f"/proc/{me}/status").is_file():
        pytest.skip("no /proc on this system")
    assert found["renderer_rss_bytes"] > 0
    assert found["gpu_rss_bytes"] is None


def test_the_table_names_the_renderer_and_that_gpu_memory_was_not_run():
    report = {
        "level": "small", "machine": {"platform": "p", "cpus": 2, "memory_kib": 1},
        "browser": {"version": "1", "renderer": "SwiftShader", "viewport": [1440, 900]},
        "fixture": {"total_triangles": 158, "zip_bytes": 10, "component": "demo_arm",
                    "meshes_drawn": 5, "meshes_unreadable": 2, "triangles_drawn": 60},
        "gpu_memory": "not_run",
        "measures": {"select_ms": {"n": 2, "median": 1.0, "p95": 2.0, "max": 2.0}},
        "failures": ["cycles: the heap retained grows"]}
    text = browser.table(report)
    assert "renderer SwiftShader" in text and "GPU memory: not_run" in text
    assert "| select_ms | 2 | 1 | 2 | 2 |" in text
    assert "Failures: cycles: the heap retained grows" in text


def test_the_leak_kept_on_purpose_is_in_the_javascript_heap():
    # A typed array's bytes are outside the heap that the detector reads.
    assert "Uint8Array" not in browser.LEAK and "Array.from" in browser.LEAK
    assert f"length: {browser.LEAK_BYTES // 8}" in browser.LEAK
