# RDSA as an MCP server

`rdsa-mcp` lets a coding agent (Claude Code, Cursor, Codex and other MCP clients) use RDSA's
catalog, resolver, exporters and verifiers as tools. It runs on your computer and talks MCP over
stdio. The web app does not need it: its install has no MCP SDK.

## Install it

rdsa-mcp needs Python 3.10 or newer and nothing else to start. What it can do depends on what it
finds:

| Setup | Tested | What works |
| --- | --- | --- |
| `pip install './rdsa[mcp]'`, no ROS | CI job `mcp-install`, Python 3.10 and 3.12 | `get_capabilities`, `inspect_description` of URDFs and packages with plain files. Catalog tools answer `RUNTIME_CATALOG_UNAVAILABLE` |
| the same, in a terminal with ROS 2 Jazzy or Humble and the robot packages sourced | Jazzy: `rdsa/test`; Humble: weekly CI | every tool |
| the Docker image, `docker run -i --rm rdsa rdsa-mcp` | CI job `docker` | every tool, with the image's robot packages |

No simulator, GPU or network is needed for any of them. Installing starts nothing: the server
runs only while an MCP client keeps it open, and it has no network endpoint.

### Without ROS

```bash
git clone https://github.com/tinfoilmoon/robot-description-setup-assistant.git
python3 -m venv ~/.rdsa-mcp
~/.rdsa-mcp/bin/pip install './robot-description-setup-assistant/rdsa[mcp]'
~/.rdsa-mcp/bin/rdsa-mcp --help
```

The image's exact versions are in `rdsa/requirements-image.txt`; add
`-c robot-description-setup-assistant/rdsa/requirements-image.txt` to install those on Python
3.12. The web app's install (`rdsa/requirements.txt`) stays as it was and has no MCP SDK.

### With ROS

Start the server from a terminal where the robot packages are sourced, or from a client that
starts it with them:

```bash
source /opt/ros/jazzy/setup.bash && source ~/rdsa_ws/install/setup.bash
~/.rdsa-mcp/bin/rdsa-mcp --output ~/rdsa-out
```

`python3 -m rdsa.mcp` in a checkout does the same after
`pip install -r rdsa/requirements.txt -r rdsa/requirements-mcp.txt`.

### In the Docker image

```bash
mkdir -p ~/rdsa-out
docker run -i --rm --network none --user "$(id -u):$(id -g)" \
  -v ~/rdsa-out:/out rdsa \
  rdsa-mcp --output /out
```

`rdsa` is the image of `docker/image.sh build`. Released images
(`ghcr.io/sshaizkhan/robot-description-setup-assistant`) have `rdsa-mcp` from the first release
after #265.

- `-i` without `-t`: stdio is the protocol, and a TTY would change it.
- `--user` makes the exported files yours. Without it they belong to the image's user `rdsa`.
- Only `/out` is written. `--rm` removes the container when the client ends the session, and the
  files in `~/rdsa-out` stay. Add `-v ~/robots:/in:ro` and `--input /in` to inspect your files.
- The client ends the server by closing stdin; Docker then stops the container.
- `--network none`: the tools need no network.

