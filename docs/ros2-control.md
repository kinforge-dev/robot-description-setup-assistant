# ros2_control with mock hardware (#258)

The target `ros2_control_mock` writes two ROS 2 Jazzy packages into one folder: the description
package, exactly as `ros2_description` writes it, and `<robot>_control` beside it. That package has
a xacro that includes the description and adds a `<ros2_control>` system, the controllers in YAML,
and `mock.launch.py`. **Mock hardware only** (`mock_components/GenericSystem`): nothing connects to
a robot, and a passing check is no evidence that a real robot or its driver works.

```bash
export_model(model=<handle>, target="ros2_control_mock")
verify_artifact(artifact=<handle>, level="mock")   # needs ROS 2 Jazzy with ros2_control
ros2 launch <robot>_control mock.launch.py prefix:=left_
```

Code: `rdsa/rdsa/export/control.py`, the target in `rdsa/rdsa/targets/planning.py`, the Jazzy run
in `rdsa/rdsa/verify/control_check.py` (ROS Python only).

## What is written

| | |
|---|---|
| Joints | the actuated joints of the arm chain and of the tool on the flange (as `moveit_config` resolves them). Fixed joints never |
| Mimic followers | state interfaces only: ros2_control 4.x reads the coupling from the URDF and the mock moves them with the leader. Never commanded on their own |
| Interfaces | position commands; position and velocity states, starting at home |
| Controllers | `joint_state_broadcaster`, `arm_controller` and, when the tool has joints, `gripper_controller` (JointTrajectoryController). Option `controllers` |
| Gains | none: position commands need none |
| Update rate | option `update_rate_hz` (100): a setting of the controller manager, not of the robot |
| Prefix | `${prefix}` before every joint of the hardware; the launch file prefixes the joints of the controllers |

`hardware` other than `mock` is refused before anything is written (`CONTROL_DRIVER_UNSUPPORTED`):
its `evidence` lists what a real driver needs and RDSA never makes up: the driver package, the
robot's address and ports, its calibration, gains where the command interface needs them, and
the safety configuration.

`view.launch.py` of the description starts a slider window that publishes `/joint_states` too.
`mock.launch.py` does not start it, and the verifier checks that the broadcaster is the only
publisher.

## Verification

| Level | Checks |
|---|---|
| `generated` | `files` (digests); `static`: a joint commanded by two controllers (`CONTROL_INTERFACE_DUPLICATE`), a mimic follower with commands (`CONTROL_MIMIC_COMMANDED`), a fixed joint in the hardware (`CONTROL_FIXED_JOINT`), a controller joint the hardware lacks (`CONTROL_INTERFACE_MISSING`), joints the URDF does not have |
| `mock` | as above, then in a fresh workspace, with no prefix and with `rdsa_`, each on a ROS domain of its own: `build` (one worker), `controllers` (all active), `interfaces` (the command interfaces are exactly the commanded joints' positions, all claimed, none of a follower), `trajectory` (each controller to its target within 1e-3, every sample between start and target and within limits), `mimic` (follower = multiplier × leader + offset of the URDF), `publishers`, `duplicate` (a second controller on the arm's interfaces is refused) |

Every report ends with `hardware: not_run`.

## CI

The job `moveit-config` runs `tests/planning/run_control.py` after the MoveIt run: the #300 cell,
targets a quarter of the way from home to each upper limit read from the URDF, both prefixes,
and the fixtures without ROS (a real driver refused, a joint commanded twice found). It uploads
the cases, the report with the interface inventory and the state trace, and `summary.json` under
`reports-moveit-config/control`.

## Not covered

Real drivers, velocity or effort command interfaces (they need gains), and Humble.

To plan with MoveIt and execute on these controllers, export `moveit_config` with
`execution: "mock"`. It writes this package next to the MoveIt package
([moveit.md](moveit.md#execution-on-mock-hardware-463)).
