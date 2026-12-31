# MuJoCo, OpenUSD and Gazebo exports (#253, #255, #254)

RDSA writes the model of an assembly for MuJoCo (`mjcf`), as an OpenUSD stage (`usd_stage`)
and as a Gazebo model directory (`sdf`), and checks each from its own files, on a CPU. All
start from the URDF bundle (`urdf_bundle`, docs/targets.md): only files whose license allows it
are copied, and the licenses go with the export. Isaac Sim itself is the verifier of #256 and
needs an NVIDIA GPU.

```bash
pip install -r rdsa/requirements.txt -r rdsa/requirements-sim.txt  # Python 3.11 or newer
pip install './rdsa[sim]'                                          # the same pins, as an extra
```

Every export carries `physical.json` (`rdsa.physical-record`, #251): per link, the inertial of
the source and the one written, each with its provenance, because none of these formats can say
whether a mass was sourced, estimated or unknown. The export's manifest names it.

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

## Gazebo: `sdf`

Options: `root` `fixed` (default) or `floating`. The writer needs nothing beyond rdsa; the
verifier needs Gazebo Harmonic (gz-sim 8, SDFormat 14, gz-physics 7 with DART), installed from
packages.osrfoundation.org with its Python bindings:

```bash
sudo apt-get install gz-sim8-cli python3-gz-sim8 python3-sdformat14 libgz-physics7-dartsim \
  libgz-sim8-plugins
```

```
<name>/model.config         name, SDFormat 1.11, model.sdf, the model revision
<name>/model.sdf            every mesh URI relative to this file
<name>/meshes/...           the meshes of the bundle, byte for byte (Gazebo reads STL, DAE, OBJ)
<name>/gazebo.json          rdsa.gazebo/1: what each link and joint became, losses, assumptions
<name>/physical.json
<name>/reference/<name>.urdf
<name>/licenses/...
```

- The SDF is written from the model, not by Gazebo's URDF parser, which merges fixed links and
  forgets their names. A link with an inertial, or below a moving joint, is an SDF `<link>`
  (`retained` in gazebo.json). A link without an inertial on a fixed joint is an SDF `<frame>`
  attached to its body (`reduced`): its geometry goes on the body with poses relative to the
  frame, so both the geometry and the frame name survive. The UR10e with its 2F-85 keeps 17
  links and 8 frames (`base_link`, `flange`, `tool0`, the TCP and the others).
- The mount is a fixed joint from `world` (a URDF `world` link, or `<root>_world` for a fixed
  root). A floating root has none. Moving joints keep their names, axes in the child frame and
  limits.
- A moving link without an inertial is refused (`INERTIAL_MISSING`): Gazebo would give it 1 kg
  that nobody chose. A link welded to the world without one gets Gazebo's default, which a
  welded link never uses; an assumption says so.
- A mimic joint is the `<mimic>` of SDFormat 1.11. Gazebo Harmonic's DART engine says it does
  not hold it, so the coupled joints move apart in simulation: the support is `approximated`
  and MCP needs `allow_approximations: ["joint.mimic"]`.
- Passive: no plugins, sensors, controllers, damping or friction.

The verifier copies the directory into a scratch folder that holds nothing else and runs
`rdsa/rdsa/verify/gazebo_runner.py` in the Python that has Gazebo's bindings (`/usr/bin/python3`
or `RDSA_GAZEBO_PYTHON`), in a clean environment (no ROS, no resource path but the scratch
folder), as a process of its own with a time limit (180 s); on a timeout its process group is
killed and the folder removed. Gazebo finds the model only as `model://<name>`.

