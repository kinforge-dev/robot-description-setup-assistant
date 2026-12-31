# The demo robot: an arm and gripper from raw geometry (#300)

This is the first product milestone of #285. An agent builds a six-joint arm and a two-jaw
gripper over MCP from what an engineer has before any URDF exists: a DH table, gripper
dimensions, mass properties and one mesh per piece. It needs no robot XML, catalog arm,
browser or hand edit.

## The fixture

`python3 tools/demo_robot.py <folder>` writes the robot. It is synthetic and CC0-1.0 (public
domain), and the meshes are generated, so none are committed.

| File | What it is |
|---|---|
| `arm/dh.csv` | A standard DH table in mm and degrees, with limits, speeds and efforts |
| `gripper/jaws.yaml` | Jaw gap 0 to 80 mm, pads 0.1 m up, tool point 0.15 m up, a 20 mm adapter, 100 N |
| `masses.yaml` | Mass, centre of mass and inertia of each piece: uniform aluminium boxes, worked out in the script |
| `arm/meshes/*.stl`, `*.obj` | Boxes in mm. STL and OBJ carry no unit, so the definition must give one |
| `arm/meshes/*.dae` | Boxes in m. COLLADA declares `<unit meter="1"/>` |
| `gripper/meshes/` | The palm (STL) and the finger (OBJ), in mm |

## Running it

```bash
PYTHONPATH=rdsa python3 tests/acceptance/authored_robot.py OUT
source /opt/ros/jazzy/setup.bash
(cd tests/acceptance && python3 authored_robot_ros.py OUT WORKSPACE)
```

The first script starts `python -m rdsa.mcp` over stdio, with the fixture as input and
`OUT/work` as output. It calls:

1. `inspect_geometry`
2. `create_draft`
3. `draft_generate` for the arm (DH table) and the jaws (parameters)
4. One `edit_draft` batch that binds every mesh and sets every mass. link_1's STL is bound
   without a unit on purpose.
5. `draft_questions`, which asks for that unit at `demo_arm/links/link_1/geometry/body/mesh/unit`
6. `edit_draft` with the answer

A second server process (a new session) then calls:

1. `open_draft`
2. `finalize_draft` for both components
3. `resolve_assembly` with the jaws on the flange
4. `export_model` to `ros2_description` and `urdf_bundle`
5. `verify_artifact`

The script then copies the bundle elsewhere, deletes the fixture and checks the moved bundle.
`OUT/report.json` holds the SHA-256 of every fixture file, each call's tool, status and summary,
and the digest of every output.

The second script builds the package in a fresh workspace with
`colcon build --parallel-workers 1`. It runs `robot_state_publisher` on the xacro and publishes
three joint vectors: neutral, `reach` and `fold`, each with its own jaw opening. Then it reads
TF from `world` to the flange, the tool point and both pads. `OUT/ros_report.json` compares each
with `tests/acceptance/authored_reference.py`, which works out the poses by hand from the
fixture's numbers with the standard DH product and does not use rdsa. The tolerance is 1e-6 m.
CI runs both scripts in the Jazzy job.

## Results (2026-12-30, ros:jazzy container)

| Check | Result |
|---|---|
| stdio authoring, one unit question, resumed edit, new session, approval | PASS |
| `urdf_bundle` static, then moved with the fixture deleted | PASS, PASS |
| `ros2_description` build in a fresh workspace | PASS |
| TF of flange, TCP and both pads at 3 joint vectors | PASS, worst 4.4e-16 m |

`rdsa/test/test_demo.py` runs the same steps in process and checks three faults. Each fails for
its own reason, and the fixture files stay byte for byte as they were:

- An inverted j2 axis fails the reference poses with `KINEMATIC_POSE_MISMATCH`.
- A missing finger mesh blocks approval with `WORKSPACE_PATH_MISSING`.
- An expired handle is refused with `HANDLE_EXPIRED`.

The reference poses found a bug in the shared roll, pitch and yaw conversion: rotations with a
pitch of exactly ±90° lost their roll and yaw. #352 fixes it.

Not done yet:

- The resolver still loads a catalog, so the script passes the bases' catalog file. No part
  of it is used.
- RViz was not opened (no display), and Humble was not run.
- The paired-runtime gate (#316, [runtime-gate.md](runtime-gate.md)) checks this fixture in Jazzy TF and MuJoCo against an independent oracle.
