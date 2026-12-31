# Inspecting an existing robot description

`rdsa.inspection.inspect_description(workspace, path, entry=None, target=None, ros_lookup=False)` diagnoses a URDF
file, a package folder or a package ZIP under the input root of a [workspace](workspace.md) (#248). It is the
engine of the MCP tool `inspect_description`.

It only reads. No xacro, launch file, `setup.py`, `CMakeLists.txt`, script or README command of the package runs,
no URI is fetched, and no file changes. XML is read without entities and with the bounds of
[the workspace](workspace.md#reading-files-of-unknown-origin); a ZIP is unpacked into a private temporary folder
after the same checks as any archive. The tests run it on read-only fixtures with process starts and network
connections made to fail, and compare content digests before and after.

## What it does

1. **Discovery.** Finds every `package.xml`, `.urdf`, `.urdf.xacro`, and `.xacro` file whose robot does more than
   define macros. An expanded `.urdf` beside its `.xacro` counts as one model. With more than one model and no
   `entry`, the report lists up to 20 (`AMBIGUOUS_ENTRY_POINT`, `needs_choice`) and inspects none.
2. **Checks**, each on its own, so one broken part does not hide another:

| Check | Looks for |
|---|---|
| `package.metadata` | Readable `package.xml` with a valid name, duplicate packages |
| `xml` | Well-formed XML whose root is `<robot>` |
| `tree` | Names missing or used twice, joints to missing links, links with several parents, loops, several roots |
| `values` | Numbers that are not numbers or not finite (origins, axes, limits, masses, inertias, scales, shapes) |
| `joints` | Joint types, zero axes, missing or inverted limits, mimics of missing joints |
| `geometry.visual`, `geometry.collision` | Each mesh separately: missing files, empty names, `file://` paths, remote URIs, unusual formats, empty geometry, links without collision |
| `packages` | `package://` meshes of packages the owner does not depend on |
| `inertial` | Missing inertials, non-positive masses, inertias that are not positive definite or break the triangle inequality |
| `scale` | Unusual scales and STL meshes whose size suggests another unit. Not required: rules of thumb only |
| `xacro.expansion` | Always `not_run`: expanding runs code of the package. Required when the entry is a xacro |
| `runtime.<target>` | Always `not_run`: inspection starts no simulator |

Each finding is a diagnostic of #236 with the file (`path`), the link or joint (`entity`), the `role` such as
`collision mesh`, the URI as `observed`, and a `next_action`. A warning whose evidence says `heuristic` rests on a
rule of thumb; an error is a proven defect.

`package://` meshes are resolved against packages inside the inspected folder. Others are `unknown`
(`PACKAGE_NOT_IN_WORKSPACE`), unless `ros_lookup` allows a look at installed ROS packages, which checks only that the
file exists. Without ROS that look is `unknown` too (`ROS_LOOKUP_UNAVAILABLE`). A `target` such as `mujoco` makes a
missing inertial an error and adds its runtime check as `not_run`.

## The report

`InspectionReport` (`rdsa.inspection/1`) has the overall `status` (pass only if every required check passed), the
checks, up to `max_findings` diagnostics and how many were left out, the packages found, every file read with its
SHA-256 and one `input_digest`, the scope that was tested (`tested_scope`, empty unless a URDF was checked) and what
was not (`not_tested`, `next_checks`). A path that is refused, such as one outside the root or an unsafe ZIP, raises
a `WorkspaceError` instead.

To repair what it finds, see [repair.md](repair.md); to use a description as a part of an assembly, see
[local-parts.md](local-parts.md).
