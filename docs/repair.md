# Reviewable repairs (#250)

[Inspection](inspection.md) says what is wrong with a description. `rdsa.repair` proposes what
to change, lets the user review it, applies it to a copy and checks the copy the same way. The
original is never written to. The code is in [`rdsa/rdsa/repair/`](../rdsa/rdsa/repair).

## 1. Plan (`plan_repair`, reads only)

The plan is made from an inspection of the URDF or package folder (with the same `entry` and
`target`). It is bound to the `input_digest` of every file inspection read and to the ids of the
findings it addresses (`dg_…`, the same for the same finding in every inspection). It holds:

| Part | What it is |
| --- | --- |
| `edits` | Exact changes to the URDF text: `before`, `after`, how often, which finding ids they remove, the expected `effect`, `confidence` (`user` or `unambiguous`) and the `evidence` |
| `needs` | What the user must supply, as the field of the next `plan_repair` call (`mappings[<address>]`, `inertials[<link>]`) with the choices |
| `unaddressed` | Findings no edit or question covers |
| `diff` | The unified diff of the edits |

What a plan repairs, and only so:

- **A missing mesh** (`MESH_MISSING`): mapped to the file the user names in `mappings`, or to the
  one file of the folder whose last folder and file name are those of the address (a folder or
  package was renamed). With several such files, or one that only has the same file name, the
  plan asks (#158): a visual mesh is never taken for a missing collision mesh.
- **A missing or impossible inertial** (`INERTIAL_MISSING`, `MASS_NOT_POSITIVE`,
  `INERTIA_*`): written only with the mass, inertia and centre of mass the user gives in
  `inertials`, with their `source`. A tensor that is not positive definite or breaks the
  triangle inequality is refused (`REPAIR_VALUE_INVALID`).
- **Nothing else.** No link name, mass, limit, axis or TCP is ever guessed.

## 2. Review, then apply or reject (`apply_repair`)

`apply_repair` needs the plan's handle and a decision. `reject` drops the plan and writes
nothing. `apply` takes a new `output_name` and the ids of the edits to apply (default all):

1. The original is inspected again. Files other than those of the plan make it stale
   (`REPAIR_PLAN_STALE`): nothing is written; plan again.
2. The folder is copied into a staging folder of the output root, and the chosen edits are made
   in the copy. A file that changes while it is copied, or afterwards before publication,
   stops it (`REPAIR_SOURCE_CHANGED`). A cancel stops it too (`JOB_CANCELLED`).
3. The copy is inspected with the same entry and target.
4. The links and joints of the copy are compared with the original's with only the planned
   changes made: any other difference (an origin, an axis, a shape, a scale) publishes nothing
   (`REPAIR_UNPLANNED_CHANGE`).
5. The copy is published under its name, never over anything (see [workspace.md](workspace.md)).

A plan is applied once; at most 3 repairs of one input per session (`REPAIR_ATTEMPTS_EXCEEDED`),
so an agent does not loop on findings that need the user.

## The result

| Field | Meaning |
| --- | --- |
| `status` | `repaired` (no required check fails, every planned finding is gone, nothing new) or `residual` |
| `removed`, `remaining`, `new` | Findings by id, before and after |
| `not_removed` | Ids an applied edit should have removed (`REPAIR_INEFFECTIVE`) |
| `comparison` | `pass`, `fail` or `unknown` (a URDF that cannot be read whole), with the planned changes |
| `verification`, `not_run` | `incomplete` while a required check, such as `runtime.mujoco`, did not run |

A runtime that is not installed leaves the verification incomplete; it is never a pass.
