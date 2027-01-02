#!/usr/bin/env python3
"""The measurement harness of #333: time and memory of the RDSA service on the projects of
tools/perf/perf_fixtures.py, and a leak detector for repeated open/edit cycles.

    python3 tools/perf/measure.py [--level small|medium|stress] [--samples N] [--cycles K]
                                  [--budget FILE] [--inject-leak] [--out DIR]

Each sample of each scenario runs in a new Python process, so its peak resident memory
(`ru_maxrss`) is its own. The first sample is reported as cold and the rest as warm; the OS file
cache is not dropped, so "cold" means a new process, not a cold disk. Scenarios:

- `inventory`: `inspect_geometry` of the whole fixture.
- `decode`: decodes every mesh, then the interrupted one (its refusal code and time).
- `author`: the #300 authoring and delivery through `rdsa.api.Client`; the time to the first
  resolved model, and each call.
- `cycles`: `--cycles` rounds of `open_draft` and `edit_draft` after authoring; the memory
  retained after each round, its median growth, and the time of each round.
- `cancel`: `inspect_geometry` of the whole fixture, cancelled 0.5 s after it starts;
  `cancel_s` from the cancel to the refusal (JOB_CANCELLED), whether the worker is gone, and
  the service's resident memory after it. An inspection done before 0.5 s (the small level)
  records `cancelled: false` and no time.

`inspect_geometry` decodes in a worker process (rdsa.memory_guard), so `peak_rss_kib` is the
larger of this process's peak and its largest child's (`worker_peak_rss_kib`).

OUT/perf-report.json holds the machine profile, every sample and the median, 95th percentile and
maximum of each measure. OUT/perf-report.md is the same as a table. Large inputs stay in a
temporary folder; nothing is written into the checkout.

There are no budgets in the repository yet (#333 sets them from measurements). `--budget FILE`
takes JSON such as `{"author": {"peak_rss_kib": 400000, "wall_s": 30}}` and fails (exit 1) when
a median is over it. The leak detector needs no timing: it fails (exit 1) when the memory
retained grows, as the median step from one cycle to the next over the second half of the
cycles, by more than `--leak-tolerance` bytes. One step, such as a cache filling once, does not
fail it; it is reported as `largest_step_bytes`. `--inject-leak` keeps 256 KiB per cycle on
purpose, to prove that it is caught.
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SCENARIOS = ("inventory", "decode", "author", "cycles", "cancel")
CANCEL_AFTER_S = 0.5  # into an inspection that takes seconds at every level but small
LEAK_TOLERANCE = 16 * 1024  # bytes per cycle; a harness default, not a budget


def rss_kib(who: int = resource.RUSAGE_SELF) -> int:
    """Peak resident memory of this process (or of its largest finished child, with
    RUSAGE_CHILDREN), in KiB (Linux reports KiB, macOS bytes)."""
    peak = resource.getrusage(who).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak


def machine() -> dict[str, Any]:
    profile: dict[str, Any] = {
        "platform": platform.platform(), "machine": platform.machine(),
        "python": platform.python_version(), "cpus": os.cpu_count()}
    try:
        meminfo = Path("/proc/meminfo").read_text().splitlines()
        profile["memory_kib"] = int(next(x for x in meminfo if x.startswith("MemTotal")).split()[1])
    except (OSError, StopIteration, ValueError):
        profile["memory_kib"] = None
    try:
        from importlib.metadata import version
        profile["rdsa"] = version("rdsa")
    except Exception:  # running from the checkout
        profile["rdsa"] = "source"
    return profile


# The scenarios, each run in its own process -------------------------------------------------

def _client(fixture: Path, work: Path) -> Any:
    from rdsa.api import Client

    return Client([ROOT / "rdsa_parts" / "catalog.yaml"], fixture, work)


def _calls(client: Any, timings: dict[str, float]) -> Any:
    async def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        start = time.perf_counter()
        answer = client.call(name, arguments).model_dump(mode="json")
        timings[name] = timings.get(name, 0.0) + time.perf_counter() - start
        return answer
    return call


def _author(fixture: Path, work: Path, timings: dict[str, float]) -> Any:
    import anyio

    sys.path[:0] = [str(ROOT / "tests" / "acceptance")]
    import authored_robot as A

    client = _client(fixture, work)
    call = _calls(client, timings)
    start = time.perf_counter()
    authored = anyio.run(A.authoring, call, fixture)
    delivered = anyio.run(A.delivery, call)
    timings["first_model_s"] = time.perf_counter() - start - timings.get("export_model", 0.0) \
        - timings.get("verify_artifact", 0.0)
    return client, call, authored, delivered


def scenario(name: str, fixture: Path, work: Path, cycles: int, inject_leak: bool
             ) -> dict[str, Any]:
    baseline = rss_kib()
    start = time.perf_counter()
    out: dict[str, Any] = {}
    if name == "inventory":
        client = _client(fixture, work)
        answer = client.call("inspect_geometry", {"folder": "."})
        assert answer.status == "ok", answer.diagnostics
        size = sum(a.size for a in answer.result.assets)
        out = {"assets": len(answer.result.assets), "bytes": size}
    elif name == "decode":
        from rdsa.geometry.decode import decode
        from rdsa.workspace import WorkspaceError

        manifest = json.loads((fixture / "manifest.json").read_text())
        total = 0
        for path in manifest["triangles"]:
            if path.endswith((".stl", ".obj", ".dae")):
                total += len(decode(fixture / path, path).triangles)
        out["triangles"] = total
        refused = time.perf_counter()
        try:
            decode(fixture / "interrupted" / "base.stl", "interrupted/base.stl")
            out["interrupted"] = "accepted"
        except WorkspaceError as error:
            out["interrupted"] = error.diagnostics[0].code
        out["interrupted_s"] = time.perf_counter() - refused
    elif name == "author":
        timings: dict[str, float] = {}
        _client_, _call, _authored, delivered = _author(fixture, work, timings)
        out = {"first_model_s": timings.pop("first_model_s"), "calls_s": timings,
               "exports": {t: delivered[t]["status"] for t in ("ros2_description",
                                                               "urdf_bundle")}}
    elif name == "cycles":
        import tracemalloc

        import anyio

        timings = {}
        _client_, call, authored, _delivered = _author(fixture, work, timings)
        revision = authored["revision"]
        held: list[bytearray] = []
        retained: list[int] = []
        seconds: list[float] = []
        tracemalloc.start()
        for k in range(cycles):
            began = time.perf_counter()
            async def one(k: int = k, revision: int = revision) -> int:
                opened = await call("open_draft", {"project": "demo"})
                assert opened["status"] == "ok", opened
                answer = await call("edit_draft", {
                    "project": "demo", "expected_revision": opened["result"]["revision"],
                    "edits": [{"op": "set",
                               "path": "demo_arm/links/link_1/inertial/mass_kg",
                               "value": 8.0 + (k % 2) * 0.5}]})
                assert answer["status"] == "ok", answer
                return int(answer["result"]["revision"])
            revision = anyio.run(one)
            seconds.append(time.perf_counter() - began)
            if inject_leak:
                held.append(bytearray(256 * 1024))
            gc.collect()
            retained.append(tracemalloc.get_traced_memory()[0])
        tracemalloc.stop()
        out = {"cycles": cycles, "retained_bytes": retained, "cycle_s": seconds,
               "revisions": revision,
               "growth_bytes_per_cycle": growth(retained[len(retained) // 2:]),
               "largest_step_bytes": max(
                   (b - a for a, b in zip(retained, retained[1:], strict=False)), default=0)}
    elif name == "cancel":
        import multiprocessing
        import threading

        from rdsa.cancel import run_with_stop

        from rdsa import memory_guard

        client = _client(fixture, work)
        stop = threading.Event()
        answer: list[Any] = []
        thread = threading.Thread(target=lambda: answer.append(run_with_stop(
            stop, lambda: client.call("inspect_geometry", {"folder": "."}))))
        thread.start()
        time.sleep(CANCEL_AFTER_S)
        cancelled = time.perf_counter()
        stop.set()
        thread.join(timeout=60)
        out = {"cancel_s": time.perf_counter() - cancelled,
               "code": answer[0].diagnostics[0].code if answer and answer[0].diagnostics
               else None, "workers_left": len(multiprocessing.active_children()),
               "rss_after_kib": memory_guard.own_rss() // 1024}
        out["cancelled"] = out["code"] == "JOB_CANCELLED"
        if not out["cancelled"]:
            out["cancel_s"] = None  # it was done first
        assert not out["workers_left"], out
    else:
        raise SystemExit(f"unknown scenario {name}")
    worker = rss_kib(resource.RUSAGE_CHILDREN)
    out.update(scenario=name, wall_s=time.perf_counter() - start, baseline_rss_kib=baseline,
               peak_rss_kib=max(rss_kib(), worker), service_peak_rss_kib=rss_kib(),
               worker_peak_rss_kib=worker)
    return out


def growth(values: list[int]) -> float:
    """The median growth from one cycle to the next; 0 for fewer than two values.

    A leak grows the memory every cycle, so the median of the steps catches it. A cache that
    fills once makes one step, which a least-squares slope would mistake for a leak."""
    steps = [b - a for a, b in zip(values, values[1:], strict=False)]
    return float(statistics.median(steps)) if steps else 0.0


# The parent: fixtures, samples and the report ----------------------------------------------

def summary(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    p95 = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return {"n": len(ordered), "median": statistics.median(ordered), "p95": p95,
            "max": ordered[-1]}


def run(level: str, samples: int, cycles: int, inject_leak: bool, out: Path,
        leak_tolerance: float = LEAK_TOLERANCE, budget: dict[str, Any] | None = None,
        scenarios: tuple[str, ...] = SCENARIOS) -> dict[str, Any]:
    sys.path.insert(0, str(HERE))
    import perf_fixtures as fixtures

    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {"schema_version": "rdsa.perf-report/1", "level": level,
                              "machine": machine(), "scenarios": {}, "failures": []}
    with tempfile.TemporaryDirectory(prefix="rdsa-perf-") as temp:
        fixture = Path(temp) / "fixture"
        report["fixture"] = {k: v for k, v in fixtures.write(level, fixture).items()
                             if k in ("level", "params", "total_triangles")}
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(
            [str(ROOT / "rdsa"), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep)}
        for name in scenarios:
            runs = []
            for k in range(samples):
                work = Path(temp) / f"work-{name}-{k}"
                work.mkdir()
                done = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()), "--child", name,
                     str(fixture), str(work), str(cycles), "1" if inject_leak else "0"],
                    capture_output=True, text=True, env=env, check=False)
                if done.returncode != 0:
                    raise SystemExit(f"{name} sample {k} failed:\n{done.stderr[-4000:]}")
                sample = json.loads(done.stdout.strip().splitlines()[-1])
                sample["run"] = "cold" if k == 0 else "warm"
                runs.append(sample)
            measures = {key: summary([float(r[key]) for r in runs])
                        for key in ("wall_s", "peak_rss_kib")}
            if name == "cancel":
                timed = [r["cancel_s"] for r in runs if r["cancel_s"] is not None]
                if timed:
                    measures["cancel_s"] = summary(timed)
            measures["worker_peak_rss_kib"] = summary([float(r["worker_peak_rss_kib"])
                                                       for r in runs])
            if name == "author":
                measures["first_model_s"] = summary([r["first_model_s"] for r in runs])
            if name == "cycles":
                measures["growth_bytes_per_cycle"] = summary(
                    [r["growth_bytes_per_cycle"] for r in runs])
                measures["first_cycle_s"] = summary([r["cycle_s"][0] for r in runs])
                measures["last_cycle_s"] = summary([r["cycle_s"][-1] for r in runs])
                worst = measures["growth_bytes_per_cycle"]["max"]
                if worst > leak_tolerance:
                    report["failures"].append(
                        f"cycles: memory retained grows {worst:.0f} B per cycle, over the "
                        f"tolerance of {leak_tolerance:.0f} B")
            for key, limit in (budget or {}).get(name, {}).items():
                if key in measures and measures[key]["median"] > limit:
                    report["failures"].append(
                        f"{name}: median {key} {measures[key]['median']:.3f} is over the "
                        f"budget {limit}")
            report["scenarios"][name] = {"measures": measures, "samples": runs}
    (out / "perf-report.json").write_text(json.dumps(report, indent=2) + "\n")
    (out / "perf-report.md").write_text(table(report))
    return report


def table(report: dict[str, Any]) -> str:
    m = report["machine"]
    lines = [f"# RDSA performance, level {report['level']}", "",
             f"{m['platform']}, {m['cpus']} CPUs, {m['memory_kib']} KiB memory, Python "
             f"{m['python']}, rdsa {m['rdsa']}. Fixture: "
             f"{report['fixture']['total_triangles']} triangles.", "",
             "| Scenario | Measure | n | Median | p95 | Max |", "|---|---|---|---|---|---|"]
    for name, found in report["scenarios"].items():
        for key, s in found["measures"].items():
            lines.append(f"| {name} | {key} | {s['n']} | {s['median']:.4g} | {s['p95']:.4g} | "
                         f"{s['max']:.4g} |")
    lines += ["", "Failures: " + ("; ".join(report["failures"]) or "none"), ""]
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if argv[:1] == ["--child"]:
        name, fixture, work, cycles, leak = argv[1:6]
        print(json.dumps(scenario(name, Path(fixture), Path(work), int(cycles), leak == "1")))
        return 0
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--level", default="small", choices=("small", "medium", "stress"))
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--cycles", type=int, default=20)
    parser.add_argument("--scenario", action="append", choices=SCENARIOS)
    parser.add_argument("--budget", type=Path)
    parser.add_argument("--leak-tolerance", type=float, default=LEAK_TOLERANCE)
    parser.add_argument("--inject-leak", action="store_true")
    parser.add_argument("--out", type=Path, default=Path("perf-out"))
    args = parser.parse_args(argv)
    budget = json.loads(args.budget.read_text()) if args.budget else None
    report = run(args.level, args.samples, args.cycles, args.inject_leak, args.out,
                 args.leak_tolerance, budget, tuple(args.scenario or SCENARIOS))
    print(table(report))
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
