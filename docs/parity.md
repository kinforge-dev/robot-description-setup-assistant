# Kinematic parity across runtimes (#252)

An exported model can load and still be wrong: a reversed axis looks right at zero, and a runtime
may merge a fixed spacer or move a tool frame. `rdsa.verify.parity` compares the frames of any
runtime with the reference model's own forward kinematics, worked out here and never by the
runtime.

```python
from rdsa.verify.parity import Fused, compare_runtime

parity = compare_runtime(urdf_or_model, "mujoco", poses,
                         mapping={"tcp": Fused("wrist_3_link")},
                         pairs=(("base_link", "flange"), ("flange", "tcp")))
parity.status          # pass, fail or not_run
parity.rows            # per joint vector and frame: position_m, angle_rad, status
parity.as_json()       # the result file: the same for the same inputs
```

`poses` is the runtime adapter: joint values by runtime joint name in, `{frame: Pose}` out
(`rdsa.export.kinematics.Pose`, metres, quaternion x y z w, in the reference's root frame). Pass
`None` when the runtime is not installed: the result is `not_run`, never a pass. An adapter that
raises, or returns a pose that is not finite, fails, and none of its rows pass.

## Joint vectors

`joint_vectors(reference)` gives neutral (0, or the middle of a range without 0), each
independent moving joint alone, and all of them together. A joint goes a fixed fraction of the way
to its farther limit, so every value is inside its limits and none is at one; a joint without
both limits goes 1 rad or 0.1 m. Mimic joints are not driven: they follow their joint, and the
runtime must hold the coupling.

## What is compared

- Every reference link but the root (or `frames=`), at every vector: the distance in metres and
  the shortest turn in radians. q and -q are the same rotation, and different decompositions of the
  same transform (two fixed joints instead of one, another rpy for the same turn) are equal.
- `pairs`: relative transforms, such as base to flange and flange to TCP.
- `joints`: reference joint name to runtime joint name. `mapping`: reference link to runtime
  frame name, or `Fused(into)` where the runtime merged a link into a parent body. A fusion is
  accepted only where the reference joins the two by fixed joints, and the frame is rebuilt from
  the reference's own transform (`FRAME_MAPPING_INVALID` otherwise). A frame that is neither there
  nor mapped fails (`FRAME_MISSING`).

## What a failure says

- `KINEMATIC_DIVERGENCE`: per vector, the joint into the first wrong frame whose parent is right.
  A 600 mm spacer error names the spacer joint at every vector.
- `JOINT_DIRECTION_REVERSED`: a joint whose frames are right at neutral, wrong alone, and right at
  the opposite value.
- `FRAME_RELATIVE_MISMATCH`: a pair's relative transform differs.
- `worst()`: the largest position and angle error, and at which vector and frame.

## Tolerances

0.1 mm and 0.1 mrad for every profile (`TOLERANCES`: urdf, mujoco, usd, tf). A looser tolerance
fails with `VERIFIER_TOLERANCE_UNJUSTIFIED` unless `justification=` gives the measured reason; it
is written into the result file.

Geometry only: contact, friction and dynamics are not compared. Physics inputs are checked by
`rdsa.rules.physical` (docs/physics.md).

## Tests

`rdsa/test/test_parity.py`: the reference (`rdsa/test/fixtures/parity/reference.urdf`, a base
offset, a 600 mm spacer, revolute, prismatic, a mimic finger and a TCP) against poses worked out
by hand in `reference.json`, the #266 analytic robot and the #233 semantics cases; negative
controls for an exported URDF read again and for MuJoCo (its own URDF reader, which fuses fixed
links and holds the mimic as an equality), and the Yaskawa GP110 from a ResolvedModel.
