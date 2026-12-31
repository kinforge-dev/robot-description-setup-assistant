# Replaying a job without the chat: Python API, CLI and recipes

An agent's result is worth as much as an engineer's ability to run it again. RDSA's MCP tools
([mcp.md](mcp.md)) are also a Python API (`rdsa.api`) and a command line (`rdsa`, or
`python3 -m rdsa.cli`). All three call the same functions of `rdsa.mcp.tools` with the same
arguments, so the same request gives the same answer, diagnostic codes and entities included.

```mermaid
flowchart TD
    A["Saved recipe"] --> B["CLI"]
    A --> C["Python API"]
    A --> D["MCP client"]
    B --> E["rdsa.mcp.tools and rdsa.service"]
    C --> E
    D --> E
    E --> F["The same JSON answers"]
```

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

A recipe holds no handle. A handle belongs to one MCP session or one process; a recipe resolves
the spec again and gets its own.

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
`rdsa/test/test_entry_points.py` sends the same successful and failing requests (an invalid
gripper, a package with a missing mesh) through Python, a CLI process and an MCP stdio client
and compares the JSON; with ROS sourced it also replays the example recipe in two fresh
processes and compares their sources and artifact digests.
