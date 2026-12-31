# Geometry ingestion: mesh files, their units and their links (#293)

A millimetre STL beside a metre OBJ, or a COLLADA file whose `<unit>` is applied twice, gives a robot that looks right and
is a thousand times too large or too small. Two files called `tip.stl`, one under `visual/` and one under `collision/`,
are different geometry. `rdsa.geometry` reads a robot's mesh files so that none of this happens silently: it reads, it
measures, it asks, and it writes nothing.

| | Where |
|---|---|
| Decoders: STL (binary and ASCII), OBJ, COLLADA, glTF and GLB, PLY | [`rdsa/rdsa/geometry/decode.py`](../rdsa/rdsa/geometry/decode.py), `gltf.py`, `ply.py` |
| Formats and what each allows | [`rdsa/rdsa/geometry/formats.py`](../rdsa/rdsa/geometry/formats.py) |
| Box, triangles, bodies, watertightness | [`rdsa/rdsa/geometry/measure.py`](../rdsa/rdsa/geometry/measure.py) |
| Asset inventory, units, up axes, link frames | [`rdsa/rdsa/geometry/ingest.py`](../rdsa/rdsa/geometry/ingest.py) |
| Browser twin (the part form) | [`frontend/src/geometryIngest.ts`](../frontend/src/geometryIngest.ts) |
| Fixtures with known corners | [`rdsa/test/fixtures/geometry/`](../rdsa/test/fixtures/geometry) |
| Shared cases | `frontend/src/__tests__/geometryCases.json`, written by `rdsa/test/test_geometry.py` |

```python
from rdsa.contracts import definition as D
from rdsa.geometry import inventory, world_origin
from rdsa.workspace import Workspace

arm, _ = D.load_file("my_arm/arm.yaml")
found = inventory(Workspace("my_arm", "out"), definition=arm, definition_path="arm.yaml")
found.digest                                   # sha256 of every file's path, size and sha256
found.asset("meshes/visual/tip.stl")           # size, sha256, media type, uses, roles, references, measurement
found.binding("tip", "look").normalization     # unit, metres per unit, export scale, bounds in metres
[d.code for d in found.diagnostics]            # MESH_UNIT_MISSING, MESH_REFERENCE_MISSING, ...
world_origin(arm, "link_3")                    # geometry origin of a mesh drawn in whole-robot CAD coordinates
```

## Rules

**Read only.** `inventory` reads files under the workspace's input root ([workspace.md](workspace.md)) and writes
nothing, in either root. A symlink that leads out is listed (`WORKSPACE_LINK_ESCAPES`) and not read. A file larger than
`Limits.max_file_bytes`, a mesh with more than 1 million triangles (`max_triangles`) and a folder over the file or byte
limits are refused before or while reading. COLLADA is XML from an unknown source and is parsed with no DTD and no
entities. Reading checks the run's stop event and ends with `JOB_CANCELLED` when its caller gives up.

**Nothing is fetched.** A URL (`http:`, `https:`, `file:`), an absolute path or a path that climbs out of the input root,
in an OBJ `mtllib`, an MTL `map_Kd`, a COLLADA image or `instance_*` URL, or a definition's mesh path, is reported as
`MESH_EXTERNAL_REFERENCE` (category `policy`) and never opened.

**Exact paths.** A file is known by its full relative path and its sha256. A definition's mesh path is relative to the
definition file and must name the file exactly. A missing one is `MESH_FILE_MISSING`, with files of the same name in
`expected`: offered, never used in its place. A visual mesh in a `collision/` folder (or the other way round) is a
warning, `MESH_ROLE_FOLDER_MISMATCH`.

**Sidecars are scoped.** An OBJ's material library and an MTL's or COLLADA file's textures are followed to files of the
workspace. A missing one is a warning, `MESH_REFERENCE_MISSING`, on the file that names it, with the missing name in
`path` and `material`, `texture` or `geometry` in `role`.

**Observations, not repairs.** Each mesh gets a `Measurement` in its file's numbers: triangles, distinct points, box,
coordinates that are not finite, triangles without area, bodies (triangles joined by shared points), open edges and
watertightness (`pass` when every edge has two triangles of opposite direction). Points are equal only when every
number is; welding with a tolerance would be a guess. A repair is only suggested in `next_action`.

## Units, once