| Option | What it does |
| --- | --- |
| `--catalog-file <catalog.yaml>` | Read the catalog from this file instead of the sourced ROS packages. May be given more than once. |
| `--input <folder>` | The only folder the tools read your files from. |
| `--output <folder>` | The only folder exports are published in. Without it the server is read-only. |
| `--component-registry NAME=FOLDER` | A directory registry of components (#320). `NAME` is what locks record. May be given more than once. See [components.md](components.md). |
| `--log-level <level>` | Diagnostics on stderr (default `WARNING`). Each line is cut at 2,000 characters. |

stdout carries only MCP messages. Everything else, including what the ROS setup files print in
the image, goes to stderr.

Without a sourced ROS workspace or `--catalog-file`, the server still starts: `get_capabilities`
reports `RUNTIME_CATALOG_UNAVAILABLE`, and the tools that need no catalog keep working. That
includes the whole authoring route: drafts, `finalize_draft`, and `resolve_assembly`,
`export_model` and `verify_artifact` of an assembly whose instances are all `source.kind: local`.
A spec with a catalog part still gets `RUNTIME_CATALOG_UNAVAILABLE`.

## Connect a client

Start with a read-only session: no `--output`, so nothing can be written. Name an output folder
only when you want exports.

**Claude Code** (tested: 2.1.358 lists the server as connected, installed without ROS, with a
space in the output path):

```bash
claude mcp add rdsa -- ~/.rdsa-mcp/bin/rdsa-mcp                        # read-only
claude mcp add rdsa -- ~/.rdsa-mcp/bin/rdsa-mcp --output ~/rdsa-out    # writes exports there
claude mcp get rdsa                                                    # Status: Connected
```

With ROS, start it through a shell that sources the robot packages:

```bash
claude mcp add rdsa -- bash -c 'source /opt/ros/jazzy/setup.bash >&2 && \
  source ~/rdsa_ws/install/setup.bash >&2 && exec ~/.rdsa-mcp/bin/rdsa-mcp --output ~/rdsa-out'
```

**Codex** (not tested: no Codex CLI was available; this follows its documented
`~/.codex/config.toml` format):

```toml
[mcp_servers.rdsa]
command = "/home/you/.rdsa-mcp/bin/rdsa-mcp"
args = ["--output", "/home/you/rdsa-out"]
```

**Any MCP client**: `tests/mcp_smoke.py` is the client CI uses (MCP Python SDK). It writes what
it sent and got, with your folders replaced by `<input>` and `<output>`:

```bash
python3 tests/mcp_smoke.py --ros-free --transcript calls.jsonl -- \
  ~/.rdsa-mcp/bin/rdsa-mcp --input {input} --output {output}
```

## Changes for existing users

Since #319, which comes after release 1.0.0, rdsa-mcp releases less by default. The schemas are the same. Some values differ:

| Before | Now | To get the old behaviour |
| --- | --- | --- |
| `workspace.inputs` and `outputs` were absolute folders | `<input>` and `<output>`. Any other absolute path is `<local>` or `<home>` | `--release path=release` |
| A diagnostic's `observed` held text read from your files | `<withheld:source_text>` (numbers stay) | `--release source_text=release` |
| `verify_artifact` `build`/`runtime` ran when the call had `allow_network: true` | The server must also be started with `--allow-build` (`OPERATION_NOT_ALLOWED`) and `--allow-network` (`NETWORK_DISABLED`), or with `--allow-build --offline-bundle` for no network at all (#322) | Add `--allow-build --allow-network` to the server's command |
| No connection checks in the process | Connections to other computers are refused unless `--allow-network` | Add `--allow-network` |
| `render_preview` sent the PNG as image content, and `rdsa://preview/…` served it | The reply keeps the description and the image's digest, size and URI, without the picture. Reading the resource gives `OPERATION_RENDER_WITHHELD` | `--release render=release` |
| `start_verification_job` `build`/`runtime` ran when the call had `allow_network: true` | As for `verify_artifact`, the server must also have `--allow-build` and `--allow-network` | Add `--allow-build --allow-network` |

Since #499, `get_capabilities` answers in short by default: each target keeps its id, title, export state with what it lacks, its verification levels with only `available` and its option names, and geometry readers leave out their operations. `get_capabilities` with `detail: true` gives the whole answer as before. `finalize_draft` of an unchanged component that this session approved already gives the same handle instead of `LOCAL_PART_NAME_CONFLICT`.

Since #501, `verify_artifact` at `generated` passes on the ROS 2 package of an authored robot; before, it always failed with `VERIFIER_FAILED`. That package's README now names `rosdep install` and `colcon build --packages-up-to`, the commands the verifier runs, instead of `--packages-select`. Since #502, `draft_generate` and `build_robot` also return the frames of the links they made. Since #503, `inspect_geometry` also returns each mesh's bounds in the file's own numbers, its triangles, bodies and whether it is watertight; `edit_draft`'s `value` and `render_preview`'s `spec` describe their shapes in the input schema. Since #505, a geometry entry or an inertial may name `in_frame`. Since #519, `build_robot` also takes `bodies`, `masses_file` and `deliver`; its `frames` no longer tell agents to call once without edits to read them. Since #523, `build_robot` with `deliver` writes its exports in `<project>/outputs/` instead of beside the delivered files, and its answer has `checks`, with each DH table compared with the written URDF. Since #530, `build_robot` checks every argument before writing and returns all the problems in one answer, `in_frame` takes `dh_0`, link ids and, with `at_zero`, frames on other links, and the answer's `bodies` says where each mesh and mass is in world. Since #544, the answer also has `boxes` and `neighbours`, and `base` says it is required for a `dh_table` component. Since #546, the server's instructions say `build_robot` needs no `get_capabilities` call first, and each box says whether its meshes are watertight. Since #548, a `build_robot` body without `unit` takes the unit its COLLADA file states (or metres for glTF); a COLLADA file that states none is still a question. Since #561, `build_robot` says that a `parallel_jaws` component already holds its file's adapter, and warns with `MOUNT_REPEATS_ADAPTER` when the mount repeats it. Since #535, #536 and #537, `build_robot` refuses a draft whose components were generated from other inputs (`DRAFT_INPUTS_CHANGED`), has `result.status` for all its checks together (so `rdsa.api.outcome` is `verification_failed` when one fails), and checks every `deliver` path before writing anything.

New tools: `get_disclosure_policy`, `revoke_disclosure` and `preflight_offline` ([offline.md](offline.md)). New optional fields in `get_capabilities`: `execution` and
`privacy`. See [privacy.md](privacy.md).

## When it does not work

| You see | Why, and what to do |
| --- | --- |
| `rdsa-mcp needs the MCP SDK` | Installed without `[mcp]`: `pip install './rdsa[mcp]'`. |
| `RUNTIME_CATALOG_UNAVAILABLE` | No robot packages: the client started the server without a sourced ROS workspace. Start it through `bash -c 'source … && exec rdsa-mcp'`, or pass `--catalog-file`. |
| `catalog.parts` is 0 | The packages are sourced but none of the catalog's are built: build `rdsa_parts` and the vendor packages (docs/development.md). |
| `RUNTIME_XACRO_UNAVAILABLE` | xacro is not installed: `sudo apt install ros-jazzy-xacro`. |
| `WORKSPACE_READ_ONLY` | The server has no `--output`: add one to export. |
| `WORKSPACE_NO_INPUT` | `inspect_description` needs `--input`. |
| `NETWORK_DISABLED` | `verify_artifact` `build` or `runtime` on a server started without `--allow-network`. Run `generated` or `static`, or restart with the flag. |
| Paths show as `<input>`, `observed` as `<withheld:source_text>` | The disclosure policy (privacy.md). Restart with `--release path=release` or `--release source_text=release` if the client may see them. |
| Permission denied writing exports in Docker | The mounted folder is not writable by `--user`: run with your own id as above. |
| A path with spaces is cut | Give it as one argument: quoted in a shell, one list item in JSON or TOML. |
| `isaac_usd` and other targets missing | They are optional and arrive with their own issues; `get_capabilities` lists what this server has. |

## Turn it off

`claude mcp remove rdsa` (or delete the `[mcp_servers.rdsa]` table for Codex), then
`rm -rf ~/.rdsa-mcp`. The server keeps nothing between sessions: handles live only in its
memory, exports are built in a `.rdsa-staging` folder inside the output folder, which may stay there empty in the
output folder, and your exports stay where you put them.

## What every tool answers

Each tool has a JSON Schema for its input and for its output, both in `tools/list`. A server
builds each tool's descriptor once, on its first `tools/list`, and answers later requests with
copies (#543). Before, every request built all of them again, about 0.3 s for 57 tools. Every result
has the same envelope:

| Field | Meaning |
| --- | --- |
| `status` | `ok`, `needs_input`, `blocked` or `error` |
| `summary` | one line, at most 300 characters, also sent as the text content |
| `diagnostics` | `code`, `severity`, `category`, `message`, `path`, `expected`, `observed`, `unit`, `next_action`, … |
| `needs` | for `needs_input`: the one field to give next, the question and the choices |
| `result` | the tool's answer, for `ok` |

- `needs_input` is not a failure. The request can be read more than one way, such as "a 10 kg
  arm" (rated capacity or workpiece mass?). Ask the user and call again with the named field.
- `blocked` is a refusal of a well-understood request, such as a workpiece heavier than the
  gripper can hold. Nothing was written. The result has `isError: true`.
- `error` covers wrong arguments (`ARGUMENT_INVALID`, with the argument's `path`), a missing
  runtime (`RUNTIME_*`) and bugs (`INTERNAL_TOOL_ERROR`). The server keeps serving after each.
- A tool that does not exist, or a message that is not MCP, is a protocol error from the SDK,
  not a tool result.

A diagnostic's `category` says who can fix it: `input` (the request), `environment` (install
or source something), `artifact` (the files themselves), `policy` (a folder or permission) or
`internal` (report it).

## Tools

| Tool | Since | Reads or writes |
| --- | --- | --- |
| `get_capabilities` | #240 | Reads nothing. Catalog size and revision, ROS distro, xacro and colcon on the PATH, targets and what each needs, the input and output folders, and `works`: what this installation can do, such as the authoring route and the targets that export here. A missing optional runtime is one `warning` that names the targets it holds back (#483). Short by default; `detail: true` adds each target's options schema and verification levels and each geometry reader's operations (#499). Call it first. |
| `build_robot` | #500 | **Writes** the whole authoring route in one call: `create_draft` (or `open_draft`), `draft_generate` of each new component, one `edit_draft` batch, `draft_questions`, `finalize_draft`, `resolve_assembly`, `export_model` of each target and `verify_artifact`. Stops at the first answer that is not ok and returns it as it is. See [build_robot](#build_robot). |
| `search_parts` | #241 | The catalog. Kind, brand, rated payload, reach, axes, collaborative and words; pages. |
| `describe_part` | #241 | The catalog and, with ROS, the part's own xacro and meshes. |
| `resolve_assembly` | #243 | Runs xacro on the catalog parts and reads their meshes. Writes nothing. |
| `check_export` | #470 | Reads nothing of yours and starts nothing. For a resolved model and a target: whether the target is written from what the model is made of, whether the options are its own, which features it cannot hold or approximates, whether it can export here, and for each verification level whether its runtime is here and whether the server's flags allow it. See [targets.md](targets.md#compatibility-one-check-before-anything-is-written). |
| `export_model` | #245 | **Writes** one new folder under `--output`, never over anything. |
| `verify_artifact` | #245 | Reads the artifact; writes only in a temporary folder. `build` and `runtime` fetch the pinned sources and run colcon and the launch file. |
| `inspect_description` | #248 | Reads a URDF, package folder or package ZIP under `--input`. Runs nothing from it. |
| `diagnose_description` | #311 | Robot Doctor: the same reads, grouped findings with stable ids and repair kinds. Starts a runtime only for a named `profiles` entry, on a staged copy. See [doctor.md](doctor.md). |
| `readiness_matrix` | #331 | Reads report JSON files under `--input` and digests `artifact` under `--output`. Runs nothing. See [readiness.md](readiness.md). |
| `search_guidance` | #325 | Reads nothing of yours. Pages of RDSA's reviewed guidance: diagnostic codes, questions, what each target keeps, profiles, frames, example calls. See [guidance.md](guidance.md). |
| `get_guidance` | #325 | Reads nothing of yours. One entry: meaning, units, recovery, next calls that fit the schemas here, verification commands, and why it is unavailable here if it is. |
| `render_preview` | #244 | Reads the meshes of a resolved model and draws a PNG in memory. Writes nothing, fetches nothing. |
| `import_part` | #249 | Reads a URDF, package folder, ZIP or one mesh under `--input` and copies its meshes into a private folder of this session. Writes nothing in your folders. |
| `list_local_parts` | #249 | The parts imported in this session. |
| `dispose_local_part` | #249 | Removes an imported part and its copies. |
| `plan_repair` | #250 | Reads a URDF or package folder under `--input` and proposes edits with a diff. Writes nothing. |
| `apply_repair` | #250 | **Writes** a repaired copy under `--output`, never the original, and checks it again. |
| `list_runners` | #269 | Reads nothing and starts nothing. Probes the local runner and those of `--runners`. |
| `start_verification_job` | #269 | **Starts** a worker process (or a configured container or approved remote runner) that verifies an artifact; the worker writes only in a temporary folder, and reports may go to `evidence_dir`. Returns at once. [jobs.md](jobs.md) |
| `job_status` | #269 | Reads the job's state and report. |
| `cancel_job` | #269 | **Stops** the job's worker and removes what it made. |
| `screen_pick_place` | #326 | The catalog. Screens every arm against a pick-and-place task; writes nothing. See docs/pick-place.md. |
| `study_pick_place` | #327 | Runs xacro on one catalog arm and solves the task's poses. Writes nothing. See docs/pose-study.md. |
| `compose_scene` | #263 | Runs xacro on each robot of a workcell scene and composes the cell. Writes nothing. See docs/scene.md. |
| `search_components` | #320 | The catalog and the `--component-registry` folders. Runs nothing from them. |
| `lock_components` | #320 | **Writes** `rdsa-components.lock` in a workcell folder under `--output`. With `frozen`, it only checks the lock. |
| `explain_component` | #320 | Reads the lock of a workcell folder under `--output`. |
| `update_component` | #320 | Stages an update. **Writes** the lock only with `apply`, and needs `accept_review` for an identity change. |
| `get_disclosure_policy` | #319 | Reads nothing. What replies may hold, grants, network and runners, data boundaries. |
| `preflight_offline` | #322 | Reads the offline bundle and says what build and runtime would miss. Runs and fetches nothing. |
| `import_datasheet` | #420 | Reads an `rdsa.datasheet-proposal` file and, if named, the source document under `--input` (digest and quotes checked here; nothing is sent). **Writes** evidence records of the draft's review only. See [datasheet-review.md](datasheet-review.md). |
| `import_engineering_table` | #420 | Reads a CSV under `--input`. **Writes** evidence records only; formulas, missing units and repeated rows are left out. |
| `datasheet_review` | #420 | Reads the draft's review: proposals with their citations and status, conflicts side by side, open claims. Writes nothing. |
| `decide_datasheet_values` | #420 | **Writes** a person's decisions as evidence records and at most one new revision with the approved values. Checks the review sequence and the draft revision. |
| `apply_datasheet_decisions` | #420 | The same, from the `rdsa.datasheet-decision` file the Robot Designer writes. |
| `revoke_disclosure` | #319 | Narrows one category or drops one grant for the rest of the session. Widening is refused. |
| `propose_collision_proxy` | #268 | Reads one mesh of a draft and **writes** a proposal under the project's outputs; the draft is not changed. See [collision-proxies.md](collision-proxies.md). |
| `apply_collision_proxy` | #268 | **Writes** one revision of the draft with the reviewed proxy as derived collision geometry. |
| `discard_collision_proxy` | #268 | Removes a proposal; the draft is not changed. |
| `plan_workflow` | #477, #571 | Builds a workflow plan, or checks one, and writes nothing: a robot from local files with the arguments of `build_robot` (`build`), one approved model to several targets (`exports`), a plan of your own of these tools, or a recipe. Refuses before a run what a run would refuse. See [workflows](#plan_workflow-run_workflow-workflow_status-list_workflows-cancel_workflow). |
| `run_workflow` | #477 | **Writes** through the granular tools, one step at a time, and keeps the plan and its journal in the output folder. Resumes by name after a question, a cancellation or a restart, and never repeats a write. |
| `workflow_status`, `list_workflows` | #477 | Read a workflow's state, steps, targets and next action, or the workflows there are. Write nothing. |
| `cancel_workflow` | #477 | **Writes** the journal only: nothing more of the plan runs until `run_workflow` with `restart`. |

## Privacy

Replies leave your computer through the client, so RDSA filters them: paths are relative to the
input or output folder, file text, logs, pictures and artifact bodies are withheld, and private
terms, secrets and the folders of this computer are redacted in every reply and log line.
Without `--allow-network` the process refuses every connection to another computer, and
`get_capabilities` reports `execution.egress`. Flags `--release`, `--private-term`,
`--grant`, `--allow-network`, `--runner` and `--record-replies` set it (`--runner` names a runner the disclosure policy allows; `--runners` is the jobs configuration of #269); nothing is kept between
starts. See [privacy.md](privacy.md) for the data boundaries, the categories and how to review
what was sent.

`--hide-tool NAME`, given once per tool, keeps a tool from clients: it is not listed, not
callable and not in `get_capabilities`, and the server's instructions name only the tools that
are left. The agent benchmark uses it to compare `build_robot`, the workflow tools and the
granular tools (#477, #526). `get_capabilities` cannot be hidden.

### inspect_description

- Input: `path` relative to the input folder, and optionally `entry`, `target` and
  `ros_lookup`. Without `--input` it is `WORKSPACE_NO_INPUT`; a path that leaves the input
  folder is refused with a `policy` diagnostic.
- `ok` with the InspectionReport of #239 (docs/workspace.md): each check, every finding with
  its category, every file read with its digest, and what was not tested. The report's own
  `status` says whether the description passed; the failed required checks' diagnostics are
  repeated in the envelope.
- A folder with several descriptions is `needs_input` with `entry` and the choices.

### diagnose_description

- Input: `path`, `entry`, `target`, `ros_lookup` as for `inspect_description`, and `profiles`
  (such as `["mujoco"]`; none by default), `compare_with` (a baseline path, such as the
  original of a staged repair) and `filter` (`groups`, `min_severity`, `codes`).
- `ok` with the DoctorReport (`rdsa.doctor/1`). Its `status` is the answer: `pass` only if
  every required check passed. A selected profile is required, so a runtime that is not
  installed leaves it `not_run`. The probable primary faults are repeated as diagnostics.
- A folder with several descriptions is `needs_input` with `entry` and the choices.

### compose_scene

- Input: `scene`, an `rdsa.scene` 1.x (schemas/scene-1.schema.json), and `include_urdf`. A scene
  that does not validate is `error` with one `SCENE_` diagnostic per problem: duplicate ids,
  prefixes or namespaces, an unknown parent or frame, a loop, a unit other than m and rad.
- `ok` with an `rdsa.scene-report`: every frame in world with its parent, each robot's name
  map and model revision, the task poses in world, what the cell URDF leaves out, and per
  export target whether it holds the whole cell, one robot at a time or nothing.
- A robot whose assembly does not resolve keeps its frame and gets the resolver's diagnostics.

### screen_pick_place

- Input: `task`, an `rdsa.pick-place-task` 1.x (schemas/pick-place-task-1.schema.json), and
  optionally `catalog_revision`. A task that does not validate is `error` with one
  `TASK_INVALID` diagnostic per field.
- `ok`, or `needs_input` when a field is missing: `needs.field` is the one field that leaves the
  most arms undecided, such as `task.adapters[0].mass_kg` or `task.tool.tcp`. The result is
  complete either way, with every clarification in `clarifications`.
- Advisory: candidates are worth a pose study, nothing more. See docs/pick-place.md.

### readiness_matrix

- Input: `target` (such as `ros2_description`, `mjcf`, `usd_stage`, `isaac_sim`), `reports`
  (paths of stored reports under the input folder), `features` (such as `["gripper"]`), and what
  is current: `artifact` (a path under the output folder), `subjects`, `options`, `runtimes`.
- `ok` with the matrix (`rdsa.readiness`): per capability its state, scope, what it does not
  claim, the evidence links of the checks that passed, and their freshness. Stale evidence is
  shown and not counted. The same matrix as `rdsa-readiness --format json`.

### search_guidance and get_guidance

- `search_guidance`: `query` (words or a sentence: any word finds an entry, as a whole word
  or the start of one, and entries with more of the words come first; words such as "a" and
  "the" are left out), `kind` (`diagnostic`, `question`, `feature`, `target`,
  `profile`, `frame`, `example`), `available_only`, `limit` (at most 50) and `cursor` (the
  `next_cursor` of the page before). A cursor of another index revision is
  `GUIDANCE_CURSOR_STALE`. An empty page says what to search instead.
  `example:author-robot-from-dh-table` lists the authoring route, `create_draft` to
  `verify_artifact`, as its `next_calls` (#484).
- `get_guidance`: `id`, such as `diagnostic:MESH_MISSING`, `feature:joint.mimic` or a bare
  code. An id that does not exist is `error` with `GUIDANCE_NOT_FOUND` and the nearest ids in
  `expected`; nothing is made up for a code without curated text.
- Both are offline and read no files. See [guidance.md](guidance.md).

### import_part, list_local_parts, dispose_local_part

- Input: `path` and `kind` (`arm`, `end_effector`, `base`), and what the files cannot say:
  `entry`, `flange`, `tcp` for a URDF; `unit`, `frame_xyz_m`, `frame_rpy_rad`, `mass_kg` for one
  mesh. See docs/local-parts.md.
- `ok`: a `local_…` handle for `{"kind": "local", "handle": …}` in an AssemblySpec, the part's
  frames with who chose each, its links and joints, and every file read with its sha256.
- `needs_input`: the one field to give (`entry`, `flange`, `unit` or `frame_xyz_m`) with the
  choices; nothing is guessed.
- `blocked`: the files are refused, with inspection's diagnostics or `LOCAL_PART_*` codes.
- `dispose_local_part` removes the copies; models that use the part become `HANDLE_STALE`.

### plan_repair, apply_repair

See docs/repair.md. `plan_repair` answers `ok` with a `repair_…` handle when the plan has
edits, or `needs_input` with the first question when it has only questions. `apply_repair`
takes the handle once, with `decision` `apply` (and a new `output_name`) or `reject`.

### search_parts

- `min_rated_payload_kg` and `max_rated_payload_kg` are the part's own rated payload: an arm's
  at its flange, a gripper's grip. A workpiece mass is a different question: the gripper and
  any adapter count against the arm too (#242).
- A value the catalog does not know is `null` in the answer, never `0`, and it matches no
  range. `rejected.unknown` counts the parts left out for that reason.
- Order is stable: `catalog` (kind, brand, model), or `rated_payload` or `reach`, largest
  first, ties in catalog order. `next_cursor` gets the next page; it carries the catalog
  revision and the constraints, so a page of a changed catalog (`PART_CATALOG_CHANGED`) or of
  another search (`ARGUMENT_INVALID`) is refused rather than mixed in.
- An empty result is `ok` with `PART_NO_MATCH`. Its `next_action` says how many parts each
  constraint alone would let in, an unknown brand id, and parts in packages that are not
  installed here (`rejected.not_installed`). Nothing is dropped by itself: ask the user.

### describe_part

- `specifications`: `rated_payload_kg` and `mass_kg` apart (a 2F-85 holds 5 kg and weighs
  0.9 kg), and for an arm `reach_mm`, `axes` and `repeatability_mm`. Each carries where it is
  from, or `provenance: unknown`.
- `frames`: `mount`, `flange` (the link and its turn) and `tcp`. A catalog TCP is a nominal
  tool point, not a calibrated one, and says so.
- `joints` with types, limits (a limit of 0 is a real 0) and mimics, the number of links, and
  each mesh with its sha256 where the file can be read here, from the part's own xacro.
  Without xacro, these are `null` and `unavailable` says why.
- `source`: package, repository, commit and license; `PART_SOURCE_MODIFIED` if the package
  has edits that are in no commit.
- A part whose package is not installed is `RUNTIME_PACKAGE_UNAVAILABLE`, with what to
  install; an id that no catalog lists is `PART_NOT_FOUND`.

### build_robot

- Input: `project`, `id`, `components` (each with `id`, `generator` `dh_table`,
  `parallel_jaws` or `fixed_body`, `file`, `folder`, optional `base`, `tool`, `flange`,
  `top` and `prefix`, `parent` (`component` and `frame`, default `flange`) and a required `transform`),
  `bodies`, `masses_file`, `edits`
  (more `edit_draft` edits, in the same batch), `targets` (default `urdf_bundle`), `profile`,
  `verify` and `deliver`.
- `bodies` binds each link's mesh in one line: `link` (`<component>/<link>`), `mesh` (relative
  to the component's folder), `unit`, and `in_frame`, the named frame or link the mesh and its
  mass are drawn in (such as `dh_3`, or `dh_0` for DH frame 0, where the table's base puts it).
  A frame or link on another link, such as fingers drawn in the `palm` frame, also needs
  `at_zero: true`, which says the data was drawn with every joint at zero (jaws closed); RDSA
  then places it where it was at zero (#530). `origin` places the drawing frame in that frame.
  `collision_mesh` (with `collision_unit`) is a separate mesh for `<collision>` in the same
  frame (#583). Without one the visual mesh is also the collision geometry, and the answer's
  `collision_from_visual` lists those links.
- `flange` places a `dh_table` arm's flange in its last DH frame, such as a datasheet's flange
  turned by 90 degrees about z; without it the flange is the last DH frame. The DH check
  compares the flange with it too.
- `fixed_body` (#582) is one link named as the component, with no joint and no file, such as
  a pedestal under the arm. `top` is where the next component mounts, in the body's frame; it
  is the body's flange, so the arm takes the pedestal as `parent` with the default frame. Its
  mesh and mass are given like any other link's (`pedestal/pedestal`).
- `prefix` (#581) starts every link, joint and frame name of the component in the exports.
  Without it the names are `<component>_<id>`, such as `arm_j1`. An empty prefix gives the
  generator's own names, such as `j1`, `link_1`, `flange`, `palm`, `finger_left_joint` and
  `tcp`, when a datasheet or existing code fixes them. The mount link and its two joints, which
  RDSA adds itself, stay `<component>_mount...`, so that two components never share them. Two
  names that still collide are refused with `PART_NAME_CONFLICT`.
- `masses_file` is an input-relative YAML or JSON file mapping `<component>/<link>` to
  `{mass_kg, center_of_mass, inertia}`. RDSA reads it, so the agent copies no number. Each
  entry is in the drawing frame of its link's body, else in the link frame.
- `deliver` copies the exports where the user asked for them, under the output folder and
  never over anything: `package` (the `ros2_description` package) and `urdf` (one expanded
  URDF whose meshes are those of the delivered package, else a `meshes` folder beside it).
  `delivered` in the answer names what was written. With `deliver`, the exports themselves
  are written in `<project>/outputs/`, so the output folder holds only the draft and what was
  asked for.
- `checks` holds checks of what was written against the inputs. For each `dh_table`
  component, `kinematics.dh_table` compares every DH frame and the flange of the written URDF
  (the delivered one, else an export's) with the DH product of the table file's rows, at all
  joints zero and at 50 seeded joint vectors inside the limits, and says where DH frame 0 is.
  The table side does not go through the draft, so a wrong joint sign, offset or order shows.
- With `deliver.urdf`, `checks` also holds `delivery.urdf`: the delivered URDF's links and
  joints, passing only when every mesh file it names is there, in the delivered package for
  `package://` paths or beside the file (#533).
- `bodies` in the answer gives, for each body, where its mesh origin and its centre of mass are
  in world with every joint at zero, read back from the written URDF (#530).
- `boxes` gives each URDF link's visual meshes as an axis-aligned box in world with every
  joint at zero, read from the mesh files the written URDF names. `neighbours` gives, for each
  link and the nearest link with meshes above it (`joint`), and for each pair of links hanging
  from the same one (`siblings`), how far their boxes reach into each other (`overlap_m`) or
  the shortest distance between them (`gap_m`). Each box also says whether its meshes are `watertight` (#546). Boxes are not meshes: a gap is a real gap,
  an overlap may not be a collision (#544). In pair 10 the agent spent 24 s computing these
  itself.
- It runs the tools of `example:author-robot-from-dh-table` in that order, with their own
  checks, and verifies each export at the cheapest level its target has (`static`, else
  `generated`).
- Before it writes anything, it makes each new component in memory and places every body in
  it, and returns every problem it finds in one answer, with `stopped_at` `build_robot`, no
  steps and the `frames` of the components it could make (#530). In benchmark #437 pair 8,
  three problems had cost three refused calls in a row.
- A component the draft already has is not generated again, so a call whose generator, file,
  file contents, `base` or `tool` differ from those it was generated from is refused before
  anything is written, with `DRAFT_INPUTS_CHANGED` (#535): the old geometry would have been
  exported, and the DH check would have found it only after delivery. Build into a new
  project for the new inputs. The comparison is with what `draft_generate` wrote, so edits
  made since stay. A component the draft did not get from `draft_generate` is used as it is,
  with the warning `DRAFT_INPUTS_UNCHECKED`.
- `deliver` paths are checked before the draft is written: a taken path, or a URDF inside the
  package, is refused with nothing written (#537). The mesh folders beside a URDF delivered
  from `urdf_bundle` are named only by the export, so they are checked before the first
  delivered file instead. A path another program takes between that check and its write
  stops the delivery with `OUTPUT_PARTIAL`, which names what was written; nothing that was
  there is replaced or removed.
- `result.status` is every check and export verification together (#536): `fail` if one
  failed, else `unknown` if one could not decide, else `pass`; `not_run` when nothing was
  checked or the call stopped first. A failing build is still `status` `ok` (the report was
  made), but its summary starts with `CHECKS FAIL` and `rdsa.api.outcome` says
  `verification_failed`.
- At the first answer that is not ok it stops and returns that answer's status, diagnostics
  and `needs`, with `stopped_at`, the steps so far and the draft revision. Calling it again
  with the same arguments and the answering edits added continues: the draft is opened, a
  component it has is not generated again, and `finalize_draft` gives the same handle.
- It guesses nothing: a mesh without a unit is the same question as in `draft_questions`.
- `frames` gives, for each component it generated, where each link frame and named frame
  (`tcp`, `pad_left`, ...) is in that component's root link frame, with every joint at zero.
  This is the same list `draft_generate` returns. Data drawn in one of those frames needs no
  reading first: name the frame as the body's `in_frame`.
- Why (#500): in benchmark #437 an agent took eleven calls in a row for this route, each a
  model turn. With `build_robot` it is one call, two with one question. Why `bodies`,
  `masses_file` and `deliver` (#519): in pair 6 the agent's two `build_robot` calls held every
  mesh binding and mass, 6 KB that took the model about 30 s to write, and it spent 19 s more
  copying the exports into the folders it was asked for. RDSA itself took 3 s. Why `checks`
  and `<project>/outputs/` (#523): in pair 7 RDSA was done 26 s into a 56 s run; the agent
  then spent 16 s writing its own check of the frames against `dh.csv` and 7 s moving the
  draft's exports out of the output folder.

### plan_workflow, run_workflow, workflow_status, list_workflows, cancel_workflow

These tools run a whole route, with each step's own checks, and keep what happened in the output
folder. A new conversation, or a new server, can pick it up by the plan's name.
[workflows.md](workflows.md) describes the plan, the journal and the states.

1. `plan_workflow` with `name` and `build` for a robot from local files (#571). `build` takes
   the arguments of `build_robot`: components, bodies, masses_file, edits, targets, profile
   and verify. It has no `deliver`, because no step copies exports elsewhere. The arguments are
   checked as `build_robot` checks them before it writes, and the masses are read at once. The
   plan is the same tools, one step each: `create_draft` (or `open_draft` for a draft that
   exists), `draft_generate` per component, one `edit_draft`, `draft_questions` and
   `finalize_draft` per component, `resolve_assembly`, then per target `check_export`,
   `export_model` to `<name>-<target>` and `verify_artifact` at the cheapest level it has.

   Or use `plan_workflow` with `name` and `exports`. `exports` holds the `resolve_assembly` arguments,
   the steps before them (draft, generate, edit, finalize), and the targets, each with its
   options, the losses the user agreed to and its verification levels. `policy` is `all` or
   `subset`. The answer has the plan (`plan_document`), which you can read or edit. It also has
   `deferred`, the checks that only a run can decide, and anything that would refuse the plan.
   Nothing is written.
2. `run_workflow` with `name` and `plan` (or the same `build` or `exports`). The first call stores the plan. Later calls give only
   the name.
3. When the plan stops at a missing fact, such as an STL without a unit, the status is
   `needs_input` and `needs.field` names the fact. Ask the user, then call `run_workflow` with
   `name` and `answers: {<field>: <value>}`. Never invent the value.
4. When it stops at a step to confirm (`next.action: confirm`), show the user why. Two cases:
   a write that was running when a run stopped, and an approval of a draft that changed since.
   Call again with `confirm: [<step>]` only when the user agrees.
5. A finished run gives `targets`: for each target, `refused`, `failed`, `exported` or
   `verified`, its artifact, model revision, producer, losses and the checks that ran.

The granular tools stay as they are, and a plan calls them. After an edit that you make with
them, the next `run_workflow` checks what it had done. An approval of a component that changed
since stops the run with APPROVAL_NOT_CURRENT. A changed model runs the steps after it again.

No argument grants a permission. A level that builds or reaches the network runs only if the
server was started with that flag. Otherwise it is refused before any step, after a restart
too.

`build_robot` (#500) is the one-call version of the authoring route, for one session. Use
`run_workflow` to go on after a restart, to export to several targets from one approved model,
or to choose which steps run.

### draft_generate

- Input: `project`, `expected_revision`, `id`, `generator` (`dh_table`, `parallel_jaws` or
  `fixed_body`), `file` (none for `fixed_body`), for a DH table `base` and optionally `tool`,
  and for a fixed body `top`.
- Writes one new revision with the component. Its answer lists the component's `frames`: each
  link and named frame with its `link`, `translation_m` and `rpy_rad` in the root link frame
  at zero joint values. They come from the definition that was written.
- Why (#502): in benchmark #437 an agent searched the disk for the jaws generator's source to
  learn where the finger frames are, and its search used half of the run's time.

### edit_draft values

The schema of `edit_draft` describes the two values agents set most (#503):

- `<component>/links/<link>/geometry`: a list of `{id, role, shape, mesh: {path, unit}, origin}`, with `role` one of `visual`, `collision` or `both`. The mesh `path` starts in the folder `finalize_draft` is given.
- `<component>/links/<link>/inertial`: `{mass_kg, center_of_mass, inertia: {ixx, ixy, ixz, iyy, iyz, izz}}`, with the inertia in kg m² about the centre of mass.

Origins are in the link frame, which `draft_generate` returns. To give an origin in another frame of the same link, add `in_frame` to the geometry entry or the inertial, such as `"in_frame": "dh_3"` for a mesh drawn in DH frame 3 (#505). RDSA then writes it in the link frame. A frame on another link is refused with `FRAME_ON_OTHER_LINK`, because its place depends on the joints in between, unless the entry also says `"at_zero": true`: the data was drawn with every joint at zero, such as fingers drawn in the palm frame with the jaws closed (#530). `dh_0`, DH frame 0, is a frame of every arm made from a DH table, and a link id works as a frame too. `edit_draft` reports every `in_frame` problem of a batch at once. Where each generator puts its link frames, and what to do when nothing says which frame the data is in, is the guidance entry `question:mesh_frame`.

### resolve_assembly

- Input: an AssemblySpec 1.x (`spec`, see docs/assembly-spec.md), and optionally a load the
  user named as `payload_kg` with `payload_meaning`. With the meaning `unspecified` the answer
  is `needs_input` with the one question to ask (rated payload of the arm, or workpiece mass).
- `ok`: a `handle` (`model_…`) for export, valid for an hour of this server process and this
  session, with the model's revisions, the parts in order with their transforms at full
  precision, every named frame in world (`<instance>.mount`, `.flange`, `.tcp`), counts, the
  payload and mounting checks (docs/payload.md), unknowns and what is not checked.
- `blocked`: the spec is refused (`SPEC_*`, `PART_NOT_FOUND`, `PART_NAME_CONFLICT`, a
  local handle that is not of this session, `TASK_CONFLICT`) with no result, or the task fails (`GRIPPER_PAYLOAD_EXCEEDED`,
  `ARM_PAYLOAD_EXCEEDED`, `ARM_RATED_PAYLOAD_BELOW_TASK`): then the candidate is shown, to
  inspect, but has no handle.
- `error` with `MESH_MISSING` (and its role, such as collision mesh of a link): the model is
  incomplete here and gets no handle.
- A handle is checked again whenever it is used: if a mesh's bytes or a part's source commit
  changed, it is `HANDLE_STALE` and dropped; resolve again. `HANDLE_EXPIRED`,
  `HANDLE_FOREIGN` (another session) and `HANDLE_UNKNOWN` (such as after a restart) also mean
  resolve again. A model is never refreshed silently.
- The answer stays small: no URDF text and no mesh bytes, at most 50 frames and 50 unknowns
  (`omitted` counts the rest). The model itself is written by `export_model`.

### render_preview

- Input: a `model` handle from `resolve_assembly`, or instead a `spec` to draw as it resolves
  now (also a blocked or incomplete one, which has no handle). Optional: `joints` by name
  (`angle_unit` `rad` or `deg`; the rest are neutral: 0, or the middle of their limits where 0
  is outside them; mimic joints follow), `layers` (`visual`, `collision`, `frames`, `grid`;
  default all but `collision`), `tcp` (a named frame; default the last `*.tcp`), a `view`
  (`iso`, `front`, `back`, `left`, `right`, `top`) or `azimuth_deg`, `elevation_deg`,
  `target_m` and `distance_m`, and `width` and `height` up to 1,024 pixels.
- The answer: the PNG as image content (the agent sees it), and in `result` the model revision,
  URDF and asset digests it shows, the joint vector drawn, the camera, the layers, the TCP and
  every named frame at that pose (xyz, rpy and quaternion), the missing geometry and a
  `description` for text-only clients and screen readers. `image.uri` (`rdsa://preview/…`)
  reads the same PNG with `resources/read`.
- Links are placed with the forward kinematics the export checks use (rdsa.export.kinematics)
  on the model's full-precision joints. Collision geometry is drawn over the visual in orange;
  frames as axes, x red, y green, z blue, the TCP longest.
- `status`: `complete` when every geometry of the chosen layers is drawn; `partial` when a mesh
  is missing, cannot be read, or has changed since the model was resolved: each is listed with
  `MESH_MISSING` (warning), drawn as a magenta box, and the picture gets a magenta border;
  `not_rendered` when no picture is drawn: `RUNTIME_RENDERER_UNAVAILABLE` says why (the
  renderer needs numpy) and the numbers are still exact. The model handle stays good.
- Only `package://` and `file://` meshes of this computer are read; anything else is missing.
- Pictures are cached by session, workspace, model revision and digests, render version, pose,
  camera, layers and size. A preview URI is good only in its session and workspace, and only
  while its model handle is: a mesh that changed makes reading it `HANDLE_STALE`.
- Joint names it does not know, mimic joints and values outside the limits are refused
  (`ARGUMENT_JOINT_UNKNOWN`, `ARGUMENT_JOINT_MIMIC`, `ARGUMENT_JOINT_OUT_OF_LIMITS`), as is a
  `tcp` that is not a named frame (`FRAME_UNKNOWN`).

### export_model

- Input: the `model` handle, the `expected_revision` you reviewed, a `target` and its
  `options`, an optional `output_name`, `strict` and `allow_approximations`.
- Before writing: the handle is checked again, meshes and source commits (`HANDLE_STALE`), and
  xacro runs again past its size-and-time cache (`REVISION_CONFLICT` if the URDF differs, such
  as after an included macro changed); the target's preflight (`TARGET_FEATURE_UNSUPPORTED`,
  `TARGET_APPROXIMATION_NEEDS_CONSENT`).
- The exporter writes into a staging folder. Then the inputs are confirmed again and each
  copied mesh is compared with the resolved bytes; only then is the folder moved into place
  under a name nothing has (`OUTPUT_EXISTS` otherwise). A failure, a change during staging or
  a cancel (`JOB_CANCELLED`) publishes nothing and leaves earlier artifacts alone.
- The answer: an `artifact` handle, its path, digest (`sha256:` of the inventory, see
  docs/evidence.md), inventory (first 200 files), assumptions, losses and what is unresolved.
  The same request again returns the same artifact (`reused: true`) while its bytes are
  unchanged.

### verify_artifact

- Input: an `artifact` handle and a `level` (the target's levels are in `get_capabilities`).
  After a restart, handles are gone: give `path`, `expected_digest` and `target` instead.
- The bytes are identified before and after: bytes that differ from the artifact's are
  `ARTIFACT_CHANGED`, and no earlier report applies to them. Each call makes a new
  VerificationReport (docs/evidence.md) bound to the digest, the producer and the runtimes.
- `build` and `runtime` need `allow_network: true` (`NETWORK_NOT_ALLOWED` otherwise): ask the
  user. The server must also have been started with `--allow-build` (`OPERATION_NOT_ALLOWED`
  otherwise) and `--allow-network` (`NETWORK_DISABLED` otherwise): the agent's flag alone opens
  nothing (#319, #322). With `--offline-bundle`, they build from the bundle with no network and
  no `allow_network` (docs/offline.md). A missing runtime makes its checks `not_run`; a failed check makes the report `fail`;
  only a report whose required checks all pass is `pass`. Messages are cut at 1,000 characters
  and secrets and the home folder are redacted.
- A target without a verifier is `VERIFIER_MISSING`. A cancelled verification makes no report.

## Without a chat

The same tools are a Python API (`rdsa.api.Client`) and a command line (`rdsa`), and a job can
be saved as a recipe and replayed in another session with its sources checked:
[replay.md](replay.md).

## Verification jobs

`list_runners`, `start_verification_job`, `job_status` and `cancel_job` run a verification in a
worker outside the server, locally by default, or on a configured container or approved
external GPU runner: [jobs.md](jobs.md).

## Cancelling and disconnecting

Slow tools run in a worker thread. When the client cancels a call (`notifications/cancelled`) or
closes the connection, the server sets the call's stop event (`rdsa.cancel.stop_requested()`):
the tool stops the processes it started and removes what it staged. No answer is sent for a
cancelled call. After the input ends, a tool gets 5 seconds to stop; then the server exits
anyway.

## stdout carries only protocol

While it serves, the MCP SDK points file descriptor 1 at stderr, so a stray `print` or a child
process's output goes to stderr and cannot corrupt the protocol stream. The server flushes
Python's own buffer before the stream closes and sends anything printed later to stderr too.

## Tests

`rdsa/test/test_mcp.py` starts the server as a real process and talks to it with the SDK's
client and with raw JSON-RPC lines: listing and calling, an invalid call followed by a valid
one, an unknown tool, a broken tool, a missing catalog, a stray print, cancelling a slow call,
closing the input during a slow call and a tool that ignores the stop.
`rdsa/test/mcp_fake_server.py` adds the slow and broken tools for those tests only.
