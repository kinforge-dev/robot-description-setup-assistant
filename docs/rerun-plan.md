# Stale evidence and selective reruns (#314)

[`rdsa/rdsa/changes/plan.py`](../rdsa/rdsa/changes/plan.py) decides which checks still hold after a change, and which must
run again. It runs nothing itself: dispatch belongs to the job runner (#269), and the exact-byte check of a delivered
artifact belongs to `verify_artifact` (#245).

## The graph

A `Graph` ([schema](../schemas/dependency-graph-1.schema.json)) holds nodes with stable keys and one content identity per
aspect, plus edges that say which aspect needs which:

| Node | Aspects | Depends on |
|---|---|---|
| `link:<name>` | `kinematics` (its place), `dynamics` (inertia in its frame), `collision`, `visual` (shapes in its frame) | its parent joint; its meshes; its component |
| `joint:<name>` | `kinematics` (type, ends, origin, axis, mimic), `limits` | its parent link; the joint it mimics |
| `frame:<name>` | `kinematics` | its link |
| `mesh:<address>` | `assets`: sha256 of the bytes | |
| `component:<id>` | `provenance` | |
| `runtime:`, `tolerance:`, `option:`, `scenario:`, `file:`, `artifact:` | `content` | |

`model_graph(model, prefix)` builds the first five from a ResolvedModel. Link, joint and frame keys get the prefix, such
as `cell_a/`. Mesh keys do not, so two assemblies that use one tool mesh share its node. `graph(...)` joins models and
other nodes. If one key arrives with two contents, that identity becomes unknown (`INVENTORY_CONFLICT`).

A project revision (#294) maps onto it: a component's `identity()` becomes `component:<id>`, and an asset's sha256 becomes
its `mesh:` node.

## Jobs and the plan

A `Job` lists the `key`+`aspect` pairs it reads and, if it makes a claim about delivered bytes, its `artifact`. Its
input key is the digest of the identities of everything those reads reach. `plan(graph, jobs, history)`
([schema](../schemas/rerun-plan-1.schema.json)) gives each job one action:

- `reuse`: a finished `pass` or `fail` result with the same input key exists. For an artifact claim, its
  VerificationReport must also still apply to the artifact's current digest (`applies_to` of #236).
- `rerun`: there is an earlier result, but something changed. Each reason gives the path from the job down to the
  changed `key@aspect`, the before and after identities, and, if a ModelDiff of that model is passed in `diffs`, the
  #312 change code that explains it (such as `JOINT_ORIGIN_MOVED`).
- `run`: no earlier result.

Unknown coverage never saves a job. A graph marked incomplete, a read that is not in the graph
(`INVENTORY_DEPENDENCY_MISSING`) or an identity that is not known (a mesh that was not read) reruns the job. The plan
also counts the jobs to run by kind (`computation`, `static`, `build`, `runtime`, `gpu`, `docs`) and the jobs it
avoids.

## History

`History` is append-only, and a `Record` is never changed. `accept(history, plan, job, input_key=..., ...)` appends a
worker's result. A result is marked unfinished, and so is never reused, in three cases: it answers other inputs than
the plan gave the job (`JOB_RESULT_STALE`, such as a worker that started before an edit), it was interrupted, or its
report is about other bytes than it claims (`REPORT_STALE_BYTES`). Planning writes nothing. After the original inputs
are restored, the next plan finds their old results and reuses them, while the newer records stay in the history.

In a project (#294) the history is the project's append-only `evidence/` folder. `record(store, project, plan, job,
input_key=..., status=..., ...)` checks a result as `accept` does and appends it with `ProjectStore.append_evidence`.
The store gives it its sequence and never replaces a record, so two workers that finish at once get two sequences.
`load_history(store, project)` reads the records back for the next plan, so a reopened project reuses what still holds.
Each record carries `kind: rdsa.rerun-record` and `version: 1.0`. Evidence of other kinds in the folder is left
alone. A record that does not read gives `RERUN_RECORD_UNREADABLE` and its job runs again.

## Mutation matrix

From [`rdsa/test/test_plan.py`](../rdsa/test/test_plan.py): two cells share one tool, with 11 jobs (per cell: TCP pose,
flange pose, collision, dynamics, package build; plus one docs job). Every job's value is computed from the model, and
each reused job is checked against a full recompute.

| Change | Rerun | Avoided |
|---|---|---:|
| 15 mm spacer in cell A | A TCP pose, A collision, A build | 8 |
| Shared palm collision mesh, same address, other bytes | A and B collision, A and B build | 7 |
| `docs/README.md` | docs | 10 |
| MuJoCo 3.3.0 to 3.4.0 | A and B dynamics | 9 |
| Pose tolerance | A and B TCP and flange poses | 7 |
| A visual mesh of cell B | B build (a new package digest) | 10 |
| Graph incomplete, mesh unread, interrupted run, stale worker | everything affected, never a reuse | — |

## Limits

- The jobs declare their reads. A job that reads more than it declares can be reused wrongly. Declare conservatively
  and add a full recompute in CI (#315).
- Included xacro macros and generated files are nodes only when a caller adds them, as `file:` or `artifact:` nodes.
