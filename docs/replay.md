# Replaying a job without the chat: Python API, CLI and recipes

An agent's result is worth as much as an engineer's ability to run it again. RDSA's MCP tools
([mcp.md](mcp.md)) are also a Python API (`rdsa.api`) and a command line (`rdsa`, or
`python3 -m rdsa.cli`). All three call the same operations of `rdsa.operations` with the same
arguments, so the same request gives the same answer, diagnostic codes and entities included.

```mermaid
flowchart TD
    A["Saved recipe"] --> B["CLI"]
    A --> C["Python API"]
    A --> D["MCP client"]
    B --> E["rdsa.operations and rdsa.service"]
    C --> E
    D --> E
    E --> F["The same JSON answers"]
```

A recipe runs from the start each time. To stop at a question, a cancellation or a restart and
go on later without repeating a write, run it, or a plan of your own, as a workflow
([workflows.md](workflows.md)): `rdsa workflow cell.recipe.yaml`.

## Recipes

A recipe writes down one job: the AssemblySpec ([assembly-spec.md](assembly-spec.md)), a load
the user named, the export and the verification level. Every number carries its unit in its
key: `translation_m`, `rpy_rad`, `payload_kg`, `workpiece_mass_kg`. A recipe is JSON or YAML;
its schema is [schemas/recipe-1.schema.json](../schemas/recipe-1.schema.json) and
`rdsa schema recipe` prints it. An example:
[schemas/examples/recipe/ur10e-2f85-pedestal.yaml](../schemas/examples/recipe/ur10e-2f85-pedestal.yaml).

| Key | Meaning |
|---|---|
| `schema`, `version` | `rdsa.recipe`, `1.x`. Another major version is refused (RECIPE_UNSUPPORTED_VERSION). |
| `spec` | AssemblySpec 1.x, as resolve_assembly takes it. |
| `payload_kg`, `payload_meaning` | As resolve_assembly: a load and whether it is a rated payload or a workpiece mass. Left `unspecified`, the replay asks (exit 6). |
| `export` | `target`, `options`, `output_name`, `strict`, `allow_approximations`, as export_model. |
| `verify` | `level`, `allow_network`, as verify_artifact. Needs `export`. |
| `sources` | The source manifest, written by `--save`: catalog revision, model revision, URDF and asset digests, and each package's commit. |
| `draft` | 1.1: RobotDefinition draft steps run before the spec is resolved, see below. |

A recipe holds no handle. A handle belongs to one MCP session or one process; a recipe resolves
the spec again and gets its own.

### Draft steps (1.1)

