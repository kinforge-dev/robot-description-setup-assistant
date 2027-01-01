# Architecture

One Python program serves a web page, the catalog and the robot models. The browser draws them.

```mermaid
flowchart LR
    subgraph packages["ROS 2 packages in the workspace"]
        Brand["<b>abb_robot_, kuka_extra_<br/>descriptions</b><br/>robots + catalog.yaml"]
        Parts["<b>rdsa_parts</b><br/>bases + catalog.yaml for<br/>fanuc_, kuka_, motoman_,<br/>ur_ and robotiq_ packages"]
    end
    subgraph rdsa["rdsa (Python)"]
        Catalog["<b>catalog</b><br/>finds and reads<br/>catalog.yaml"]
        Assembly["<b>assembly</b><br/>joins parts into<br/>one xacro file"]
        Export["<b>export</b><br/>ROS 2 package<br/>as a zip file"]
        Live["<b>live</b><br/>listens to<br/>/joint_states"]
        Server["<b>server</b><br/>HTTP, WebSocket"]
    end
    Browser["<b>frontend</b><br/>React + three.js"]

    Brand --> Catalog
    Parts --> Catalog
    Catalog --> Assembly --> Export --> Server
    Assembly --> Server
    Live --> Server
    Server <--> Browser
```

## Rules

- **A fact about a robot has one place: the package that holds the robot.** Name, payload, picture and model are there.
  This repository has no copy.
- **What you see is what you download.** `assembly` writes one xacro file. The 3D view shows it after `xacro`, and the
  downloaded package contains the same text. If a file of the robot changed in between, the page says so, shows the new
  model on request, and only then downloads it.
- **The server has no robot logic.** It turns an address into a call of the other parts, and the result into an answer.
- **Generated files are not in git.** The meshes for the browser are attached to releases.

## One service for every caller (#237)

`rdsa.service.Service` holds the operations: find a part, put parts together, expand the model,
write its package, read and resolve an AssemblySpec. The HTTP server, the MCP server, the CLI
and the tests call it, and only turn its answers into their own: an HTTP status, an MCP tool
error, an exit code. None of them puts parts together or checks a request itself.

```mermaid
flowchart LR
    HTTP["server (FastAPI)"] --> Service
    MCP["mcp (stdio)"] --> Service
    CLI["cli"] --> Service
    Service --> Contracts["contracts: spec, definition, model, diagnostics, evidence"]
    Geometry["geometry: mesh files, units, link frames (#293)"] --> Contracts
    Service --> Assembly["assembly, resolve, export"]
    Assembly --> Catalog["catalog"]
```

Arrows point from a caller to what it uses; nothing points back. `rdsa.service`, `rdsa.resolve`
and `rdsa.contracts` import neither FastAPI nor the MCP SDK nor any runtime (a test checks it).
A problem is a `DiagnosticError`; the server answers 404 for `PART_NOT_FOUND`, 409 for
`REVISION_CONFLICT` and 422 for the others, with the same messages as before.

