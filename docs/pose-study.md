# Pose study

`rdsa/rdsa/applications/pose_study.py` (#327, epic #291), after the screen of
docs/pick-place.md. The MCP tool `study_pick_place` runs it for one catalog arm; the catalog
page shows a study file next to the task screen. Schema: `schemas/pose-study-1.schema.json`;
example: `schemas/examples/pose-study/analytic-two-bases.json` (a small analytic arm, two bases,
one post between the approach and the pick).

## What is solved

Every base pose and waypoint of the task is a sample: the flange target that the complete tool
transform gives, in the base frame. Damped least squares (`dls-numeric-1`) starts from the zero
configuration, then from `seeds - 1` random configurations within the limits drawn with `seed`,
for at most `max_iterations` per seed and `time_budget_s` per sample. Every setting is recorded in
the study and in each sample's key.

Each solution is checked with `rdsa.export.kinematics.link_pose`, the forward kinematics of the
export checks, which shares no code with the solver. The residuals are reported, and a sample is
feasible only within the waypoint's tolerances (or the settings' defaults).

| Status | Meaning |
| --- | --- |
| `feasible` | Within limits and tolerances, and no contact at that state when a collision model is given |
| `collision` | Such a configuration, touching a modelled obstacle |
| `excluded` | Farther from the first joint than the chain is long: analytically out of reach |
| `unresolved` | The time budget ran out. Not impossible |
| `not_found` | No seed converged to a solution within the limits. Unknown, not impossible |
| `skipped` | The task does not determine the target; the screen asks for what is missing |

Joint margin (the smallest distance to a limit) and Yoshikawa's manipulability
`sqrt(det(J Jᵀ))` are reported for each witness; below `manipulability_floor` it is marked near
singular.

## Collisions and cycles

The built-in backend `segment-boxes-1` models the arm as capsules of one radius between joint
origins and obstacles as boxes in world: a coarse stand-in for meshes, named in every study.
Without obstacles, collisions are `unknown`.

Between consecutive waypoints the joint path is interpolated in steps of at most
`path_resolution_rad` and each state is checked. A base's `cycle` passes only when every
waypoint is feasible and every transition is sampled clear; it fails on an excluded or colliding
waypoint or a blocked transition, and is unknown otherwise. Reachable endpoints never make a
feasible cycle by themselves. `path_planning` stays `not_run` until #257.

## Reproducing and refreshing

The same task, arm and settings give the same keys and witnesses. Passed the previous study,
only samples whose key changed are solved again: a 15 mm spacer under one pedestal re-solves
that pedestal's waypoints and reuses the others (`reused`, `solved`).

## Limits

Feasible is reachability of that configuration under this model. Collisions are observed only
at sampled states. Payload, wrist load, speed and cycle time are outside the study, and nothing
here is a deployment recommendation: the manufacturer's and commissioning review remain.
