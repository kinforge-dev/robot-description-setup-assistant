"""The watched worker of #333 (rdsa.memory_guard): a step that outgrows its memory budget, or is
killed by the kernel, answers MEMORY_LIMIT_REACHED naming the file it was reading, and the
service carries on; a cancelled step is stopped at once; inspect_geometry leaves such a mesh
out and reads the rest."""
from __future__ import annotations

import os
import signal
import threading
import time
from pathlib import Path

import pytest
from rdsa.cancel import run_with_stop
from rdsa.contracts.diagnostics import DiagnosticError

from rdsa import memory_guard as G

linux = pytest.mark.skipif(not G.available(), reason="the worker needs fork and /proc (Linux)")
MB = 1024 * 1024


@linux
def test_the_answer_and_an_error_come_back_from_the_worker():
    assert G.run(lambda progress: (progress("a.stl"), os.getpid())[1], what="x") != os.getpid()
    with pytest.raises(ValueError, match="bad input"):
        G.run(lambda progress: (_ for _ in ()).throw(ValueError("bad input")), what="x")


@linux
def test_growing_past_the_budget_is_stopped_and_names_the_file():
    def hungry(progress):
        progress("arm/big.stl")
        hold = []
        while True:
            hold.append(bytearray(8 * MB))

    started = time.perf_counter()
    with pytest.raises(DiagnosticError) as raised:
        G.run(hungry, what="inspecting .", limit=64 * MB)
    found = raised.value.diagnostics[0]
    assert found.code == "MEMORY_LIMIT_REACHED" and found.entity == "arm/big.stl"
    assert found.expected == 64 * MB and found.observed > 64 * MB
    assert "arm/big.stl" in found.next_action and "open drafts" in found.message
    assert time.perf_counter() - started < 10


@linux
def test_an_out_of_memory_kill_or_memory_error_is_a_memory_limit():
    def killed(progress):
        progress("tool.obj")
        os.kill(os.getpid(), signal.SIGKILL)

    with pytest.raises(DiagnosticError) as raised:
        G.run(killed, what="inspecting .")
    assert raised.value.diagnostics[0].code == "MEMORY_LIMIT_REACHED"
    assert raised.value.diagnostics[0].entity == "tool.obj"

    def short(progress):
        raise MemoryError

    with pytest.raises(DiagnosticError, match="needed more than"):
        G.run(short, what="inspecting .")


@linux
def test_a_cancelled_step_is_killed_at_once():
    stop = threading.Event()

    def slow(progress):
        progress("slow.stl")
        time.sleep(60)

    threading.Timer(0.3, stop.set).start()
    started = time.perf_counter()
    with pytest.raises(DiagnosticError) as raised:
        run_with_stop(stop, lambda: G.run(slow, what="inspecting ."))
    assert raised.value.diagnostics[0].code == "JOB_CANCELLED"
    assert time.perf_counter() - started < 5


def test_the_budget_comes_from_the_setting_or_the_control_group(monkeypatch, tmp_path):
    monkeypatch.setenv("RDSA_MEMORY_LIMIT_MB", "300")
    assert G.budget() == 300 * MB
    monkeypatch.setenv("RDSA_MEMORY_LIMIT_MB", "1")
    assert G.budget() == G.FLOOR
    monkeypatch.delenv("RDSA_MEMORY_LIMIT_MB")
    limit = tmp_path / "memory.max"
    monkeypatch.setattr(G, "CGROUP_FILES", (limit,))
    limit.write_text("max\n")
    assert G.cgroup_limit() is None and G.budget() is None
    limit.write_text(f"{1024 * MB}\n")
    monkeypatch.setattr(G, "own_rss", lambda: 100 * MB)
    assert G.budget() == 1024 * MB - 100 * MB - G.HEADROOM


def test_without_fork_the_step_runs_in_process(monkeypatch):
    monkeypatch.setattr(G, "available", lambda: False)
    assert G.run(lambda progress: os.getpid(), what="x") == os.getpid()


@linux
def test_inspect_geometry_leaves_out_a_mesh_that_does_not_fit(tmp_path, monkeypatch):
    import rdsa.geometry.ingest as ingest
    from rdsa.api import Client

    source, work = tmp_path / "in", tmp_path / "out"
    source.mkdir()
    work.mkdir()
    box = (Path(__file__).parent / "fixtures" / "geometry" / "cube_100mm.stl").read_bytes()
    for name in ("a.stl", "huge.stl", "huge_copy.stl", "z.stl"):
        (source / name).write_bytes(box + (b"\n" if name.startswith("huge") else b""))
    real = ingest.decode

    def decode(path, *args, **kwargs):
        if Path(path).name == "huge.stl":
            hold = []
            while True:
                hold.append(bytearray(8 * MB))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(ingest, "decode", decode)
    monkeypatch.setenv("RDSA_MEMORY_LIMIT_MB", "96")
    answer = Client([], source, work).call("inspect_geometry", {"folder": "."})
    assert answer.status == "ok", answer.diagnostics
    by_path = {a.path: a for a in answer.result.assets}
    assert by_path["a.stl"].mesh.triangles == 12 and by_path["z.stl"].mesh.triangles == 12
    assert by_path["huge.stl"].mesh is None and by_path["huge_copy.stl"].mesh is None
    codes = {(d.code, d.entity, d.severity) for d in answer.diagnostics}
    assert ("MEMORY_LIMIT_REACHED", "huge.stl", "warning") in codes
    assert ("MESH_NOT_READ", "huge_copy.stl", "warning") in codes