A robot authored over MCP ([authoring.md](authoring.md), #300) is not a catalog part, so its
recipe carries the steps that made it. Each entry of `draft` is one call of `create_draft`,
`draft_generate`, `edit_draft` or `finalize_draft`, with its `arguments` as they were called,
`expected_revision` included, and the `revision` the step left. An instance of the spec takes a
finalized component with `source: {kind: draft, component: <id>}`:

```yaml
schema: rdsa.recipe
version: "1.1"
draft:
  - {tool: create_draft, arguments: {project: demo, id: demo, title: Demo robot}, revision: 1}
  - tool: draft_generate
    arguments: {project: demo, expected_revision: 1, id: demo_arm, generator: dh_table,
                file: arm/dh.csv, base: {translation_m: [0, 0, 0], rpy_rad: [0, 0, 0]}}
    revision: 2
  # ... the edit_draft batches, then one finalize_draft per component
  - {tool: finalize_draft, arguments: {project: demo, component: demo_arm, folder: arm}, revision: 5}
spec:
  id: demo_cell
  instances:
    - {id: arm, source: {kind: draft, component: demo_arm}, transform: {translation_m: [0, 0, 0], rpy_rad: [0, 0, 0]}}
export: {target: urdf_bundle}
```

`rdsa replay` runs the steps in order in its output folder, then gives each finalized
component's handle to the instances that name it and goes on as for any recipe. It stops at the
first step that fails, and with REPLAY_DRAFT_DIVERGED (exit 2) when a step leaves another
revision than the recorded one, before anything is resolved or exported. The project is created
by the first step, so an output folder that already holds it is refused (exit 5). A draft
source that no step finalizes is RECIPE_DRAFT_COMPONENT before anything runs. `validate` checks
each step's arguments against its tool's schema, that there is an output folder, that the input
folder holds the files and folders the steps name (WORKSPACE_NO_INPUT, WORKSPACE_PATH_MISSING),
and the spec's structure with each draft component standing in for the handle it will get:
duplicate ids, unknown parents, malformed instances, catalog parts and loops. `replay` runs the
same checks first, so a recipe they refuse leaves the output folder empty. What needs the
finalized components, their frames, masses, payload rules and meshes, is checked by the replay
and listed under `deferred` in the dry run's result. A saved recipe keeps the
draft sources, never a handle, and `--save` records the model's sources as usual, so a second
replay in another folder compares the same URDF digest. The input folder must hold the files
the steps read, at the same relative paths. A recipe without `draft` is written as before and
stays readable by an RDSA that reads only 1.0.

### Sources and refresh

`rdsa replay recipe.yaml --save recipe.yaml` writes the recipe back with the sources this run
saw. A later replay, in another process or on another machine, compares what it finds with
them after resolving and before exporting. On any difference it stops with exit code 7 and one
REPLAY_SOURCES_CHANGED diagnostic per value, with `expected` and `observed`, and exports
nothing. `--refresh` accepts the change, goes on, lists the changes in `changes` and saves the
new sources with `--save`. A model never changes silently between two runs.

## Command line

```bash
pip install './rdsa'            # or source the ROS 2 workspace, as for the web app
rdsa --catalog-file rdsa_parts/catalog.yaml capabilities
rdsa --catalog-file rdsa_parts/catalog.yaml search --set type=arm --set min_rated_payload_kg=10
rdsa --catalog-file rdsa_parts/catalog.yaml describe --set id=robotiq_2f85
rdsa --input ./mine inspect --set path=my_robot_description
rdsa resolve --args @resolve.yaml           # {spec: ..., payload_kg: ..., payload_meaning: ...}
rdsa validate schemas/examples/recipe/ur10e-2f85-pedestal.yaml          # dry run
rdsa --output out replay schemas/examples/recipe/ur10e-2f85-pedestal.yaml --save cell.yaml
rdsa --output out verify --set path=<path> --set expected_digest=<digest> \
    --set target=ros2_description --set level=generated
```

- Arguments are those of the MCP tool: `--args` takes a JSON object or `@file` of JSON or
  YAML (`@-`: standard input); each `--set key=value` sets one, with dotted keys for nested
  ones and values read as JSON where they parse. `rdsa <command> --help` lists them from the
  tool's schema; `rdsa schema <command>` prints the schema MCP clients get.
- `export` is a recipe of one spec, export and verification, run at once, since a handle does
  not outlive the process. `verify` takes the path and digest an export reported.
- `--input` and `--output` are the folders of `rdsa-mcp`, with the same rules
  ([workspace.md](workspace.md)): files are read only under `--input`, and an export only
  creates a new folder under `--output`, never over anything. Without `--output` nothing is
  written.
- `validate` (or `replay --dry-run`) checks the recipe, the spec, the parts and their order,
  the task's payload rules, the target, its options, the output name and the verification
  level, without xacro and without writing anything, not even a handle.
- Build and runtime verification build and launch the export, and are off by default, as in
  `rdsa-mcp`. `rdsa` takes the same operator flags: `--allow-build` lets it build and launch,
  `--allow-network` lets those levels fetch sources, and `--offline-bundle <folder>` builds from
  a prepared bundle instead ([offline.md](offline.md)). A recipe's `verify.allow_network` only
  asks for the network; it never grants it. Without the flags, `validate` and `replay` stop
  before anything is written with OPERATION_NOT_ALLOWED or NETWORK_DISABLED and exit code 5, and
  the next action names the flag to give `rdsa`. With them, `validate` exits 0 when the rest of
  the recipe is valid. There is no validation-only mode that ignores this check: a recipe
  `validate` accepts is one this command can run.

stdout holds exactly one JSON document: the tool's envelope (`status`, `summary`,
`diagnostics`, `needs`, `result`), or for `replay`, `validate` and `export` each step's
envelope with `sources`, `changes`, `versions` and `saved`. Both carry `outcome`, `exit_code`
and `replay_command`. Logs, and anything an exporter or a child process prints, go to stderr.
`versions` names what ran: the tools' version, Python, pydantic, PyYAML, the MCP SDK, the ROS
distribution and xacro.

