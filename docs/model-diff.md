# Mechanical comparison of robot revisions (#312)

`rdsa.changes.compare_models(before, after)` compares two [ResolvedModels](../rdsa/rdsa/contracts/model.py) by what
they describe, not by how they are written, and returns a `ModelDiff`
([schema](../schemas/model-diff-1.schema.json)). `compare_urdf(before_text, after_text, before_digests=...,
after_digests=...)` reads two URDF texts first, without ROS, xacro or running anything in them. The same JSON goes to
the command line, and later to MCP, the web app and CI (#313, #314, #315).

```bash
python3 -m rdsa.changes before.urdf after.urdf \
  --pose home:joint_2=1.5707963267948966 --frame tcp --relative-to flange
```

Exit status: `0` equivalent, `1` changed, `2` unknown, `3` bad input. Meshes are read to compare their bytes: `file://`,
`package://` (with ROS sourced) or a path relative to the URDF.

## What is compared

| Kind | Fields | Affects |
|---|---|---|
| Topology | links, joints, root, parent and child of each joint | kinematics |
| Joint | type, origin (as a transform), signed axis, limits, mimic multiplier and offset | kinematics, limits |
| Inertial | mass, centre of mass, inertia tensor in the link's axes, a user's override | dynamics |
| Geometry | visual and collision shapes: origin, mesh scale, primitive size, material, mesh bytes | collision or visual, assets |
| Named frame | link, pose with every joint at zero | kinematics |
| Instance | part, package, repository, commit, license, specifications such as payload | provenance, specification |
| `<gazebo>`, `<transmission>` and other kept elements | canonical XML | runtime |
| Every value's trace | provenance, confidence, source, formula | provenance |

`affects` says which evidence a change can make stale; #314 plans reruns from it ([rerun-plan.md](rerun-plan.md)).

## Categories

| Category | Meaning | Example |
|---|---|---|
| `formatting` | The text changed and nothing it describes | reordered elements, other white space |
| `representation` | Written otherwise for the same mechanics | rpy `(pi, 0, 0)` for `(-pi, 0, 0)`, axis `0 0 2` for `0 0 1`, an inertia in other axes, a moved mesh file with the same bytes |
| `physical` | Kinematics, limits, dynamics or collision changed | a 15 mm spacer, a reversed axis, a new collision mesh |
| `visual` | Only what is drawn changed | another visual mesh or material |
| `provenance` | Only where a value comes from changed | `sourced` became `estimated` |
| `unknown` | Cannot be compared | a mesh that was not read, an uninterpreted `<gazebo>` that differs, a possible rename |

`status` is `changed` if any change is physical or visual or a pose moved, else `unknown` if anything could not be
compared, else `equivalent`. `complete` is false whenever something could not be compared, also next to real changes.

## Rules

- **Names.** Links, joints and frames are matched by their full name (which carries the instance prefix), by the
  same authoring id of the same instance (`InstanceRecord.entities`, #297), or by `rename`. Nothing is paired because names end alike. A link that is gone, where exactly one new link sits at the same
  place below the same parent, is listed in `matches` as `suggested` and `certain: false`, with `LINK_MATCH_UNCERTAIN`:
  it is not compared, so the result is `unknown` until a rename is given. A named frame is compared only with its own
  counterpart, never through its link.
- **Numbers.** Full precision, with `Tolerances` per unit: position 1 µm, angle 1 µrad, mass 1 mg, inertia
  1e-9 kg m², limits 1e-6. A mass that becomes zero, or a principal moment of inertia that becomes zero, is a change
  even below the tolerance: rounded display text cannot hide it.
- **Rotations** are compared as rotations: by the angle between them, so q and -q are the same.
- **Meshes** are the same only when their sha256 is: size and time do not count. A mesh not read on either side is
  `MESH_UNREAD`, never unchanged.

## Poses

`configurations` names joint vectors in the baseline's joint names (rad or m, others at zero; default `zero`). For each
frame in `frames` (default: the named frames, or the leaf links) and each configuration, `poses` gives the frame's pose
in both revisions, the displacement in the root frame, the turn, and, with `relative_to`, the change of its pose
relative to that frame. `attributed_to` names the first joint on the way from the root that differs: a changed origin,
axis, type, coupling or a joint that is new.

Example, from `rdsa/test/test_changes.py`: the synthetic six-axis arm with its spacer lengthened from 20 mm to 35 mm.
The expected values are worked out by hand from the joint table in the test.

| Configuration | TCP before (m) | TCP after (m) | Change in world (m) | Change relative to the flange (m) | First differing transform |
|---|---|---|---|---|---|
| zero | (0, 0, 1.620) | (0, 0, 1.635) | (0, 0, 0.015) | (0, 0, 0.015) | `palm_joint` origin.xyz |
| home, joint_2 = π/2 | (1.220, 0, 0.400) | (1.235, 0, 0.400) | (0.015, 0, 0) | (0, 0, 0.015) | `palm_joint` origin.xyz |

The same arm with joint_2's axis reversed is unchanged at zero; at home its TCP is at (-1.220, 0, 0.400), 2.44 m and
π rad away, attributed to `JOINT_AXIS_REVERSED` on joint_2.

## What it does not do

- It compares models, not runtimes: whether ROS, MuJoCo or Isaac Sim load them the same way is #252 and #316.
- `<gazebo>`, `<transmission>` and `ros2_control` are compared as canonical XML only, and a difference is `unknown`.
- A closed chain or a floating joint on the way to a frame makes that pose `unknown`.
- There is no MCP tool yet; the shape is stable for one.

## In the browser (#313)

The Robot Designer compares two revisions in 3D: **Designer > Compare**, or `#/designer/compare`.
Open the baseline and candidate URDF (and, optionally, the STL or OBJ files they name, matched by
file name). With the local service the page posts both texts and the sha256 of each mesh it was
given to `POST /api/compare`; a mesh it was not given is unread, never unchanged. The website has
no service, so there open the JSON that `python3 -m rdsa.changes BEFORE.urdf AFTER.urdf` wrote;
the page warns when that file names other URDF bytes than the ones open.

- **Left**: the changes by category (physical, visual, not compared, representation, provenance,
  formatting), with the arrow keys, Home and End.
- **Centre**: both revisions at the same joint values (the poses the diff compared, from **Pose**).
  The baseline is a see-through wireframe with dashed triads, the candidate solid with full
  triads, so that the legend does not depend on color. **Overlay** draws both in one view,
  **Split** side by side with one camera, **Isolate** only the links of the selected change.
  Selecting a change puts a triad on its old and new frame, an arrow on each frame it moved and
  the camera on both. A collision change shows the collision geometry with the visual hidden.
  A link whose pairing is a guess (a suggested match or `LINK_MATCH_UNCERTAIN`) is never drawn
  over the other revision; **Compare X as Y** under Notes runs the comparison again with that rename.
- **Right**: the numbers of the change in mm or m, degrees or radians, its tolerance, and every
  pose it moved with the joint values (q).
- **Text** shows the whole result as text.

A file that does not read keeps the list and details working, with **Try again**; a load that is
no longer wanted is cancelled and its buffers freed. The example in
`frontend/src/compareExample` is checked against `rdsa.changes` by
`rdsa/test/test_changes.py::test_the_example_of_the_comparison_view_is_current`.
