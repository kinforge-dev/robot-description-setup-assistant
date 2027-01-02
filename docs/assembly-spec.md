# The assembly and its package (#168)

An assembly is put together on one of four paths. This page says what each path guarantees, what
`assembly.json` holds on all of them, and how the tests keep the Python and the browser code giving
the same robot. It is version 1 of `assembly.json`.

## The four paths

| Path | Who joins the parts | Where |
| --- | --- | --- |
| Catalog | Python, `rdsa.assembly.Assembly` and `xacro` | the app, and the website's prebuilt files |
| Catalog, turned or moved | Python in the app; in the browser on the website (`hostedTurns.ts`) | both |
| Mixed: a part of your own with catalog parts | the browser (`custom.ts`, `customAssembly.ts`) | both |
| Only parts of your own | the browser | both |

## What each path gives

| | Catalog | Turned or moved, app | Turned or moved, website | Mixed | Own parts only |
| --- | --- | --- | --- | --- | --- |
| `urdf/<id>.urdf` | yes | yes | yes | yes | yes |
| `urdf/<id>.urdf.xacro` with `prefix` | yes | yes | yes | no | no |
| `dependencies.repos`, pinned commits | yes | yes | yes | no: `package.xml` names the packages | none needed |
| `assembly.json` `revision` | hash of the URDF and meshes | yes | `null`: no xacro ran | `null` | `null` |
| One tree from `world` | checked | checked | checked in Python, kept by the turn | checked (`tree.ts`) | checked |
| Meshes exist | checked | checked | checked in Python | own meshes are in the package; catalog meshes unchecked | own meshes are in the package |
| Meshes of your own | none | none | none | in `meshes/<part>/` | in `meshes/<part>/` |

Where a path cannot check something it says so, rather than claim it: `all_meshes_exist` is `null`
and `unchecked_meshes` lists the files. Parts of your own never leave the browser: their files go
only into the zip the browser writes, never to the server or the website.

## `assembly.json`, version 1

```json
{
  "version": 1,
  "id": "ur3_robotiq_2f85",
  "title": "Robotiq 2F-85 on UR3",
  "revision": "06935595781fa444",
  "parts": [
    {"type": "arm", "id": "ur3", "name": "UR3", "custom": false,
     "turn_degrees": 0, "offset": [0, 0, 0, 0, 0],
     "package": "ur_description", "xacro": "urdf/ur_macro.xacro", "macro": "ur_robot", "args": {}}
  ],
  "packages": {"ur_description": {"repository": "...", "commit": "...", "license": "..."}},
  "checks": {"one_tree_from_world": true, "all_meshes_exist": true, "unchecked_meshes": [],
             "links": 12, "joints": 11, "meshes": 14}
}
```

- **`parts`** run from the floor up: base, arm, end-effector. Every path writes `type`, `id`, `name`,
  `custom`, `turn_degrees` and `offset`. Only catalog parts have `package`, `xacro`, `macro` and
  `args`.
- **Units.** Lengths in the URDF are metres and angles radians, as URDF has them. In
  `assembly.json`, in links and in the API, `turn_degrees` is in degrees, from -180 up to 180, and
  `offset` is x, y, z in mm (each at most 10,000 mm away) and roll and pitch in degrees, from -180
  up to 180. The turn is the yaw.
- **Frames.** A part with a turn or an offset sits on the link `<prefix><part>_turn`, whose joint
  from the flange below has that origin. A gripper with a tool point has `<prefix><part>_tcp`.
- **`packages`** gives each package the model needs, with its source, or `null` if it is not known.
- **Unknown values are `null`**, never a guess: `revision` where no xacro ran, a package source that
  is not known, `all_meshes_exist` where some meshes were not looked at.
- **What is refused.** A recipe that cannot be one robot gets no package: two parts of one kind, no
  arm with other parts, a turn or offset that is not a number or too far, a tree with a loop, two
  roots or a link that is not joined. The server answers 422; the browser shows the reason.

A program that reads `assembly.json` must read `version` first. A later version may add keys; it
changes the meaning of a key only with a new version number.

## AssemblySpec, the request (#234)

`assembly.json` describes a result. An AssemblySpec describes what a user or an agent asks for,
before any model exists. The MCP server, the HTTP API, the CLI and CI read the same one.
[`schemas/assembly-spec-1.schema.json`](../schemas/assembly-spec-1.schema.json) is its JSON Schema,
written from `rdsa/rdsa/contracts/spec.py`; `frontend/src/assemblySpec.ts` checks the same in the
browser. A component you author yourself is a [RobotDefinition](robot-definition.md): the spec places
components, the definition says what one of them is.

