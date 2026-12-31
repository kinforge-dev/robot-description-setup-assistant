# Getting started: three ways in (#332)

RDSA has three starting points, and each needs something different. The start screen shows all
three. Each walkthrough below has a manual version and an agent version. Each one lists its inputs,
the output you should get, a problem it has on purpose with its fix, and a command that verifies
the result.

| Way in | In the browser (website or local app) | Needs RDSA on your computer | Needs ROS 2 |
|---|---|---|---|
| Browse and assemble | Catalog, 3D, joint sliders, package download | Nothing more | Building the package, RViz, Live |
| Create from geometry | Robot Designer: samples, editing, checks, change files | Approving a draft and exporting it (`rdsa-mcp`) | Building and launching the export |
| Inspect a description | Opening an RDSA definition or project ZIP | Inspecting a URDF, package folder or ZIP (`rdsa inspect`) | `package://` lookup, xacro, building |

**What the page can see.** The start screen checks the things it can see. *This page* is always
`PASS`. *RDSA service* is `PASS` when the local service answers `/api/health`. It is `FAIL` when the
service does not answer within 3 s; you can check again or cancel, and your work in the tab stays.
On the website it is `NOT_RUN`. *ROS 2, MCP and simulators* are always `UNKNOWN` in a page, because
a page cannot see them. To see them, run:

```bash
rdsa capabilities
```

It prints one JSON document: the catalog, the sourced ROS distribution, `xacro` and `colcon`, each
export target with what it is missing, and whether exports are allowed. Missing things are listed
as diagnostics, such as `RUNTIME_XACRO_UNAVAILABLE`. A simulator that is not installed stays
`not_run`. RDSA never reports it as passed.

Install RDSA as `docs/mcp.md` describes (`pip install './rdsa[mcp]'` gives `rdsa` and `rdsa-mcp`).

## 1. Browse and assemble

**Inputs:** none. The catalog is built in.

**Manual.**

1. On the start screen, click **Build an assembly**.
2. Pick an arm, a gripper and a base.
3. Click **Download ROS 2 package**.
4. Build it in a workspace that holds the robot packages, as the README of the package says:

   ```bash
   cd ~/ros2_ws
   unzip ~/Downloads/<name>_bringup.zip -d src
   colcon build --merge-install --symlink-install --parallel-workers 1 --packages-select <name>_bringup
   source install/setup.bash
   ros2 launch <name>_bringup view.launch.py
   ```

**Agent.** Over MCP, call these tools in order:

1. `get_capabilities`
2. `search_parts`
3. `resolve_assembly`
4. `export_model` with the target `ros2_description`
5. `verify_artifact` at level `static`

**Expected output:**

```
<name>_bringup/
  package.xml  CMakeLists.txt  README.md  assembly.json  dependencies.repos
  urdf/<name>.urdf.xacro  urdf/<name>.urdf
  launch/view.launch.py
  rviz/view.rviz
  config/pose.yaml  config/<name>.srdf (when there is an arm)
```

**Known diagnostic:** `RUNTIME_CATALOG_UNAVAILABLE` from `rdsa capabilities` when ROS 2 and the
robot packages are not sourced. **Fix:** source them, or start with `--catalog-file`.

**Verify:** `verify_artifact` at level `static` checks the files. The `build` and `runtime` levels
need ROS 2 and `allow_network`. Without them they are `not_run`, never `pass`.

## 2. Create from geometry

**Inputs:**
- In the browser: the three samples in the Robot Designer. They are synthetic, made for RDSA and
  CC0-1.0, and need no account.
- For the agent: the demo robot of #300, `python3 tools/demo_robot.py <folder>` (see
  `docs/demo-robot.md` once #300 has merged).

**Manual.**

1. On the start screen, click **Open the Robot Designer**.
2. Under **Samples**, open **Two-link arm**.
3. The diagnostics show `DEFINITION_MISSING_UNIT`: link1's mesh has no unit. Click the diagnostic,
   choose `mm`, and the diagnostic goes away.
4. **Save** downloads `two_link_arm.json`.

