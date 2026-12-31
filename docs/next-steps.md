# After the download

The package that the assistant makes shows the robot in RViz: `ros2 launch <package> view.launch.py`.
Its `urdf/` folder has the model twice. `<robot>.urdf.xacro` is the one to edit. `<robot>.urdf` is
the same after `xacro`, with every mesh at `package://`. Most tools take one of them.

## Plan motions with MoveIt 2

The export target `moveit_config` writes a tested planning package beside the description, with
no Setup Assistant step: see [moveit.md](moveit.md). By hand:

Build the package, source the workspace, and start the MoveIt Setup Assistant on the xacro file:

```bash
sudo apt install ros-$ROS_DISTRO-moveit-setup-assistant
ros2 launch moveit_setup_assistant setup_assistant.launch.py
```

Choose **Create New MoveIt Configuration Package** and load `urdf/<robot>.urdf.xacro` from the
`share` folder of the package (`ros2 pkg prefix <package>`). Then:

- **Self-Collisions**: generate the matrix.
- **Planning Groups**: an arm group with the chain from the arm's base link to its flange. The
  flange is the link where the gripper goes, `<gripper id>_turn` if the gripper is turned.
- **End Effectors**: the gripper's links as a group, its parent the arm's flange.
- **Robot Poses**: a `home` pose.

The assistant writes a `<robot>_moveit_config` package. `ros2 launch <robot>_moveit_config demo.launch.py`
plans in RViz.

A package with an arm has `config/<robot>.srdf` too: the arm and gripper groups, the end effector,
a `home` pose and the links that share a joint, which never collide. The Setup Assistant starts a
new configuration from the URDF alone, so take it as the answers to the steps above, or put it in
place of the SRDF that the Setup Assistant wrote and generate its collision matrix again. MoveIt's
`MoveItConfigsBuilder` can also read it directly with `.robot_description_semantic(file_path=...)`.
It names the links without a prefix.

A catalog gripper has a tool point: the link `<gripper id>_tcp`, between the tips of its open
fingers. Plan to it, or give it as the TCP of a tool that needs one. The Frames view shows it.

## Simulate it

- **Gazebo**: the model has no `<gazebo>` tags or `ros2_control` hardware. Add them to the xacro file.
  Many vendor models have no inertial data; Gazebo needs it. For a passive Gazebo model directory
  that keeps every frame, use the `sdf` export of RDSA's MCP server (docs/simulators.md).
- **Webots**: the experimental `webots_proto` export of RDSA's MCP server writes a PROTO and a
  test world for fixed-base robots without mimic joints (docs/simulators.md has what it holds).
- **Isaac Sim, MuJoCo, PyBullet**: they read a URDF. Give them `urdf/<robot>.urdf` with the
  workspace sourced, or replace `package://` with the paths of the meshes.

## Report a wrong model

Each robot in the app has a **Report a problem with this model** link. It opens the bug form with
the robot's name.