The MCP server, the CLI and the Python API also share `rdsa.operations`, the transport-free
operation layer: the operation table, `call()` and the session (`rdsa.operations.session`), with
one module per group of operations. `rdsa.mcp.tools` keeps the names it held before as the same
objects. Which module may import which, who owns what, and how dispatch moved there are in
[decision 3](decisions/0003-shared-engineering-core.md) (#465); `rdsa/test/test_boundaries.py`
enforces the import rules.

```python
from rdsa.catalog import Catalog
from rdsa.service import Service

service = Service(Catalog.installed())
assembly = service.assembly({"arm": "ur10e", "end_effector": "robotiq_2f85",
                             "base": "pedestal_large"}, turns={"arm": 90})
model = service.model(assembly)            # the URDF after xacro, and its revision
name, data, _ = service.package(assembly, wanted=model.revision)
resolved, _ = service.resolve(spec)        # an AssemblySpec, at full precision
```

The catalog, xacro (`expand`), the revision, the sources and the targets are passed in, so a test
gives a catalog read from a file and a URDF in place of xacro, and needs no ROS or web server.

## The engineering core (#464)

After epic #464 every interface reaches the same core, and the core reaches no interface:

```mermaid
flowchart LR
    MCP["mcp (stdio)"] --> Ops
    CLI["cli"] --> Ops
    API["Python api"] --> Ops
    HTTP["server (FastAPI)"] --> Service
    Designer["offline Designer"] -.->|"handoff file"| Ops
    Ops["operations: table, call(), session"] --> Workflow["workflow: plan, journal, resume"]
    Ops --> Service["service"]
    Workflow --> Ops
    Service --> Project["project: revisions, approvals"]
    Service --> Resolve["resolve: source providers"]
    Resolve --> Model["ResolvedModel 1.1"]
    Model --> Targets["targets: registry, compatibility, plugins"]
    Targets --> Evidence["evidence: identity, reports, handover"]
```

A workflow calls operations through the same `call()` that a client uses, so it has no rights of
its own. The exit test, the CI lanes, the supported versions and the rollback are in
[epic-464.md](epic-464.md).

## From click to picture

1. The page asks for `/api/assembly/urdf?arm=ur3&end_effector=robotiq_2f85&base=pedestal_small`.
2. `catalog` knows the package, the xacro file and the macro of each part.
3. `assembly` writes a xacro file. It starts with the link `world` and calls one macro per part. Each part gets the
   flange of the one below as its parent:

   ```xml
   <robot xmlns:xacro="http://www.ros.org/wiki/xacro" name="ur3_robotiq_2f85_pedestal_small">
     <xacro:arg name="prefix" default=""/>
     <xacro:include filename="$(find rdsa_parts)/urdf/pedestal_small_macro.xacro"/>
     ...
     <link name="world"/>
     <xacro:pedestal_small prefix="$(arg prefix)" parent="world"> ...
     <xacro:ur_robot tf_prefix="$(arg prefix)" parent="$(arg prefix)mount_point" ...> ...
     <xacro:robotiq_gripper prefix="$(arg prefix)" parent="$(arg prefix)tool0" ...> ...
   </robot>
   ```

4. The program `xacro` turns it into a URDF. `assembly` checks that all links form one tree that starts at `world`, and
   names the joints and links that do not fit. It also checks that every visual and collision mesh exists. The output of
   `xacro` is kept for the last 64 models, together with the files that `xacro --deps` names: a changed xacro or YAML
   file shows without a restart, and viewing and then downloading a model runs `xacro` once. At most 4 run at a time;
   more requests wait. It takes about 0.15 s for a UR3 with a gripper and a base on a PC.
5. `urdf-loader` parses the URDF in the browser and asks for the meshes. For `package://<package>/<path>.dae` the viewer
   first looks for a small copy in `/meshes-opt`, then takes the original from `/meshes`.
   The page keeps the last 300 small meshes it parsed, and one 3D stage while the viewer is open, so a model that comes
   again or gets its collision shapes loads at once. three.js comes with the 3D view, not with the start screen.
6. The download names the `revision` that came with the URDF. It is a hash of the URDF, in which comments, white space and
   the order of attributes do not count, and of the content of each mesh file it names: a mesh changed under the same
   name is another model. `server` expands the model again, and refuses if the hash is another one.

## What is in a download

A package with the xacro file, the URDF, a launch file and the RViz settings, and what is needed to build it elsewhere:

- **`dependencies.repos`** lists the repositories of all robot packages at the commits in use, for `vcs import`. `sources`
  asks git for them. A Docker image has no git repositories, so `docker/image.sh` writes them to `docker/sources.json`.
- **`assembly.json`** has the parts, the commits, the `revision` and the result of the checks, for programs. `all_meshes_exist` is `true` when every mesh was found; a mesh at another address, such as `http://`, is not looked for, so then it is `null` and `unchecked_meshes` lists them (link, visual or collision, address). A package joined in the browser has `assembly.json` too, with `revision` `null`. [assembly-spec.md](assembly-spec.md) gives the format, what each of the four paths guarantees, and the tests that keep Python and the browser alike.
- **`README.md`** has the commands. CI runs exactly these in a container that has only ROS 2.

If a package has local changes, a commit that was never pushed or no known source, the file and the README say so.

## The website without a server

`python3 -m rdsa.hosted` writes the app as files, which any static host can serve. A visitor needs no ROS. It runs
`--jobs` xacro programs at a time, 2 unless told otherwise, because each takes memory; the website workflow uses 4.

- **`assembly` and `export` make every model ahead:** each part alone, and each arm with each gripper and base. These are
  about 6000 URDF files and as many ROS 2 packages. So the website gives the same results as the app on your computer.
- **The web page is built a second time**, with `npm run build:hosted`. `frontend/src/hosted.ts` reads the files in place of
  the server. Only the search and the sort by payload or reach run in the browser. `filterCases.json` tests that they find the
  same as `catalog`, in the same order.
- **It has no Live (ROS)**, and shows a changed robot only after it is written again.
- **Meshes:** it takes the small ones from the bundle, and the originals only for collision shapes and for the few that
  are not in the bundle. It stops with an error if a model is broken or a mesh is missing.
- **Licenses:** `licenses.html` holds the license texts of all meshes on the website. A robot whose folder of meshes has a
  license file of its own is left out. These are the UR20 and UR30, whose terms do not allow every website.

A website with parts that the browser joins would be much smaller, and could have offsets between parts. This is
[proposed, with a prototype](decisions/0001-join-parts-in-the-browser.md).

The workflow [`website.yml`](../.github/workflows/website.yml) publishes the latest release on GitHub Pages, so the
website and the release always match. The Release workflow starts it after each release, and somebody can start it
with the latest release, or a tag or commit given. Merges to master wait for the next release. To try it on your
computer:

```bash
docker/image.sh build
docker/image.sh site site
python3 -m http.server --directory site
```

## Joint states

The app never publishes joint states. The sliders move only the picture. With **Live (ROS)** switched on, `live`
subscribes to `/joint_states` or another topic, and the page gets the latest values about 10 times a second, each with the
seconds since ROS delivered it. The page compares them with the joints of the model, whose names have the prefix that the
user typed. It never guesses one. It says when only some joints come, when they stop, or when ROS is missing, and leaves
the other joints to the sliders. If the connection fails, the page tries again every 3 seconds.

Each viewer has its own topic and prefix. `live` has one subscription per topic, and ends it with the last viewer.

Many robots have the joints `joint_1` to `joint_6`, so names do not show whose they are. `live` also listens to the
`robot_description` next to the topic, and the page compares where the moving joints are:

| `robot_description` | What the page does |
|---|---|
| Has the same joints, within 5 mm and 0.01 rad | Moves the model. **Live**, in green, if every joint is at most 2 seconds old |
| Is not published | Moves the model, and says that the robot is not verified |
| Is of another robot | Says so. Moves the model only after **Move it anyway** |

A robot that was calibrated by its maker can differ by more than that. The values can come from a robot driver, a bag, or a
downloaded package: its launch file starts `robot_state_publisher`, `joint_state_publisher_gui` and RViz.

## Addresses

| HTTP | Returns |
|---|---|
| `GET /api/robots`, `GET /api/robots/{id}` | All entries, or one. `offset` and `limit` select a page, `X-Total-Count` is the number of all |
| `POST /api/robots/filter` | The entries that match a filter |
| `GET /api/categories` | The brands |
| `GET /api/robots/{id}/image` | The picture of an entry |
| `GET /api/sources/{package}` | The license of a package, from its `package.xml`, and its repository and commit. The website has them in `data/sources.json` |
| `GET /api/robots/{id}/urdf`, `GET /api/robots/{id}/package` | The same as below, for one part. Kept for programs; the page uses `/api/assembly` |
| `GET /api/assembly/urdf?arm=…&end_effector=…&base=…` | The URDF, after `xacro`, and its `revision`. `arm_turn`, `end_effector_turn` and `base_turn` turn a part about the flange below it, in degrees: a link `<id>_turn`. `arm_offset` and the others move it off that flange: `x,y,z,roll,pitch` in mm and degrees |
| `GET /api/assembly/package?arm=…&end_effector=…&base=…` | A ROS 2 package as a zip file, or 422 and the reason if the model is broken or a mesh is missing. With `&revision=…`, 409 if the model is another one by now |
| `GET /api/health` | `{"status": "ok"}` |
| `GET /meshes/{package}/{path}` | A mesh or a picture of a ROS package (STL, DAE, OBJ, glTF, PLY and their textures), no other file |
| `GET /meshes-opt/{path}` | A small mesh for the browser |
| `WS /ws/joint_states?topic=…` | The latest joint states, and the robot description next to them. Only for the page of the app or a program without `Origin`, at most 8 topics at a time |

`http://127.0.0.1:8000/docs` lists them too, with a form to try each one.

The answers have models in `rdsa/rdsa/catalog/answers.py` (`PartOut`, `BrandOut`, `UrdfOut`), which
`/openapi.json` names. `frontend/src/api.ts` writes the same types by hand, with their comments, and
`rdsa/test/test_answers.py` fails when a field or whether it may be left out differs. Tests of the page
build whole answers with `part()` and `brand()` of `frontend/src/__tests__/fixtures.ts`.

## Meshes for the browser

The robot packages hold COLLADA and STL meshes (`.dae`, `.stl`), which are slow to load in a browser. CI converts them once to
compressed glTF (`.glb`) and publishes them as a GitHub pre-release named `meshes-<hash>`. These bundles are not versions
of the software. A bundle holds the meshes that the catalog uses, and no others: some robots in the packages have terms of
their own. [`tools/used-meshes.txt`](../tools/used-meshes.txt) lists them. The hash is made of these meshes, the converter and the license texts, so a new bundle is only needed when
one of them changes. A new license text converts no mesh again. The folder `licenses/` in a bundle holds these texts, and
the website takes from there which robots it must leave out.

`run.sh` calls [`tools/mesh-bundle.sh`](../tools/mesh-bundle.sh), which gets the bundle for your checkout:

- **It is published:** the script downloads it.
- **It is not published:** the script keeps the unchanged meshes of the newest bundle, and the viewer shows the
  original ones for the rest. `tools/mesh-bundle.sh build` converts those.
- **You are offline and have no bundle:** the script converts all meshes itself, which is slow.

## The robot packages

Each brand has a repository of its own, which also works without this app. They are submodules in `vendor/`. All are
checked with the same files, [`tools/robot_check/`](../tools/robot_check): the actions in
[`.github/actions/`](../.github/actions) run them in the CI of each package.
