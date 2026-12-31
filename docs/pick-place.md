# Pick-and-place task screen

`rdsa/rdsa/applications/pick_place.py` (#326, epic #291), mirrored for the browser by
`frontend/src/pickPlace.ts`. Both run the cases of `rdsa/test/test_pick_place.py`, which are
written to `frontend/src/__tests__/pickPlaceCases.json` (`RDSA_WRITE_CASES=1`).

The same task JSON goes to the MCP tool `screen_pick_place`, to `POST
/api/tasks/pick-place/screen` and to the catalog page, whose task panel can load a task file
and copy the task it screens.

## The task

Schema: `schemas/pick-place-task-1.schema.json`. Examples: `schemas/examples/pick-place/`
(a draft with unknowns, the complete conveyor-to-pallet task with six stack levels, and the
same task in metres).

| Frame | Meaning |
| --- | --- |
| `world` | The cell, z up. Every pose of the task is in it. |
| `base` | The arm's mount frame. Each entry of `bases` is an alternative pose of it in world, pedestal and spacers included. Its orientation must be given. |
| `flange` | The arm's tool flange, z out of the flange. |
| `tcp` | The tool point. `tool.tcp` is its pose in the flange frame, adapters included. |
| `workpiece` | A frame on the workpiece. `workpiece.grasp` is the TCP in it while held. |

A waypoint (`approach`, `pick`, `retreat`, `place`) gives either the TCP or the workpiece frame
in world, with an optional tolerance and stack level. A surface (`top_z`) is context: an 850 mm
conveyor is never turned into an 850 mm TCP target. A workpiece waypoint below its surface is
warned about (`TASK_POSE_BELOW_SURFACE`).

Lengths are in `units.length` (`m` or `mm`), angles in `units.angle` (`rad` or `deg`), masses
in kg. Normalizing divides millimetres by 1000, which IEEE arithmetic rounds exactly, so the
same task in mm and m has identical transforms and the same `task_sha256`.

## The screen

| Check | Rule | Pass | Fail | Unknown |
| --- | --- | --- | --- | --- |
| `filter:axes`, `filter:collaborative`, `filter:brand` | the task's `arm` | matches | `TASK_ARM_*` | the catalog has no axes |
| `arm_payload` | #242: workpiece, tool and adapters against the arm's rating | all known, within | `ARM_PAYLOAD_EXCEEDED` by the known masses alone | `PAYLOAD_TERMS_MISSING`, `ARM_PAYLOAD_UNKNOWN` |
| `reach_screen` | radial distance of the flange from the base z axis against nominal reach, from each base | some base has every waypoint within | every base has one beyond | the flange target needs a missing input (`TASK_POSE_INPUT_MISSING`) |
| `wrist_load` (not required) | — | never | never | always: the catalog has no wrist load diagram |
| `pose_study` (not required) | #327 | never | never | `not_run` |

The gripper is checked once, on its own (`gripper`), with the workpiece against its rating.

Without an orientation the flange lies within the tool's length of the TCP, so the TCP's radial
distance less that length is a lower bound: it can fail an arm but never pass one.

An arm is `excluded` when any check fails, `incomplete` when a required one is unknown or not
run, and a `candidate` otherwise. A candidate is worth a pose study; it is not a selection.
Every check has a trace row: the rule, the catalog field and package, and the screen carries
the catalog revision.

## The question

Every missing field is a clarification with its unit and what it is needed for. The one
returned as `question` (MCP `needs`) is the one that leaves the most arms undecided; ties go
in the order workpiece mass, tool and adapter masses, tool transform, grasp, bases, waypoints.

## What it does not decide

Moments and inertia at the flange, the grip, inverse kinematics, joint limits, collisions with
the cell, cycle time, and the manufacturer's review and commissioning. They are listed under
`remaining` in every screen.
