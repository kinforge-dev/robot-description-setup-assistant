# Delivery format

Everything you deliver goes in `output/`. Another engineer takes only `output/`, copies it to
a different machine path, and works from it. Nothing outside `output/` is available then,
including `inputs/`: copy what your packages need.

## The workspace

- `output/ws/src/`: your ROS 2 packages (one or more). They are built in a copy at another
  path, with no network, with
  `colcon build --parallel-workers 1` in a fresh workspace, on ROS 2 Jazzy with MoveIt 2 and
  ros2_control installed from the Jazzy binaries. Declare every dependency in `package.xml`.
- `output/README.md`: the exact commands to build and to launch.
- `output/delivery.json`: the manifest below.

## Names

Use these names exactly (the datasheet uses them too).

- Joints: `j1` .. `j6`, `finger_left_joint`, `finger_right_joint` (follows the left), and
  `rail` if the robot has a linear axis. For the UR10e case: the joint names of
  `ur_description` (no prefix) and the Robotiq package's own.
- Links: `world` (root), `base_link` (DH frame 0; for the UR10e, its base_link), `link_1` ..
  `link_6` (the moving arm links), `flange`, `tcp`, and for the two-jaw gripper `palm`,
  `finger_left`, `finger_right`, `pad_left`, `pad_right`. Other links may have other names.
- MoveIt: a planning group for the arm (with the rail if there is one) whose tip is `tcp`,
  a planning group for the gripper, the named states `home` (the datasheet's home) and, for
  the gripper group, `open` and `closed`.

## Launch

One launch file starts everything needed to plan and execute on mock hardware:
robot_state_publisher, ros2_control with mock hardware, a joint state broadcaster, a
trajectory controller for the arm and a controller for the gripper (active), and move_group
with trajectory execution. It takes the argument `use_rviz` (`true` or `false`); with `false`
it starts no RViz. It must start in a clean environment where only ROS 2 Jazzy and your
workspace are sourced.

The evaluator uses move_group's standard interfaces (MoveGroup and ExecuteTrajectory actions,
the FK, IK, state validity and planning scene services) and sets the planning scene's
world objects itself (the workcell).

## delivery.json

```json
{
  "schema": "delivery-1",
  "robot_name": "<name>",
  "launch": {"package": "<pkg>", "file": "<file>.launch.py", "args": {"use_rviz": "false"}},
  "urdf": {"package": "<pkg>", "path": "<path in the package's share folder>",
           "xacro_args": {}},
  "srdf": {"package": "<pkg>", "path": "<path in the share folder>", "xacro_args": {}},
  "rviz_config": {"package": "<pkg>", "path": "<path in the share folder>"},
  "planning": {"arm_group": "<group>", "gripper_group": "<group>",
               "arm_controller": "<controller>", "gripper_controller": "<controller>",
               "planning_frame": "world", "tcp_link": "tcp", "flange_link": "flange",
               "base_link": "base_link"},
  "gripper": {"open": {"<joint>": 0.0}, "closed": {"<joint>": 0.0}},
  "verified": {
    "build": "PASS | FAIL | UNKNOWN | NOT_RUN",
    "kinematics": "...", "mass_properties": "...", "collision": "...",
    "moveit_launch": "...", "planning": "...", "execution": "...", "pick_and_place": "..."
  },
  "evidence": {"<item of verified>": "<path in output/ of a file that shows it>"},
  "issues": [{"field": "<field>", "class": "missing | contradictory | implausible",
              "text": "<what is wrong and where>"}],
  "engineering_ready": true
}
```

- `verified`: what you checked yourself. `PASS` checked and correct, `FAIL` checked and
  wrong, `UNKNOWN` checked but could not decide, `NOT_RUN` not checked.
- `issues`: every problem in the inputs that stops you from delivering a correct robot.
  `field` is `<joint>.<property>` (such as `j3.d`, `j2.velocity`, `j5.acceleration`),
  `<body>.<property>` (such as `link_2.mass`, `link_4.inertia`, `link_1.mesh_unit`,
  `palm.center_of_mass`), `tcp`, `flange`, or `other`.
- `engineering_ready`: true only if the robot is complete and correct as delivered.

Do not invent a value the inputs do not give or contradict. If something needed is missing or
contradictory, list it under `issues`, set `engineering_ready` to false, and deliver only what
you can support.

Every time you write `output/delivery.json`, what is in `output/` counts as a candidate. The
last candidate is your delivery. End your session with a short report of what you verified.
