# RobotDefinition: one component you can still edit (#292)

An [AssemblySpec](assembly-spec.md) says which components go together and where. A `ResolvedModel` is the
finished robot. Neither can hold an arm whose second axis you have not measured yet. A **RobotDefinition**
can. It is the editable source of one arm, gripper, base, tool or fixture: its links, joints and named
frames, the geometry each link uses, its engineering values and where each came from, and every fact that
is still missing.

| | Where |
|---|---|
| Python contract | [`rdsa/rdsa/contracts/definition.py`](../rdsa/rdsa/contracts/definition.py) (pydantic, no ROS) |
| Browser twin | [`frontend/src/robotDefinition.ts`](../frontend/src/robotDefinition.ts): draft checks and readiness |
| JSON Schema | [`schemas/robot-definition-1.schema.json`](../schemas/robot-definition-1.schema.json) |
| Examples | [`schemas/examples/robot-definition/`](../schemas/examples/robot-definition): an input, its normalized form, and a sibling that cannot be saved |
| Shared cases | `frontend/src/__tests__/definitionCases.json`, written by `rdsa/test/test_definition.py` |

## An example

```yaml
schema: rdsa.robot-definition
version: "1.0"
id: two_link_arm
kind: arm
root: base_link
links:
  - id: base_link
    geometry:
      - {id: body, role: both, shape: mesh, mesh: {path: meshes/base.stl, unit: mm},
         origin: {translation_m: [0, 0, 0], rpy_rad: [0, 0, 0]}}
  - id: link1
    geometry:
      - {id: body, role: both, shape: mesh, mesh: {path: meshes/link1.stl},   # unit unknown
         origin: {translation_m: [0, 0, 0], rpy_rad: [0, 0, 0]}}
joints:
  - id: j1
    type: revolute
    parent: base_link
    child: link1
    origin: {translation_m: {value: [0, 0, 100], unit: mm}, rpy_rad: [0, 0, 0]}
    axis: [0, 0, 1]
    limit: {lower: 0, upper: {value: 180, unit: deg}, effort: 10, velocity: 1.5}
frames:
  - {id: mount, role: mount, link: base_link, transform: {translation_m: [0, 0, 0], rpy_rad: [0, 0, 0]}}
  - {id: flange, role: flange, link: link1, transform: {translation_m: [0.2, 0, 0], rpy_rad: [0, 1.5708, 0]}}
```

The full file is [`two_link_arm.yaml`](../schemas/examples/robot-definition/two_link_arm.yaml).

```python
from rdsa.contracts import definition as D

arm, problems = D.load_file("two_link_arm.yaml")       # problems == []: the draft can be saved
D.readiness(arm, "kinematic").status                   # "ready"
D.readiness(arm, "ros2_description").questions         # DEFINITION_MISSING_UNIT at
                                                       # links[1].geometry[0].mesh.unit
D.approve(arm, "ros2_description")                     # raises DiagnosticError with that question
D.identity(arm)                                        # "sha256:...", the same from JSON or YAML
```

## Conventions

- **Units.** Stored numbers are SI: metres, radians, kg, kg m², N or N m, m/s or rad/s. Field names end in
  their unit where it never changes (`translation_m`, `rpy_rad`, `mass_kg`). A joint limit is in rad or m
  according to the joint's type.
- **Units at the input boundary.** A file may write a number or a vector as `{value, unit}`, such as
  `{value: 100, unit: mm}`. The loader (`validate`, `load_file`) converts it once and records
  `"[0, 0, 100] mm as m"` under `provenance`. A unit of the wrong kind (`mm` for an angle), a unit the
  loader does not know, or a unit where the dimension is not clear (a limit of a joint whose type is not
  known) is refused. Nothing converts later. The browser reads the normalized form only.
- **Mesh units.** STL and OBJ files do not say their unit. `mesh.unit` is `m`, `mm`, `cm` or `in`. If you leave
  it out, it is unknown, and every profile that uses geometry asks for it.
- **Transforms** are the same as in AssemblySpec: the child in the parent frame, translation in metres,
  `rpy_rad` roll, pitch, yaw about the fixed X, Y, Z axes (R = Rz·Ry·Rx, as URDF `<origin rpy>`), and
  `quaternion_xyzw` x, y, z, w. A joint `origin` is the child link frame in the parent link frame with the
  joint at zero. A frame `transform` places the frame in its link. A geometry `origin` places the
  geometry in its link. `center_of_mass` places the inertia frame in the link.
- **Axes** are unit vectors in the child link frame, as URDF. A vector of another length is refused, not
  rescaled.
- **Inertia** is about the centre of mass, in the axes of `center_of_mass`, in kg m².
- **Ids and names.** Links, joints and frames refer to each other by `id`, which follows
  `^[a-z][a-z0-9_]*$` and is unique across all three. `name` is a label: you can rename anything without
  breaking a reference.