| Level | Checks |
| --- | --- |
| `files` | `sdf_files`: every URI of model.sdf is a file inside the directory; model.config names model.sdf. A missing mesh fails here, before Gazebo runs |
| `load` | and `gz_load` (libsdformat and Gazebo load it in a fresh world with no error; a mesh Gazebo could not use is an error; Gazebo's own warning that it does not hold a mimic joint is kept), `gz_inventory` (every link, reduced frame, TCP frame, joint type, axis, limit, mimic, the mount and every mass against gazebo.json and the URDF: `LINK_MISSING`, `FRAME_MISSING`, `INERTIAL_MISSING`, `INERTIAL_MISMATCH`, `MOUNT_MISSING`, ...), `gz_scale` (each body's collision bounding box in Gazebo, in the body's frame, against one worked out here from the URDF and the mesh files: `GEOMETRY_SCALE_MISMATCH`, 1 mm) |
| `kinematics` | and `gz_poses`: every joint reset in Gazebo with gravity off, mimic joints from the loaded `<mimic>`, one step, and every link and frame against the URDF over the vectors of #252. A joint Gazebo does not keep at its value, such as a mimic joint pushed past its limit, is named (`JOINT_VALUE_OUTSIDE_LIMITS`) |
| `simulation` | and `gz_simulation`: with gravity, the first independent joint driven at 0.5 per second for 500 steps of 1 ms; the mount stays (`MOUNT_MOVED`), the joint moves, the state stays finite. A numerical check only |

Gazebo's world bounding box of a link turns only two corners of the local one, so the scale is
compared in each body's own frame. A collision placed at an angle that is not a multiple of 90
degrees in its link is still compared through Gazebo's local box, which has the same flaw.

## PyBullet: level `pybullet` of `urdf_bundle` (#260)

PyBullet reads a URDF, so nothing is generated for it: the verifier loads the portable bundle
the other runtimes start from, and the report links the two by the sha256 of the URDF and of
bundle.json. PyBullet 3.2.7 has wheels up to Python 3.11, so it runs in a Python of its own
(`RDSA_PYBULLET_PYTHON`, else this Python if it has pybullet), as
`rdsa/rdsa/verify/pybullet_runner.py`, in a process with a time limit (120 s) and one DIRECT
connection that is always closed:

```bash
python3.11 -m venv /tmp/pb && /tmp/pb/bin/pip install pybullet==3.2.7 "numpy<2.4"
RDSA_PYBULLET_PYTHON=/tmp/pb/bin/python ...
```

The bundle is copied into a scratch folder and loaded there with `useFixedBase` (a fixed base
unless `base="floating"`) and the flags `URDF_USE_INERTIA_FROM_FILE | URDF_MAINTAIN_LINK_ORDER`,
which the report records. Fixed links are not merged, so every frame keeps its name. Joint
indices are found by name.

| Check | What |
| --- | --- |
| `portable_bundle` | the static check of the bundle: a missing mesh fails here, before PyBullet runs |
| `pybullet_load` | the base is the URDF's root, every joint and link is there by name, no mesh failed to load; the importer differences go into the loss report |
| `pybullet_joints` | the joint table PyBullet built against the URDF: type, axis, lower, upper, effort, velocity |
| `pybullet_poses` | every link frame over the vectors of #252, mimic joints set from the URDF's `<mimic>` |
| `pybullet_smoke` | 240 steps of 1/240 s with gravity, the first joint driven by a velocity motor: finite, the fixed base stays, the joint moves |
| `pybullet_dynamics` | not required: fails where PyBullet put its default mass on a link that moves |

What PyBullet does differently, all in the loss report:

- A link without an inertial gets 1 kg and a unit inertia. On the UR10e with its 2F-85 that is
  4 kg on `ft_frame`, `flange`, `tool0` and the TCP, which move with the wrist
  (`PHYSICS_DEFAULT_SUBSTITUTED`). `URDF_MERGE_FIXED_LINKS` avoids it, but drops those frames.
- `<mimic>` is not read: the five coupled joints of the 2F-85 move on their own unless the
  program adds a gear constraint (`MIMIC_NOT_SUPPORTED`).
- Collision meshes of moving bodies are convex hulls.
- `getJointInfo` gives a joint axis in the child's inertial frame, and
  `getBasePositionAndOrientation` gives the base's centre of mass. The verifier turns both back
  to the URDF link frame. Poses come back in single precision, about 1e-7 m.

## Poses

Every simulator verifier compares its runtime with the reference URDF through the shared
comparison of #252 (`rdsa.verify.parity.compare_runtime`): neutral, each independent joint
alone, and all of them moved, inside the limits. A wrong fixed transform is named by the first
joint below which frames go wrong, a reversed axis as `JOINT_DIRECTION_REVERSED`. Tolerances
0.1 mm and 0.1 mrad. A frame that is missing fails; a runtime that did not run is `not_run`,
never a pass. `rdsa.verify.poses` is kept for callers of its joint vectors.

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

## CI: the job `gazebo-models`

On ubuntu-24.04 with Gazebo Harmonic from packages.osrfoundation.org, on every pull request
that builds:

1. `rdsa/test/test_gazebo.py` on the analytic fixture of the simulator tests (its mimic limits
   widened to hold every value the coupling gives), coverage at least 90 % of `export/sdf.py`
   and `verify/gazebo_model.py`. The writer tests also run in build-and-test, without Gazebo;
2. `tests/acceptance/check_gazebo.py` on the moved URDF bundle of build-and-test: the export from
   a moved copy at the level `simulation`, and the tool poses against
   `tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json` (1e-5 m, 1e-4 rad);
3. negative controls that must fail: the turn of the arm reversed (named at `ur10e_turn_joint`),
   a mesh taken out (`MESH_MISSING`), the inertial of `forearm_link` taken out
   (`INERTIAL_MISSING`), the `tool0` frame taken out (`FRAME_MISSING`), the collision scale of
   `upper_arm_link` changed (`GEOMETRY_SCALE_MISMATCH`);
4. PyBullet, in the image's Python 3.11: `rdsa/test/test_pybullet.py`, and
   `tests/acceptance/check_pybullet.py` on the same moved bundle, with the tool poses against the
   same file and two negative controls: the turn reversed (named at `ur10e_turn_joint`) and a
   mesh taken out (`BUNDLE_FILE_MISSING`). `reports-gazebo/pybullet.json` is its loss report.

The artifact `reports-gazebo` has `gazebo.json` (Gazebo, SDFormat, physics and Python versions,
the artifact digest, the model inventory as written and as loaded, the pose errors per vector,
the bounding boxes, the simulation trace, the headless log, every check) and
`gazebo-model.json`.

Locally, with the bundle of a CI run:

```bash
PYTHONPATH=rdsa python3 tests/acceptance/check_gazebo.py \
  bundle/ur10e_robotiq_2f85_pedestal_large \
  --expect tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json --out /tmp/gazebo
```
