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

## Handing a draft to and from an agent (#304)

An agent may stop on a question it cannot answer, such as where a TCP is. The engineer answers it in
the page, and the agent goes on with the same draft. The two exchange files; there is no connection
between them, so the page works the same offline and on the website.

1. The agent exports its draft (a #294 project) with `export_draft`, which writes a new ZIP in its
   output folder (in Python: `rdsa.project.archive.export_archive`).
2. **Open** the ZIP. The bar shows the project and the revision, and the diagnostics tray lists:
   - **Questions from revision N**: what the draft lacked at that revision, with the entity path
     `draft_questions` gives. A question focuses its field. Once answered it shows a **Source of the
     answer** field (a drawing, a datasheet), written into the value's trace.
   - **Files to relink**: meshes the draft names but the ZIP does not hold. **Relink** takes a file you
     pick. If the project recorded its SHA-256 and it matches, it is used. Otherwise the page asks
     first, and the file is used to view only.
3. **Export change** downloads `<project>-r<N>-change.json` (`rdsa.draft-change` 1.0): the edits since
   revision N as entity paths, the questions answered, and an idempotency key. It holds no file bytes
   and no absolute path. Fields the page does not know, such as `extensions`, are not written, so they
   stay as they are in the draft. A change that cannot be written as edits without losing a value is
   refused (`DESIGNER_CHANGE_LOSSY`); so is one with nothing in it.
4. The agent runs `apply_draft_change` with the file in its input folder. If the draft moved on since
   revision N, the answer is `PROJECT_REVISION_CONFLICT` and nothing is written: an old file never
   replaces newer agent edits. The same file twice gives the first revision again.
5. When the agent's newer ZIP is opened over unsaved work on an older revision, the page shows how many
   of your changes it can make again on the newer one, and lists each entity both sides changed. Every
   conflict needs a side (yours or the revision's) before anything is applied; undo shows the newer
   revision as the agent left it. An older or equal revision does not replace unsaved work unless you
   say so.
6. `finalize_draft` approves the component and adds it as a part of your own, which Assembly Builder
   and a new MCP session use through a fresh handle. Approval is never part of a change file.

| | Offline page (website) | Page with the local service | MCP client |
|---|---|---|---|
| Open a project ZIP, answer questions, relink files | Yes | Yes | No (no page) |
| Write a change file | Yes | Yes | It edits with `edit_draft` instead |
| Apply a change, refuse a stale one | No | No | `apply_draft_change` |
| Create and export a draft | No | Python (`rdsa.project`) | `create_draft`, `edit_draft`, `export_draft` |
| Approve and use in Assembly Builder | No | Through MCP or `rdsa.api.Client` | `finalize_draft`, then `resolve_assembly` |
| Run scripts found in a project | Never | Never | Never |

## Mass, inertia and grippers (#303)

Select a link to see its **Mass and inertia**: mass, centre of mass (position and the roll, pitch, yaw
of the inertia axes, in the link frame) and the six components of the inertia tensor about the
centre of mass, in kg m². An empty field is unknown; 0 is a value. Each value has a **Status**:
given by a user, measured, from a source, derived or estimated. The page never fills one in.

The page checks what it can without a solver, as advisories that never block saving:

| Code | Means |
|---|---|
| `DESIGNER_INERTIA_NOT_POSITIVE` | A principal moment is zero or negative |
| `DESIGNER_INERTIA_TRIANGLE` | One principal moment is larger than the other two together: no body has this tensor |
| `DESIGNER_MASSLESS_WITH_INERTIA` | Mass 0 with an inertia tensor that is not 0 |
| `DESIGNER_MASS_WITHOUT_INERTIA` | A mass with no tensor (warning) |

Below the tensor, the page shows the principal moments and the semi-axes of the uniform solid
ellipsoid with the same mass and inertia (a = sqrt(5/(2m) (Ij + Ik - Ii))).

**Replacing a sourced value.** When you change a value that came from a source, the page keeps the
first sourced value and its trace in `extensions["rdsa.designer.overrides"]` and lists it under
**Replaced sourced values**. **Put back** restores the value and its trace exactly.

**Layers in the 3D view.** **Visual** and **Collision** show each kind of geometry; collision is an
orange wireframe. A geometry used for both is drawn as visual while visuals are on, and as collision
when they are off. A collision mesh that is not loaded is listed under *Partial geometry*; nothing is
drawn in its place. **Inertia** shows each link's centre of mass, dashed principal axes and the
equivalent ellipsoid. A tensor no body has gets a red dot and no ellipsoid.

**Grippers.** For an end effector with a `command`, select the component and move the **Aperture**
(or finger angle) slider. The view shows the fingers there, coupled fingers included, with the
reference pose see-through; the definition does not change. The readout gives the command, the
distance between the contact pads and each joint value, and says when the command is fully open or
closed. **Back to the reference pose** ends the preview.

| Code | Means |
|---|---|
| `GRIPPER_COMMAND_OUT_OF_RANGE` | The command is outside closed..open |
| `DESIGNER_NO_CONTACT_PADS` | No two contact frames, so the pad distance is unknown |
| `DESIGNER_PAD_UNPLACED` | A contact frame has no transform |
| `DESIGNER_JAWS_INVERTED` | The pads move together as the command opens |
| `DESIGNER_APERTURE_MISMATCH` | The pad distance differs from the command by more than 1 µm (check `per_finger`) |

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
| Answer a draft's questions and write a change file for the agent | This page, with no connection to the agent |
| Apply a change file to a draft, refusing one made on an old revision | Local service or an MCP client (`apply_draft_change`) |
| Approve a draft and use it in Assembly Builder | Local service or an MCP client (`finalize_draft`) |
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
- `frontend/src/draftExchange.ts`, `DesignerExchange.tsx`: change files, rebasing on a newer revision,
  missing files (#304). The service side is `rdsa/rdsa/authoring/exchange.py` and the MCP tool
  `rdsa/rdsa/mcp/exchange_tools.py`.
- `frontend/src/physical.ts`, `DesignerPhysical.tsx`: principal inertia, the equivalent ellipsoid,
  mass checks, replaced sourced values, gripper aperture (#303).
- `frontend/src/designerExample.json`: the two-link fixture of #292
  (`schemas/examples/robot-definition/two_link_arm.normalized.json`; a test keeps them equal).

## Samples, starting over and problem reports (#332)

The empty Designer lists three samples (synthetic, CC0-1.0), each with a problem it has on
purpose. **Start over** goes back to them. When there are unsaved changes, it and **Open** ask
first and offer to download the draft as it is. **Report a problem** shows a report without ids,
names or files before saving it. `docs/getting-started.md` walks through all three ways in.

## Not yet

- Writing a whole project ZIP from the page, and approving a draft from the page without an MCP
  client (#304 sends changes as files; approval stays a call of its own).
- Mass properties computed from meshes in the page (the service does it, #307), contact and
  friction parameters, and a gripping force check.
