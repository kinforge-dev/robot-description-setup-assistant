# MuJoCo, OpenUSD, Gazebo and Webots exports (#253, #255, #254, #262)

RDSA writes the model of an assembly for MuJoCo (`mjcf`), as an OpenUSD stage (`usd_stage`),
as a Gazebo model directory (`sdf`) and, experimental, as a Webots PROTO (`webots_proto`), and
checks each from its own files, on a CPU. All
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

## What the writers read (#472)

The MJCF, USD, SDF and Webots writers take `rdsa.export.inputs.ExportInputs`. It holds the
resolved model, whose mesh addresses point at the staged copies, and the manifest of those
copies. Each entry names its original address, the package that owns it (or `local`), the
sha256 of the bytes read, its staged path, the license files that go with it, its scale and,
for COLLADA, its unit. It also holds the colours of the named materials and the reference URDF.
`staged()` makes these inputs. It writes the portable bundle into a scratch folder, so only
files whose terms allow it are copied. It then checks every staged copy against the manifest:
a copy that is not the bytes read is `ASSET_STAGED_CHANGED` for that address alone, and nothing
is published. Two packages can each hold a `meshes/base.stl`, since every copy is staged under
its own package. A bundle that would leave an asset out is refused
(`ASSET_NOT_REDISTRIBUTABLE`). It is never written without that asset.

