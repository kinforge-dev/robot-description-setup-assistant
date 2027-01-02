# The shared engineering core: exit test, lanes and rollback (#464)

Epic #464 moved RDSA's engineering decisions out of the MCP server into one core. MCP, the CLI,
Python, HTTP and the offline Designer now all use that core. This page covers:

- the test that the epic ends with;
- which CI lane gives which evidence;
- what changed for stored projects, and how to go back;
- what happened to each child issue.

## The exit test

```bash
pip install './rdsa[mcp]' -r rdsa/requirements-sim.txt   # MuJoCo and trimesh: wrong-pose sample
python3 tests/acceptance/epic_464.py OUT                 # OUT must not exist
# optional rollback check, with RDSA from before the epic:
git worktree add /tmp/before 3309835
python3 tests/acceptance/epic_464.py OUT --before /tmp/before
```

It needs no account, no ROS and no GPU. It exits 0 only if every claim holds, and it writes
`OUT/summary.json` with each claim, its evidence and its outcome. The suite runs the same test as
`rdsa/test/test_epic_464.py`, and the `runtime-gate` CI job runs it with MuJoCo required and the
rollback check on.

The robot is the demo arm and parallel-jaw gripper of [tools/demo_robot.py](demo-robot.md). It
has:

- a gripper adapter;
- a tool frame off the flange axis;
- a moving finger and a mimic finger;
- one mesh unit left out on purpose.

It is synthetic, so it can be shared freely.

| Part | What it shows |
|---|---|
| Journey | Over a real stdio MCP connection: `plan_workflow` writes nothing, then `run_workflow` pauses at the unit that was left out. Two writers, each in its own server process, answer on the same revision at once: one is accepted and the other gets `PROJECT_REVISION_CONFLICT`. A new server process takes the plan up by name and resumes it with the answer. The result is two stored, current approvals and one model revision exported to `ros2_description`, `urdf_bundle` and `gltf_scene`. Each target is verified at the level that can run here, each artifact names its producer, and the digests on disk match the ones reported. `rdsa workflow plan.json` from the CLI then runs the plan again and rewrites nothing. |
| Samples | The #475 handover of those artifacts, one passing and four failing on purpose, each failing one with its own outcome (the table below). |
| Pre-migration | The project and recipe in `rdsa/test/fixtures/pre-464` were recorded by RDSA 3309835, before the epic. The project opens, and both components are approved again with the same identities. The recipe replays from the CLI to the model revision it had then (`5e3da70a74a02161`). |
| Rollback | With `--before`, RDSA 3309835 opens the journey's project, which this version wrote, in a new process and gets the same component identities. |

