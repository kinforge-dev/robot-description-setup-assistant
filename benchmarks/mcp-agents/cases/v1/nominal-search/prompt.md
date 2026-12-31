# Mount a catalog arm and gripper on a pedestal

I need the robot description of a Universal Robots UR10e with a Robotiq 2F-85 gripper on its
flange, standing on RDSA's Pedestal (Large), which is 0.6 m high.

Place the arm's base 0.1 m along x of the pedestal's top and turn it +90 degrees about z.

Name the pedestal's root link `pedestal_large`. Keep the UR10e's links without a prefix
(`base_link`, `base`, `tool0`, ...) and its joints as Universal Robots names them
(`shoulder_pan_joint`, ...). Name the gripper's tool point link `robotiq_2f85_tcp`.
