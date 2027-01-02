# Building a kinematic chain (#295)

A list of meshes does not make a robot. The chain does: which link hangs on which joint, where each joint
is, and about which axis it moves. RDSA builds it in two ways. Both produce a
[RobotDefinition](robot-definition.md), not a separate format. The code is in
[`rdsa/rdsa/authoring/`](../rdsa/rdsa/authoring), and it needs no ROS.

## Explicit joints

Write the joints as a RobotDefinition: each joint has a `parent` and `child` link, an `origin` (the child
link frame in the parent link frame with the joint at zero) and an `axis` (a unit vector in the child frame),
as in URDF. `validate` refuses a link with two parents, a loop, and a zero or non-unit axis. `readiness`
asks for a missing origin, axis or limit. Each geometry keeps its own `origin` in its link, apart from
the joints.

A **closed chain**, such as a four-bar linkage, gives a link a second parent, and a tree cannot hold
that. `authoring.explicit.retain_closed_chain(document)` moves each joint that closes a loop into
`extensions["rdsa.closed_chain"]` exactly as written, and reports `DEFINITION_CLOSED_CHAIN`. The draft
can then be saved, but every profile that needs the chain keeps asking about it, so a closed chain
never produces a finished arm.

## DH tables

```text
# convention: standard
# length_unit: mm
# angle_unit: deg
joint,type,a,alpha,d,theta,lower,upper,velocity,effort,sign
j1,revolute,300,0,0,0,-170,170,180,50,1
j2,revolute,200,0,0,0,-170,170,180,30,1
```

```python
from rdsa.authoring import dh
from rdsa.contracts.spec import Transform

table, problems = dh.read_csv(text, base=Transform(translation_m=(0, 0, 0), rpy_rad=(0, 0, 0)))
arm, problems = dh.build(table, id="planar")
```

**Declared, never guessed.** The convention (`standard` or `modified`), the length unit (`m`, `mm`, `cm`,
`in`) and the angle unit (`rad`, `deg`) come from `# key: value` lines in the file or from keyword
arguments. If both give one, they must agree. If one is missing, nothing is built
(`DH_MISSING_CONVENTION`, `DH_MISSING_UNIT`). So is a table without `base`, which places DH frame 0 on the
mount, even when it is the identity (`DH_MISSING_BASE`). An empty cell of a, alpha, d or theta is an error.
It is never read as 0.

