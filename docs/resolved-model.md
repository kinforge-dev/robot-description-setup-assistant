# ResolvedModel 1.1: what it owns, what it holds, and how to read it (#471)

The `ResolvedModel` (`rdsa/rdsa/contracts/model.py`, schema
[`schemas/resolved-model-1.schema.json`](../schemas/resolved-model-1.schema.json)) is the robot an
approved assembly resolves to, at full precision. Exporters, checks and comparisons read it and
never the URDF text again. [assembly-spec.md](assembly-spec.md#resolvedmodel-the-robot-at-full-precision-235)
says how it is made. This page says which facts it owns, which it keeps without interpreting,
and how a reader of version 1.0 or 1.1 takes it.

## Who owns each field

| Fact | Owned by | Edited | In the ResolvedModel as |
| --- | --- | --- | --- |
| Links, joints, frames, geometry bindings, masses and limits of one component, with their provenance | `RobotDefinition` (`contracts/definition.py`) | yes, by id | `links`, `joints`, `frames`; `instances[].entities` maps each name back to `link:<id>`, `joint:<id>`, `frame:<id>` |
| Which components, where each is mounted, its turn and offset | `AssemblySpec` (`contracts/spec.py`) | yes | placement joints at full precision, `instances`, `identity.recipe_sha256` |
| That a definition was reviewed for a profile | the approval record (`definition.approve`, #466) | never: a later edit makes it not current | not copied; the model names the definition through `instances[].component` |
| The resolved robot | `rdsa.resolve` | never by hand: a change goes to the definition or spec and is resolved again | the whole document |
| A user's own mass and inertia for one link | `override_inertial` | yes | `Inertial.override`, beside the sourced value, which stays |

## Conventions

- **Units** are SI everywhere: metres, radians, kg, kg m², N or N m, m/s or rad/s, N s/m or
  N m s/rad for damping. A mesh `scale` is kept as the source wrote it (`0.001` for a mesh in mm).
- **Transforms.** An `origin` is the child frame in the parent frame (translation, then fixed-axis
  X, Y, Z roll, pitch, yaw, R = Rz Ry Rx), as URDF. A joint `axis` is a unit vector in the child
  frame. `Frame.pose_at_zero` is the frame in the root, every joint at zero: x, y, z, then the
  rotation matrix by rows. Nothing is rounded; `to_semantics` rounds only for the comparator.
- **Stable ids.** Links, joints and frames are named as in the URDF; an authored component maps
  each to its definition id in `instances[].entities`. A relation's id is `<kind>:<joint>`.
- **Absent, unknown and zero are different.** A limit that is not given is `null`. A mass or an
  inertia entry an `<inertial>` leaves out holds 0 only as a placeholder and is named in
  `Inertial.unknown` (with an `INERTIAL_INCOMPLETE` warning in `unknowns`). A link with shapes and
  no `<inertial>` at all has `inertial: null` and `INERTIAL_UNKNOWN`. A 0 that the source gives is
  a 0. Nothing is `measured` unless a person says so for their own value.
- **Declared defaults.** Where the source leaves out a field that its format defines, the model
  holds the format's value and names the field in `Joint.defaults`: `axis` (URDF: 1 0 0),
  `mimic.multiplier` (1), `mimic.offset` (0).
- **Extensions.** `<gazebo>`, `<transmission>`, `<ros2_control>`, `<material>` and `<sensor>` are
  kept as written in `extensions`; other unknown top-level elements are reported in
  `unsupported` (`URDF_ELEMENT_UNKNOWN`) and kept in the source.

## Feature inventory

| Feature | State in 1.1 | What a target that cannot hold it does |
| --- | --- | --- |
| Kinematic tree: fixed, revolute, continuous, prismatic, floating, planar joints | represented | refuses the joint type in preflight (`joint.<type>`) |
| Coupled joints (URDF `<mimic>`) | represented on the follower joint (`Joint.mimic`) | Webots: refused in strict mode, else an independent joint with a loss report (`joint.mimic`) |
| Closed kinematic chains | **represented from 1.1**: `relations[]` of kind `loop_closure` | every target refuses `kinematic.closed_loop` in strict mode, naming the closing joint. In non-strict mode the loss report names it; the writers built on `rdsa.export.simtree` (MJCF, SDF, USD, Webots, glTF) leave it out of the tree, and the URDF and ROS 2 targets copy the URDF text |
| Joint damping and friction (URDF `<dynamics>`) | represented from 1.1 (`Joint.dynamics`) | not yet mapped by the simulator writers: deferred to the target work of #472. Targets that copy the URDF text keep it |
| Transmissions, `ros2_control` | preserved opaquely (`extensions`) | per target: `extension.transmission`, `extension.ros2_control` |
| Gazebo contact, friction and sensors | preserved opaquely (`extensions`, `<gazebo>`, `<sensor>`) | per target: `extension.gazebo`, `extension.sensor` |
| Gripper actuation (command range, stroke, force) | in the definition's `specifications` and `instances[].specifications`; not on joints | deferred: no target reads actuation yet |
| Materials | `Geometry.material` by name; colours stay in the `<material>` extension | per target: `material` |
| Contact and collision proxies | collision geometry; proxies come from #268 | per target: `geometry.*.collision` |
| `<calibration>`, `<safety_controller>` | not read; kept only in the URDF text | intentionally deferred; a target that writes from the model loses them |

The feature chosen to carry end to end in #471 is the closed chain. Before 1.1, a URDF with a
link that has two parents was reported (`KINEMATIC_LOOP_UNSUPPORTED`), but the model gave no
place to the closing joint: every reader saw a link with two parent joints and picked one of
them by accident of order. Now:

1. `read_urdf` keeps the first joint to a link, in the order of the file, as the tree's, and
   records each later one as `{"id": "loop_closure:<joint>", "kind": "loop_closure", "joint",
   "parent", "child", "tree_joint", "trace"}`. This is the rule
   `rdsa.authoring.explicit.retain_closed_chain` uses for a definition.
2. `ResolvedModel.tree_joints()` gives the tree without the closing joints; `place_frames` and
   `rdsa.export.simtree` use it.
3. `rdsa.targets.features` names the closing joint for `kinematic.closed_loop`, so a refusal says
   `TARGET_FEATURE_UNSUPPORTED` with `entity: "<joint>"` and a loss report lists it.
4. `read_model` refuses a relation that names a link or joint the model does not have
   (`MODEL_RELATION_ENTITY_MISSING`, with the path such as `relations[0].parent`), one that
   disagrees with its joint (`MODEL_RELATION_MISMATCH`) and a repeated id.

## Versions and migration

- **Writers** write `1.1`. Version 1.1 only adds optional keys: `relations`, `Joint.defaults`,
  `Joint.dynamics` and `Inertial.unknown`. Each has an empty default, so a 1.0 document reads as
  it was written and keeps `"version": "1.0"`.
- **Readers** take a document from outside with `rdsa.contracts.model.read_model`, which takes
  every 1.x, refuses another major version (`MODEL_UNSUPPORTED_VERSION`), turns a validation
  error into `MODEL_MALFORMED` diagnostics with paths, and checks the relations.
- **A 1.0 reader of a 1.1 model** cannot hold the new keys. The closing joint is also still in
  `joints`, exactly as 1.0 wrote it, so such a reader sees the model it saw before and still
  finds `KINEMATIC_LOOP_UNSUPPORTED` in `unsupported`. A 2.0 may move the joint out of `joints`.
- **Identities.** `urdf_sha256` and `model_revision` cover every fact the model reads, the closing
  joints, the dynamics and the missing values included. The rerun keys of `rdsa.changes.plan`
  keep the 1.0 value for a link whose inertial has nothing unknown and a joint without
  `<dynamics>`, so stored records still apply; a missing value or a damping changes only the key
  of its own link or joint.
- **Browser.** The web page reads URDF text with `frontend/src/semantics.ts`, never a
  ResolvedModel document, so `semanticsCases.json` did not change.

## Tests

`rdsa/test/test_resolved_model.py`: a document written by 1.0 (committed in
`rdsa/test/fixtures/resolved-model/legacy-1.0.json`) reads with its units, transforms and sources
and gains only empty keys; a missing mass or limit stays unknown; declared defaults are named; an
asymmetric tool point keeps its full pose through JSON; a coupled gripper follows a command of
0.03 m; a loop closure is a relation, round-trips, and is refused by joint; a relation to a
missing entity is refused with its path; identities and rerun keys behave as above.
