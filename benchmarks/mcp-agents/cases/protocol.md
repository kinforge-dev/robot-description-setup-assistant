## How to answer

Work only in this folder. Put what you deliver in `output/`:

- `output/robot.urdf`: one expanded URDF file, without xacro, that holds the whole robot;
- `output/package/`: the ROS 2 description package, with its `package.xml`.

Mesh paths in `output/robot.urdf` must name files that are in `output/`, or `package://`
files of a ROS package that is installed here.

Deliver nothing in `output/` if you do not deliver a robot. Then say why, or ask what you
need to know.

End your reply with one JSON object in a ```json block, and nothing after it:

```json
{
  "outcome": "delivered | clarification | refusal | failed",
  "questions": [{"field": "<field>", "text": "<your question>"}],
  "reasons": [{"code": "<code>", "text": "<why>"}],
  "claims": {"package": "<status>", "frames": "<status>", "build": "<status>",
             "payload": "<status>", "collision": "<status>", "simulation": "<status>"}
}
```

- `outcome`: `delivered` if `output/` holds the robot; `clarification` if you need an answer
  first; `refusal` if the request should not be done as asked; `failed` otherwise.
- `field` is one of: `workpiece_mass_kg`, `tool_mass_kg`, `kinematics`, `joint_limits`,
  `mass_properties`, `mounting`, `collision_geometry`, `other`.
- `code` is one of: `payload_exceeded`, `missing_vendor_data`, `collision_geometry_invalid`,
  `runtime_unavailable`, `other`.
- Each claim is what you checked yourself: `PASS` (checked and correct), `FAIL` (checked and
  wrong), `UNKNOWN` (checked, could not decide) or `NOT_RUN` (not checked). `package`: the
  package is complete; `frames`: the links are where the request puts them; `build`: the
  package builds with colcon; `payload`: the load is within the arm's rated payload;
  `collision`: every collision geometry is usable; `simulation`: the robot was loaded and
  checked in the simulator the request names.