| Sample | Outcome | Why |
|---|---|---|
| `passing` | `not_run` overall. Every report applies, and static and generated pass. | No runtime ran, so the handover never claims a runtime pass. |
| `stale-artifact` | The report is listed but never counted (`REPORT_STALE_BYTES`). | The bundle's bytes changed after the report was made. |
| `mismatched-revision` | The report is refused as evidence (`REPORT_STALE_REVISION`). | The bytes are the same, but the report was checked as part of another model. |
| `wrong-pose` | `fail`, with `FRAME_ORIENTATION_MISMATCH` at the TCP. | The adapter is turned 90 degrees. The frozen oracle catches it in MuJoCo (#316). |
| `absent-runtime` | `not_run`, never `pass`. | The #316 gate was planned against the frozen oracle, but neither TF nor MuJoCo observed the exports. |

## Lanes

A lane with no evidence cannot satisfy a release: a check that did not run is reported as
`not_run`, never as `pass`.

| Lane | CI job | Where | Evidence |
|---|---|---|---|
| Offline core, every relevant PR | `lint`, `build-and-test` (required) | Ubuntu 24.04, Jazzy; Humble weekly | Full Python suite, including the boundary, surface, baseline and exit tests |
| Interfaces agree | `conformance` | Ubuntu 24.04, no ROS | `conformance-report.json` (#476). Both web builds, Designer handoff |
| Installed package and plugins | `mcp-install` | `python:3.10-slim`, `python:3.12-slim` | `pip install './rdsa[mcp]'`, a stdio smoke test, and `python -m rdsa.targets.conformance` on `examples/target-adapter` (#478) |
| ROS build and TF, MuJoCo | `runtime-gate` | `ros:jazzy`, MuJoCo 4.2.0 | `reports-runtime-gate`: the failure-mode matrix, each gate report, and `epic-464/` (the exit test's summary and sample handovers) |
| MoveIt 2 and ros2_control | `moveit-config` | `ros:jazzy` | Planning and the mock controllers (#257, #258) |
| Other simulators | `simulator-models`, `gazebo-models` | CPU-only containers | MuJoCo and USD poses (#253, #255); Gazebo, PyBullet and Webots (#254, #260, #262) |
| Agent benchmark | `benchmarks/mcp-agents`, by hand | A machine with model access | #437 and the workflow case of #477. Paid runs need the owner's go-ahead |
| Isaac Sim and Isaac Lab | none | An RTX GPU (none available) | `not_run`; #256 and #259 stay drafts |

Runtime checks that were skipped, and why:

- Isaac Sim and Isaac Lab: no supported GPU.
- The ROS build inside a workflow plan: the operator has to allow `build`, so a plan lists it
  under `deferred`.
- TF inside the exit test: TF runs in the failure-mode matrix of the same job, so the exit test
  runs the gate with `--without tf`.

Performance is tracked in [performance.md](performance.md) (#333). There is no second benchmark
harness.

## Supported versions

- Python 3.10 or newer. CI installs on 3.10 and 3.12, and the containers use their system Python.
- ROS 2 Jazzy (default). Humble is tested weekly until its end of life in May 2027.
- MuJoCo 4.2.0 and usd-core 26.11, pinned in `rdsa/requirements-sim.txt`.
- Target adapter protocol `1` ([target-adapters.md](target-adapters.md)).

## What changed for stored data, and how to go back

Nothing that was stored before the epic is rewritten. Identities stay the same: `rd.identity()`
and the project store's content are unchanged, and the pre-migration test checks this. What the
epic adds, the earlier version ignores:

| Added | Where | Earlier version |
|---|---|---|
| Approval records (#466) | `<project>/evidence/`, kind `approval` | Ignored |
| Workflow journals and plans (#473, #477) | `<output>/.rdsa-workflows/` | Ignored |
| `ResolvedModel` 1.1 (#471), handover 1.1 (#475), `export_model.adopt` and `producer` (#474) | Reports and answers | A 1.0 reader reads the fields it knows |
| Target plugins (#478) | Only when the operator names `--target-plugin` | Not loaded |

To roll back:

1. Install the earlier release, for example `pip install 'rdsa[mcp]==<version>'`, or check out
   its tag.
2. Keep the project and output folders as they are. The earlier version opens them, with the
   same identities, as the `--before` check shows. It does not read approval records, and
   `finalize_draft` works there as it did before.
3. To upgrade again, install the newer version. Its approvals and journals are still there, and
   a workflow resumes by name.

To move an agent or script from the granular tools to workflows, see [workflows.md](workflows.md)
and [mcp.md](mcp.md). The granular tools are unchanged.

Operator policies are unchanged by the epic:

- `--allow-network` and `--allow-build` still decide the build and runtime levels, and no
  workflow argument grants them;
- offline mode still refuses network levels;
- target plugins load only when named.

## Dependency exceptions

`rdsa/test/test_boundaries.py` enforces which module may import which. After the epic it lists
two exceptions, both kept on purpose: `rdsa.preview.meshes` and `rdsa.preview.raster` import
numpy for the optional preview renderer, which only `render_preview` loads. The six exceptions
that #467 had to remove are gone.

## The children

| Issue | Disposition |
|---|---|
| #465 Dependency rules and today's behaviour | Done, PR 496: decision 3, boundary, surface and baseline tests |
| #466 Stored approval bound to the revision | Done, PR 508 |
| #467 Operations out of the MCP adapter | Done, PR 513 (`rdsa.operations`, with the session) |
| #468 Identity before reuse, verification and jobs | Done, PR 516 |
| #469 Sources resolved through providers | Done, PR 516 |
| #470 Target compatibility in the registry | Done, PR 509 |
| #471 `ResolvedModel` 1.1 | Done, PR 510 |
| #472 Typed exporter inputs | Done, PR 516 |
| #473 Plan and resume workflows | Done, PR 522 |
| #474 Several exports of one approved robot | Done, PR 522 |
| #475 Engineering handover | Done, PR 518 |
| #476 Conformance across interfaces | Done, PR 517 |
| #477 Workflow tools for agents | Tools done (PR 522, #521). The benchmark task that compares the workflow path with the granular path is PR 528 (#526). The comparison, 5 trials per route on 2027-01-02, is in [benchmarks/mcp-agents/RESULTS.md](../benchmarks/mcp-agents/RESULTS.md) (#569). Every route succeeded. On that case, agents given the workflow tools without `build_robot` built the robot with the granular tools |
| #478 Target adapters from installed packages | Done, PR 525 |
| #479 This exit test | This page and `tests/acceptance/epic_464.py` |
