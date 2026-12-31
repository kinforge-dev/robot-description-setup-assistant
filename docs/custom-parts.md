# Your own parts

The Assembly Builder takes parts that are not in the catalog, from files on your computer. Each tab has
**Add your own arm**, **Add your own gripper or tool** and **Add your own base**. It works the same in the app and on the
website, because the browser does all of it. No file goes to a server.

| Part | Files | What you give |
|---|---|---|
| Gripper or tool | One mesh: STL, DAE or OBJ | Name, unit of the file, a turn of the mesh, the tool point (TCP), the mass |
| Base | One mesh: STL, DAE or OBJ | Name, unit of the file, a turn of the mesh, where the arm goes, the mass |
| Arm | A URDF file and its meshes, picked together or as a folder | Name, the flange link (snapped, see below) |

**A DAE (COLLADA) file says its unit itself** (`<unit meter="0.001"/>` for millimetres), and RViz and the 3D view use
it, so the form takes that unit and offers no other. STL and OBJ files have none, and neither has a DAE file without
`<unit>`: choose it. The form starts with no unit and shows no size and adds nothing until you do, because a millimetre
file read as metres looks like a plausible part a thousand times too large ([#293](geometry-ingestion.md)). Below the
size, the form names a material library or texture the file needs but you did not give, and an up axis other than
`Z_UP`.

**An arm needs its joints**, so one mesh is not enough. A xacro file is refused: run `xacro robot.urdf.xacro > robot.urdf`
and add the result. Each mesh of the URDF is found among the files by the longest matching end of its path, so
`package://my_arm/meshes/link_1.stl` finds `meshes/link_1.stl`. The flange is the link that the gripper goes on. The
proposal is the link at the end of the longest chain. Textures are left out; colors from the URDF stay.

## Snapping

The forms place a part so that it seldom needs a correction. Each snap fills in fields, which stay editable:

- **Gripper or base: which side is mounted.** CAD programs put the origin of a part where it is mounted, so the side of the
  mesh nearest the origin goes on the flange, or stands on the floor. If the origin is well inside the mesh, it is the
  bottom (−Z). The mesh is turned so that this side faces down, and *Turn the mesh* shows the turn.
- **Gripper or base: centred.** The mesh is moved so that the middle of that side is on the flange axis, or on the floor
  at the origin. *Mesh offset* shows by how much.
- **Base: where the arm goes** is the middle of its top. **Gripper: the tool point** is the middle of its far end.
- **Arm: the flange.** If the last link has meshes, its frame is usually in its joint, not on its face. The flange is then a
  new link on the axis of that joint, at the end face of the link's meshes, with z pointing out. If the last link has no
  meshes, such as `tool0`, it is the flange itself.
- **Arm: standing on the base.** If the meshes of the first link reach below its origin, the arm is raised so that its
  lowest point sits on the base, and the form says by how much.

**A gripper or a base is one link** with the mesh as its visual and collision shape, and a link `<id>_flange` for the next
part. The form starts with the mesh centred and standing on z = 0, and the frame for the next part at the middle of its
top. A mass gives an inertia of a solid box of the size of the mesh. A gripper's mass is compared with the payload of the
arm, as for catalog grippers.

## Frames and turning a part

**Frames** in the toolbar of the 3D view shows arrows at each flange (long) and where each part is mounted (short):
red, green and blue are x, y and z. When a part sits right, the short arrows lie on the long ones.

**Mounting**, beside the view, turns each part about the z axis of the flange below it: the arm on its base, the gripper on
the arm, in steps of 90° or by any angle. **Offset** under it moves the part off the flange: x, y and z in mm, roll and
pitch in degrees, such as an arm off the middle of a table or on a wall. A turn or an offset is a link of its own,
`<part>_turn`, so it works for catalog parts too.
An assembly of catalog parts with a turn keeps the package it has without one: the xacro file, the `prefix` argument
and the pinned sources, and `assembly.json` gives the turn and the offset of each part (`turn_degrees`, `offset`). The app turns the parts itself.
The website has a file of each assembly only as it comes, so the page adds the same `<part>_turn` link to its xacro file
and URDF (`frontend/src/hostedTurns.ts`; `turnCases.json` keeps it the same as the app). Its `assembly.json` then has the
`revision` `null`, because the website did not expand the model with `xacro`. An assembly with a part of your own is
joined in the browser, and so is its package.

## Where they are kept

In the browser (IndexedDB), until you remove a part with the bin on its card. Another browser or computer does not have
them. Clearing the site data of the browser removes them too.

## How they are joined

Each catalog part comes as its single-part model, which the app (`/api/robots/<id>/urdf`) and the website
(`data/models/<id>.urdf`) have anyway. `frontend/src/custom.ts` puts each part on the flange of the one below, as
`rdsa/rdsa/assembly` does: the joints that hang from `world` hang from that flange instead, and a `flange_rpy` gets a link
of its own. For this the catalog answers have `flange` and `flange_rpy`. A link or joint name that two parts have is
refused. An assembly of catalog parts only is still made by the app or taken from the website as before.

## The package

**Download ROS 2 package** writes a zip file in the browser (`frontend/src/customAssembly.ts`):

```
<robot>_bringup/
  package.xml          depends on the packages of the catalog parts in it
  CMakeLists.txt
  launch/view.launch.py
  rviz/view.rviz
  urdf/<robot>.urdf    meshes of your parts at package://<robot>_bringup/meshes/...
  meshes/<part>/...    your files
  README.md
```

It has no xacro file, `dependencies.repos` or `assembly.json`, and its launch file has no `prefix`. Get the packages of the
catalog parts as the README of a catalog package says. Your files go into the package as they are, so mind their license
before you share it.
