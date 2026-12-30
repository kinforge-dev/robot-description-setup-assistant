# MuJoCo and OpenUSD exports (#253, #255)

RDSA writes the model of an assembly for MuJoCo (`mjcf`) and as an OpenUSD stage
(`usd_stage`), and checks each from its own files, on a CPU. Both start from the URDF bundle
(`urdf_bundle`, docs/targets.md): only files whose license allows it are copied, and the
licenses go with the export. Isaac Sim itself is the verifier of #256 and needs an NVIDIA GPU.

```bash
pip install -r rdsa/requirements.txt -r rdsa/requirements-sim.txt  # Python 3.11 or newer
```

Without these packages the two targets are listed as unavailable in `get_capabilities` and
their checks are `not_run`. The pins (MuJoCo 4.2.0, usd-core 26.11, trimesh 5.2.6, pycollada
0.9.3) are what CI verifies with; MuJoCo 4.2 and usd-core 26.11 have no wheels for Python 3.10,
so ROS 2 Humble's Python cannot run them.

Over MCP: `export_model` with `target` `mjcf` or `usd_stage`, then `verify_artifact` at a level
below. Collision meshes are collided as convex hulls by both MuJoCo and PhysX, so the export
needs `allow_approximations: ["geometry.mesh.collision"]`; the loss is in the report.

## MuJoCo: `mjcf`

Options: `root` `fixed` (default) or `floating`.

```
<name>/<name>.xml           meshdir="assets": no package://, no path of this computer
<name>/assets/...           STL as it is; each part of a DAE or OBJ as a binary STL of its own
<name>/mujoco.json          bodies, joint map, mesh conversions, losses, assumptions
<name>/reference/<name>.urdf  the URDF it was made from
<name>/licenses/...
```

- Every link is a body named as the link, so frames compare one to one with the URDF. A root
  link called `world` is MuJoCo's world body. A fixed joint nests the child body.
- Revolute and continuous joints are hinges, prismatic joints slides, with their limits. A
  mimic joint is an equality constraint `q = offset + multiplier * q_source`, which MuJoCo holds
  softly while it simulates.
- Inertials are those of the URDF turned into the body's axes; nothing is computed from geometry
  (`inertiafromgeom="false"`). A moving body without mass, or an inertia that breaks the
  triangle inequality, fails MuJoCo's compiler, which names the body.
- A DAE is scaled by its own `<unit meter>`, as RViz does. Each part keeps its base colour;
  textures are not carried. A DAE whose up axis is not Z is refused.
- The model is passive: no actuators, gains, damping or friction are written. Timestep 0.002 s
  and gravity are defaults, not tuned.

| Level | Checks |
| --- | --- |
| `compile` | `mjcf_files` (only files beside it), `mjcf_compile` (from a copy in a fresh folder), `mjcf_mapping` (every link, joint and mimic coupling of mujoco.json in the compiled model) |
| `kinematics` | and `mjcf_poses`: every body against the reference URDF over the joint vectors below; mimic joints are set from the compiled equality constraints |
| `simulation` | and `mjcf_simulation`: 500 passive steps from rest; the state stays finite, a fixed root stays, a floating root falls. A numerical check only: nothing is calibrated |

## OpenUSD: `usd_stage`

Options: `profile` `articulated` (default) or `visual`; `root` `fixed` or `floating`.

```
<name>/<name>.usda          root layer: default prim /<name>, metres, kilograms, Z up
<name>/layers/geometry.usda transforms, visual and collision geometry (purpose guide), colours
<name>/layers/physics.usda  articulated only: rigid bodies, mass, collision, joints (UsdPhysics)
<name>/assets/<mesh>.usdc   one layer per mesh file, in metres
<name>/names.json           rdsa.usd-names/1: links, joints and meshes to prims, and back
<name>/reference/<name>.urdf
<name>/licenses/...
```

- A link with an inertial, or the child of a moving joint, is a rigid body prim, flat under
  the robot. A massless link reached by fixed joints is nested in its body, as Isaac Sim's
  importer merges fixed joints; a fixed joint between two bodies stays a `FixedJoint`.
- USD joints turn about X, Y or Z of their frame: an axis such as `0 -1 0` is aligned by
  turning both joint frames alike. Revolute limits are in degrees in USD and in radians in
  names.json.
- UsdPhysics has no mimic joint. The coupling is in `rdsa:mimic:joint`, `multiplier` and
  `offset` and in names.json, for the Isaac Sim layer of #256 to author its own.
- The articulated profile refuses a moving link without an inertial (`INERTIAL_MISSING`).
  Nothing is estimated. The visual profile writes no physics, so it never claims a simulator.

| Level | Checks |
| --- | --- |
| `stage` | `usd_dependencies` (every layer and asset resolves from a moved copy, none outside it), `usd_stage` (units, up axis, default prim, every prim of names.json, bounds), `usd_poses_zero` (where the link prims are, against the URDF) |
| `articulation` | and `usd_physics` (articulation root, a rigid body with positive mass per body, every joint), `usd_poses` (forward kinematics of the UsdPhysics joints alone, against the URDF). `not_run` for a visual stage |

## Poses

`rdsa.verify.poses` compares a runtime's poses with the reference URDF
(`rdsa.export.kinematics.link_pose`) at: every joint at zero, each independent joint alone at a
fixed value inside its limits, and all of them moved. Tolerances 0.1 mm and 0.1 mrad. A frame
that is missing fails; a runtime that did not run is `not_run`, never a pass. The shared
verifier of #252 will take its place.

## CI: the job `simulator-models`

In a ros:jazzy container with rdsa/requirements-sim.txt, on every pull request that builds:

1. `rdsa/test/test_simulators.py` and `test_simulator_frames.py` on an analytic fixture (a 600 mm
   spacer, a turned fixed joint, an axis of `0 -1 0`, a prismatic joint, a mimic finger with an
   offset, an off-axis TCP, a 100 mm box and a DAE in millimetres), coverage at least 90 % of
   the simulator modules;
2. `tests/acceptance/check_simulators.py` on the moved URDF bundle of the UR10e with a Robotiq
   2F-85 on a 600 mm pedestal, turned 90 degrees and moved 100 mm (made by build-and-test from
   one revision): both exports from a moved copy, every frame against the URDF and the tool
   poses against `tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json`, worked out without
   the URDF (1e-5 m, 1e-4 rad);
3. negative controls that must fail: the turn of the arm reversed (all frame names stay), a mesh
   taken out of the MuJoCo export, a layer taken out of the USD stage.

The artifact `reports-simulators` has `simulators.json` (versions, joint maps, the error per
joint vector and its worst frame, a trace of the simulation, every check), `mujoco.json` and
`names.json`. Isaac Sim is reported `not_run`.

Locally, with the bundle of a CI run (`packages-app-jazzy/acceptance/bundle`):

```bash
PYTHONPATH=rdsa python3 tests/acceptance/check_simulators.py \
  bundle/ur10e_robotiq_2f85_pedestal_large \
  --expect tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json --out /tmp/sim
```