| File | Unit given | Result | URDF `<mesh scale>` (`export_scale`) |
|---|---|---|---|
| STL, OBJ | none | `MESH_UNIT_MISSING`, no size | none |
| STL, OBJ | `mm` | 0.001 m per unit | 0.001 |
| DAE with `<unit meter="0.001">` | none or `mm` | 0.001 m per unit, from the file | 1: RViz and the browser apply `<unit>` |
| DAE with `<unit meter="0.001">` | `m` | `MESH_UNIT_CONFLICT`, no size | none |
| DAE without `<unit>` | none | `MESH_UNIT_MISSING` | none |
| DAE without `<unit>` | `cm` | 0.01 m per unit | 0.01 |

The units are those of `RobotDefinition` (`m`, `mm`, `cm`, `in`); `readiness` already asks `DEFINITION_MISSING_UNIT`
for a mesh without one. The three fixtures, a 100 mm STL, a 0.1 m OBJ and a DAE with `meter="0.001"` whose points run
from -50 to 50 and whose node moves them by 50, all give the eight corners of a cube from 0 to 0.1 m.

The packages written from approved definitions (`rdsa.authoring.package` and the authored parts of
`rdsa.local.authored`) follow the same column (#422). They read each mesh when the part is added and use
`ingest.export_scale`, so a DAE that states its `<unit>` gets no `scale`, and a DAE whose `<unit>` disagrees
with the definition's `mesh.unit` is refused with `MESH_UNIT_CONFLICT`. Checked against both loaders with
the same 200 mm file: assimp 5.3.1 (`assimp info`, the library RViz uses) and three.js's `ColladaLoader`
(`frontend/src/__tests__/colladaUnit.test.ts`) apply `<unit meter="0.001">` themselves and give 0.2 m.

## Up axis

A COLLADA file says its up axis. `Z_UP` is used as it is. Any other, or none (COLLADA then means `Y_UP`), is the
question `MESH_UP_AXIS_UNCONFIRMED` until the caller answers `as_authored` (keep the file's x, y, z) or `z_up` (turn the
file's up axis to +z: `Y_UP` by +90° about x, `X_UP` by -90° about y). The turn is returned in `up_axis_turn_rpy` for
the geometry origin; the file is not rewritten. The browser's 3D view, like urdf-loader, shows a COLLADA file as
authored (it drops three.js's own Z_UP turn), so the part form says so and the user turns the mesh. What RViz does with
a non-Z_UP file is not checked here.

## Link frames and whole-robot CAD

A geometry `origin` places a mesh in its link. Meshes drawn per link need the identity. Meshes exported in the common
coordinates of the whole robot need the inverse of their link's placement at the reference pose (every joint at zero):
`world_origin(definition, link)` computes it from the joint origins, and fails with `DEFINITION_MISSING_ORIGIN` if the
chain has an unknown one. `link_points(..., frame="root")` gives a bound mesh's points in the root link; the tests check
that a link-local mesh and its world-space twin give the same points to 1e-12 m, in both frames.

## Mass properties from a closed mesh (#307)

[`rdsa/rdsa/geometry/mass.py`](../rdsa/rdsa/geometry/mass.py) estimates volume, mass, centre of mass and the full
inertia tensor of a mesh, in SI. It does this only when asked (`opt_in=True`), and only for a mesh that encloses a volume.

```python
from rdsa.geometry import decode
from rdsa.geometry.mass import apply_to_model, estimate, for_definition

mesh = decode(path, "meshes/finger.stl")
est = estimate(mesh, "meshes/finger.stl", sha256, 0.001, opt_in=True,
               density_kg_m3=2700, density_source="6061 aluminium, solid")   # or mass_kg=0.042
est.mass_kg, est.com_m, est.inertia        # kg; m in the mesh frame; kg m^2 about the COM, mesh axes
model = apply_to_model(model, "finger_left", est, geometry_origin)          # kept as an override
value, provenance = for_definition(est, "finger_left", geometry_origin)     # for a RobotDefinition draft
```

**Method.** The welded mesh is split into signed tetrahedra from a point of each body (the mean of its vertices), and their
volumes, first moments and covariances are summed (divergence theorem). This is exact for the polyhedron the triangles bound.
Integrating about the body itself instead of the file's origin keeps the digits of a part drawn far from it, as a whole-robot
CAD export is. The tensor about the centre of mass is `trace(C) E - C`, with `C` the covariance about the centre.

**Refused, never guessed** (all `MASS_*`, category `input` or `artifact`):

| Code | When |
|---|---|
| `MASS_ESTIMATE_NOT_ALLOWED` | not asked for |
| `MASS_UNIT_MISSING` | the mesh's unit is unknown ([units](#units-once)) |
| `MASS_MESH_NOT_CLOSED` | an edge is not shared by exactly two triangles of opposite direction: no defensible volume |
| `MASS_VOLUME_ZERO` | a body encloses no volume |
| `MASS_BODIES_AMBIGUOUS` | several bodies, and the caller has not said `union` or `separate` |
| `MASS_BODIES_OVERLAP`, `MASS_BODIES_NESTED` | separate bodies whose boxes overlap, or an inward body inside an outward one (a cavity) |
| `MASS_INPUT_MISSING`, `MASS_INPUT_INVALID`, `MASS_DENSITY_INVALID`, `MASS_DENSITY_SOURCE` | no mass and no density, a mass that is not positive, a density without its source |
| `MASS_OVERRIDE_EXISTS` | `apply_to_model` on a link that already has a user's or measured value, without `replace=True` |
| `INERTIAL_*` (#251) | the result fails the checks of `rules.physical`: the estimate is refused as a whole |

A mesh whose faces all point inward is the same solid. Its integrals are negated back, and the warning `MASS_WINDING_INWARD` says so.

**Bodies.** `union` is one solid with one mass, shared by volume. `separate` is one mass per body (in the order of their
first triangles). Both combine the bodies with the parallel-axis theorem, `I = sum(I_i + m_i (|d_i|^2 E - d_i d_i^T))`.

**What the estimate says about itself.** Algorithm and version, mesh path and SHA-256, metres per unit, body mode, mass or
density and its source, volume, the frame (mesh axes after the unit and any up-axis turn), the caveats (uniform density;
cavities and undrawn parts are not modelled; tessellation error), and `recompute_when`. `stale(est, sha256, unit)` gives
`MASS_ESTIMATE_STALE` when the mesh or its unit changed. As a model value its `Trace` is `estimated`, with all of this in
`source`, `formula` and `note`.

**Into the link.** `in_link` and `inertial` use the geometry origin: `COM' = R COM + t` and `I' = R I R^T`. The result is
the link's `override`: the source's or supplier's value stays where it was. #251's checks (`rules.physical.effective`)
judge the override. No exporter writes overrides into its files yet: that is for #299 and the simulator targets. `for_definition` gives the `inertial` and three provenance entries for a RobotDefinition.
Choosing between it and a measured value is the user's step.

**Precision.** Tests compare against textbook solids, not the mesh code. A 10 g, 10 mm cube gives 1.6667e-7 kg m^2 per
diagonal to 1e-12 relative. An off-centre box turned by (0.3, -0.5, 1.1) rad matches `R I R^T` in every term, the products
of inertia included, to 1e-12 kg m^2. Metres and millimetres agree to 1e-9. Doubling the size at a fixed density multiplies
the mass by 8 and the tensor by 32.

## Memory and time

The decoders and measurement are plain Python, with no 3D library to install. On a 200,000-triangle binary STL
(10 MB) in the cloud container (Python 3.13): decoding 0.17 s, measuring 1.2 s, peak memory 363 MiB, of which 53 MiB
before reading. That is about 1.6 KB per triangle, so the default limit of 1 million triangles stays near 1.6 GB.
Catalog meshes are simplified far below that. Reproduce with a strip of triangles written by `struct` and
`resource.getrusage`, as in the PR that added this page.

## STEP assemblies (#308)

A CAD assembly places one finger twice. Flattened into one mesh, the robot loses which bodies move together and that the
two fingers are the same part. `rdsa.geometry.step` reads a STEP file into its definitions and placements, without
making a joint.

```python
from rdsa.geometry import step
from rdsa.workspace import Workspace

step.support()                                     # each format and whether this computer reads it; imports no kernel
work = Workspace("cad", "out")
result, meshes = step.import_step(work, "gripper.step", step.Tessellation(linear_m=0.0005, angular_rad=0.5))
[(o.path, o.name, o.definition) for o in result.occurrences]  # finger_left and finger_right share 0:1:1:4
step.placed_points(result, meshes, "0:1:1:1/0:1:1:1:1/0:1:1:2:3")  # that finger's points in the root frame, m
step.candidates(result, group=["0:1:1:1/0:1:1:1:1"])  # rigid candidates; the gripper as one, on request
step.export_meshes(work, "gripper", result, meshes)   # meshes/<definition>.stl in metres and import.json
step.stale(step.load(step.save(result)), work)       # None, or STEP_SOURCE_CHANGED once the file changed
```

- **Definitions and occurrences.** A definition is a reusable shape: its name, part or assembly, colour, box in metres,
  and for a part one display mesh in its own frame. An occurrence is one placement, with its local and world 4x4
  matrix. Its key is the chain of XCAF component entries (`0:1:1:1/0:1:1:1:1/0:1:1:2:3`), which stays unique when two
  components have the same name. A mesh is stored once per definition and placed by the matrix, so no placement or
  scale is applied twice.
- **Units once.** OpenCascade converts the file's unit to metres while reading; `file_units` records which unit the
  file declared (`millimetre` for the fixture). Nothing scales the result again.
- **Rigid candidates only.** Every part occurrence is a candidate rigid body. `candidates(group=[...])` merges a fixed
  subassembly into one candidate when the engineer asks. Joints, axes and limits come from the engineer (#292).
- **Deterministic meshes.** The chordal (`linear_m`) and angular deflection are part of the result, with the STEP
  file's sha256 and size. The same file and settings give the same triangles; `save` and `load` keep all of it.
- **Reader check.** An installed OCP is not enough: the first `get_capabilities` or import runs the worker with
  `--probe`, which makes exactly the imports a read makes, and keeps the answer per interpreter and OCP install.
  A binding that cannot run them (such as `cadquery-ocp` 7.8.1.1.post1) is shown as unavailable with the import error
  and the supported install, and imports are refused with `STEP_READER_INCOMPATIBLE` or `IGES_READER_INCOMPATIBLE`
  before the user's file is read (#459).
- **Refusals.** `STEP_READER_UNAVAILABLE`, `STEP_READER_INCOMPATIBLE`, `STEP_TOO_LARGE`, `STEP_NOT_STEP`, `STEP_EXTERNAL_REFERENCE` (a file that
  names other files is refused before the kernel starts; nothing is fetched), `STEP_UNREADABLE`,
  `STEP_WORKER_FAILED`, `STEP_GROUP_INVALID`, `STEP_OCCURRENCE_NOT_FOUND`, `JOB_TIMEOUT` and `JOB_CANCELLED`.

### The reader runs in a worker

The kernel never loads in RDSA's process. `import_step` copies the file into a private temporary folder and starts
[`step_worker.py`](../rdsa/rdsa/geometry/step_worker.py) with `python -I` in its own process group, with an address-space
limit (3 GiB by default), a time limit (300 s), a minimal environment and stderr to a file. On time-out or cancellation
the whole group is killed and the folder removed. The workspace is only read; `export_meshes` is the one call that
writes, under the output root.

### Choosing the kernel

| | OpenCascade via `cadquery-ocp-novtk` 8.0.1.2 (chosen) | `cadquery-ocp` (with VTK) | FreeCAD, Gmsh, commercial SDKs |
|---|---|---|---|
| Licence | Apache-2.0 bindings, LGPL-2.1 OpenCascade with its exception | same, plus VTK (BSD) | LGPL or GPL; commercial terms |
| Install | `pip install -r rdsa/requirements-step.txt`, 49-78 MB wheel, about 410 MB installed | about 640 MB more for VTK | system packages or a licence |
| Platforms | Python 3.11-3.14; Linux x86-64 and aarch64 (glibc 2.28), macOS x86-64 and arm64, Windows x86-64 | same | varies |
| Output | same triangles for the same file and deflection | same | not checked |

On Linux the wheel links `libgl1` and `libx11-6` (`apt install libgl1 libx11-6` in a bare container). ROS 2 Humble's
Python 3.10 has no wheel, so there `support()` reports STEP and IGES as unavailable and everything else works. CI runs the
whole suite without the reader, then installs it and runs `rdsa/test/test_step.py` and `test_formats.py` on Jazzy.

Measured in the cloud container (Linux 6.18, Python 3.13): importing the 35 KB fixture takes 0.8 s, almost all of it
the worker starting the kernel, and the worker peaks at 266 MiB. The fixture is
[`rdsa/test/fixtures/cad/gripper.step`](../rdsa/test/fixtures/cad/gripper.step), written by `make_gripper_step.py` beside
it: a tool assembly placing a gripper at (100, 20, 50) mm turned 90 degrees about z, holding a palm and one finger
definition placed twice with different offsets and turns.

## glTF, PLY, IGES and what each format allows (#310)

A file name does not say whether a file holds a surface, a solid, a unit or a part hierarchy.
[`rdsa/rdsa/geometry/formats.py`](../rdsa/rdsa/geometry/formats.py) lists each format with what RDSA does for each
operation. `formats.readers()` gives the same table with whether its reader works on this computer, without importing a
CAD kernel, and `get_capabilities` returns it as `geometry`. The tests in
[`rdsa/test/test_formats.py`](../rdsa/test/test_formats.py) check the rows that a fixture can show.

| Format | preview | surface_mesh | volume | units | up_axis | materials | hierarchy |
|---|---|---|---|---|---|---|---|
| stl (.stl) | yes: triangles | yes: triangles | partial: only when the mesh is closed and the user opts in (#307) | no: the format says no unit: the user is asked | no: the format says no up axis: read as authored | no: STL has none | no: one mesh, no parts |
| obj (.obj) | yes: triangles | yes: triangles; polygons split into fans | partial: only when the mesh is closed and the user opts in (#307) | no: the format says no unit: the user is asked | no: the format says no up axis: read as authored | partial: material libraries and textures are recorded, not applied | no: objects and groups are merged into one mesh |
| dae (.dae) | yes: triangles | yes: triangles | partial: only when the mesh is closed and the user opts in (#307) | yes: <unit meter>, applied once | yes: <up_axis>; the user chooses as_authored or z_up | partial: images are recorded, not applied | partial: node transforms and instances are applied, then flattened |
| gltf (.gltf, .glb) | yes: triangles | yes: triangles | partial: only when closed; a mirrored instance is re-wound so its normals point out | yes: metres, by the glTF specification | yes: +Y up by the specification; the user chooses as_authored or z_up | partial: images are recorded, not applied | partial: node transforms and instances are applied, then flattened; compressed geometry and GPU instancing are refused |
| ply (.ply) | yes: triangles, or points for a file without faces | partial: only when the file has faces; points are never meshed | partial: only closed faces; never a point cloud | no: the format says no unit: the user is asked | no: the format says no up axis: read as authored | no: colours and normals are dropped | no: one mesh, no parts |
| step (.step, .stp) | yes: tessellated with recorded tolerances | yes: one display mesh per part definition | partial: parts whose topology is a closed solid, from the tessellation | yes: the file's unit, converted to metres once | no: CAD has no up axis: read as authored | partial: surface colours | yes: definitions and placed occurrences (#308) |
| iges (.igs, .iges) | yes: tessellated with recorded tolerances | yes: one mesh per top-level shape | partial: only shapes with a closed solid; open surfaces are refused | yes: the global section's unit, converted to metres once | no: CAD has no up axis: read as authored | partial: surface colours when the file has them | no: each top-level shape is one part; no assembly is mapped |

Native CAD files (SLDPRT, SLDASM, IPT, IAM, CATPart, CATProduct, PRT, ASM, F3D, X_T, SAT) are not read: their formats
belong to their vendors. Export STEP, or use the connector contract below.

- **glTF and GLB** ([`gltf.py`](../rdsa/rdsa/geometry/gltf.py), no dependency). Metres and +Y up by the specification,
  so no unit is asked, and the up axis is asked as for COLLADA (`as_authored`, or `z_up`, which turns +Y to +Z and the
  glTF front, +Z, to -Y). Node matrices or translation, rotation and scale are applied. A mesh placed by several nodes
  gives one copy per node (`instances` counts the extra ones). A placement with a negative determinant mirrors the mesh;
  its triangles are reversed so their normals still point out, `mirrored` counts it, and `MESH_MIRRORED_PLACEMENT` says
  so. Buffers come from the GLB itself, a `data:` URI or a file under the input root; a URL gives
  `MESH_EXTERNAL_REFERENCE`, a missing file `MESH_REFERENCE_MISSING`, a path out of the input folder
  `WORKSPACE_LINK_ESCAPES`. Draco or meshopt compression, quantized positions, GPU instancing and sparse accessors give
  `MESH_FEATURE_UNSUPPORTED`; skins, animations, morph targets and line primitives are named in `dropped`
  (`MESH_FEATURES_DROPPED`).
- **PLY** ([`ply.py`](../rdsa/rdsa/geometry/ply.py), ASCII and binary). Faces become triangles. A file with vertices
  and no faces is a point cloud: `primitive` is `points`, it can be shown as points (`normalize` gives them in metres),
  `measure` does not call it open (`watertight` is `not_run`, `MESH_POINTS_ONLY`), and a mass estimate is refused with
  `MASS_POINTS_ONLY`. Nothing turns a scan into a surface or a solid. Colours and normals are dropped and named.
- **IGES** (`step.import_iges`, the optional reader, the same isolated worker as STEP). Each top-level shape is one part
  with its topology: solids, shells, open shells and faces. An open surface has no solid, so no volume is computed from
  it. The unit comes from the global section (`file_units`, such as `MM`) and OpenCascade converts it to metres once. A
  file with an External Reference entity (type 416) is refused (`IGES_EXTERNAL_REFERENCE`) before the kernel starts.
- **Renamed files.** The inventory reads the first bytes of each mesh. A GLB named `.stl` gives `MESH_FORMAT_MISMATCH`
  and is not decoded.

### A connector contract for CAD exporters

[`rdsa/rdsa/geometry/connector.py`](../rdsa/rdsa/geometry/connector.py) defines `rdsa.cad-exchange` 1.0, a JSON file a
plug-in inside a CAD tool can write beside the meshes it exported: definitions (a mesh file and its unit), occurrences
(the tool's own stable ids, parent, 4x4 placement in metres) and optional mates (kind, the two occurrences, axis).
`check()` reports duplicate or unknown ids, cycles, placements that scale, shear or mirror, and axes of zero length.
`to_import()` gives the same `StepImport` as a STEP file, so `step.candidates` applies. A mate is evidence for an
engineer to confirm (#309); it never becomes a joint here.

### Fixtures

[`rdsa/test/fixtures/formats/`](../rdsa/test/fixtures/formats) holds owned files written by `make_formats.py` there
(the IGES ones with `--iges`, which needs OCP; the timestamp is fixed so the bytes do not change): a 0.1 x 0.2 x 0.3 m
box as glTF with a separate buffer, as GLB and with a `data:` buffer, placed twice under a node turned 90 degrees about
+Y, once mirrored; a glTF whose buffer is missing, one that names a URL and one that requires Draco; the box in
millimetres as a binary PLY with faces and as an ASCII point cloud; a closed IGES box and an open IGES face. The tests
copy the folder to two places and check that both give the same digest, measurements and diagnostics.

## Joint-axis and mounting suggestions (#309)

`rdsa.geometry.axes` proposes where two parts could turn or be fastened, and says when it has no
evidence. It never makes a joint by itself: a candidate is evidence beside the robot, and only
`confirm()` (Python) or Accept in the Designer turns it into a joint, with the engineer's answers.

**Evidence.** A STEP or IGES file gives analytic faces from the reader worker (cylinders with their
axis, radius, extent and arc; planes with their normal, centre and area), so no fit is needed. A
mesh is welded, split into smooth regions, and each region is fitted: a plane, or a cylinder (axis
from the normals, circle by least squares). A fit is kept only if its RMS residual is under
`fit_residual_m` (0.5 mm) and it turns at least `min_arc_rad` (90°) round its axis. A bore is a
surface that faces its own axis.

**Candidates.** Cylinders of two bodies whose axes agree within `angle_rad` (1°) and `offset_m`
(0.5 mm) form one axis. Each candidate lists the source feature ids, the angle and offset between
them, the length along the axis with evidence, and its parent options; it never picks the parent.

| What the parts show | Candidate | Status |
| --- | --- | --- |
| One shared axis between two bodies (hinge, pin) | `revolute` | `suggested` |
| The same axis shared by three or more bodies (separate pin) | one `revolute` per pair | `needs_selection`, with `alternatives` |
| More than one shared axis between the same two bodies (bolt circle) | `fixed` | `fixed_evidence`: only a fixed joint follows |
| Coplanar faces with opposite normals | `mount` | `suggested`, fixed only |
| One body, no cylinder, or no axis two bodies share | none | `AXIS_NO_EVIDENCE` with the reason and the manual path |

**Ids.** A candidate id is a digest of the bodies' geometry, the features and the algorithm. New
geometry gives new ids: `stale()` reports `AXIS_CANDIDATE_STALE` for the old ones, and
`confirm()` refuses them.

**Confirmation.** `confirm()` needs the joint type, parent, child, the sign of the direction, that
the imported pose is the zero, and both limits of a revolute joint (`AXIS_CONFIRMATION_INCOMPLETE`
lists what is missing). It refuses a moving joint from fixed or mounting evidence, a parent and
child that are not the candidate's bodies, and another zero (`AXIS_CONFIRMATION_INVALID`). Effort
and velocity stay unknown. The joint keeps the candidate and features under the extension
`rdsa.axis_evidence`.

**Preview.** `preview(candidate, angle, sign)` gives the 4x4 that turns the child about the axis.
It changes nothing and refuses a candidate that does not move (`AXIS_NOT_MOVABLE`).

**MCP.** `suggest_joint_axes` (reads only) takes meshes (`[{body, path, unit}]`, the same unit
questions as the inventory) or a STEP/IGES file, optional tolerances and an optional preview of
one candidate, and returns the suggestions and the preview matrix.

**Designer.** In a joint's inspector, *Axis suggestions* opens that JSON. It lists the candidates
between the joint's parent and child, draws each as a dashed line in the 3D view (orange: turning,
blue: fixed), shows the child turned to a test angle without changing the definition, flips the
direction, rejects (no line, no change; *Show again* brings it back) and accepts with the engineer's
type, parent, zero and limits. Accept is one history step, so Undo takes it back whole. It puts the
joint origin on the axis and re-expresses the child's geometry, centre of mass, frames and child
joints, so nothing the child carries moves. `frontend/src/axisCandidates.ts` is the browser's copy
of the preview and confirmation rules; `rdsa/test/test_axes.py` writes
`frontend/src/__tests__/axisCases.json` with `RDSA_WRITE_CASES=1`.

### Fixtures and results

`rdsa/test/axis_shapes.py` builds the shapes from numbers, so every expected axis is known.

| Shape | Expected | Result |
| --- | --- | --- |
| Hinge: bracket with two bores, arm with a pin, axis (1, 2, 2)/3 | one revolute axis | found; noise 0 mm: 0° and 0 mm off |
| Hinge, 0.02 mm vertex noise | the same axis | 0.0039° and 0.0015 mm off, fit residual 0.012 mm |
| Pinned: a separate pin through two links | a choice | 3 candidates, each `needs_selection` |
| Bolted plates: 4 holes on a 30 mm circle | not a joint | `fixed_evidence` and a mounting face; no revolute |
| Fused: the hinge as one mesh | abstain | `AXIS_NO_EVIDENCE` (one body) |
| Two balls | abstain | `AXIS_NO_EVIDENCE` (no cylindrical surface) |
| Two cubes side by side | abstain from an axis | a mounting face only |
| STEP hinge from the OCP kernel (optional reader) | analytic axis | found from CAD faces, no fit |

No false positive: no shape without a turning pair gave a revolute candidate.

## Not done here

- Simplification (#268) and portable output (#247) use the inventory; they are not part of it.
- No mesh is converted or written. A tolerant weld and hole filling are later work.
- COLLADA skins, morphs, splines and `<lines>` give no triangles; only `triangles`, `polylist` and `polygons` count.
- The browser's part form still takes STL, OBJ and DAE only; glTF, PLY and IGES are read by the Python service and MCP.
- A glTF or PLY file is read for analysis. Whether RViz or a simulator loads it as a URDF mesh is not checked here:
  export STL or DAE for a description package.
- Axis suggestions (#309) cover cylinders and planes. Cones, spheres, splines and slots are not
  fitted, and a prismatic joint is never suggested. The browser does not fit: it opens the JSON of
  `suggest_joint_axes`. Only the imported pose can be the zero of an accepted joint.
