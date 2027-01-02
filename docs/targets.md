# Targets: exporters, verifiers and losses (#238)

A target writes a model for one consumer, such as a ROS 2 package, and may check what it wrote.
`rdsa.targets.Registry` holds them; MCP, HTTP and the CLI only look them up, so a new target needs
no change there. `rdsa.targets.builtin.default_registry()` has the targets of RDSA itself. A target can also come
from another installed package that the operator enables with `--target-plugin`: see
[target-adapters.md](target-adapters.md) (#478).

## A target

| Field | Meaning |
| --- | --- |
| `id` | Stable, lower case: `ros2_description` |
| `format`, `title` | What it writes |
| `version` | Of what it writes. A target that writes something else for the same options gets a new version; reports name it |
| `target_version` | The runtime or format version it is for, such as `jazzy` |
| `options` | A pydantic model based on `rdsa.targets.Options`: unknown keys and non-finite numbers are refused (`TARGET_OPTIONS_INVALID`) |
| `support` | Feature pattern to `preserved`, `mapped`, `approximated` or `unsupported`; `notes` says what happens |
| `probe` | Whether it can export here. Never starts a simulator. A probe that fails makes only its own target unavailable |
| `export` | `ExportJob` (model, options, an empty folder, the source) to `ExportOutput` (files, entry, assumptions, losses) |
| `verifier` | Optional: the checks each level needs, a probe per level, and the checks themselves |
| `sources` | What it can be written from: a set of `catalog`, `imported`, `authored` and `mixed`, or a predicate of one (#470). Left out, catalog parts only |

Heavy libraries (a simulator, a GPU runtime, the USD library) are imported inside `probe`,
`export` and `verify`, never when the registry is built.

```python
from rdsa.targets import ExportOutput, Options, Target
from rdsa.targets.builtin import default_registry

class MjcfOptions(Options):
    timestep: float = 0.002

def export(job):
    (job.destination / "robot.xml").write_text(...)
    return ExportOutput(files=("robot.xml",))

registry = default_registry()
registry.register(Target(id="mjcf", format="MJCF", title="MuJoCo model", version="mjcf/1",
                         target_version="3.2", options=MjcfOptions, export=export,
                         support={"joint.revolute": "preserved", "joint.mimic": "approximated"},
                         notes={"joint.mimic": "an equality constraint, solved softly"}))
```

## Before writing: preflight

`registry.preflight(model, target_id, strict=True, allow=())` lists every feature of the model
with the entities that have it, and what the target does with it:

- `joint.<type>`, `joint.mimic`, `inertial`, `geometry.mesh.visual`, `geometry.<shape>.collision`,
  `material`, `frame.tcp`, `extension.<tag>` (such as `extension.gazebo`), `kinematic.closed_loop`.
- A feature the target says nothing about is `unchecked`, never preserved.
- In strict mode, an `unsupported` feature stops the export before anything is written
  (`TARGET_FEATURE_UNSUPPORTED`). Not strict, it is dropped and stays in the loss report.
- An `approximated` feature always needs the caller to allow it by name
  (`TARGET_APPROXIMATION_NEEDS_CONSENT`); the allowed names are kept in the result.

## What a target is written from

A model is made of catalog parts only (`catalog`), of parts of your own only with at least one
imported (`imported`), of authored components only (`authored`, #299), or of both catalog parts
and parts of your own (`mixed`). An imported part's meshes exist only in the session, so a
target that writes `package://` addresses cannot take it. Each target says what it takes in
`sources`; no list of target names is kept anywhere else (#470), and a new target that says
nothing is written from catalog parts only.

| Sources | Targets |
| --- | --- |
| all four | `urdf_bundle`, `mjcf`, `usd_stage`, `sdf`, `webots_proto`, `gltf_scene`: they copy every mesh |
| `catalog`, `authored` | `ros2_description`, `moveit_config`, `ros2_control_mock`: a package of catalog xacro, or of the authored components' xacro |
| `catalog` | `urdf`, `xacro` |

Another source gives `TARGET_LOCAL_PARTS`, with the targets that take it in `expected`.
`registry.source_check(target_id, kind)` is the check; `rdsa.service.mixed.source_kind` says
what a spec is made of.

## Compatibility: one check before anything is written

`registry.compatibility(model, target_id, source=..., options=..., strict=..., allow=...,
probe=False, authorize=None)` gives what an export would do, kept apart:

| Field | Meaning |
| --- | --- |
| `source_refused` | `TARGET_LOCAL_PARTS` when the target is not written from this source |
| `options_invalid` | `TARGET_OPTIONS_INVALID` for each option that is not the target's |
| `unsupported`, `approximations` | The preflight's blockers: features it cannot hold in strict mode, and approximations not allowed by name |
| `losses` | Every feature and what happens to it; `unchecked` where the target says nothing |
| `exportable` | None of the above stops `export_model` |
| `export` | With `probe`: whether the target's runtime is here. A missing runtime does not make the request invalid |
| `verify` | With `probe`: for each level, `available` (its runtime is here) and `permitted` (`authorize(level)`, the operator's policy, did not refuse it), with what is `missing` and why it was `refused`. Without a policy, no level is permitted |

`export_model`, a recipe's dry run (`rdsa validate`, `replay --dry-run`) and the MCP tool
`check_export` use the same checks, so they refuse the same requests. Probes only look at files
and the PATH; nothing starts a job, imports a simulator or fetches a package, and no argument
of a request can grant a verification level: the flags of the process do (#458).

## Export and verification, apart

`registry.capabilities()` gives for each target whether it can export here (`export`), and for
each level of its verifier whether it can be checked here (`verify`), or that it has no verifier
(`verifier_missing`). A target without a verifier still exports, and a level whose runtime is
missing gives `not_run`, which never counts as success (docs/evidence.md).

## Targets

| Id | Writes | Holds | Not |
| --- | --- | --- | --- |
| `ros2_description` | the package the app downloads (`rdsa.export.package_files`), for Jazzy or Humble | every URDF feature and extension | closed loops: URDF is a tree |
| `mjcf` | a MuJoCo model with its meshes and licenses (docs/simulators.md) | joints, mimic couplings as equality constraints, inertials, TCP sites, colours | gazebo and other extensions; collision meshes become convex hulls (needs consent) |
| `sdf` | a relocatable Gazebo model directory, SDFormat 1.11 (docs/simulators.md) | every link, as an SDF link or as a frame on its body; joints, axes, limits, inertials, the mount, TCP frames, colours, meshes byte for byte | plugins, sensors, controllers; mimic is written but Gazebo's DART engine does not hold it (needs consent) |
| `webots_proto` | experimental: a relocatable Webots PROTO and test world, `rdsa.webots/0` (docs/simulators.md) | fixed-base robots: hinge and slider joints with axes, anchors, motor limits and position sensors, Physics of moving links, primitives, meshes, colours, TCP frames | mimic joints (strict export stops), floating roots, textures, controllers; static links carry no Physics |
| `usd_stage` | an OpenUSD stage, `visual` or `articulated` (docs/simulators.md) | links, UsdPhysics joints, mass, colours, a name map | drives and PhysX schemas; mimic only as attributes; convex hulls (needs consent) |
| `gltf_scene` | one GLB, or a .gltf with its .bin, at a chosen pose, with a sidecar of frames ([gltf.md](gltf.md)) | link nodes with stable names, the TCP, colours; joints and masses as sidecar data | visualization only: no joints, physics or collision model; textures and DAE colours |
| `moveit_config` | the description package and a MoveIt 2 planning package beside it, for Jazzy ([moveit.md](moveit.md)) | arm group, end effector, TCP, prefix, home, joint limits, collision policy; with `execution: mock`, the ros2_control package and execution on its mock controllers | real hardware; execution without acceleration limits; accelerations unless given |
| `ros2_control_mock` | the description package and a ros2_control package with mock hardware beside it, for Jazzy ([ros2-control.md](ros2-control.md)) | actuated joints, position commands, mimic followers as states, trajectory controllers | real drivers, gains, velocity or effort commands |
| `isaac_sim_usd` (experimental) | the articulated stage of `usd_stage` with one layer over it for Isaac Sim 6.2.0: drives from the caller's gains, PhysX mimic joints, `isaac.json`, reference poses (docs/isaac-sim.md) | joints, mimics (unverified until a runtime run), inertials, geometry | Gazebo and ros2_control extensions, floating or planar joints inside the tree, closed loops |
| `isaac_lab_cfg` (experimental) | the `isaac_sim_usd` stage unchanged, and beside it `<name>_isaac_lab/`: an Isaac Lab 3.0 `ArticulationCfg` module that refuses other USD bytes, and `isaac_lab.json` with groups, DOF mapping and where each value came from (docs/isaac-sim.md) | as `isaac_sim_usd` | as `isaac_sim_usd`; rewards, observations and policies |
