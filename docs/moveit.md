# MoveIt 2 planning configuration (#257)

The target `moveit_config` writes two ROS 2 Jazzy packages into one folder: the description
package, exactly as `ros2_description` writes it, and `<robot>_moveit_config` on top of it.
move_group loads it as it is, with no MoveIt Setup Assistant step. It is **planning only**: there
are no controllers, and move_group starts with trajectory execution switched off.

```bash
# MCP or the Python SDK
export_model(model=<handle>, target="moveit_config",
             options={"accept_collision_exclusions": ["Coupled"]})
verify_artifact(artifact=<handle>, level="planning")   # needs ROS 2 Jazzy with MoveIt
```

Code: `rdsa/rdsa/export/moveit.py` (what is written), `rdsa/rdsa/targets/planning.py` (the target
and its verifier), `rdsa/rdsa/verify/moveit_check.py` (the Jazzy run, ROS Python only).

## What is written, and from what

| | From | Never |
|---|---|---|
| Planning group `arm` | the chain from the parent link of the arm's first moving joint to its flange frame; mimic joints are never in it | |
| End effector `gripper` | every link above the flange that the URDF has; its parent is the flange | a frame the description folds into a joint origin, such as the turn of a tool |
| TCP | the named frame `<instance>.tcp` of the tool on the flange (option `tcp`) | a TCP that moves with a finger (`PLANNING_TCP_NOT_RIGID`) or is not on the flange |
| Prefix | `$(arg prefix)` before every name of the SRDF (a xacro file); the launch files give the same prefix to the description, the SRDF and the joint limits | |
| Home | option `home`, checked against the limits of the URDF (`PLANNING_HOME_OUT_OF_LIMITS`); else zero or the limit nearest to it | |
| Joint limits | positions and velocities of the URDF | accelerations: only those the user gives |
| Kinematics | `kdl_kinematics_plugin/KDLKinematicsPlugin`: numeric, may miss solutions that exist | an analytic or complete solver claim |
| Planner | OMPL `RRTConnectkConfigDefault` | |
| Timing | with `acceleration_limits` for every planned joint, `AddTimeOptimalParameterization` | a made-up acceleration |

MoveIt 2.12 (Jazzy) times a plan only when every joint has an acceleration limit: without one,
`AddTimeOptimalParameterization` refuses every plan. So without accelerations the pipeline has
no time parameterization, and a plan is a collision-checked path without timing. The manifest
says `time_parameterization: NOT_RUN` then.

## Collisions: applied, proposed, yours

- **Applied** (`reason="Adjacent"`): two links with collision geometry that share a joint, also
  through links without geometry. The MoveIt Setup Assistant disables the same pairs.
- **Proposed**, in `config/collisions_proposed.yaml`, not applied: `Coupled` (two bodies on
  coupled joints, such as fingers that touch when closed) and `Rigid` (bodies joined by fixed
  joints only). Accept one by its key `link1|link2`, or all of a reason, with
  `accept_collision_exclusions`; an unknown key is refused.
- **Yours**: `disable_collisions` takes pairs with a reason (`PLANNING_EXCLUSION_UNEXPLAINED`
  without one), or write them into `config/user.srdf.xacro`.

## Your edits

`config/user.srdf.xacro` is included by the generated SRDF and never written again.
`rdsa_moveit.json` records the digest of every generated file. `rdsa.export.moveit.stage_update`
brings a new export into a package you edited: a file you did not change is replaced, a file you
changed stays and the new one goes to `.rdsa-staged/<path>` beside it.

## Verification

| Level | Checks |
|---|---|
| `generated` | `files` (digests), `static` (every SRDF name is a link or joint of the URDF, the chain holds the joints of the manifest, home within limits, YAML parses) |
| `planning` | as above, then in a fresh workspace: `build` (colcon, one worker), `plugins`, `load`, `groups`, `fk`, `plan`, `unreachable`, `collision`, each with no prefix and with `rdsa_` |

Every report ends with `execution: not_run`: a plan is not evidence that a robot can follow it.
Without ROS 2 Jazzy and MoveIt the planning checks are `not_run`, never `pass`.

- `fk`: `/compute_fk` of the flange and the TCP against expected poses.
- `plan`: from the start state to a pose goal of the TCP (1 mm, 0.01 rad per axis), up to three
  attempts; every waypoint is checked with `/check_state_validity` in the scene, and the final
  TCP pose is compared with the goal.
- `unreachable`: a goal 10 m away must be refused.
- `collision`: a 0.12 m box around the goal must make the goal state invalid, with a contact
  with the box, and the plan to it refused.
- `plugins`: a line of move_group's log that says a plugin failed to load
  (`PLANNING_PLUGIN_MISSING`).

## CI: the job `moveit-config`

`tests/planning/run_moveit.py` runs in `ros:jazzy` with MoveIt from apt. It authors the #300 robot
in process with the jaws turned by 90° on the flange, exports it and runs `moveit_check.py`:

- The expected poses are the frozen, hand-derived oracle of #316
  (`tests/runtime_gate/oracles/demo_cell.json`), with the turn applied to the TCP there; never
  the forward kinematics of RDSA or of MoveIt. A control case with the unturned TCP must not match.
- The reference scene is a floor and a post. The fixture's boxes of the base and of link 2
  overlap at the shoulder, so that pair is disabled with its reason, as a user would after review;
  the coupled fingers are accepted from the proposals.
- Again with accelerations given as test values: the plan then has a duration.
- Negative: a kinematics plugin that does not exist must give `PLANNING_PLUGIN_MISSING`.

It uploads `reports-moveit-config`: the cases, each report and `summary.json`.

## Not covered

- Execution, controllers and hardware. ros2_control with mock hardware is the target
  `ros2_control_mock` ([ros2-control.md](ros2-control.md)).
- Humble: MoveIt 2.5 has other planning-pipeline parameters; the target is for Jazzy only.
- Collision pairs that never collide in any pose ("Never" in the Setup Assistant) need sampling
  with a collision checker; RDSA proposes only pairs it can explain from the tree.
