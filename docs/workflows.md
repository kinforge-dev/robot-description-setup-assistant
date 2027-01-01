# Workflow plans: pause at a question, resume after a restart (#473)

A recipe ([replay.md](replay.md)) runs its steps from the start every time. A workflow plan runs
the same operations one step at a time and writes down each step that finished. If a step asks
a question, is refused, or the process stops, the next run picks up from there. It does not
repeat a write, and it checks that the work already done still holds.

The code is in `rdsa/rdsa/workflow/`. It is part of the core, like `rdsa.operations`, so it
imports no transport. The Python API (`Client.workflow`) and the CLI (`rdsa workflow`) call the
same functions.

```mermaid
flowchart TD
    A["Validate the plan"] -->|refused| R["Fix the plan or ask for permission; nothing written"]
    A --> B["Take up finished steps from the journal"]
    B -->|drift| I["Invalidate that step and the steps that use it"]
    B --> C["Run the next step"]
    I --> C
    C -->|needs input| Q["Save the question; state awaiting_input"]
    Q -->|answer| A
    C -->|refused| K["State blocked; next action"]
    C -->|ok| D["Save its reference"]
    D --> C
    D -->|last step| E["completed"]
```

## A plan

A plan is JSON or YAML. Its schema is
[schemas/workflow-1.schema.json](../schemas/workflow-1.schema.json), and `rdsa schema workflow`
prints it.

```yaml
schema: rdsa.workflow
version: "1.0"
name: arm                     # also the journal's name
steps:
  - {id: create, operation: create_draft, arguments: {project: cell, id: cell}}
  - id: add_arm
    operation: edit_draft
    after: [create]
    arguments: {project: cell, expected_revision: 1,
                edits: [{op: create, path: two_link_arm, value: {...}}]}
  - {id: approve, operation: finalize_draft, after: [add_arm],
     arguments: {project: cell, component: two_link_arm, folder: arm}}
  - id: resolve
    operation: resolve_assembly
    arguments:
      spec: {id: cell, instances: [{id: arm, transform: {...},
             source: {kind: local, handle: {$from: approve.handle}}}]}
  - {id: export, operation: export_model, arguments: {model: {$from: resolve.handle},
     expected_revision: {$from: resolve.model_revision}, target: urdf_bundle}}
  - {id: verify, operation: verify_artifact,
     arguments: {artifact: {$from: export.artifact}, level: static}}
```

| Key | Meaning |
|---|---|
| `operation` | Any operation that `get_capabilities` lists, with the same arguments as the tool. |
| `{"$from": "<step>.<field>"}` | A value that an earlier step returns, such as a handle. A plan never holds a live handle or an absolute path (WORKFLOW_NOT_PORTABLE). |
| `after` | Steps that must finish first, in addition to the ones its `$from` values name. |
| `expect` | Fields that the step's result must have, such as a recorded `revision` or `model_revision`. A different value is WORKFLOW_DIVERGED, and no later step runs. |

## Validation, before anything is written

Every run checks the whole plan first, and `--dry-run` only checks it. Validation writes nothing,
not even the journal. It refuses:

- a step id used twice (WORKFLOW_STEP_DUPLICATE), an operation that does not exist
  (WORKFLOW_OPERATION_UNKNOWN), or a `$from` value that names a later or unknown step
  (WORKFLOW_REFERENCE_UNKNOWN);
- arguments that do not fit the operation's schema (WORKFLOW_ARGUMENT_INVALID). A `$from` value
  stands in for any type;
- each AssemblySpec's structure: a duplicate instance (SPEC_DUPLICATE_INSTANCE), a parent that
  is not there (SPEC_UNKNOWN_PARENT), a cycle;
- a verification level that this process may not run, such as `build` without `--allow-build`
  (OPERATION_NOT_ALLOWED). The answer's `next.action` is then `permission`.

Checks that only a run can decide, such as the levels `build`, `runtime` and `simulation`, are
listed under `deferred`.

## The journal

The journal is `.rdsa-workflows/<name>.json` under the output folder. Each write replaces the
whole file, so a reader sees either the old journal or the new one. It holds:

- the plan's digest. A different plan under the same name is WORKFLOW_PLAN_CHANGED;
- the state: `planned`, `awaiting_input`, `blocked`, `running`, `cancelled`, `interrupted` or
  `completed`, and every transition with its time;