A model without a source document, such as one built in code, reaches these writers when it
names no mesh, and its export has no reference URDF (`reference` is null in its manifest). A
mesh such a model names is `TARGET_ASSETS_UNAVAILABLE`, one diagnostic per address. The ROS 2
package, URDF, Xacro and URDF bundle targets still write the source document, since that is
their format. `rdsa/test/test_export_inputs.py` keeps the digest of each simulator export of a
fixture. A writer change that alters bytes updates its exporter version and that digest.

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
                            and <stem>.collision.obj for each OBJ or DAE collision mesh
                            without normals (#568)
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
- Collision meshes need normals in Gazebo Harmonic. Its own OBJ and COLLADA readers give none
  for an OBJ without `vn` lines or a DAE without a `NORMAL` input (its STL reader makes them),
  DART then drops the mesh ("does not have a normal count that matches its vertex count"), and
  two such links that touch abort the simulator in ODE's trimesh collider (#568). So such a
  collision points at `<stem>.collision.obj`, written beside the file: the same triangles with
  one normal each, in the same unit (a DAE's in metres, its `<unit>` applied, read with the
  optional mesh reader). Visuals keep the file. gazebo.json lists the copy with `derived_from`
  and `role: collision`; without the mesh reader a bare DAE is kept and an assumption says so.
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

## Webots: `webots_proto`, experimental (#262)

An experimental target: its format is `rdsa.webots/0`, `get_capabilities` lists it as
"Webots PROTO (experimental)", and webots.json says `"experimental": true`. Options: `root`
`fixed` only. The export is a folder that can be moved anywhere:

```text
<name>/protos/<Proto>.proto    the robot; every mesh URL relative to it
<name>/protos/meshes/...       the meshes of the bundle, and scaled copies of collision STLs
<name>/worlds/<name>.wbt       a minimal world that opens the PROTO: no floor, no controller
<name>/webots.json             what each link and joint became, losses, assumptions
<name>/physical.json           #251's record of each inertial
<name>/reference/<name>.urdf   the URDF it was made from
<name>/licenses/...            the licenses of the bundle
```

The PROTO header names the format and the model revision. Its fields are `translation`,
`rotation`, `name`, `controller` (`"<none>"`), `controllerArgs`, `supervisor` and
`selfCollision`. No controller, gain or control mode is chosen.

### Support matrix

| Feature | Support | What Webots gets |
| --- | --- | --- |
| fixed root | supported | the Robot node is the root link; it and the links fixed to it are static Solids without Physics |
| floating root | unsupported | refused by the options |
| `revolute`, `continuous` | mapped | HingeJoint, axis and anchor in the parent's frame, child Solid at the joint origin; a RotationalMotor (URDF limits as `minPosition`/`maxPosition`, effort as `maxTorque`, velocity as `maxVelocity`) and a PositionSensor named after the joint |
| `prismatic` | mapped | SliderJoint with a LinearMotor (`maxForce`) and a PositionSensor |
| `fixed` | mapped | the child Solid nested in its parent; a link without an inertial inside a moving body is a Pose in that body |
| `mimic` | unsupported | Webots has no joint coupling. A strict export stops (`TARGET_FEATURE_UNSUPPORTED`); non-strict makes the joint independent, with a loss and `MIMIC_NOT_SUPPORTED` |
| `planar`, `floating` joints, closed loops | unsupported | refused |
| inertial of a moving link | mapped | Physics: mass, centre of mass, inertia turned into the link's axes |
| moving link without an inertial | refused | `INERTIAL_MISSING`: Webots needs the Physics of every moving Solid |
| inertial of a static link | mapped | not written: Webots never moves a static Solid; physical.json keeps it |
| box, cylinder, sphere, capsule | preserved | the Webots primitive (Webots cylinders and capsules lie along Z, as URDF) |
| collision mesh | mapped | a Mesh in the bounding object; a scaled STL becomes a scaled copy, since a bounding object cannot be scaled |
| scaled DAE or OBJ collision mesh | refused | `COLLISION_SCALE_UNSUPPORTED` |
| visual mesh | mapped | a Mesh in a Shape, with the URDF colour as a PBRAppearance; a DAE or OBJ without a URDF colour is a CadShape, which keeps the colours of the file |
| textures | unsupported | not carried |
| TCP frames (`*.tcp`) | mapped | a Pose node on its link |
| Gazebo, transmission and other extensions | unsupported | not carried |
| sensors, controllers, damping, friction, joint stops | not written | no value is invented |

### The verifier

`verify_artifact` levels: `files` (`wb_files`), `load` (and `wb_load`, `wb_inventory`,
`wb_scale`), `kinematics` (and `wb_poses`) and `simulation` (and `wb_simulation`). Webots runs
in fast mode without rendering under `xvfb-run`, in a process group with a time limit (180 s),
with a clean environment and its own HOME. Webots is found at `RDSA_WEBOTS_HOME`, else
`/usr/local/webots` of the release .deb; without it every check after `wb_files` is `not_run`,
with `RUNTIME_MISSING` as the reason.

The export is copied to a scratch folder beside a check world, which holds the PROTO twice: as
delivered, by its relative EXTERNPROTO path, which must open as a Robot (`PROTO_NOT_LOADED`
otherwise), and its body as a plain node, its fields bound to their defaults, which a probe
robot measures. Webots answers a lookup inside a PROTO (`getFromProtoDef`) by searching all of
it: three minutes for the acceptance arm against milliseconds outside a PROTO. The probe is a
supervisor whose controller is `rdsa/rdsa/verify/webots_runner.py`, with Webots' own Python
module only.

| Check | What |
| --- | --- |
| `wb_files` | webots.json, the PROTO and the world are there; the world opens the PROTO; every mesh URL is a file inside the export |
| `wb_load` | no error in the log of the run and no node skipped (`MESH_NOT_LOADED`, `WEBOTS_NODE_REFUSED`) |
| `wb_inventory` | every Solid, Pose, joint and frame is there; each joint's axis, anchor and motor limits and each moving Solid's mass as the reference URDF gives them, worked out from the URDF |
| `wb_scale` | six rays at each link with collision geometry, from outside its box towards its centre, cast by a distance sensor in Webots and worked out here from the URDF and the mesh files; 1 mm |
| `wb_poses` | every link frame over the joint vectors of #252; joints set with `setJointPosition`, mimic joints commanded by the probe |
| `wb_simulation` | gravity on, no controller, 250 steps of 2 ms: static links stay, the state stays finite, and every child of a fixed joint or hinge stays where its parent holds it (`LINK_DETACHED`) |

The first version of the writer made every link a Solid. On the acceptance arm, the gravity run
showed the gripper falling away from the wrist: `flange` and `tool0`, without inertials, were
Solids without Physics between the wrist and the gripper, and Webots makes a Solid with Physics
whose parent Solid has none a body of its own. They are Poses now, and `LINK_DETACHED` is a
negative control.

### Measured on the acceptance assembly

Webots R2025a (the release .deb, sha256 `6253d58c...0b0657`), Ubuntu 24.04, no GPU, from a moved
copy of the bundle of the UR10e with a Robotiq 2F-85 on a 600 mm pedestal, turned 90 degrees:
22 Solids (7 static) and 4 links as Poses, 12 joints, 32 mesh URLs. The largest pose error is
below 1e-11 m and 3e-12 rad over 9 joint vectors and 25 frames; the tool poses against
`tests/acceptance/ur10e_robotiq_2f85_pedestal_large.json` are within 4.7e-6 m (the 1.5708 of the
xacro); 99 rays agree within 4e-7 m; under gravity the passive arm moves 0.3 mm on its motors
and the mount does not move. The whole check, with seven negative controls, takes about 20 s.
A strict export stops on the five mimic joints of the 2F-85.

### Recommendation: keep it experimental, with this subset

Go for fixed-base arms and tools without joint couplings: everything RDSA can say about them
maps to Webots and is measured in a real Webots run. No-go for a general option yet:

- grippers with mimic joints, which most catalog grippers are, need a controller to hold the
  coupling; a coupling written by RDSA would be invented controller configuration;
- mobile bases need a floating root, which is not in the subset;
- visual DAE meshes are not measured (the rays see collision geometry only), and textures are
  not carried;
- catalog meshes in millimetres with a scale are rescaled only for STL collisions.

Promote it when a controller convention for mimic joints is chosen and a second fixture (a
gripper alone, a mobile base) passes the same checks.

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
   mesh taken out (`BUNDLE_FILE_MISSING`). `reports-gazebo/pybullet.json` is its loss report;
5. Webots R2025a from its release .deb, pinned by sha256, under xvfb: `rdsa/test/test_webots.py`
   (coverage at least 90 % of `export/webots.py` and `verify/webots_model.py` with the rest), and
   `tests/acceptance/check_webots.py` on the same moved bundle: the strict refusal of the mimic
   joints, the non-strict export at the level `simulation`, the tool poses against the same file,
   and negative controls that must fail: the turn reversed, a mesh taken out (`MESH_MISSING`),
   the Physics of `forearm_link` taken out (`INERTIAL_MISSING`), `tool0` renamed
   (`LINK_MISSING`), `tool0` as a Solid without Physics (`LINK_DETACHED` of the gripper), and the
   bounding object of `upper_arm_link` pointed at a copy 1.5 times too large
   (`GEOMETRY_SCALE_MISMATCH`). `reports-gazebo/webots.json` has the version, the artifact
   digest and files, the inventory as written and as loaded, the pose errors, the rays, the
   gravity run, the log and every check; `webots-model.json` is the export's manifest.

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