**Parallel jaws, 85 mm** shows mass, inertia and the aperture slider (#303).

**Two-link arm, collision file missing** lists `meshes/link1_collision.stl` under *Files to
relink* and draws nothing in its place. **Relink** takes a file of yours. The sample itself is not
changed.

If you leave with unsaved changes, the start screen offers **Resume it**. **Start over** and
**Open** both ask first when there are unsaved changes, and offer to download the draft as it is.

**Agent.** Use `tests/acceptance/authored_robot.py` (#300). It runs over stdio:

1. `inspect_geometry`
2. `create_draft`
3. `draft_generate`
4. `edit_draft`
5. `draft_questions`. This asks one clarification, the unit of an STL at
   `demo_arm/links/link_1/geometry/body/mesh/unit`.
6. `edit_draft` with the answer.
7. In a new session: `finalize_draft`, `resolve_assembly`, `export_model` and `verify_artifact`.

A draft can also go between the browser and the agent as files: `export_draft`, then
**Export change**, then `apply_draft_change` (#304, `docs/designer.md`).

**Expected output:** `OUT/work/` with the draft project, the `ros2_description` and `urdf_bundle`
exports, and `OUT/report.json` with the digest of every input and output.

**Known diagnostic:** the unit question above. **Fix:** answer `mm`.

**Installed client.** The same script drives an installed server from outside the checkout:

```bash
python3 tests/acceptance/authored_robot.py /tmp/demo --server rdsa-mcp
```

CI runs this in the `mcp-install` job, against `pip install "./rdsa[mcp]"` in a new venv with no
ROS. It checks that the clarification is asked, that the moved `urdf_bundle` passes and that the
`ros2_description` package is `not_run` there: it was generated, and nothing built it.

**Verify:** the second script builds the package with `colcon build --parallel-workers 1` and
compares TF with hand-computed poses. It needs ROS 2 Jazzy.

## 3. Inspect a description

**Input:** `examples/getting-started/inspect/`. It is a two-link URDF whose link1 collision mesh is
missing on purpose. It is synthetic and CC0-1.0.

**Manual.** Copy the sample to a folder of your own, here one with a space in its name. Then
inspect the copy. Nothing in it is run, and the original files are never changed.

<!-- checked: rdsa/test/test_getting_started.py runs each block below, in order -->

```bash
mkdir -p "$HOME/robots/my arm"
cp -r examples/getting-started/inspect "$HOME/robots/my arm/two_link"
rdsa --input "$HOME/robots/my arm/two_link" inspect --set path=two_link.urdf > before.json || echo "exit $?"
```

This prints `exit 1` (verification failed). `before.json` reports
`MESH_MISSING: the collision mesh of link:link1 does not exist`.

**Fix.** Point the collision at a mesh that exists, in your copy only. Then inspect again:

```bash
sed -i.orig 's#meshes/link1_collision.stl#meshes/link1.stl#' "$HOME/robots/my arm/two_link/two_link.urdf"
rdsa --input "$HOME/robots/my arm/two_link" inspect --set path=two_link.urdf > after.json && echo "exit 0"
```

This prints `exit 0`, and the summary is `two_link.urdf: pass`. The report's `not_tested` lists
what inspection does not do: xacro expansion, launch files, and build and install.

The start screen writes the same command for the folder you type. It quotes the folder, so names
with spaces or quotes stay one argument.

**Agent.** Call the MCP tool `inspect_description` with `{"path": "two_link.urdf"}`, with the server
started as `rdsa-mcp --input <folder>`.

**Agent repair.** An agent fixes a missing collision mesh in a copy, never in the original
(#250). `tests/acceptance/repair_demo.py OUT [--server rdsa-mcp]` runs it on a synthetic arm
whose collision mesh of `my_link_2` names a folder that was renamed (`mesh/` for `meshes/`):

1. `inspect_description` reports `MESH_MISSING`.
2. `plan_repair` proposes one edit with `confidence: unambiguous`, because one file has that
   folder and name. It writes nothing. If only a file of the same name fits, such as the
   visual mesh, it asks for `mappings[<address>]` instead (#158).
3. `apply_repair` with `decision: apply` writes `my_arm_repaired` to the output folder and
   inspects it again: `status: repaired`, `comparison: pass`.

The script then checks that every original file has its old bytes and that the copy differs
only in that address. CI runs it with the installed server, next to the authored example.

**Expected output:** an `InspectionReport` with each check (`xml`, `tree`, `joints`,
`geometry.visual`, `geometry.collision`, `inertial` and more), every file read with its SHA-256,
and `not_tested`.

**Verify:** run the second command again. It gives exit code 0.

## Reporting a problem

In the Robot Designer, **Report a problem** shows a report before you save it. The report holds
the shape of the component (counts of links, joint types and geometry kinds) and the codes of its
diagnostics. The place of each diagnostic is written as `link#2`, never as an id. Ids, names,
notes, sources, file names, numbers and meshes are left out. Nothing is sent: attach the file to a
GitHub issue if you want to. RDSA collects no usage data.

## Not covered yet

- Cancelling a long job from the page. The page starts no long jobs: opening a project ZIP is
  the longest step. The jobs of the service and MCP are covered by `docs/replay.md`.
- An opt-in usability exercise (#332), with steps, blockers and elapsed time, and without models.
- Robot Doctor's page (#311): the inspect way in links to it once it has merged.