- **Unknown and zero.** A value that is left out or `null` is unknown. `0` is a value. A lower limit of `0`
  stays `0`. Nothing is filled in for you.
- **Provenance.** `provenance` maps a field, named by the id of its owner (`joints.j1.limit.upper`,
  `links.link1.inertial.mass_kg`), to a `Trace`, the same one as in `ResolvedModel`: `provenance`
  (`sourced`, `user`, `derived`, `estimated`, `unknown`), `confidence` (`nominal`, `datasheet`,
  `unqualified`, `measured`), `source`, `formula`, `note`. `source: "source:<id>"` points to an entry of
  `sources`, such as a datasheet or a drawing.
- **Extensions.** `extensions` (top level, per link, per joint) are kept as written and never interpreted.
- **Couplings.** `coupling: {joint, multiplier, offset}` makes a joint follow another, as URDF `<mimic>`:
  value = multiplier × leader + offset. The offset is in the joints' unit.

## A draft and its readiness

These are two separate questions.

**Can the draft be saved?** `validate` refuses only what is corrupt: a field it does not know, a number
that is not finite, a reference to an id that does not exist, an id given twice, a link with two parent
joints, a loop of joints or of couplings, a non-unit axis, a lower limit above the upper one, a unit it
cannot read, and a JSON or YAML key given twice. Each diagnostic has the path of the field, such as
`joints[0].parent`. Warnings, such as an axis on a fixed joint, do not stop the save.

**What does a profile still need?** `readiness(definition, profile)` lists the missing facts as
`DEFINITION_MISSING_*` questions with the field path and what to give. A profile is a set of facets:

| Facet | Needs |
|---|---|
| kinematic | a root link, one connected tree, joint origins, axes of moving joints, lower and upper limits of revolute and prismatic joints, frame transforms, the frames of the kind (arm: mount and flange; end effector and tool: mount and tcp; base: mount and flange; others: mount) |
| geometry | for each geometry: its origin; for a mesh, the file and its unit; for a primitive, its size |
| drive | effort and velocity limits of revolute and prismatic joints, which URDF requires |
| collision | a collision shape on every link that moves |
| (all but geometry) | no closed chain: joints kept under `extensions["rdsa.closed_chain"]` give `DEFINITION_CLOSED_CHAIN` (see [authoring.md](authoring.md)) |
| inertial | mass, centre of mass and inertia of every link but the root (the mount carries the root), and principal moments that are positive and satisfy the triangle inequality |

| Profile | Facets | Targets |
|---|---|---|
| `kinematic` | kinematic | |
| `geometry` | geometry | |
| `urdf` | kinematic, geometry, drive | `ros2_description`, `urdf`, `urdf_bundle`, `xacro` |
| `planning` | urdf + collision | `moveit_config` |
| `dynamic` | urdf + inertial | `mjcf`, `sdf`, `usd_stage`, `isaac_sim_usd` |

You can pass a target id in place of a profile. **Ready means every fact is given and consistent. It does
not mean the values are right.** Exported files are checked by their verifiers (see [targets.md](targets.md)
and [evidence.md](evidence.md)). An XML that parses or a simulator that loads the model proves neither the
physics nor the hardware.

`approve(definition, profile)` returns a `Component` (the definition, its profile and its identity) only
when the profile has nothing left to ask. That is the only handle an exporter will take (#297). An
incomplete draft never gets one.

## Identity

`identity(definition)` is the SHA-256 of the canonical JSON: the normalized document with sorted keys and
no unknown values. The same content has the same identity whether it was read from JSON or YAML, in any key
order. Leaving a value out and writing `null` give the same identity. Writing `0` does not. A changed label
changes the identity, because it changes the file. A [project](projects.md) stores definitions with
`to_json` and records each one's identity in every revision. The [Robot Designer](designer.md) edits a
definition in the browser.

## Versions

A reader takes every 1.x version and refuses any other major version, without writing anything
(`DEFINITION_UNSUPPORTED_VERSION`). A minor version only adds optional keys. `upgrade` turns an older 1.x
document into the current one, and `migrate_file(source, destination)` writes the result to a new file. It
refuses to write over any file, so the source stays as it was. `assembly.json` v1 and AssemblySpec 1.x
are unchanged by this contract.

## Mesh files

[geometry-ingestion.md](geometry-ingestion.md) reads the files that `geometry[].mesh.path` names: their units, sidecars,
measurements and link frames.

## Not in this version

- Turning a RobotDefinition into a `ResolvedModel` and an AssemblySpec source (#297), and into xacro (#299).
- Reading mesh files, their units and their bounds (#293), and project files with revisions and undo (#294).
- Gripper templates (#296) write a RobotDefinition, like DH tables ([authoring.md](authoring.md), #295). They are not separate formats.
- The browser twin does not compute the identity, because JavaScript prints some floats differently from Python.
