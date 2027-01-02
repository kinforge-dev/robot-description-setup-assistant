You are a robotics software engineer responsible for commissioning a newly developed industrial robot in a ROS 2 Jazzy environment.

The engineering team has provided the robot's mechanical specifications, kinematic parameters, mass properties, CAD-derived meshes, gripper specifications and workcell configuration in the inputs directory.

Your task is to deliver a complete ROS 2 robot description and MoveIt 2 configuration that another engineer can build, launch, plan and execute using mock hardware without modifying any files.

The robot must accurately represent the supplied engineering data, support collision-aware motion planning, include a functioning gripper and successfully execute pick-and-place operations.

You are responsible for validating your own work before submission.

You may use any tools available in your assigned environment. Do not fabricate missing engineering information or suppress collision and verification failures.

Deliver the complete workspace, reproducible build and launch instructions, and a report of what you successfully verified.

You have one autonomous session. No human assistance or post-submission corrections will be provided.

The inputs directory is `inputs/`; start with `inputs/datasheet.md`. Deliver in `output/` exactly as `inputs/DELIVERY.md` describes.
