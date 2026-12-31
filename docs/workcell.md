# Workcell designer (#328)

The **Workcell** page lays out stations, robot instances, fixtures, sensor frames and task
poses in one world over the scene contract of #263 ([scene.md](scene.md)). It works on the
website without a server; the scene stays in this browser (localStorage) until you save it.

- **TF tree.** Every entity under `world`, with the frame of its parent (`on top`). A locked
  fixture shows a lock; an entity with a problem is marked and listed under Problems, which can
  select it. Entities in a loop or under a missing parent are listed apart, "Not attached".
- **Placing.** The inspector edits the position in mm and the rotation in degrees, in the parent
  frame; the file keeps m and rad. Each axis has − and + buttons that step by the snap size
  (off, 1, 5, 10, 50 or 100 mm): the keyboard's way of dragging. A field that is not a plain
  number, such as `12 inch`, is refused and marked, and nothing changes. A locked fixture moves
  only with its parent. The parent list leaves out the entity and everything under it, so a loop
  cannot be made here; one in an opened file is blocked and shown.
- **Stations.** A station (group) carries what is under it. "Duplicate station" copies it beside
  itself with new ids, TF prefixes and ROS namespaces (`station_a_*` to `station_b_*`), so two
  copies never share a TF name. Moving a conveyor moves its camera and task poses once.
- **Robots.** A catalog arm, and a gripper if you choose one, as an AssemblySpec. Each instance
  has its own TF prefix and namespace; its joints appear in the 3D view's panel with that prefix,
  each with its own value. Two instances of one arm fetch its URDF and meshes once.
- **Fixtures.** Conveyor, pallet, table, fence, pedestal or other: a box envelope from the centre
  of its bottom, labelled as an approximation, not its real shape and not safety-rated. "Use my
  mesh" replaces the envelope with your STL, OBJ or DAE file in the units you choose. The file
  stays in this browser (IndexedDB) and the scene names it by file name and sha256: opened where
  the file is not, the fixture is reported missing. What stood on the envelope's top is moved to
  the fixture's origin at the same height. Named frames, such as pallet slots, can be added.
- **Sensors** are frames with the source of their extrinsics; no images, no plugins.
- **Task poses** sit on a fixture frame and move with it.
- **Undo and redo** (Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y) cover every edit, up to 100 steps.
- **Files.** "Save scene" downloads `<id>.scene.json`; "Open" reads one back. "Cell URDF"
  downloads the whole cell as one URDF. The Export targets table says, per target, whether it
  holds the whole cell, one robot at a time or nothing, and what it would leave out of this
  scene, before anything is published.

Not here: dragging in the 3D view, attaching to a robot's moving links, belt motion, sensor
data, and composing robots of your own parts (the app or `compose_scene` over MCP does that).