- the answers given;
- for each step: its status, summary, diagnostics, drift, the question it asked, and a reference
  to its work that does not depend on this process.

| Step | Reference | Taken up again by |
|---|---|---|
| `create_draft`, `edit_draft`, `draft_generate` | project and revision | the reference itself |
| `finalize_draft` | project, component, profile, folder, approval id, identity, revision | `finalize_draft` with `approval`: the same part from the stored approval (#466) |
| `resolve_assembly` | `model_revision` | resolving again (read-only); another revision is WORKFLOW_DRIFT |
| `export_model` | output-relative path, digest, target, options | hashing the folder; other bytes are ARTIFACT_CHANGED |
| `verify_artifact` | level and status | kept, unless the export it checked is invalidated |

The journal holds no handle and no absolute path.

## Resuming

`run` (`Client.workflow`, `rdsa workflow`) starts a plan or resumes it. For each step that is
already done, the journal's reference is taken up again, as shown in the table. If the work no
longer holds, the step and every step that uses it run again. Nothing else runs again:

- **A missing fact.** A `finalize_draft` that is refused for a missing fact, such as an STL
  without a unit, asks `draft_questions`. The plan stops in `awaiting_input`, and `next` gives
  the field path, the question and the options. Answer with `answers={field: value}`
  (`--answer field=mm`), in this process or a later one. The answer is saved as an `edit_draft`
  of the newest revision, and then the step runs again. The result is the same component, and
  the same model revision, as a run that had the unit from the start.
- **An interruption.** If the journal says `running`, the last process stopped during a step,
  and the state moves to `interrupted`. An `edit_draft` or `draft_generate` runs again with the
  idempotency key the plan gave it, so an edit that was already saved returns its first answer
  and is not saved a second time. A `create_draft` is checked first with `open_draft`. Any other
  writing step, such as an export, stops with WORKFLOW_UNCERTAIN_WRITE until the caller checks
  what it wrote and confirms it (`confirm=[step]`, `--confirm step`).
- **An edit after approval.** If the draft changed the approved component since, the approval is
  no longer current (#466). The plan stops with APPROVAL_NOT_CURRENT. It approves the newest
  revision only when the caller confirms that step. The model and the steps after it then run
  again.
- **A changed artifact.** The export runs again under the name `<name>-<step>-<attempt>`, and
  the verification after it runs again too.
- **A stale revision.** An `edit_draft` whose `expected_revision` is no longer the newest stops
  with PROJECT_REVISION_CONFLICT. Nothing is written.
- **A permission taken away.** Validation runs on every resume, so a build that a restarted
  process may not run is refused before any step. The finished steps stay as they were.

`cancel` (`--cancel`) stops the plan where it is, and a run checks for this before each step.
A cancelled plan runs again only with `restart` (`--restart`). `status` (`--status`) shows the
journal without running anything.

Each answer carries `next`, which a program can act on: `none`, `answer` (with `step`, `field`,
`question` and `options`), `resume`, `fix_plan`, `permission`, `confirm` or `restart`.

## Recipes as plans

`rdsa workflow cell.recipe.yaml` runs a recipe 1.x as a plan of its own operations, in the
order that replay runs them (`workflow.from_recipe`):

- its draft steps, each expecting the revision that was recorded;
- `resolve_assembly`, with each `draft` source replaced by the handle of the step that finalizes
  it, and expecting the recorded `sources.model_revision` if there is one;
- `export_model`;
- `verify_artifact`.

A recipe's answer stays the same under `rdsa replay` and `rdsa validate`.

## Exit codes

`rdsa workflow` prints one JSON document, the outcome (`rdsa schema workflow-outcome`), and
uses the exit codes of [replay.md](replay.md):

| State | Exit code |
|---|---|
| completed, every verification passed | 0 |
| completed, a verification failed | 1 |
| awaiting_input | 6 needs input |
| blocked or refused | by the first error's category: 2 bad input, 3 toolchain unavailable, 4 artifact problem, 5 refused by policy (a permission, a cancelled plan, a step to confirm) |

## What it does not do

- It runs on one computer, one step at a time. It has no scheduler and needs no model provider.
- It does not follow a verification job (`start_verification_job`) across a restart. Jobs run in
  the process that started them ([jobs.md](jobs.md)). After a restart, such a step waits for
  `confirm`.
- The MCP tools for plans are #477.
