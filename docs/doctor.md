# Robot Doctor

Robot Doctor (#311, epic #289) diagnoses a URDF, a ROS 2 package folder or a package ZIP that someone handed you: what
failed, which link or joint it is, what probably caused what, and what to do next. It is one service operation,
`rdsa.doctor.diagnose()`, with three ways in that return the same report with the same finding ids:

| Caller | How |
|---|---|
| Command line | `rdsa-doctor PATH` (`pip install ./rdsa`, or `python -m rdsa.doctor`). `rdsa doctor` once the `rdsa` command of #264 is merged |
| MCP | The tool `diagnose_description` of `rdsa-mcp` ([mcp.md](mcp.md#diagnose_description)) |
| Web app | `POST /api/doctor?name=<file>.zip` with the file as the body, from the Doctor view of the local app |

Doctor composes what exists, and adds no second inspection engine: the static checks are those of
`inspect_description` ([inspection.md](inspection.md)), the repairs those of `plan_repair` (#250).

## Static by default

Doctor only reads. No xacro, launch file, `setup.py`, `CMakeLists.txt` or script of the package runs, no `http://`
mesh is fetched and no file changes. The test fixture `rdsa/test/fixtures/doctor/doctor_broken_arm` holds a xacro that
would run Python, a CMake file, a `setup.py`, a launch file and a script that would each write a marker file and
open a connection. `test_doctor.py` diagnoses it with process starts and connections made to fail, checks that no
marker exists and that every byte of the input is unchanged, and serves a remote mesh from a local server that must
see no request.

A runtime check starts only when the caller names an **execution profile**:

| Profile | Check | What it proves | What it does not |
|---|---|---|---|
| `mujoco` | `runtime.mujoco` | MuJoCo compiles the URDF with masses from the file only (`inertiafromgeom="false"`), so a link without an inertial fails instead of getting a mass MuJoCo makes up | Nothing is simulated and no pose is compared (#252, #316) |

A profile runs after the static checks, on a copy in a staging folder of the output root, through the workspace
`Runner`, which starts only the declared operation (`mujoco.compile`: the Python of RDSA with `-I` and a fixed script).
`executed` in the report lists every operation started. A selected profile is **required**: when its runtime is
not installed the check is `not_run`, the report is `not_run` and the exit code 3, never `pass`. When the static
structure is broken (`discovery`, `xml` or `tree` did not pass) or a mesh cannot be given to the runtime, the profile
starts nothing. `--target mujoco` without the profile adds the static requirements of the target and leaves
`runtime.mujoco` `not_run` too.

## The report

`DoctorReport` (`rdsa.doctor/1`, `rdsa/rdsa/doctor/report.py`):

- `status`: `pass`, `fail`, `unknown` or `not_run`, of the required checks. A filter never changes it.
- `outcome` and `exit_code`: 0 `ok`, 1 `verification_failed` (fail or unknown), 2 `bad_input`, 3
  `toolchain_unavailable` (a required check was not run), 6 `needs_input` (several descriptions; give `entry`), 70
  internal error. The numbers are those of the `rdsa` command of #264.
- `groups`: `structure` (files found, XML, link tree), `resources` (mesh files, package references, scale),
  `kinematics` (joints, axes, limits, mimics), `physical` (masses, inertias) and `target` (xacro expansion,
  runtimes, what a named target needs). Each has its status, its checks, its counts and `blocked_by`: the findings
  that stopped its checks.
- `findings`: every finding, probable primary faults first. Each has its `id`, `group`, `check`, `source` (engine and
  check, such as `inspection/joints` or `profile/runtime.mujoco`), the diagnostic fields of #236 (`code`, `severity`,
  `category`, `path`, `entity`, `role`, `expected`, `observed`, `unit`, `evidence`, `next_action`), `assumptions`,
  `primary` and `caused_by`, and `repair`.
- `primary`: ids of the error findings that are probable causes. A finding that follows from another, such as
  `MULTIPLE_ROOTS` after a joint names a missing link, has `primary: false` and the cause in `caused_by`. The rules are
  `CAUSES` in `diagnose.py`; a finding without a rule is primary.
- `repair`: for `MESH_MISSING` and the inertial findings, the `plan_repair` kind (`set_mesh`, `set_inertial`), what the
  user has to give, and the id plan_repair knows the finding by (`dg_...`). Doctor applies nothing. A mesh mapping
  needs the user's choice or one unambiguous match; an inertial needs the user's values and their source. An axis,
  a limit or a calibration is never guessed and has no repair kind.
- `shown`: the ids the filter (`groups`, `min_severity`, `codes`) lets through. `findings` keeps them all.
- `checks` (without their diagnostics, which are the findings), `profiles` with the runtime versions found,
  `packages`, `inputs` with each file's SHA-256, `input_digest`, `tested_scope`, `not_tested`, `next_checks`,
  `executed`, and `comparison`.

### Finding ids

`dx_` and 16 hex digits of the SHA-256 of the code, the place, the entity, the role and the observed value. A place
inside a package is written `package://<name>/<path>`, any other relative to the path that was asked for. So a
folder, a ZIP of it, a copy elsewhere and the CLI, MCP and web callers all give a finding the same id, and a finding
that a change did not touch keeps its id. The ids are compared across the three callers in `test_doctor.py`.

## Before and after a repair

`compare_with` (CLI `--compare-with`) diagnoses a baseline as well and lists the findings that are `resolved`,
`remaining` and `new`, each side with its own digest and status. The test transcript, on the broken fixture: the
collision mesh of `link_1` is mapped to its visual mesh in a staged copy, as `plan_repair` does with a mapping the user
confirmed.

```text
$ rdsa-doctor doctor_broken_arm --min-severity error
Robot Doctor  doctor_broken_arm/urdf/arm.urdf  FAIL
  7 files read, sha256:d076beb0d6ad66a8...

  structure   PASS
  resources   FAIL     1 error
  kinematics  FAIL     1 error
  physical    PASS
  target      PASS     1 warning

Probable primary faults
  ERROR   MESH_MISSING  link:link_1 collision mesh
          the collision mesh of link:link_1 does not exist
          id dx_b0e3e040ca258d99  (resources, inspection/geometry.collision)
          observed "package://doctor_broken_arm/meshes/collision/link_1.stl"
          next: Add the file at that path or correct the filename.
          repair: plan_repair set_mesh (dg_57fef67ec0838064), needs the file the URDF means (a mapping the user confirms), unless exactly one file in the folder has the same folder and file name
  ERROR   JOINT_AXIS_ZERO  joint:joint_2
          joint joint_2 has the axis 0 0 0
          id dx_3ee193a1f5990646  (kinematics, inspection/joints)
          next: Give the joint a unit axis.

1 finding not shown by the filter; the status covers them all.
...
Exit 1: a required check failed or could not be decided.

$ rdsa-doctor staged/doctor_broken_arm --compare-with doctor_broken_arm --min-severity error
Robot Doctor  staged/doctor_broken_arm/urdf/arm.urdf  FAIL
  7 files read, sha256:823750d1ca505b6b...

  structure   PASS
  resources   PASS
  kinematics  FAIL     1 error
  ...
Compared with doctor_broken_arm (FAIL, sha256:d076beb0d6ad66a8...)
  resolved 1, remaining 2, new 0
  resolved  MESH_MISSING link:link_1 dx_b0e3e040ca258d99
  remaining JOINT_AXIS_ZERO joint:joint_2 dx_3ee193a1f5990646
  remaining XACRO_NOT_EXPANDED staged/doctor_broken_arm/urdf/arm.urdf dx_ea00522cad363498
...
Exit 1: a required check failed or could not be decided.
```

The partial repair removed one failure and kept the unrelated axis failure with its id. `plan_repair` and
`apply_repair` write their checked copy under the output folder; to compare it with Doctor, the copy must be
readable, that is under the input folder too.

## Limits

- Doctor diagnoses files. A RobotDefinition project (#292) is to be diagnosed through its own `validate()` and
  `readiness()` once that contract is merged; until then, export it and diagnose the URDF.
- Xacro is never expanded: a xacro entry is `not_run` (exit 3). Expand it with a trusted xacro and diagnose the
  `.urdf`.
- The physical checks per simulator of #251 (PR 318) take a ResolvedModel and are not part of Doctor yet.
- `mujoco` covers compilation only. It reads STL, OBJ and MSH; a COLLADA mesh fails the profile.
- The web view needs the local server (`./run.sh`); the website without a server has no Doctor.

## In CI

`rdsa-ci` runs Doctor on every model of a repository in its CI and compares each with a reviewed baseline. See
[ci.md](ci.md).
