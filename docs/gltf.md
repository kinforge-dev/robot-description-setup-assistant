# glTF and GLB scenes for viewers (#261)

`gltf_scene` writes the model of an assembly as one glTF 2.0 scene, for a viewer, a web page or
a design review. It is **visualization only**. The scene has no joint, no mass and no collision
model. The capability title, the export's assumptions, `asset.extras.rdsa.scope` and the sidecar
all say so. A scene that loads is not evidence that a model simulates.

It needs nothing beyond `rdsa/requirements.txt`: the writer and the `generated` checks use the
standard library. The `reload` check reopens the scene with trimesh
(`rdsa/requirements-sim.txt`). Without trimesh that check is `not_run`.

Over MCP: `export_model` with `target` `gltf_scene`, then `verify_artifact` at `generated` or
`reload`. In Python: `default_registry().get("gltf_scene")`.

## Options

| Option | Default | Meaning |
|---|---|---|
| `container` | `glb` | `glb`: one file with everything in it. `gltf`: `<name>.gltf` and `<name>.bin`, referenced relatively |
| `pose` | `{}` | Joint name to value in rad or m. A joint left out is at zero, the reference pose. A value outside the joint's limits is `GLTF_POSE_OUT_OF_LIMITS`, a mimic joint is `GLTF_POSE_JOINT_MIMIC` (set its leader), and anything else is `GLTF_POSE_JOINT_UNKNOWN`. Nothing is written then |
| `collision` | `false` | Draws collision geometry as a separate overlay: nodes `<link>/collision/<i>` in the translucent orange material `rdsa_collision`, marked `extras.rdsa.role = "collision"` |

## What is written

```
<name>/<name>.glb            or <name>.gltf with <name>.bin
<name>/<name>.frames.json    the sidecar, "rdsa.gltf-frames/1"
<name>/licenses/...          the licenses of the meshes, from the URDF bundle
```

The sidecar is also inside the file, in `asset.extras.rdsa`, so a GLB copied on its own still
maps its nodes. `asset.copyright` names the license files.

- **Axes and units.** glTF is metres and +Y up. The model is metres and +Z up, so the root node
  `<name>` turns it by -90 degrees about X. Model +Z becomes glTF +Y, model +Y becomes glTF -Z,
  and +X stays +X. Every node below the root is in the model's axes.
- **Nodes.** One node per link, nested as the kinematic tree, named as the link. A link node's
  transform is its joint origin times the joint's motion at the chosen pose. Below it are
  `<link>/visual/<i>` (or the geometry's own name), `frame:<name>` for named frames such as the
  TCP, and, with `collision`, the overlay. Names are unique: a clash gets `~2`.
- **Meshes.** One glTF mesh per mesh file, named by its path in the bundle, so two files that
  are both called `part.stl` stay apart. A DAE is scaled by its own `<unit meter>` into the
  mesh; a URDF mesh scale stays on its node. Boxes are exact. Cylinders and spheres have 48
  segments with corners on the true surface, so their bounds are exact.
- **Materials.** The base colour of the URDF material. Without one, a DAE with one diffuse colour
  keeps it (material `dae:<path>`); otherwise the geometry is grey (`rdsa_default`) with an
  assumption. A DAE with several colours or a texture loses them (`material.mesh_color`), and
  textures are never carried (`material.texture`); the losses name each file. A texture that is
  not there is a loss, not a failure.
- **Data, not physics.** The sidecar has, for each link, its node, joint, pose (x, y, z and the
  rotation by rows, in the model frame) and visual bounds, and its mass and centre of mass with
  their provenance. For each joint it has the type, axis, limits, mimic and the value used. For
  each drawn node it has the bounds, material and colour. Counts of nodes, meshes, drawn nodes
  and materials are also there.

## Licenses and the optimized cache

The scene starts from the URDF bundle (`rdsa.export.portable`), as `mjcf` and `usd_stage` do.
Meshes are read only from files the bundle carries. A mesh whose package's license does not
allow copying stops the export with `ASSET_NOT_REDISTRIBUTABLE` before anything is written. The
optimized GLBs of `tools/optimize_meshes.py` (the web viewer's `meshes-opt` tree) are never
read, so a restricted mesh cannot enter that way either. Collision meshes are needed only with
`collision: true`; without it, a restricted collision mesh stays out of the scene.

## Checks

| Level | Check | What it compares |
|---|---|---|
| `generated` | `gltf_structure` | The container. A GLB must need no other file (`GLTF_EXTERNAL_FILE`). A `.gltf` must resolve each buffer beside itself (`GLTF_REFERENCE_MISSING`, `GLTF_REFERENCE_OUTSIDE`). The scope must be `visualization` and no physics extension may be used. Every drawn node must be where the sidecar says, with its material and colour, and the counts must match |
| `generated` | `gltf_frames` | Each node's pose worked out from the file's own transforms and turned back to +Z up, against the sidecar, for every link and named frame (1 um and 1e-6). The bounds of every drawn node, from its float32 vertices, against the sidecar |
| `reload` | `gltf_reload` | trimesh reopens the file. Link and frame poses, the number of meshes and drawn nodes, the bounds of the whole scene and the base colour of each drawn node are compared with the sidecar. trimesh renames a node called `world` to `world_1`; the check looks up both |

The tests (`rdsa/test/test_gltf_scene.py`) take their expected poses from rotation matrices
written out by hand, not from the exporter's kinematics. They cover: an offset, turned pedestal
and a turned wrist, the TCP, a 100 mm DAE in millimetres, two meshes called `part.stl`, a mimic
finger, a GLB moved on its own, a `.gltf` folder moved and then missing its buffer, a restricted
mesh beside an optimized copy, a missing texture, and a scene with a moved node, a changed
colour, a physics extension and no scope, each of which must fail.
