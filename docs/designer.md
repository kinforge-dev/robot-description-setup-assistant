# Robot Designer

The Robot Designer (#301, epic #287) is the page of the app where one component is authored: an arm,
a gripper, a tool, a base or a fixture, link by link. It sits beside Catalog and Assembly Builder
(`#/designer`). The Assembly Builder still joins finished parts; the Designer makes the parts.

It edits a [RobotDefinition](robot-definition.md) (#292) and checks it with the browser twin of the
server's checks, `frontend/src/robotDefinition.ts`. Nothing is sent anywhere.

## The workspace

| Area | What it shows |
|---|---|
| Parts (tree) | The component, each link, its frames, the joints to its children and their links. Badges: hidden, referenced by N, detached (not reached from the root), open questions. |
| 3D view | The links at the reference pose (every joint at 0), their geometry, a triad for each link and frame, an arrow for each joint axis. A click selects what it hits; a drag turns the camera. |
| Properties | The fields of the selection: value, display unit, where the value comes from, and what it was when the definition was opened. |
| Diagnostics | What blocks saving, what the chosen profile still needs (kinematic, geometry, urdf, planning, dynamic), advisories, and the checks that are not run in the page (`NOT_RUN`). A click selects the entity and focuses the field. |

One id selects the same entity everywhere: links, joints and frames share one id namespace (decision
D3 of #292). Names are labels, so a rename keeps the id, every reference and the selection.

## Editing

- Every edit is one undo step that restores the definition and the selection it was made with.
  Selecting is not an edit. The page keeps 200 steps; a reload keeps 50.
- A number being typed is a preview: the 3D view shows it and says it is not applied. Enter (or leaving
  the field) applies it, Escape cancels it.
- Numbers are stored in SI (decision D2). The length (m or mm) and angle (deg or rad) units of the
  inspector only change the display, so switching them never changes the definition.
- An empty field means unknown. A draft may have unknown values; the diagnostics ask for them. Nothing
  is filled in by a guess: a new link gets a joint of the type the user picks, with no origin, axis or
  limits, and a new frame has no transform. What has no known place is not drawn, and the 3D view lists
  it under "Partial geometry".
- An edited value is traced to the user in `provenance` (`{"provenance": "user"}`); a cleared value
  loses its trace.
- Delete shows everything that goes with the entity first: a link takes the joint that holds it, its
  frames and everything below it. A deleted joint leaves its child link detached, and a coupling to it
  is removed; both are listed. The root link cannot be deleted. Undo brings it all back.
- Duplicate copies a link with the joint that holds it (and its traces), or a frame. Hide and isolate
  change only the view.

## Placing joints and frames (#302)

A joint origin and a frame transform are edited in one of three bases. Only the stored numbers, in the
frame of the parent link (URDF convention), are ever written.

| Basis | The fields show | Applying |
|---|---|---|
| Parent | The stored numbers | Writes the edited part (position or rotation) only, so the other keeps its trace |
| World | The pose in the root link's frame | Converts with P⁻¹W, P the parent link's world pose |
| Local | A move relative to the current pose, starting at zero | Composes T·D with the current pose |

- World needs the parent link placed (`DESIGNER_PARENT_UNPLACED`); Local needs a known pose
  (`DESIGNER_LOCAL_NEEDS_POSE`). A quaternion orientation is edited in Parent only. Switching the basis
  or the display unit back and forth never changes the stored numbers (a test runs 100 toggles).
- **Pick origin**: click on drawn geometry; the point is converted into the parent frame. The
  orientation is kept.
- **Axis from two points**: two clicks on geometry. Points closer than 1 µm are refused
  (`DESIGNER_AXIS_DEGENERATE`). **Axis from a surface** takes the normal of the clicked face.
  **Reverse axis** flips the sign. Axes are stored as unit vectors in the joint frame.
- **Handles**: a move or turn gizmo on the selected joint or frame, in its local axes, with an optional
  snap of 5 mm and 5°. Dragging is a preview: a see-through copy shows the pose before, the badge shows
  the numbers, and Apply or Cancel (Escape) decides. Typing an exact value works the same way.
- **Show at** Lower, Reference or Upper draws the joint at that limit without changing the definition;
  a joint with a missing limit cannot be shown there.
- A joint's parent link list leaves out its child and the links below it (`DESIGNER_SELF_PARENT`).
- Nothing is placed without a user action: a new joint or frame still starts with no origin, axis or
  transform, and every applied value is traced to the user.

## Keyboard

| Key | Where | Does |
|---|---|---|
| Up, Down, Home, End | Parts | Move the selection |
| Enter | Parts | Go to the first property (on a narrow screen: open Properties) |
| F2 | Parts | Rename |
| Delete | Parts | Delete, after the review |
| Enter, Escape | A field | Apply, cancel |
| Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y | Anywhere but a text field | Undo, redo |
| Ctrl+S | Anywhere | Save |
| Escape | 3D view | Cancel a handle preview or a pick |

On screens up to 900 px wide, Parts and Properties are drawers that the toolbar opens. Escape closes
one and focus goes back to its button; the selection stays.

## Files and storage

- Open: a RobotDefinition as JSON (as `definition.to_json` writes it), or a project ZIP (#294,
  `frontend/src/projectArchive.ts`). From a project, the page shows the revision and draws the embedded
  STL and OBJ meshes. A YAML definition or one with `{value, unit}` quantities is first normalized by the
  Python loader.
- Save: downloads the definition as `<id>.json`. Saving is refused while something blocks it.
- The draft is kept in this tab (sessionStorage), so a reload keeps unsaved work and undo steps. Mesh
  bytes are not kept; after a reload the 3D view says which files to open again.
- The address is only `#/designer`. A definition, an entity or a file name never goes into a link.

## What runs where

| Operation | Runs in |
|---|---|
| Open, edit, undo, check and save a definition file | This page, also on the website without a service |
| Open a project ZIP and see its meshes | This page |
| Save into a project folder with revisions | Local service (`rdsa` project store, #294) |
| Build a ROS 2 package, run simulators and Robot Doctor runtime checks | Local service or an MCP client |

A clean diagnostics list in the page means the definition passes the checks of its profile. It is no
claim that the robot loads in a simulator or matches the hardware.

## Code

- `frontend/src/designerModel.ts`: the document model. Tree rows, references, delete plans, edits,
  history, diagnostics with their target entity and field. Pure, no React.
- `frontend/src/designerScene.ts`: the three.js scene of a definition; forward kinematics at the
  reference pose (R = Rz Ry Rx, as URDF).
- `frontend/src/Designer.tsx`, `DesignerInspector.tsx`, `DesignerViewport.tsx`: the page.
- `frontend/src/designerSession.ts`: the draft in sessionStorage.
- `frontend/src/frameEdit.ts`, `DesignerPlacement.tsx`: the placement math (bases, picking, axes,
  limits) and its inspector section.
- `frontend/src/designerExample.json`: the two-link fixture of #292
  (`schemas/examples/robot-definition/two_link_arm.normalized.json`; a test keeps them equal).

## Not yet

- Saving a project ZIP from the page, review of an agent's questions and handing a draft to Assembly
  Builder and MCP: #304.
- Physical properties, contact roles and gripper behaviour: #303.