### Exit codes

| Code | Outcome | When |
|---|---|---|
| 0 | `ok` | Done. A report counts by its status: pass is ok. |
| 1 | `verification_failed` | A verification or inspection ran and a check failed or stayed unknown. |
| 2 | `bad_input` | The request is wrong or refused: an invalid field, an unknown part, a gripper too weak for the workpiece. Also a command line that does not parse. |
| 3 | `toolchain_unavailable` | No catalog, no xacro, or a runtime missing: checks are not_run. |
| 4 | `artifact_problem` | The files read or written are wrong, such as a missing mesh. |
| 5 | `policy_refused` | The workspace refuses it: no output folder, a path outside the input folder, a name that exists. |
| 6 | `needs_input` | A question first: `needs` names the field and the options. |
| 7 | `sources_changed` | The recipe's sources changed; review them and replay with `--refresh`. |
| 70 | `internal_error` | A bug of RDSA. |
| 130 | `interrupted` | Stopped with Ctrl-C; a half-written export is never published. |

## Python

```python
from rdsa.api import Client

client = Client(catalog_files=["rdsa_parts/catalog.yaml"], outputs="out")
arms = client.search_parts(type="arm", min_rated_payload_kg=10)
print(arms.summary, [part.id for part in arms.result.items])

replay = client.replay("schemas/examples/recipe/ur10e-2f85-pedestal.yaml")
print(replay.outcome, replay.exit_code, replay.summary)
for step in replay.steps:
    print(step.tool, step.status, [d.code for d in step.diagnostics])
```

Each method (`get_capabilities`, `search_parts`, `describe_part`, `resolve_assembly`,
`inspect_description`, `export_model`, `verify_artifact`) takes the tool's arguments as keywords
and returns its envelope as a pydantic object. A handle from `resolve_assembly` works in the
same `Client`, as in one MCP session. `replay(recipe, dry_run=..., refresh=...)` takes a path,
a mapping or a `rdsa.contracts.recipe.Recipe` and returns `rdsa.api.Replay`; `replay.saved` is
the recipe with the sources it found. Importing `rdsa.api` needs neither the MCP SDK nor
FastAPI; resolving catalog parts needs a sourced ROS 2 workspace for xacro.

## MCP

The same job from an agent's client, as in [mcp.md](mcp.md):

```json
{"name": "resolve_assembly", "arguments": {"spec": {"schema": "rdsa.assembly-spec", "...": "..."}}}
{"name": "export_model", "arguments": {"model": "<handle>", "target": "ros2_description",
 "options": {"ros_distro": "jazzy"}, "expected_revision": "<model_revision>"}}
{"name": "verify_artifact", "arguments": {"artifact": "<handle>", "level": "generated"}}
```

To keep what an agent did, write its spec, load and export as a recipe and run
`rdsa replay --save` once: the file then reproduces the job, and says when it no longer can.

## Tests

`rdsa/test/test_replay.py` covers recipes, dry runs, refresh and the CLI without ROS.
`rdsa/test/test_replay_draft.py` records the #300 demo robot's draft steps as they run and
replays them in fresh folders to the same component identities and URDF digest.
`rdsa/test/test_entry_points.py` sends the same successful and failing requests (an invalid
gripper, a package with a missing mesh) through Python, a CLI process and an MCP stdio client
and compares the JSON; with ROS sourced it also replays the example recipe in two fresh
processes and compares their sources and artifact digests.
