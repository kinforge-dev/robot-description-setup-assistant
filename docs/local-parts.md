# Parts of your own, for agents (#249)

The browser keeps parts of your own in the browser (see [custom-parts.md](custom-parts.md)), where
a separate MCP process cannot reach them. `rdsa.local` gives the MCP server and scripts the same
parts from files you name, so that an agent can join an arm, a tool or a fixture of yours with
catalog parts and export the result. The code is in [`rdsa/rdsa/local/`](../rdsa/rdsa/local).

## What can be imported

`import_part` reads only what you name, under the `--input` folder of the server
([workspace](workspace.md)):

| Input | Kinds | Needs |
| --- | --- | --- |
| An expanded URDF, a package folder or a package ZIP (also a bundle RDSA exported) | arm, end_effector, base | An arm needs a joint that moves |
| One STL, OBJ or COLLADA mesh | end_effector, base (a rigid tool, base or fixture) | The unit of an STL or OBJ, and the frame for the next part |

It never reads browser storage, never runs anything of the package and never fetches a URI.

1. **Inspection first.** The files go through [inspection](inspection.md). A description with an
   error (a broken tree, a missing mesh, a mass that is not positive, a document type
   declaration) is refused with those diagnostics and never becomes a part.
2. **Meshes by their whole path.** `package://<package>/<path>` is found in the package of that
   name in the input, a relative path from the URDF's folder. A file of the same name in another
   folder is never taken instead: a missing collision mesh stays missing even when the visual
   one has its name (#158). A mesh outside the input is refused (`LOCAL_PART_MESH_OUTSIDE`).
3. **Xacro is refused** (`LOCAL_PART_XACRO`): expanding it runs code of the package, and its
   macros could not be kept. Run `xacro` yourself and import the URDF. A part of your own is
   always expanded URDF only; the model says so (`LOCAL_PART_EXPANDED_ONLY`).
4. **Units.** An STL or OBJ has no unit, so `unit` (`m`, `mm`, `cm`, `in`) is asked for; it
   becomes the mesh's `scale`. A COLLADA file names its own unit (`<unit meter="0.001"/>`),
   which RViz and the browser apply, so its scale stays 1 and another `unit` is refused
   (`LOCAL_PART_UNIT_CONFLICT`, #159). The unit of each COLLADA file is recorded.
5. **Kept as authored.** Inertials, axes, limits, mimic joints and fixed transforms are not
   changed. `<gazebo>`, `<transmission>` and other elements are kept as they are, and each is
   named in a `LOCAL_PART_EXTENSION_KEPT` note.
6. **Copied for the session.** The meshes (and the textures of a COLLADA file) are copied into a
   private folder of the server process, with the addresses
   `package://rdsa_custom/<part id>/<path in the input>` that the browser uses too. Nothing is
   uploaded, the catalog is not changed, and no vendor or revision is made up: the source of a
   part is the path you named and the digest of the files read (`input_digest`).

## Frames

| Frame | URDF part | One mesh |
| --- | --- | --- |
| `mount` | its root link, which stands on `world` through `<id>_mount` | `<id>_link`, the origin of the mesh's link |
| `flange` | the one link at the end of the tree (`derived`), or the link you name; with several end links the answer is `needs_input` with the choices | `<id>_flange`, at `frame_xyz_m`, `frame_rpy_rad` |
| `tcp` | only the link you name (`LOCAL_PART_TCP_UNKNOWN` otherwise) | a gripper's `<id>_flange` |

A frame is never guessed. For one mesh the answer to a missing frame is `needs_input` with the
middle of the top and bottom faces of its box as choices; nothing is taken until you give it.
`chosen_by` says for each frame whether you chose it or why it was derived.

A mass of one mesh gives an inertia of a solid box around it, marked `estimated`; without a mass
the part has no inertial (`INERTIAL_UNKNOWN`). A COLLADA file's points are not read, so it gets
no box and no estimate.

## Mixed assemblies

The handle of an imported part is a `local` source of an
[AssemblySpec](assembly-spec.md#assemblyspec-the-request-234):

```json
{"id": "arm", "source": {"kind": "local", "handle": "local_…"},
 "parent": {"instance": "pedestal", "frame": "flange"},
 "transform": {"translation_m": [0.1, 0, 0], "rpy_rad": [0, 0, 1.5707963267948966]}}
```

A spec with a local part is joined by `rdsa.local.compose` as the browser's `joinWithFrames`
does: each catalog part from its own xacro, each local part from its import, every placement at
full precision. Links, joints and materials keep their names: two parts with one name are
refused with each name (`PART_NAME_CONFLICT`), so nothing is joined to the wrong link. The model
binds the sha256 of every mesh, the session's copies included: a copy that changes, or a part
that is disposed of, makes the model's handle `HANDLE_STALE`.

Payload checks treat a local part's rating as unknown, never as zero or as enough; its mass is
the sum of its inertials, or the mass you gave a mesh.

### Where each instance comes from (#469)

Each instance goes to the source it declares, and only that source is asked:

| Source | Needs | Never |
|---|---|---|
| `local` | the session's copy of the part, by its handle; its meshes by their `package://rdsa_custom/` address, read from that copy | a catalog, ROS or ament, also when they are installed: an assembly of local parts only asks ament for nothing, through resolve, recheck, export and static verification |
| `catalog` | a catalog file (`--catalog-file`) or a sourced ROS 2 workspace with the robot packages, and xacro | a local copy |

When the catalog cannot be loaded, a spec with catalog instances is refused with
`RUNTIME_CATALOG_UNAVAILABLE` for each of those instances, with the instance as `entity`, its
`instances[i].source` as `path` and the part as `observed`. The local instances are not named,
and an assembly of local parts only is unaffected. `get_capabilities` lists both sources in
`sources`, each with `available`, what it `needs` and, if it is unavailable, the `reason`. Asking
for capabilities first changes no outcome.

A local copy that is missing or changed makes the model's handle stale. It is never replaced by
a file at the same path of an installed package, even one named `rdsa_custom`.

### Export

`urdf_bundle` writes the URDF with every mesh beside it, the meshes of your own included, and
opens wherever the folder is moved. `mjcf`, `usd_stage`, `sdf`, `webots_proto` and `gltf_scene`
copy their meshes too (#316). A URDF or a ROS 2 package would still point at
`package://rdsa_custom/`, which exists only in this session, so they are refused for now
(`TARGET_LOCAL_PARTS`). Each target declares what it is written from, and `check_export` says
it before anything is written ([targets.md](targets.md#what-a-target-is-written-from)).

## The session

`list_local_parts` lists the parts of the session. `dispose_local_part` removes a part and its
copies; when the server stops, every part of its session is removed. Handles are bound to the
session and its workspace like model handles (`HANDLE_FOREIGN`, `HANDLE_EXPIRED`,
`HANDLE_UNKNOWN`).

## The same robot in the browser

`rdsa/test/test_local.py` writes `frontend/src/__tests__/localCases.json` (with
`RDSA_WRITE_CASES=1`): the arm, the tool and the pedestal the service imported and joined, and
the semantics of each and of the whole. `frontend/src/__tests__/local.test.ts` joins the same
files with `readArm`, `meshPartUrdf` and `joinWithFrames` and finds the same links, joints,
frames, meshes, scales and inertias, and a tool point that is one millimetre off.
