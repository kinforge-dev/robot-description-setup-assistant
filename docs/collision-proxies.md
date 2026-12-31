# Collision proxies with measured geometry change (#268)

A CAD-heavy part, or a tool of your own, may have no usable collision mesh. RDSA can derive one,
but only when you ask for it. It measures how far the proxy is from the mesh, shows you the
difference, and changes the draft only when you apply the proxy. Nothing here runs during an
export. A collision file that is missing still fails `finalize_draft` and every export.

The steps run in `rdsa.authoring.proxies` and over MCP. They need numpy, which is in
`rdsa/requirements-mcp.txt`.

| Tool | Writes | What it does |
|---|---|---|
| `propose_collision_proxy` | a proposal only | Derives a candidate from a staged copy of one mesh geometry, measures it and writes `proxy.stl`, `overlay.glb` and `proposal.json` under `<project>/outputs/proxies/<id>/`. The draft is not changed |
| `apply_collision_proxy` | one revision | Adds the proxy as an embedded asset under `rdsa-derived/` and makes it the link's collision geometry, from `expected_revision` |
| `discard_collision_proxy` | removes the proposal | The draft is not changed |

## Methods

Each method gives the same bytes for the same input and settings.

- `convex_hull`: the convex hull of the mesh's points (quickhull). Its corners are points of the
  source, written in the source file's own units. MuJoCo and PhysX collide with hulls like this
  one. A hull fills every hollow and gap.
- `vertex_clustering` with `cell_m`: points snap to a grid of `cell_m` from the mesh's lowest
  corner. The points of each cell become their mean, and triangles that collapse are dropped.
  Features smaller than a cell disappear.

## What is measured

Both meshes are placed in the link frame in metres, with the geometry's origin and the file's
unit applied. The mesh needs a known unit, otherwise the answer is `MESH_UNIT_MISSING`.

| Metric | Definition |
|---|---|
| `source_bounds_m`, `proxy_bounds_m`, `bounds_change_m` | Axis-aligned bounds in the link frame, and the largest change of any bound |
| `deviation.hausdorff_m` | The sampled two-sided Hausdorff distance: the largest distance from a point of one surface to the other surface, both ways. Points are every vertex plus `samples` (default 2000) area-weighted points per surface from a seeded generator (seed 268). So it is a lower bound of the exact value, and it tightens as `samples` grows |
| `source_to_proxy_m`, `proxy_to_source_m` | The two directions apart. A large `proxy_to_source_m` means the proxy adds volume, such as a filled gap. A large `source_to_proxy_m` means it loses a feature |
| `rms_m`, `p95_m` | Over all sampled points |
| `contacts` | The largest deviation within `contact_radius_m` (default 10 mm, a reporting choice) of each `contact` frame of the link |
| `source_triangles`, `proxy_triangles`, `open_edges`, `non_manifold_edges` | Counts. An open or non-manifold source gives the warning `PROXY_SOURCE_NOT_CLOSED` |
| `seconds`, `pairs` | The cost: the time taken and the point-to-triangle distances evaluated |

The proposal is flagged when the Hausdorff distance (`PROXY_TOLERANCE_EXCEEDED`), a bound
(`PROXY_BOUNDS_CHANGED`) or a contact region (`PROXY_CONTACT_CHANGED`) is beyond `tolerance_m`.
`apply_collision_proxy` refuses a flagged proposal unless `accept_exceeding` is true. When it
is, the trace records that the tolerance was exceeded and accepted.

## Review

`overlay.glb` holds the source mesh in translucent grey and the proxy with each vertex coloured
by its distance to the source: green within half the tolerance, yellow within it, red beyond.
A hull's corners lie on the source, so up to 400 sampled points of the proxy that are beyond the
tolerance are drawn as small red cubes, farthest first. Contact frames are small blue cubes. It is +Y up like every glTF (docs/gltf.md).

## Apply

- A `visual` or `both` source keeps its mesh for drawing (a `both` source becomes `visual`), and
  the link gets a `collision` geometry `<id>_proxy` with the same origin and unit. If the link
  already has another collision geometry, the proposal's `mapping.warning` says that both would
  collide.
- A `collision` source keeps its id and points at the proxy instead.
- The provenance of the new collision geometry, `links.<link>.geometry.<id>`, is `derived`. Its
  `source` is the source path and SHA-256, its `formula` is the method and settings, and its
  `note` holds the proxy's SHA-256, the measured deviation and the tolerance. No mass, centre of
  mass or inertia is derived, and the proxy is never called a certified collision model.
- The source file and its digest do not change. A proposal whose geometry changed is
  `PROXY_STALE`, an edited `proxy.stl` is `PROXY_FILE_CHANGED`, and an old `expected_revision`
  is `PROJECT_REVISION_CONFLICT`. Nothing is written in each case.

`finalize_draft` reads `rdsa-derived/` meshes from the project, not from the input folder. A
ROS 2 package of the component copies the proxy beside the other meshes, and its
`provenance.json` lists each derived geometry. `verify_artifact` adds the check
`derived_geometry`. It is not required, so it does not decide the overall result. It names each
derived geometry, its role and its provenance, and it fails if a derived file in the package
has other bytes than the measured one.

The tests (`rdsa/test/test_proxies.py`) use a box, a thin-walled U channel whose hull fills a
56 mm gap (28 mm measured, flagged), a turned and offset box in millimetres, and a tool whose
visual shell and collision pad have different names and offsets. They also run the whole MCP
path into a package and its verifier.
