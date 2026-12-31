# Geometry ingestion: mesh files, their units and their links (#293)

A millimetre STL beside a metre OBJ, or a COLLADA file whose `<unit>` is applied twice, gives a robot that looks right and
is a thousand times too large or too small. Two files called `tip.stl`, one under `visual/` and one under `collision/`,
are different geometry. `rdsa.geometry` reads a robot's mesh files so that none of this happens silently: it reads, it
measures, it asks, and it writes nothing.

| | Where |
|---|---|
| Decoders: STL (binary and ASCII), OBJ, COLLADA | [`rdsa/rdsa/geometry/decode.py`](../rdsa/rdsa/geometry/decode.py) |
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

## Memory and time

The decoders and measurement are plain Python, with no 3D library to install. On a 200,000-triangle binary STL
(10 MB) in the cloud container (Python 3.13): decoding 0.17 s, measuring 1.2 s, peak memory 363 MiB, of which 53 MiB
before reading. That is about 1.6 KB per triangle, so the default limit of 1 million triangles stays near 1.6 GB.
Catalog meshes are simplified far below that. Reproduce with a strip of triangles written by `struct` and
`resource.getrusage`, as in the PR that added this page.

## Not done here

- Simplification (#268) and portable output (#247) use the inventory; they are not part of it.
- No mesh is converted or written. A tolerant weld, hole filling and inertia from a closed mesh are later work.
- COLLADA skins, morphs, splines and `<lines>` give no triangles; only `triangles`, `polylist` and `polygons` count.
