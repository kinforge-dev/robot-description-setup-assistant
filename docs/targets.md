# Targets: exporters, verifiers and losses (#238)

A target writes a model for one consumer, such as a ROS 2 package, and may check what it wrote.
`rdsa.targets.Registry` holds them; MCP, HTTP and the CLI only look them up, so a new target needs
no change there. `rdsa.targets.builtin.default_registry()` has the targets of RDSA itself.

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

## Export and verification, apart

`registry.capabilities()` gives for each target whether it can export here (`export`), and for
each level of its verifier whether it can be checked here (`verify`), or that it has no verifier
(`verifier_missing`). A target without a verifier still exports, and a level whose runtime is
missing gives `not_run`, which never counts as success (docs/evidence.md).

## Targets

| Id | Writes | Holds | Not |
| --- | --- | --- | --- |
| `ros2_description` | the package the app downloads (`rdsa.export.package_files`), for Jazzy or Humble | every URDF feature and extension | closed loops: URDF is a tree |
| `isaac_sim_usd` (experimental) | the articulated stage of `usd_stage` with one layer over it for Isaac Sim 6.2.0: drives from the caller's gains, PhysX mimic joints, `isaac.json`, reference poses (docs/isaac-sim.md) | joints, mimics (unverified until a runtime run), inertials, geometry | Gazebo and ros2_control extensions, floating or planar joints inside the tree, closed loops |
| `isaac_lab_cfg` (experimental) | the `isaac_sim_usd` stage unchanged, and beside it `<name>_isaac_lab/`: an Isaac Lab 3.0 `ArticulationCfg` module that refuses other USD bytes, and `isaac_lab.json` with groups, DOF mapping and where each value came from (docs/isaac-sim.md) | as `isaac_sim_usd` | as `isaac_sim_usd`; rewards, observations and policies |
