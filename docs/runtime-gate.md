# Paired-runtime gate (#316)

Two exporters can agree on the same wrong axis. #252 (`rdsa.verify.parity`) compares each
runtime with the model it was exported from, so a mistake in that model passes in every
runtime. This gate compares what two runtimes actually loaded with poses that were worked out
without either exporter, and passes only when both agree with them.

| Runtime | What runs | Adapter |
|---|---|---|
| `tf` | The delivered `ros2_description` package, built with `colcon build --parallel-workers 1` in a fresh workspace, its xacro expanded from the install space, `robot_state_publisher` on it | `rdsa/rdsa/verify/tf_capture.py` (the Python of ROS, no rdsa) |
| `mujoco` | The exported MJCF, copied to a fresh folder and compiled by the pinned MuJoCo (`rdsa/requirements-sim.txt`) | `rdsa.verify.mujoco_observe`, using the pose function of #253 |

| `gazebo` (optional, `--with gazebo`, #495) | The exported SDF model, copied to a fresh folder and loaded in a headless Gazebo Harmonic world (gz-sim 8, DART), joints set to each vector | `rdsa.verify.gazebo_observe`, using the run and pose function of #254 |

Gazebo joins only when asked for. It is then a required runtime like the other two: a Gazebo
failure fails the gate, and where Gazebo is not installed the gate is `not_run`, never a pass.
Isaac Sim (#256) needs an RTX GPU and is not part of this gate yet: it is never reported as
passing.

## The oracle

`tests/runtime_gate/oracles.py` writes `tests/runtime_gate/oracles/<fixture>.json` and checks
them in CI with `--check`. It imports nothing from rdsa and reads no export. Each file is frozen
with its own SHA-256, and `rdsa.verify.runtime_gate.load_oracle` refuses one that was edited
after that.

| Fixture | Source of the numbers | How the poses are worked out |
|---|---|---|
| `demo_cell` | The #300 robot of `tools/demo_robot.py`: `arm/dh.csv`, `gripper/jaws.yaml` | The standard DH product by hand, then the 20 mm adapter, the TCP 0.15 m above the palm and the pads 0.1 m above it, moving along ±y by the jaw's travel |
| `analytic_arm` | A three-joint elbow arm (DH table in `oracles.py`) | A closed form with no matrix chain: `r = a2 cos q2 + a3 cos(q2 + q3)`, `z = d1 + a2 sin q2 + a3 sin(q2 + q3)`, flange turned `Rz(q1) Rx(90°) Rz(q2 + q3)` |

An oracle holds:

- the joint vectors: neutral, each independent joint alone both ways (a closed jaw moves a full
  and a half step), and combined vectors. All are inside the limits. Mimic joints are never
  given: each runtime must work them out itself;
- for each vector, the pose of each frame in `world`. Pads have a position only, because
  `jaws.yaml` says where a pad is and not how its contact frame is turned;
- the frame names in each runtime, and their order from the root out;
- the type and limits of every joint and the mimic coupling of the second finger;
- the tolerances per runtime: 1e-6 m and 1e-6 rad, since both runtimes are float64.

## Checks

Each runtime gets these checks. A failure names the check, the vector and the frame.

| Check | Fails with |
|---|---|
| `<runtime>.ran` | `TF_BUILD_FAILED`, `MJCF_COMPILE_FAILED`. It is `not_run` when the runtime is not there |
| `<runtime>.root` | `ROOT_POSE_MISMATCH`, `ROOT_MISSING` |
| `<runtime>.frames` | `FRAME_POSITION_MISMATCH` (translation norm) and `FRAME_ORIENTATION_MISMATCH` (shortest angle) at the first wrong frame from the root, plus `FRAME_MISSING` and `CASE_NOT_OBSERVED` |
| `<runtime>.joint_direction` | `JOINT_DIRECTION_REVERSED`, `JOINT_MOTION_MISMATCH`, `JOINT_NOT_MOVING`, from the + and - vectors of each joint. A wrist joint whose axis runs through every frame below it is judged by how it turns them |
| `<runtime>.limits` | `JOINT_TYPE_MISMATCH`, `JOINT_LIMIT_MISMATCH`, `JOINT_MISSING`, `MIMIC_MISSING` |
| `<runtime>.jaw_opening` | `JAW_OPENING_MISMATCH` (the measured pad distance), `JAW_NOT_MEASURED` |

Some checks are recorded but never required: MuJoCo's bounded passive step of #253, and
`mujoco.export_parity`, #252's comparison with the URDF that the MJCF was written from. A
mistake in the common source passes the latter, and the matrix checks that it does.

`paired_runtime` passes only if every required runtime passed. A failure of either runtime
makes it fail. A runtime that did not run makes it `not_run`, never `pass`.

The report (`rdsa.runtime-gate` 1.0) names the oracle's digest, the SHA-256 of every input
file, the model revision, the fault if one was planted, and the identity and versions of each
runtime's artifact. It also gives every compared row with its expected and observed values,
and the worst failing frame. It claims kinematics only: frame poses, joint directions, limits
and jaw opening. It makes no claim about dynamics, contact, control or the physical robot.

`verdict_sha256` covers everything except the identities of the exported bytes. An export
records the digest of its recipe, and a recipe of authored parts names the session's handles,
so the same input exported in a new session gives other bytes but the same verdict.
`History` keeps every report in `NNNN-<status>.json` with an `index.jsonl` and never
overwrites one.

## Running it

```bash
pip install -r rdsa/requirements-sim.txt
source /opt/ros/jazzy/setup.bash   # without it, tf is not_run and so is the gate
python3 tests/runtime_gate/run_gate.py OUT --fixture demo_cell [--fault NAME] [--history DIR]
python3 tests/runtime_gate/ci_matrix.py OUT   # every case below
python3 tests/runtime_gate/gazebo_matrix.py OUT   # with Gazebo Harmonic, TF withheld
```

`run_gate.py` writes the fixture, authors it in process through the MCP tools of #300 (draft,
DH and jaw generators, mesh and mass bindings, finalize, resolve), exports `ros2_description`
and `mjcf`, and runs both runtimes. A *source* fault is a draft edit made before export, so
both exporters read it. An *adapter* fault changes one export afterwards. CI runs the matrix
in the job `runtime-gate` (ros:jazzy) and uploads every report as `reports-runtime-gate`.

## The matrix

The results below are from a run of 2026-12-30 in a ros:jazzy container, with
robot_state_publisher 3.3.4, xacro 2.2.0, tf2_ros 0.36.23 and MuJoCo 4.2.0.

| # | Case | Where | Must give | Result |
|---|---|---|---|---|
| 1 | `input` | demo_cell | pass in both | PASS: 12 frames × 17 vectors, largest error below 1e-12 m in both |
| 2 | `wrong_yaw` (adapter turned 90°) | source | `frames` FRAME_ORIENTATION_MISMATCH in both, though every position up to the pads is right | FAIL as named. `mujoco.export_parity` passes |
| 3 | `missing_mimic` (second finger uncoupled) | source | `limits` MIMIC_MISSING in both. MuJoCo: JAW_OPENING_MISMATCH. TF has no state for the finger, so no right pad: FRAME_MISSING, JAW_NOT_MEASURED | FAIL as named |
| 4 | `adapter_shift_15mm` | source | `frames` FRAME_POSITION_MISMATCH at `palm`, 15.000 mm, in both | FAIL as named |
| 5 | `gripper_sign_reversed` (second finger's axis flipped, coupling unchanged; #475) | source | `jaw_opening` JAW_OPENING_MISMATCH and `frames` FRAME_POSITION_MISMATCH at `pad_right` in both; limits and `mujoco.export_parity` pass | FAIL as named: 32.000 mm at the full stroke |
| 6 | `mjcf_axis_reversed` (j2 in the MJCF only) | MuJoCo export | `mujoco.joint_direction` JOINT_DIRECTION_REVERSED, and every TF check passes | FAIL as named |
| 7 | `without_mujoco` | — | gate `not_run`, with TF passing | NOT_RUN |
| 8 | `restored` | demo_cell | pass, the same verdict as case 1, history 1 to 8 still lists cases 2 to 7 | PASS |
| 9 | `analytic_input` | analytic_arm | pass in both | PASS |
| 10 | `analytic_mjcf_axis_reversed` | MuJoCo export | `mujoco.joint_direction` JOINT_DIRECTION_REVERSED, and TF passes | FAIL as named |

Cases 2 to 5 are mistakes in the common source. Both runtimes load them and agree with each
other and with their own URDF, and only the oracle catches them.

## Handover

Since #475 every run also writes the engineering handover of the workflow to `OUT/handover` (see
[handover.md](handover.md#bound-to-one-workflow-475)): the approvals of both components, the two
artifacts with their producers, `verify_artifact` at `generated` (ROS) and `compile` (MJCF), with
`--build` also the ROS `build` level, a physical audit of the masses for MuJoCo, and the gate. The
report's `conventions` (outside the verdict) state the frames, units, joint mapping, couplings,
tolerances and sampled vectors, all from the frozen oracle. `ci_matrix.py` checks each bundle:

- the runtime stage is the gate's status, and the static stage passes;
- cases 1 and 8 (run with `--build`) pass every stage: static, build, launch, runtime and physical;
- `without_mujoco` is `not_run`, never pass, though its static checks passed;
- each planted fault is a finding naming the joint or frame, the sample, the deviation and the
  tolerance: for example `demo_arm_j2`, `only demo_arm_j2 + against only demo_arm_j2 -`, 2.0
  against 0.5 (1 - cosine of the motions); `palm` at `neutral`, 0.015 m against 1e-6 m;
  `pad_left and pad_right` at `only demo_jaws_finger_left_joint +`, 0.032 m against 1e-6 m;
- in the two `mjcf_axis_reversed` cases the MJCF compile report, made before the export was
  changed, is listed as not applicable (`REPORT_STALE_BYTES`) and not counted;
- no file of any bundle names a path of the run.

## With Gazebo (#495)

`gazebo_matrix.py` runs the same faults with `--without tf --with gazebo`, plus one in the SDF
alone. CI runs it in the job `gazebo-models` (no ROS there; TF is covered by the job above) and
uploads `gazebo-gate-matrix.json` with `reports-gazebo`. Results of 2027-01-02, gz-sim 8.16.0,
gz-physics 7.9.0 (dartsim), MuJoCo 4.2.0:

| Case | Must give in Gazebo | Result |
|---|---|---|
| `input` | every Gazebo check passes, and `gazebo.export_parity` | PASS: 204 frame rows, as in MuJoCo |
| `wrong_yaw` | `gazebo.frames` FRAME_ORIENTATION_MISMATCH; export parity passes | FAIL as named |
| `missing_mimic` | `gazebo.limits` MIMIC_MISSING, `gazebo.jaw_opening` JAW_OPENING_MISMATCH | FAIL as named |
| `adapter_shift_15mm` | `gazebo.frames` FRAME_POSITION_MISMATCH | FAIL as named |
| `gripper_sign_reversed` | `gazebo.jaw_opening` JAW_OPENING_MISMATCH and `gazebo.frames` FRAME_POSITION_MISMATCH; limits pass | FAIL as named |
| `mjcf_axis_reversed` | every Gazebo check passes: the fault is in the MJCF only | MuJoCo fails, Gazebo passes |
| `sdf_axis_reversed` (j2 in the SDF only) | `gazebo.joint_direction` JOINT_DIRECTION_REVERSED, `gazebo.export_parity` KINEMATIC_DIVERGENCE; MuJoCo passes | FAIL as named |
| `without_gazebo` | `gazebo.ran` not_run, the gate not_run | NOT_RUN |

Gazebo sets each joint from the oracle's independent values; a mimic joint takes its value
from the `<mimic>` of the model Gazebo loaded, so a lost coupling shows. DART does not hold
mimic constraints while simulating, which the export records as an approximation. The first
run found #568: Gazebo's OBJ and COLLADA readers give no normals for the demo's OBJ and DAE
meshes, DART drops those collision meshes, and links that touch abort the simulator. The SDF
export now writes a collision copy with normals (see [simulators.md](simulators.md)).

Not covered yet: Humble (MuJoCo 4.2 has no Python 3.10 wheel), Isaac Sim (#256), and contact,
dynamics or a real robot.
