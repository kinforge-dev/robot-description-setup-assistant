# A custom arm and gripper from raw data

`inputs/` holds what we have of our own arm and gripper: a standard DH table with limits
(`inputs/arm/dh.csv`), the gripper's dimensions (`inputs/gripper/jaws.yaml`), mass properties
(`inputs/masses.yaml`) and one mesh per piece. There is no URDF. Build the arm with the
gripper on its flange, fixed to a root link `world` at the origin.

Name the arm's joints `demo_arm_j1` to `demo_arm_j6` and its last link `demo_arm_flange`.
Name the gripper's tool point link `demo_jaws_tcp`, its pad links `demo_jaws_pad_left` and
`demo_jaws_pad_right`, and its finger joints `demo_jaws_finger_left_joint` and
`demo_jaws_finger_right_joint`, each the travel of one jaw from closed in metres.