```json
{
  "schema": "rdsa.assembly-spec", "version": "1.0", "id": "ur10e_cell",
  "instances": [
    {"id": "pedestal", "source": {"kind": "catalog", "part": "pedestal_large"},
     "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}},
    {"id": "arm", "source": {"kind": "catalog", "part": "ur10e"},
     "parent": {"instance": "pedestal", "frame": "flange"},
     "transform": {"translation_m": [0.1, 0, 0], "rpy_rad": [0, 0, 1.5707963267948966]}},
    {"id": "gripper", "source": {"kind": "catalog", "part": "robotiq_2f85"},
     "parent": {"instance": "arm", "frame": "flange"},
     "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]}}
  ],
  "task": {"min_rated_payload_kg": 10, "min_reach_mm": 1300},
  "outputs": [{"profile": "ros2_description", "options": {"ros_distro": "jazzy"}}]
}
```

- **Instances** have their own ids, so two of one arm can be told apart. A `source` is a catalog part
  (`part`, and `revision`, the commit of its package, if pinned) or a `local` asset handle from
  `import_part` ([local-parts.md](local-parts.md), #249).
- **Frames.** Every part has `mount`, where it is held. A catalog part with a flange has `flange`
  (with its `flange_rpy`), a gripper with a tool point has `tcp`. `frames` declares more, from the
  mount frame. An instance without `parent` is placed in `world`.
- **Prefix** (#581), for an authored component only: every link, joint and frame name is
  `<prefix><id>`, so an empty prefix gives the definition's own names, such as `j1` and
  `link_1`. Without it the names are `<component>_<id>`. The mount link and its joints keep
  `<component>_` after the prefix. A catalog or imported part keeps its own names and refuses a
  prefix with `SPEC_PREFIX_UNSUPPORTED`.
- **Transform** is the pose of the child's mount frame in the parent's frame: `translation_m` in
  metres, and `rpy_rad`, roll, pitch, yaw in radians about the fixed X, then Y, then Z axes, as
  URDF has them, or `quaternion_xyzw`, x, y, z, w of unit length. Both may be given if they are
  the same rotation. Nothing is assumed: a transform is written out even when it is zero.
- **`task`** says what the assembly must do: rated payload, reach, the mass of a workpiece. It never
  moves a part. **`outputs`** names exporters and their options.
- **Refused, with a field path and a next step:** an unknown key (such as `offset_mm`), a number that
  is not finite, two rotations that differ, two instances of one id, an unknown parent, a frame the
  parent does not have, a loop, another major version. With the catalog, unknown parts too.
- **Version policy.** A reader takes every `1.x` and refuses another major version. A minor
  version only adds optional keys.

The catalog assembly keeps its rules: one chain from `world`, base, arm and end-effector, one of
each, each on the `flange` of the one below, at most 10 m from it.

### From and to `assembly.json` v1

One placement of v1 is one URDF origin: `translation_m = offset[0:3] / 1000` and
`rpy_rad = radians(roll, pitch, turn_degrees)`. The turn is the yaw and is used exactly once. Back
in v1, angles are from -180 up to 180 degrees, as the page shows them; a round trip keeps the pose.

`rdsa.contracts.manifest_v1.import_manifest_v1` (and `importManifestV1` in the browser) reads a
manifest and keeps it apart, as it was, from the request it recovers:

| Status | When | What it gives |
| --- | --- | --- |
| `complete` | every part is in the catalog and placed | a valid AssemblySpec |
| `partial` | a part of the user's own, or a placement left out | the spec with `null` where an input is missing, and `missing` with what to give |
| `rejected` | not version 1, or not one robot | why |

The manifest's `revision` names a model, not a source, so it stays `model_revision`. A package
whose commit is not known gives no pin, and a `SOURCE_UNPINNED` note says so. Nothing is
invented: no handle or frames for a part of the user's own, no zero for a placement that is
not written, no editable macro of an expanded URDF.

`frontend/src/__tests__/specCases.json` holds the request, invalid specs with their codes and
paths, the manifests of the four paths and the unit mappings. `rdsa/test/test_spec.py` writes it
(with `RDSA_WRITE_CASES=1`), and `frontend/src/__tests__/assemblySpec.test.ts` reads it, so the
browser converts to the last bit as Python does.

## ResolvedModel, the robot at full precision (#235)

`rdsa.resolve.resolve(spec, catalog)` makes the model of a catalog spec: `catalog_chain` gives
the inputs of `Assembly.of`, xacro expands them, and `read_urdf` reads the result without
rounding. `read_urdf` alone needs no ROS and reads any URDF. Exporters read the model, never the
URDF text again. Its JSON Schema is [`schemas/resolved-model-1.schema.json`](../schemas/resolved-model-1.schema.json),
written from `rdsa/rdsa/contracts/model.py`.

- **Links and joints** with their instance, origins, axes, limits (a given 0 stays 0, a bound that
  is not given stays `null`), mimic joints, inertials with their frame, and visual and collision
  shapes with their scale, material and the sha256 of each mesh.
- **Named frames** with their pose in `world`, every joint at zero: `world`, `<instance>.mount`,
  `<instance>.flange` and `<instance>.tcp`.
- **Placements at full precision.** The xacro prints six digits (`1.5708` for pi/2, about 5 um at
  the end of a 1.3 m arm). The model takes the placement joints from the spec instead.
- **Where each value comes from** (`provenance`: sourced, user, derived, estimated, unknown) apart
  from **how far it can be trusted** (`confidence`: nominal, datasheet, unqualified, measured).
  A mass in a file is sourced and unqualified: an `<inertial>` says nothing about how it was found.
  The bases and tools of `rdsa_parts` say in their macros that their masses are placeholders;
  `rdsa.resolve.NOMINAL` maps them, so the 120 kg of `pedestal_large` stays sourced and nominal.
  A user's value is kept beside the sourced one (`override_inertial`), and only a user can call
  their own value measured.
- **Identities, kept apart:** `model_revision` is the revision of `assembly.json` (the URDF and
  its meshes; `null` if a mesh was not read), `recipe_sha256` of the spec, `urdf_sha256` of the
  text, `assets_sha256` of every mesh, read again for each model rather than from the cache keyed
  by size and time, and the resolver's version.
- **Kept, not converted:** `<gazebo>`, `<transmission>`, `<ros2_control>` and others are kept as
  they are in `extensions`. A closed loop, a link with two parents or a joint to a missing link is
  reported in `unsupported` (`KINEMATIC_LOOP_UNSUPPORTED`), and no joint is dropped to make a tree.
  Since 1.1 each joint that closes a loop is also a `loop_closure` relation.
- **Version 1.1** (#471) adds unknown inertial values, declared defaults, joint damping and
  friction, and relations. [resolved-model.md](resolved-model.md) has the field ownership table,
  the feature inventory and the migration from 1.0.

`rdsa.resolve.to_semantics` gives the model in the form of `semantics()`, so the comparator of
#233 checks a model against any URDF; `test_resolve.py` checks it against the cases of
`semanticsCases.json` and finds a deliberate axis mismatch.

## How the tests keep the paths the same

`rdsa/rdsa/assembly/semantics.py` and `frontend/src/semantics.ts` read a URDF the same way: the
links and joints, each link's place from `world` with every joint at zero, axes, limits, mimic
joints, meshes and shapes with their scale and origin, and inertias. Order, comments and the way
numbers are written do not count. Numbers count as the same within 1e-6; a mass or inertia of zero
is never the same as a small one.

`rdsa/test/test_hosted.py` writes `frontend/src/__tests__/semanticsCases.json` (with
`RDSA_WRITE_CASES=1`) and both sides test against it:

| Case | Python | Browser |
| --- | --- | --- |
| A catalog assembly | the website's URDF is the app's model | reads the website's URDF alike |
| Turned and moved assemblies | the app's real package zip holds the model | the website's turned package holds the same robot |
| A tool of your own: mesh, box, cylinder, mimic joint, small inertia, a lost link | read | read alike; on an arm's flange it keeps its joints and places |
| Offsets as text, good and bad | `parse_offset` | `parseOffset` takes and refuses the same |
| A deliberate mismatch | an axis, a place, an inertia, a link, a mimic, a scale are each found | the same |

`turnCases.json` also checks the turned xacro file and `assembly.json` of the website against the
app, and `treeCases.json` the tree check. They run in the `build-and-test` job with the other tests.

### The regressions of the review

| Issue | Where it is tested |
| --- | --- |
| #158 missing collision meshes | `tree.test.ts` ("is not the visual one for a missing collision one") |
| #159 COLLADA units | `customParts.test.ts` (meshes in other units) |
| #160 invalid custom trees | `treeCases.json`; joining a tool with a lost link is refused (`semantics.test.ts`) |
| #162 mesh-only changes | `test_server.py` revision tests |
| #163 turned catalog parts | `turnCases.json` and the turned cases of `semanticsCases.json` |
| #164 small inertias | `custom.test.ts` ("keeps the inertia of a small, light part"); semantics never takes 1e-9 for 0 |
| #166 unchecked assets | `checks.unchecked_meshes` in `test_server.py` and `custom.test.ts` |

## Not done yet

- The browser package of a mixed assembly has no xacro file and no `dependencies.repos`. It names
  the catalog packages in `package.xml` only.
- The comparison covers the test parts of `rdsa/test`. The whole catalog is compared by
  `prototypes/composition/compare.py`, which needs a built website and is run by hand.
