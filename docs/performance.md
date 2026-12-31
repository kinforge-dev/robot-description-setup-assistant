# Performance measurement (#333)

`tools/perf/` measures the RDSA service on generated projects, so that budgets can be set from
measurements before CI enforces them. It has no budgets yet. #333 sets them once there are
measurements from the reference low-memory machine.

## Fixtures

`python3 tools/perf/perf_fixtures.py LEVEL OUT` writes a project. The same level always gives the
same bytes, and `OUT/manifest.json` lists each file's SHA-256 and triangle count. Nothing is
committed.

| Level | Box faces split into | Repeated copies | Unique meshes | Triangles |
|---|---|---|---|---|
| small | 1 × 1 | 2 | 2 | 158 |
| medium | 20 × 20 | 8 | 4 | 76,862 |
| stress | 70 × 70 | 16 | 8 | 1,646,462 (81 MB) |

Every level holds:

- The #300 demo robot (`tools/demo_robot.py`). Its STL boxes keep their size and place and are
  only subdivided, so authoring, masses and checks behave as in the demo.
- `extra/repeated/`: byte-identical copies, the content to share between instances.
- `extra/unique/`: meshes that differ in one vertex.
- `extra/textured/`: an OBJ with an MTL and a PNG.
- `interrupted/base.stl`: a mesh cut in half, as an import that stopped part way.

Everything is synthetic and CC0-1.0.

## Measurements

```bash
python3 tools/perf/measure.py --level medium --samples 5 --cycles 20 --out perf-out
```

Each sample runs in a new process, so its peak resident memory (`ru_maxrss`) is its own. The
first sample is marked `cold` (a new process; the OS file cache is not dropped) and the rest
`warm`. `perf-out/perf-report.json` holds the machine profile and every sample. `perf-report.md`
is a table of median, 95th percentile and maximum.

| Scenario | What runs | Measures |
|---|---|---|
| `inventory` | `inspect_geometry` of the whole project | wall time, peak memory |
| `decode` | every mesh decoded, then the interrupted one | wall time, peak memory, refusal code (`MESH_MALFORMED`) |
| `author` | the #300 authoring and delivery through `rdsa.api.Client` | wall time, peak memory, time to the first resolved model |
| `cycles` | rounds of `open_draft` and `edit_draft` | memory retained after each round, its median growth, the first and last round's time |

`--budget FILE` takes JSON such as `{"author": {"peak_rss_kib": 400000}}` and exits 1 when a
median is over it. No budget file is in the repository.

## Leak detector

The `cycles` scenario uses `tracemalloc` after a garbage collection in each round. It fails
(exit 1) when the median growth from one round to the next, over the second half of the rounds,
is more than `--leak-tolerance` bytes. The default, 16 KiB, is a harness default, not a budget.

The median ignores a single step. A cache that fills once (1.9 MB, once, in the measurements
below) is reported as `largest_step_bytes` and does not fail the run. A least-squares slope
would have counted it as a leak. `--inject-leak` keeps 256 KiB per round on purpose.
`rdsa/test/test_perf_harness.py` checks that the injected leak fails and the clean run passes.
That test asserts no times, so it is not flaky on shared runners.

## First measurements

These were measured in the cloud container on 2026-12-31: Linux x86_64, 4 CPUs, 16 GB, Python
3.13, rdsa from source, 5 samples each and 20 cycles. They describe this machine, not a budget.

| Scenario | Measure | small | medium |
|---|---|---|---|
| inventory | wall s | 0.41 | 0.77 |
| inventory | peak RSS MiB | 45 | 97 |
| decode | wall s | 0.14 | 0.20 |
| author | wall s | 0.64 | 0.84 |
| author | first resolved model s | 0.28 | 0.45 |
| author | peak RSS MiB | 52 | 60 |
| cycles | growth B per round | 1063 | 955 |
| cycles | first round s | 0.23 | 0.23 |
| cycles | last round s | 1.41 | 1.51 |

The `cycles` times include `tracemalloc`. Without it, one `open_draft` and `edit_draft` take
0.04 s at 6 revisions and about 0.9 s at 105 revisions. Each one reads and re-hashes every saved
revision, so the time grows with the project's history. This is issue #403.

## Not measured yet

These stay NOT_RUN until there is a harness for them:

- the browser: time to the first usable view, selection latency, and GPU memory in the
  Designer and the viewer;
- shared geometry between instances;
- cancelling an import and the cleanup after it;
- stale workers.

The stress level runs, but its numbers belong to the reference machine. No CI job enforces a
budget yet.
