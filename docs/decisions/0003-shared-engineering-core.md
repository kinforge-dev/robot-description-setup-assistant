# 3. One engineering core, one operation layer, thin interface adapters

| | |
|---|---|
| Status | Accepted (rules and tests); the move itself is #467 onward |
| Issue | [465](https://github.com/tinfoilmoon/robot-description-setup-assistant/issues/465), epic [464](https://github.com/tinfoilmoon/robot-description-setup-assistant/issues/464) |
| Code | [`rdsa/test/test_boundaries.py`](../../rdsa/test/test_boundaries.py), [`test_public_surface.py`](../../rdsa/test/test_public_surface.py), [`test_baseline_behaviour.py`](../../rdsa/test/test_baseline_behaviour.py) |

## The question

[Architecture](../architecture.md#one-service-for-every-caller-237) says every caller uses
`rdsa.service` and only turns its answers into its own. That holds for the HTTP server. The MCP
server, the CLI and the Python API share more than the service, though: they all dispatch
through `rdsa.mcp.tools`, which holds the tool table, the input and output schemas, the session
(`Context`: handles, exports, local parts, jobs, scratch folders) and the policy checks. The
reuse keeps the three consistent, but a module named after one transport now owns application
decisions, and `rdsa.guidance` and `rdsa.jobs.worker` reach into it too.

Before anything moves (#467), where should each responsibility live, which imports are allowed,
and how do we notice if a move changes what a caller sees?

## Where things are today

```mermaid
flowchart TD
    MCP["rdsa.mcp.server<br/>(MCP SDK, stdio)"] --> TOOLS
    CLI["rdsa.cli"] --> TOOLS
    PY["rdsa.api.Client"] --> TOOLS
    TOOLS["rdsa.mcp.tools<br/>49 tools, Context, call()"] --> SVC
    HTTP["rdsa.server.app<br/>(FastAPI)"] --> SVC
    GUIDE["rdsa.guidance"] -.->|lazy| TOOLS
    WORKER["rdsa.jobs.worker"] -.->|lazy| TOOLS
    SVC["rdsa.service"] --> CORE
    CORE["contracts, geometry, authoring, project,<br/>resolve, assembly, targets, export, verify"]
    style TOOLS fill:#b45309,color:#fff
```

## Where they go

```mermaid
flowchart TD
    MCP["rdsa.mcp<br/>MCP adapter"] --> OPS
    CLI["rdsa.cli<br/>CLI adapter"] --> OPS
    PY["rdsa.api<br/>Python adapter"] --> OPS
    HTTP["rdsa.server<br/>HTTP adapter"] --> OPS
    OPS["rdsa.operations (new, #467)<br/>descriptors, dispatch, session, policy"] --> SVC
    SVC["rdsa.service"] --> CORE
    CORE["engineering core"]
    PROJ["rdsa.project<br/>store, archive"] --- CORE
    RUN["rdsa.jobs, rdsa.verify<br/>runners"] --- CORE
    OPT["optional runtimes: ROS, MuJoCo, USD,<br/>OCP, trimesh: imported where used"] -.-> CORE
    style OPS fill:#1e40af,color:#fff
    style CORE fill:#047857,color:#fff
```

Arrows point from a caller to what it uses. Nothing in the core points to an adapter or to
`rdsa.operations`. The new package is named `rdsa.operations`, not `applications`:
`rdsa.applications` already holds the pick-and-place task screens (#291).

## Ownership

| Responsibility | Owner | Not here |
|---|---|---|
| Engineering data and its schemas: RobotDefinition, AssemblySpec, ResolvedModel, reports, recipes | `rdsa.contracts` | transports, file locations |
| Geometry, authoring, kinematics, resolution, assembly, targets, exporters, verifiers | the core packages (`geometry`, `authoring`, `resolve`, `assembly`, `targets`, `export`, `verify`, ...) | session state, policy decisions |
| Catalog, mixed and local composition as operations on data | `rdsa.service` | dispatch, argument parsing |
| Operation descriptors (name, typed input and result, side effects, capabilities), dispatch, preconditions, retries, diagnostics, the session and its cleanup | `rdsa.operations` (#467) | MCP annotations, HTTP status codes, CLI formatting |
| Persistence of projects, revisions, blobs, evidence | `rdsa.project` | live handles |
| Runners for build, launch and simulator jobs | `rdsa.jobs`, `rdsa.verify` | the decision to allow them, which is policy |
| Disclosure filtering at the wire | each adapter, through `rdsa.privacy` ([decision 2](0002-filter-replies-at-the-boundary.md)) | |
| Turning a request and a result into MCP, HTTP, exit codes or Python objects | `rdsa.mcp`, `rdsa.server`, `rdsa.cli`, `rdsa.api` | any engineering decision |
| Optional runtimes (rclpy, ament, MuJoCo, USD, OCP, trimesh, numpy) | the module that needs one, imported inside the function | import time of any core module |

## Decision

1. **The rules are tests.** `test_boundaries.py` reads every core module (all of `rdsa` except
   `rdsa.mcp`, `rdsa.server`, `rdsa.api`, `rdsa.cli` and single-package front ends named
   `__main__` or `cli`) and refuses an import of a transport (FastAPI, Starlette, uvicorn, the
   MCP SDK, an HTTP client) or an adapter anywhere, even inside a function, and an import of an
   optional runtime at import time. A clean interpreter then imports every core module and
   reports each forbidden module that got asked for, with the chain of modules that asked. The
   Python API and the CLI may not import the MCP adapter.
2. **Today's breaks are listed, each with its reason and the issue that removes it.** Six were
   for #467 (`rdsa.api`, `rdsa.cli`, `rdsa.guidance.index`, `rdsa.guidance.run` twice and
   `rdsa.jobs.worker`, all on `rdsa.mcp.tools`); the migration below removed them all. Two stay:
   the optional preview renderer imports numpy. A new break fails the test, and so does a listed one that no longer happens.
3. **What callers see is recorded.** `test_public_surface.py` keeps the 49 tool names with their
   titles, read-only and slow flags, input and output field names and required fields; every
   CLI option and command; the exit codes; the public names of `rdsa.api` and the methods of
   `Client`; every HTTP route; the console scripts. `test_baseline_behaviour.py` keeps five
   answers (valid read, missing engineering fact, blocked by policy, stale revision,
   environment failure) as status, outcome, exit code, requested field and diagnostic codes and
   paths, through Python and, where it has the command, the CLI. A change fails until the
   fixture is written again with `RDSA_UPDATE_SURFACE=1` or `RDSA_UPDATE_BASELINE=1`, which makes
   it visible in review.
4. **No behaviour changes here.** This decision moves no code.

### Intentional differences between interfaces

| Interface | Reaches | Differs on purpose |
|---|---|---|
| MCP (`rdsa-mcp`) | all 49 tools, the preview resource | the only interface with MCP annotations and resources |
| Python (`rdsa.api.Client`) | all tools through `call()`, seven named methods, `replay` | returns Python objects; no disclosure filter, since nothing leaves the process |
| CLI (`rdsa`) | six tools as commands, plus `export`, `replay`, `validate`, `schema` | drafts and the other tools only through recipes; one JSON document and an exit code |
| HTTP (`rdsa.server`) | the browser's routes, which call `rdsa.service` | not tool-shaped; status 404, 409, 422 from diagnostics |
| Offline Designer | project and change files only | no server; exchanges versioned files (#304) |

## Migration order (#467 onward)

Each step is one pull request that leaves every caller working, keeps `rdsa.mcp.tools` names
importable, and passes the three tests above without writing their fixtures again.

1. **A read** (done): `rdsa.operations` holds the descriptor `Operation`, the registry
   `OPERATIONS`, `register`, `call`, `failure`, `short`, the envelope models and `VERSION`;
   `search_parts` and `describe_part` live in `rdsa.operations.catalog`. `rdsa.mcp.tools`
   re-exports all of them under their old names (`Tool`, `TOOLS` are the same objects), so no
   caller changed, and the surface and baseline fixtures are unchanged. `operations()`
   imported `rdsa.mcp.tools` to load the operations not moved yet, until step 6.
2. **The session** (done): `rdsa.operations.session.Session` (old name `Context`, re-exported
   by `rdsa.mcp.tools`) is what one client works with. `Session.config()` gives the operator's
   configuration alone as a frozen `Config` (catalog, targets, folders, renderer, components,
   offline bundle, policy levels), which no call changes; `new_session()` gives another session
   with the same configuration and none of this one's handles, exports, parts, repairs, jobs or
   scratch folders, and a disclosure policy no wider than this one's; `with Session(...)` closes
   it. `rdsa.api` and `rdsa.cli` build their session from `rdsa.operations.session`.
3. **An approval** (done): the draft operations, `inspect_geometry`, `create_draft`,
   `open_draft`, `edit_draft`, `draft_questions`, `finalize_draft` (which writes the approval
   record of #466), `list_approvals` and `draft_generate`, live in `rdsa.operations.authoring`.
   `rdsa.mcp.authoring_tools` is that same module object under its old name, so attributes and
   test patches agree under both names.
4. **An export** (done) and 5. **a verification** (done): `resolve_assembly`, `export_model`
   and `verify_artifact`, with the artifact resolver `artifact_of`, live in
   `rdsa.operations.artifacts`; `rdsa.mcp.tools` names them as before. The job operations
   (`list_runners`, `start_verification_job`, `job_status`, `cancel_job`) live in
   `rdsa.operations.jobs`, which `rdsa.mcp.jobs` is under its old name. The order of
   registration, and with it the tool list, is unchanged.
6. **The rest** (done): every other operation has a module of `rdsa.operations`
   (`capabilities`, `applications`, `inspection`, `policy`, `doctor`, `offline`, `guidance`,
   `preview`, `local`, `components`, `readiness`, `axes`, `build`, `datasheets`, `exchange`,
   `proxies`, `compatibility`). `rdsa.operations.everything.ORDER` lists them in the order of
   the tool list, and `operations()` loads them all without the MCP adapter. `rdsa.mcp.tools`
   only re-exports, and each `rdsa.mcp.*_tools` module is its new module under the old name.
   `rdsa.api`, `rdsa.cli` and `rdsa.guidance` read the operations from `rdsa.operations`, so
   their exceptions are gone; the CLI's commands, help and schemas and the guidance's tool
   names come from the same descriptors. `test_operations.py` checks that every operation has
   exactly one owner module listed in `ORDER`.

## Rollback

A step is undone by reverting its pull request. Nothing in a step changes a project on disk, a
schema or a tool's answer (the fixtures prove the last), so a project saved by the new version
opens in the old one and the other way round.

Example: step 1 moves `search_parts` and a bug shows up in the CLI's search. Reverting the pull
request puts `search_parts` back into `rdsa.mcp.tools`; the surface fixture is the same before
and after, so the revert needs no fixture change, and the boundary test still passes because
`rdsa.cli`'s exception was only removed in step 6.

## Consequences

- A pull request that adds, renames or reshapes a tool, a CLI option, a route or a public Python
  name rewrites `fixtures/surface/public-surface.json` and says so. Two pull requests that both
  add a tool conflict in that file; the second rebases and writes it again.
- A core module that needs ROS, a simulator, a CAD kernel or numpy imports it inside the
  function that uses it, as `rdsa.verify` and `rdsa.export.usd` already do.
- `rdsa.verify.check_package` is a program for the Python of ROS and is outside the rules.
- The bugs reviewed in #446 are all fixed; none of them is part of the recorded behaviour.
- Cases where a fully local robot must not touch ROS or the catalog (ament installed but not
  sourced, capabilities asked first) were already tested by `test_local_only.py` (#451, #452).
