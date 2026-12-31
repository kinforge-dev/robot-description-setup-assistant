# Workcell scenes (#263)

A scene places several robot instances, fixtures, sensor frames and task poses in one world
frame. It is the contract under the workcell designer (#328, [workcell.md](workcell.md)) and the
`compose_scene` MCP tool.
Schema: [schemas/scene-1.schema.json](../schemas/scene-1.schema.json). Examples:
[two-arm-cell.json](../schemas/examples/scene/two-arm-cell.json) and
[palletizing-station.json](../schemas/examples/scene/palletizing-station.json).

```mermaid
flowchart TD
    W["world"] --> LP["left_pedestal (fixture)"]
    W --> RP["right_pedestal (fixture)"]
    W --> T["table (fixture)"]
    LP -- top --> L["left (robot, prefix left_)"]
    RP -- top --> R["right (robot, prefix right_)"]
    T -- top --> C["camera (sensor)"]
    T -- slot_1 --> P["pick (target)"]
```

## The file

```json
{"schema": "rdsa.scene", "version": "1.0", "id": "two_arm_cell",
 "units": {"length": "m", "angle": "rad"},
 "entities": [
   {"kind": "fixture", "id": "left_pedestal", "role": "pedestal", "parent": null,
    "transform": {"translation_m": [0, 0.6, 0], "rpy_rad": [0, 0, 0]},
    "shape": {"type": "box", "size_m": [0.3, 0.3, 0.5]}, "locked": true},
   {"kind": "robot", "id": "left", "parent": {"entity": "left_pedestal", "frame": "top"},
    "transform": {"translation_m": [0, 0, 0], "rpy_rad": [0, 0, 0]},
    "assembly": {"schema": "rdsa.assembly-spec", "version": "1.0", "instances": ["..."]},
    "prefix": "left_", "namespace": "left"}
 ]}
```

- Every entity has an `id` that is unique in the scene, a `parent` (`null` for world, or an
  entity and one of its frames) and a `transform` in that frame. The transform is
  AssemblySpec's: metres, and roll, pitch, yaw in radians about fixed X, Y, Z (URDF). Nothing
  is placed by default: a zero transform is written out.
- `units` says `m` and `rad`. Anything else is refused (`SCENE_INVALID_UNIT`): an editor that
  shows millimetres and degrees converts before it writes.
- Kinds:

| Kind | Holds | Frames a child can use |
|---|---|---|
| `group` | A station. Duplicating it copies everything under it. | `origin` |
| `robot` | An AssemblySpec (catalog or local parts), its TF `prefix`, ROS `namespace` and home `joints` | `origin` only: nothing on moving links in 1.0 |
| `fixture` | `role` (conveyor, pallet, table, fence, pedestal, other); a parametric `shape` (box or cylinder, origin at the centre of its bottom face) or the user's `mesh` (file name, sha256, scale to m); `locked`; named `frames` | `origin`, `top` (derived from the shape's height) and the named frames |
| `sensor` | `sensor` (a label) and where its `extrinsics` come from: measured, calibrated, cad, user_supplied or unknown | `origin` |
| `target` | A task pose, such as a pick or a place | `origin` |

## Names

- TF frame of an entity: its id; of its other frames: `<id>_<frame>`, such as `table_top`.
- A robot's links and joints keep their own names after its `prefix`: `left_shoulder_link`.
  Mimic joints and materials are renamed with them. Prefixes and namespaces are unique in a
  scene; one prefix that starts another (`left_`, `left_b_`) is a warning, and a name that two
  entities would make is `SCENE_NAME_COLLISION`.
- Duplicating station `station_a` as `station_b` renames `station_a_conveyor` to
  `station_b_conveyor` and other ids to `station_b_<id>`; prefixes and namespaces the same way.

## What is checked

`SCENE_DUPLICATE_ID`, `SCENE_RESERVED_ID` (world), `SCENE_UNKNOWN_PARENT`,
`SCENE_MISSING_FRAME`, `SCENE_MOVING_PARENT`, `SCENE_CYCLE`, `SCENE_DUPLICATE_PREFIX`,
`SCENE_DUPLICATE_NAMESPACE`, `SCENE_INVALID_UNIT`, `SCENE_FIXTURE_GEOMETRY` (exactly one of
shape and mesh), `SCENE_FIXTURE_MISSING` (a private mesh that is not on this computer),
`SCENE_INVALID_FRAME`, `SCENE_NOT_FINITE`; warnings `SCENE_EXTRINSICS_UNKNOWN` and
`SCENE_PREFIX_OVERLAP`.

## Composing

`rdsa.scene` (and `frontend/src/scene.ts`, `cellUrdf.ts` in the browser) composes each frame
once from the root down and writes one cell URDF: a `world` link, a link per entity frame,
fixtures with their envelope as visual and collision geometry, and each robot's own resolved
URDF, unchanged but for its prefix, fixed to its entity frame. The single-arm resolver is not
changed: a scene of one robot with an empty prefix gives that robot's links and poses.

The cell carries no controllers: each robot's `transmission`, `ros2_control` and `gazebo`
elements stay in its own package, and the report says so. Fixtures are envelopes, not their
real shape; a conveyor has no belt motion; a sensor is a frame without data or plugin; a
clearance is not safety-rated.

## Targets

| Target | Holds |
|---|---|
| `cell_urdf` | The whole cell |
| `ros2_description`, `portable_urdf` | One robot per export; place them with the cell's TF |
| `mjcf` (#253), `usd` (#255) | One robot per export; no cell model yet |
| `sdf` (#254) | Not supported; use the cell URDF |

`capabilities(scene)` and the report list, per target, what it would leave out of this scene.

## Tests

`rdsa/test/test_scene.py` uses a two-joint arm whose flange pose is written in closed form, two
instances of it on pedestals, a shared table with a camera and a pick target, and a station
that is duplicated and moved. `RDSA_WRITE_CASES=1` writes the examples, the schema and
`frontend/src/__tests__/sceneCases.json`, which `scene.test.ts` reads to keep the browser the
same.