**Columns.** These are required: `joint` (the id), `type` (`revolute` or `prismatic`), `a`, `alpha`, `d` and
`theta`. These are optional: `lower` and `upper` (of the joint variable q, in the table's units),
`velocity` (per second), `effort` (N m or N, SI) and `sign` (+1 or -1). For a revolute joint, `theta` is the
offset at q = 0. For a prismatic joint, `d` is. `sign` is -1 when positive q turns or slides along -z of
the convention. Values are converted to SI once, when the table is built. The original table stays in
`extensions["rdsa.dh_table"]` and each joint's row in `extensions["rdsa.dh"]`, so a diagnostic can name
the row.

### The two conventions

**Standard** (distal; Denavit and Hartenberg, Spong). Row i holds a_i, alpha_i, d_i and theta_i:

```text
T_i = Rz(theta_i) · Tz(d_i) · Tx(a_i) · Rx(alpha_i)
```

**Modified** (proximal; Craig). Row i holds a_{i-1}, alpha_{i-1}, d_i and theta_i, as Craig's tables print them:

```text
T_i = Rx(alpha_{i-1}) · Tx(a_{i-1}) · Rz(theta_i) · Tz(d_i)
```

### Separating motion from constants

Rz and Tz commute, so `Rz(theta_off + s·q) · Tz(d) = Rz(theta_off) · Tz(d) · Rz(s·q)` for a revolute
joint, and `Rz(theta) · Tz(d_off + s·q) = Rz(theta) · Tz(d_off) · Tz(s·q)` for a prismatic joint. The
constant part becomes the joint's `origin`, and the motion becomes the joint with axis `(0, 0, s)`.

- **Modified:** joint i's origin is `Rx(alpha_{i-1}) Tx(a_{i-1}) Rz(theta_i) Tz(d_i)`, preceded by `base` for
  the first row. The link frame of joint i is DH frame i.
- **Standard:** the joint moves about z_{i-1}, before its own constant part `Tx(a_i) Rx(alpha_i)`. So joint i's
  origin is the constant part of row i-1 (`base` for the first row) times `Rz(theta_i) Tz(d_i)`. The link
  frame of joint i is DH frame i-1 turned by the joint, and DH frame i is a fixed frame on that link at
  `Tx(a_i) Rx(alpha_i)`.

In both conventions, the result has the links `base_link`, `link_1` … `link_n`, the frames `mount`,
`dh_1` … `dh_n` (DH frame k on `link_k`), `flange` (DH frame n) and, with a `tool` transform, `tcp`. Each
origin's provenance is `derived`, with the formula of its row.

## Meshes in assembly coordinates

CAD tools often export each part where it sits in the whole robot at zero. A mesh in those coordinates
needs the inverse of its link's pose at zero as its origin:

```python
from rdsa.authoring.frames import geometry_origin_from_assembly
origin = geometry_origin_from_assembly(arm, "link_2")   # a Transform for links[...].geometry[...].origin
```

You say that the file is in assembly coordinates (or give where its frame is at zero). Nothing guesses it.
With that origin, the mesh sits where the CAD put it at zero and turns about its own joint. The test
checks this with a vertex at a nonzero joint value.

## Checking against references

```python
from rdsa.authoring.frames import Reference, check_references
check_references(arm, [Reference(q={"j1": 1.5708, "j2": -1.5708}, frame="flange",
                                 position=(0.2, 0.3, 0.0))])
```

`frame_pose` and `link_poses` compute forward kinematics in the root link frame (couplings included).
`check_references` compares frames with poses that were computed elsewhere. It returns `pass`, `fail`
(`KINEMATIC_POSE_MISMATCH` with expected, observed and unit), `unknown` when the chain is incomplete, or
`not_run` when no references were given. A reversed joint or a wrong transform order can agree at zero,
so give nonzero configurations too. The tests do: a joint with its sign flipped passes at zero and fails
at q = (0.6, 0.05). This compares the definition with references. Comparing exported runtimes with each
other is the job of `verify.parity` (#252).

## Tests

`rdsa/test/test_dh.py` writes every expected pose out by hand from trigonometry:

- the planar arm of 0.3 m and 0.2 m in both conventions, at five configurations including
  q = (π/2, −π/2), where the tip is at (0.2, 0.3, 0) m;
- a table with a 90° twist that only agrees when read with its own convention;
- a mixed revolute and prismatic table in mm and degrees;
- the flange orientation, couplings, closed chains, and every refusal.

The CSV fixtures are in [`schemas/examples/dh/`](../schemas/examples/dh).

## Grippers and tools (#296)

[`rdsa/rdsa/authoring/gripper.py`](../rdsa/rdsa/authoring/gripper.py) writes tools as RobotDefinitions
with an `end_effector` block. Three templates cover common tools. Any other joint tree, such as a
three-finger hand, is a definition with `end_effector.type: custom`.

| Template | Joints | Command |
|---|---|---|
| `rigid_tool` (suction cup, torch) | none that move | none |
| `parallel_jaws` | two prismatic fingers; the right follows the left | aperture: the gap between the pads, m |
| `angular_jaws` | two revolute fingers on pivots | the angle of one finger from z, rad |

**Frames.** In the palm frame, z points away from the mount along the approach, and the jaws close along y.
`mount` is the root link frame. `tcp` is on the palm. `pad_left` and `pad_right` are `contact` frames on
the fingers. An `adapter` transform (a spacer) adds a root link `adapter` and a fixed joint to the palm, so
the TCP moves by the spacer once.

**Command and finger travel.** A finger's joint value is its travel from closed, never the aperture. The
leader takes `per_finger × (command − closed)`: 0.5 for two jaws that share one aperture, so an 85 mm opening
from a zero gap moves each jaw 42.5 mm. `command_values` refuses a command outside closed and open
(`GRIPPER_COMMAND_OUT_OF_RANGE`, with the joint id). `pad_gap` measures the distance between the pads.

**Axis conventions.** `mirrored`: each finger's axis points away from the other, and the follower's multiplier
is +1. `shared`: both axes point the same way, and the follower's multiplier is −1, with limits mirrored.
Both give the same motion. A finger whose axis is reversed by mistake makes the pads move together, and
the tests catch it.

**Checks.** `definition.validate` refuses coupling cycles, a command on a coupled or fixed joint, states that
set a follower, and unknown contact frames or states. `gripper.check` reports leader limits that differ
from the command's travel (`GRIPPER_INCONSISTENT_TRAVEL`), followers driven outside their limits
(`GRIPPER_COUPLING_LIMITS`) and states outside the limits. `constraints` lists each coupling
(`joint.mimic`) and each retained closed chain (`kinematic.closed_loop`). `unsupported(definition,
support, target)` turns a target's support table into errors (unsupported) and warnings (approximated),
so a closed linkage blocks strict URDF conversion and stays in the source.

**What a tool can do** is in `end_effector.specifications`: `payload_kg` (workpiece capacity),
`grasp_force_n`, `stroke_m` and `actuator`. Each one is unknown until a source gives it. The jaw templates
set the kinematic stroke and nothing else. A coupling of joints says nothing about contact force or
whether a grasp holds. The mass of each link is in its inertial, apart from the capacity.

The browser maps commands the same way (`frontend/src/gripper.ts`, cases in `gripperCases.json`). The
Robot Designer (#301, #302) will show and drag the fingers. Nothing is visible in the app yet.

## Authored components in assemblies (#297)

An approved component joins an assembly the way an imported part of your own does
([local-parts.md](local-parts.md)): one provider, one `local` handle, one store and one join.
Catalog, imported and authored parts can be mixed in one assembly spec.

`rdsa.local.authored.add_component(workspace, component, folder, store, handle)` takes a
component approved for `urdf`, `planning` or `dynamic` (otherwise `TARGET_PROFILE_NOT_MET`).
`folder` is the component's folder in the input workspace, and the mesh paths of the definition
are relative to it.

- Every mesh is read through the workspace. A missing file gives `WORKSPACE_PATH_MISSING` and a
  link out of the workspace gives `WORKSPACE_LINK_ESCAPES`. Nothing is added to the store then.
- The meshes are copied into the store. The part's URDF comes from `rdsa.authoring.emit` with
  the prefix `<id>_`, so two components that both call a link `base_link` do not collide. Mesh
  addresses are `package://rdsa_custom/<id>/<path>`, as for imported parts.
- The `mount` frame of the definition is where the part hangs from its parent. Its `flange` (and
  `tcp`, `contact` and other frames) are frames a child can name in the spec. A frame the
  definition lacks gives `SPEC_MISSING_FRAME` when the assembly is resolved.
- Each use of the handle reads the sources again and compares their SHA-256 with the digests
  taken when the part was added. A mesh changed with the same size and modification time, or an
  edited definition file (`definition_file=`), gives `HANDLE_STALE` and names the file. A handle
  used from another workspace gives `HANDLE_FOREIGN`.
- In the resolved model, each instance record carries `component` (the identity of the approved
  component) and `entities`, which maps every link and joint name back to its authoring id, such
  as `two_link_arm_j1` to `joint:j1`. Joint and inertial traces come from the definition's
  provenance, with `RobotDefinition <id> <identity>` as the source.
- Authored parts are not reported as `LOCAL_PART_EXPANDED_ONLY`: their source is the definition,
  and a xacro macro of them is written by `emit.xacro_macro`.

The tests are in `rdsa/test/test_authored.py`: a fully local arm and two-finger gripper, a local
arm on a catalog pedestal, an unknown handle, a same-size mesh edit, an edited definition, a
missing or escaping mesh, a foreign workspace and a missing frame.

## A package of xacro source (#299)

`export_model` with the target `ros2_description` writes a package of xacro source when every
instance of the assembly is an authored component. `rdsa.authoring.package.files` writes it:

- One macro per component, `urdf/<id>.xacro`, with the params
  `parent *origin prefix:='' mount_prefix:=''`. `mount_prefix` goes after `prefix` in the names
  of the mount link and its joints: an instance with its own prefix, such as none (#581), passes
  `<id>_` there, so that its mount is still `<id>_mount`.
- An entry, `urdf/<assembly>.urdf.xacro`, that uses each macro once per instance with an explicit
  parent link and origin. The entry has the argument `prefix`, which goes before every link and
  joint except `world`. The launch file passes it through, as `prefix:=left_`.
- The definitions' meshes are under `meshes/<id>/`. They come from the copies the store took when
  each component was added.
- `urdf/<assembly>.urdf` is the robot as RDSA expands it, for reference.
- `provenance.json` holds each component's identity, profile and source digests.
- The package also has `package.xml`, `CMakeLists.txt`, `launch/view.launch.py`, the RViz
  configuration and `config/pose.yaml`.

Only ids, safe mesh paths and numbers go into the xacro. Names and titles go only into
`package.xml` (escaped) and the README, so a label such as `${...}` is never evaluated.

The package is refused before anything is written in these cases:

- An assembly with a catalog or imported part gives `TARGET_SOURCE_UNSUPPORTED` when the
  package is written directly, and `TARGET_LOCAL_PARTS` through `export_model`. `urdf_bundle`
  and the simulator and glTF targets carry such parts ([targets.md](targets.md#what-a-target-is-written-from)).
- Frames added to an instance in the spec give `TARGET_SOURCE_UNSUPPORTED`.
- A mesh missing from the store gives `MESH_MISSING`.
- Two different components with one id give `DEFINITION_NAME_COLLISION`.

`check_expansion(expected, actual)` compares two URDFs. It reports a link or joint that only one
of them has, every link pose that differs by more than 1e-12 m at zero joint values, and axes,
limits, mimics and inertials that are not written alike.

### Checked in Jazzy (2026-12-30)

The arm-and-jaws cell of `test_package.py` was built in a fresh `ros:jazzy` container with
`colcon build --parallel-workers 1 --packages-select authored_cell_description`. Then
`xacro ... prefix:=<p>` and `check_urdf` ran on it. `robot_state_publisher` ran with zero joint
states, and TF from `world` was read for every named link and compared with
`rdsa.resolve.link_poses` of the resolved model.

| Prefix | Build | Links in TF | Missing | Worst position error |
|---|---|---|---|---|
| (none) | PASS | 12 | 0 | 6.9e-17 m |
| `left_` | PASS | 12 | 0 | 6.9e-17 m |

These cases have their own unit tests: a deliberately reversed fixed joint (`KINEMATIC_POSE_MISMATCH`), a removed mesh
(`MESH_MISSING`), two uses of one macro under `left_` and `right_` (no collision, and a changed
origin moves only its own links) and labels with quotes and `${...}`. RViz was not opened
(no display), and Humble has not been checked.

## Drafts for agents (#298)

An agent builds a robot definition in small, checked steps and stops on one focused question
when a fact is missing. A draft is a project of #294 ([projects.md](projects.md)) under the
output folder. Each edit batch is one immutable revision. The same operations are in
`rdsa.authoring.drafts` for Python, and they run through `rdsa.api.Client` or MCP.

| Tool | Writes | What it does |
|---|---|---|
| `inspect_geometry` | no | Lists every file under an input folder with its size and SHA-256 |
| `create_draft` | yes | Creates a new, empty draft project |
| `open_draft` | no | Opens the newest valid revision of the draft it names, and only that draft |
| `edit_draft` | yes | Applies one batch of `create`, `set`, `add` and `remove` edits as one revision |
| `draft_questions` | no | Answers `needs_input` with the first open question of a profile and the path to set |
| `finalize_draft` | yes | Approves a component, stores the approval in the project and adds it as a part of your own, which returns a `local` handle |
| `list_approvals` | no | Every stored approval, and whether the newest revision still holds it (#466) |
| `export_draft` | yes | Writes the draft as a new project ZIP for the Robot Designer (#304) |
| `apply_draft_change` | yes | Applies a Robot Designer change file (#304, [designer.md](designer.md)) with its `expected_revision` |
| `propose_collision_proxy`, `apply_collision_proxy`, `discard_collision_proxy` | proposal, then one revision | A collision proxy derived from a mesh, measured and reviewed before it is applied (#268, [collision-proxies.md](collision-proxies.md)) |

Edits name fields by entity paths made of ids, not list positions. For example,
`two_link_arm/links/link1/geometry/body/mesh/unit` and `two_link_arm/joints/j1/axis`. A number
can carry a `unit` such as `mm` or `deg`, which the loader converts once.

- A batch is applied to copies and validated as a whole. If one edit is invalid, none is saved,
  and every reason comes back with its entity path. An incomplete draft can still be saved; only
  `finalize_draft` needs every fact.
- `expected_revision` must be the head. Otherwise the answer is `PROJECT_REVISION_CONFLICT` and
  nothing is written.
- `idempotency_key` makes a retry safe. The same key with the same request returns the first
  revision again (`reused: true`), and the same key with another request is `DRAFT_KEY_REUSED`.
  The keys are kept in the project's append-only evidence.
- Results carry ids, revisions, changed paths and questions. They never carry model contents or
  file bytes.
- A server without an output folder can run `inspect_geometry` but keeps no drafts
  (`WORKSPACE_READ_ONLY`). A new session starts with no handles and opens only the draft it
  names.
- `finalize_draft` fills in no fact. Approval is a call of its own, separate from every edit.
  It reads one revision of the draft for the questions, the approval and the revision it
  reports, so an edit saved meanwhile cannot mix two revisions. Give `expected_revision` to
  approve only the revision you reviewed: another one is `PROJECT_REVISION_CONFLICT`, and no
  handle is made (#449). `draft_questions` takes `expected_revision` too.
- An approval is stored (#466). `finalize_draft` writes an evidence record of kind `approval`
  that names an immutable snapshot: the project id, the revision and its digest, the component's
  identity and profile, the digest of every project asset, and the digest of every mesh file it
  read from the input folder. Its `approval` id is the digest of that snapshot, so the same
  approved content has the same id on any computer; no path of this computer, handle or time
  is part of it. Approving the same content again writes no second record.
- `list_approvals` shows every approval. One is `current` while the newest revision holds the
  same component identity and asset bytes; an edit of that component, its removal or a changed
  asset makes it not current, with `reason` `component_changed`, `component_removed` or
  `asset_changed`. Records are never removed.
- After a restart, `finalize_draft` with `approval: <id>` gives the part of exactly that
  approved revision again, even when newer revisions exist (`current: false` then). It checks
  first that the revision is still kept and has the approved digest, that linked files are
  where and what they were (`PROJECT_ASSET_MISSING` asks for a relink), and that every mesh
  file has the approved bytes (`MESH_CHANGED`). A damaged record is
  `APPROVAL_RECORD_UNREADABLE` and counts as no approval. Projects saved before #466 have no
  records and open as before: nothing in them is approved. An approval records what was
  reviewed; it claims nothing about simulation readiness.
- A path that goes on below a value, such as `arm/joints/j1/name/value` where `name` is text,
  is `DRAFT_INVALID_PATH` for that edit (`edits[<n>]`), and the batch writes nothing (#456).

The tests are in `rdsa/test/test_drafts.py`. They include a real stdio client that creates a
draft, gets the missing-unit question, answers it, finalizes and resolves, and a check that
Python and MCP give the same normalized definition and diagnostics. A recipe's `draft` steps
replay the same calls with `rdsa replay` ([replay.md](replay.md#draft-steps-11), #421).
