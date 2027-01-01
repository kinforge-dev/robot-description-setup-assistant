# Target readiness

`rdsa-readiness` reads reports RDSA already wrote and says, per capability of one export
target, what they support: pass, fail, unknown, not_run or N/A. It runs nothing. Each row says
what it means, what it does not claim, which stored check passed (the evidence link), and
whether that evidence is about the current bytes.

The matrix is not a hardware approval or a safety certification. A row passes only for the
checks and runtime versions it names.

## Reports it reads

| Schema | Written by | Evidence keys |
|---|---|---|
| `rdsa.verification-report` | `verify_artifact`, `export_model` | `verify.<target>.<check>` |
| `rdsa.doctor/1` | `rdsa-doctor --json`, `diagnose_description` | `doctor.<check>` |
| `rdsa.physical-audit` | `rdsa.readiness.physical_report(audit(...))` of #251 | `physical.<profile>.<check>` |
| `rdsa.runtime-gate` 1.x | the paired-runtime gate of #316 | `gate.<runtime>.<check>`, `gate.paired_runtime` |

Anything else is refused with `READINESS_REPORT_INVALID`.

## Capabilities

| Capability | Passes when | Depends on |
|---|---|---|
| `geometry` | Doctor's visual and collision checks pass | |
| `kinematics` | one tree, and joint axes, types and limits pass (Doctor or the physical audit) | |
| `planning` | collision shapes and joint limits pass; no plan is computed | geometry, kinematics |
| `dynamics.passive` | the target's physical audit passes units, inertia and bodies | kinematics |
| `dynamics.driven` | the audit, run with `actuated`, passes the drives | passive dynamics |
| `runtime` | the target's own runtime loaded the export (colcon and robot_state_publisher, MuJoCo compile and frames, a USD stage, or Isaac Sim itself) | kinematics |
| `paired_runtime` | the #316 gate's `paired_runtime` passes | runtime |
| `gripper.motion` | the gate measured the jaw opening in this target's runtime | kinematics |
| `gripper.force`, `contact` | never: RDSA has no check, so they stay not_run | gripper motion |

Rules:

- A failed required check fails the row. A row with no evidence is not_run, never pass.
- A row whose own checks pass while a capability it depends on did not pass is unknown.
- A capability the target does not use is N/A, with the reason (a URDF has no runtime; the ROS 2
  package uses no masses).
- An OpenUSD read never passes the Isaac Sim runtime row: only Isaac Sim can. Isaac Sim and its
  gripper motion stay not_run until the RTX checks of #256 run.
- Driven dynamics with limits but no gains is unknown (`JOINT_DRIVE_GAINS_UNKNOWN`), never pass.
- Gripper rows appear when `--feature gripper` is given or a gate report has a jaw check.

## Freshness

Say what is current with `--artifact` (an export folder or file, digested now), `--subject` (a
digest, such as a Doctor `input_digest`), `--options` (the export options as JSON) and
`--runtime name=version`. Evidence about other bytes (`REPORT_STALE_BYTES`), options
(`REPORT_PRODUCER_CHANGED`) or runtime versions (`REPORT_RUNTIME_CHANGED`) is shown as STALE with
the reason and does not count. A report that does not say which bytes it checked, when the
current bytes are given, or which options it was made with, when the current options are given,
is shown as UNCONFIRMED (`REPORT_IDENTITY_UNKNOWN`) and does not count either (#468). Without any
of them, freshness is "not checked".

## Use it

```bash
rdsa-readiness --target mjcf doctor.json physics-mjcf.json gate.json
rdsa-readiness --target ros2_description verify.json --artifact out/my_robot --format markdown
python -m rdsa.readiness --target isaac_sim usd.json --format json
```

Exit code 0 means the matrix was written, whatever it says; 2 means a report or the target was
not usable. The same matrix, with the same `digest`, comes from the MCP tool `readiness_matrix`
(report paths under `--input`, `artifact` under `--output`) and from `POST /api/readiness`
(`{target, reports: [{label, report}], features, current}`), which the Robot Doctor page uses
for its own report.

## Sample

The Doctor report of `rdsa/test/fixtures/doctor/doctor_clean_arm`, a physical audit for MuJoCo
run with `actuated` on a model whose drive has no effort or velocity limit, and a gate report in
the 1.0 shape of #316 with both runtimes passing (synthetic, from `rdsa/test/test_readiness.py`):

**Readiness of MuJoCo MJCF** (`mjcf`, profile v1)

| Capability | State | Evidence | Freshness | Why | Not claimed |
|---|---|---|---|---|---|
| Geometry | **PASS** | `doctor.json#sha256:2ce43f74a070:doctor.geometry.collision`<br>`doctor.json#sha256:2ce43f74a070:doctor.geometry.visual` | not checked | visual shapes passed; collision shapes passed | Not that the shapes match the real robot, or that collision shapes are tight. |
| Kinematics | **PASS** | `doctor.json#sha256:2ce43f74a070:doctor.joints`<br>`doctor.json#sha256:2ce43f74a070:doctor.tree`<br>`physics-mjcf.json#sha256:b43e5773c9f8:physical.mjcf.joints`<br>`physics-mjcf.json#sha256:b43e5773c9f8:physical.mjcf.root` | not checked | one tree passed; joint axes, types and limits passed | Not that joint origins match the real robot: only the checks listed ran. |
| Planning inputs | **N/A** | - | - | planning uses the ROS 2 package or URDF | - |
| Passive dynamics | **PASS** | `physics-mjcf.json#sha256:b43e5773c9f8:physical.mjcf.bodies`<br>`physics-mjcf.json#sha256:b43e5773c9f8:physical.mjcf.inertia`<br>`physics-mjcf.json#sha256:b43e5773c9f8:physical.mjcf.units` | not checked | plausible units passed; valid inertials passed; every moving body has mass passed | Not measured masses, friction or damping; not that the robot behaves as built. |
| Driven dynamics | **FAIL** | - | not checked | effort and velocity of driven joints failed. Next: Read the failing report for effort and velocity of driven joints and fix the model. | - |
| Runtime execution | **PASS** | `gate.json#sha256:3dedc9840ac3:gate.mujoco.frames`<br>`gate.json#sha256:3dedc9840ac3:gate.mujoco.ran` | not checked | MuJoCo compiles the model passed; MuJoCo frames checked passed | Not behaviour over time, contact or control, and only in the versions named. |
| Paired runtimes | **PASS** | `gate.json#sha256:3dedc9840ac3:gate.paired_runtime` | not checked | TF and MuJoCo against the oracle passed | Kinematics only: frame poses, joint directions, limits and jaw opening. |
| Gripper motion | **PASS** | `gate.json#sha256:3dedc9840ac3:gate.mujoco.jaw_opening` | not checked | measured jaw opening passed | Not grip force, holding a part, or contact. |
| Grasp force | **NOT_RUN** | - | - | RDSA has no check for grasp force under load; it is not claimed. Next: Nothing in RDSA checks this yet; treat it as unverified. | - |
| Contact response | **NOT_RUN** | - | - | RDSA has no check for contact with a part; it is not claimed. Next: Nothing in RDSA checks this yet; treat it as unverified. | - |

_Each row is scoped to the checks and versions it names. Nothing here approves hardware, certifies safety or says the real robot behaves like the model._

The failed requirement is Driven dynamics. Gripper motion passes only for what the gate measured;
grip force and contact are not claimed.
