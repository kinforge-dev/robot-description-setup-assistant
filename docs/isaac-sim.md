# Isaac Sim target and runner (#256) — EXPERIMENTAL

Status: the code is written and its CPU side is tested. It ran once on a real Isaac Sim 6.2.0
(Google Cloud g2-standard-8, NVIDIA L4 24 GB, driver 595, Ubuntu 24.04, 2026-12-31) on the test
arm with a mimic gripper; see "Measured on a GPU" below. That run is one machine and one arm,
so the target stays experimental. In the cloud and in CI every runtime result is `not_run`.

## What the target writes

`isaac_sim_usd` asks `usd_stage` (#255) for the articulated stage and adds, beside it:

| File | What |
| --- | --- |
| `<name>.isaac.usda` | the entry layer: sublayers `<name>.usda`, adds drives and PhysX mimic joints, copies units, up axis and default prim. Never edits the files below it. |
| `isaac.json` | `rdsa.isaac-sim/1`: version pair (Isaac Sim 6.2.0, Isaac Lab 3.0), authoring path, articulation root, world attachment, each drive in SI and USD units, mimic joints, joint and link prims, collision approximations from `usd_stage` |
| `reference_poses.json` | `rdsa.reference-poses/1`: each link relative to the root link at zero and two vectors inside the limits, from the URDF (rdsa.export.kinematics) |

Options:

```json
{
  "root": "fixed",
  "drives": {
    "arm":  {"joints": ["shoulder_.*", "elbow_joint", "wrist_[123]_joint"], "mode": "position",
             "stiffness": 1000, "damping": 50},
    "hand": {"joints": ["finger_joint"], "mode": "position", "stiffness": 200, "damping": 5,
             "max_force": 40}
  },
  "steps": 240, "timeout_s": 600
}
```

Gains are SI (N m/rad and N m s/rad for revolute joints, N/m and N s/m for prismatic ones);
USD angular drives are per degree, and `isaac.json` keeps both. Every moving joint that is not
a mimic follower must be in exactly one group; `passive` is a deliberate choice. A pattern that
matches nothing, a joint in two groups, a joint in none, or a driven joint without an effort
limit and without `max_force` stops the export before anything is written. No gain is ever
guessed.

## Verification levels

| Level | Checks | Needs |
| --- | --- | --- |
| `stage` | `isaac_stage`: the composed stage opens, every layer and asset resolves, metres and Z up, exactly the one articulation root of `isaac.json`, a fixed base has its one fixed joint from the world to the root link (not excluded from the articulation), a floating base has none, each joint of `names.json` is a prim of its type, drives equal `isaac.json` | usd-core, CPU |
| `runtime` | `isaac_stage` and `isaac_runtime`: a headless run in Isaac Sim | Isaac Sim 6.2.0, NVIDIA RTX GPU |

`isaac_stage` passing is not an Isaac Sim result, and its summary says so.

`isaac_runtime` passes only when a run completed on bytes with the artifact's digest, under the
job id RDSA gave it, and:

- the DOF names of the articulation are the moving joints of the model;
- each link, relative to the root link, is within 1 mm and 1 mrad of the reference poses at
  every reference vector (Isaac Sim computes in float32);
- in a bounded scenario of `steps` steps with gravity, a fixed base drifts at most 1 mm, and a
  floating base moves more than that (it falls);
- every joint speed stays finite; a mimic follower is within 0.01 of
  `multiplier * source + offset`, or the summary names it UNVERIFIED;
- the transcript has no `[Error]` line. Warnings are counted.

A runner error or a timeout is `unknown`, never pass. A result with another job id or digest
fails with `JOB_RESULT_MISMATCH`.

## Runner recipe

| | |
| --- | --- |
| Isaac Sim | 6.2.0 exactly; another version is `not_run` with `RUNTIME_ISAAC_SIM_VERSION` |
| Device | Ubuntu 22.04/24.04 or Windows, NVIDIA RTX GPU with 16 GB VRAM or more (NVIDIA's minimum is an RTX 4080), 32 GB RAM |
| Python | `RDSA_ISAAC_SIM_PYTHON=/path/to/isaac-sim/python.sh`, or a venv with `pip install "isaacsim[all,extscache]==6.2.0" --extra-index-url https://pypi.nvidia.com`; else `$ISAAC_PATH/python.sh`. Keep RDSA and usd-core out of that venv: usd-core shadows Isaac's OpenUSD and Isaac logs an `[Error]`, which fails the check. RDSA runs in its own venv and starts Isaac's Python |
| System | Ubuntu cloud images lack `libgomp1` (Isaac's USD libraries do not load without it) and `python3.12-venv` |
| Wall time | measured on an L4: the Isaac Sim install about 10 min, one check about 2-3 min including the start |
| Timeout | `timeout_s`, 600 s by default, at most 3600 s |
| Cleanup | the stage is copied into a private temporary job folder that is deleted afterwards, also on timeout. `RDSA_ISAAC_EVIDENCE=<folder>` keeps `request.json`, `result.json` and `transcript.txt` |
| Network | none: the runner reads only the copied stage |

```bash
export RDSA_ISAAC_SIM_PYTHON=~/isaacsim/python.sh
python -m rdsa.verify.isaac                  # the probe: which Isaac Sim and GPU it finds
RDSA_ISAAC_EVIDENCE=/tmp/isaac-evidence \
  python -c "from pathlib import Path; from rdsa.targets import isaac; \
    print([c.model_dump() for c in isaac.isaac_verify(Path('out/ur10e_robotiq'), 'runtime', \
    isaac.IsaacOptions.model_validate_json(open('options.json').read()))])"
```

`rdsa/rdsa/verify/isaac_runner.py` runs in the Python of Isaac Sim and imports nothing of RDSA.
It measures and RDSA judges. It is written against `isaacsim.core.api` and
`isaacsim.core.prims` of Isaac Sim 5 and 6, and records which imports it used; an API change
of 6.2 shows up as `JOB_RUNNER_ERROR` with the traceback.

Only local runs exist. A remote runner, which would send user files to another machine, waits
for the job interface of #269 and needs the user's approval for each artifact.

## Settled from NVIDIA's source, without a GPU

- Mimic joints are written as the Isaac Sim URDF importer writes them
  ([UrdfImporter.cpp](https://github.com/isaac-sim/urdf-importer-extension/blob/main/source/extensions/isaacsim.asset.importer.urdf/plugins/import/UrdfImporter.cpp),
  `configureMimicAPI`): instance `rotX`/`rotY`/`rotZ` also for a prismatic joint, gearing
  `-multiplier` (PhysX: `q + gearing q_ref + offset = 0`), offset the URDF value unchanged.
  `naturalFrequency` and `dampingRatio` are left unauthored.
- Drive stiffness and damping of angular UsdPhysics drives are per degree; RDSA converts from SI.

## Measured on a GPU (Isaac Sim 6.2.0, kit 110.4.0, NVIDIA L4)

Script: `tools/isaac_gpu_run.sh` on the test branch. The test arm has 4 DOF, one of them a mimic finger.

| | fixed root | floating root |
| --- | --- | --- |
| load | 4 DOF, every link prim found | the same 4 DOF, in another order (RDSA matches them by name) |
| kinematics, 3 joint vectors, gravity off | largest error 2.4e-7 m and 3.5e-7 rad | 2.0e-7 m and 2.3e-7 rad |
| tolerance | 1 mm, 1 mrad | 1 mm, 1 mrad |
| 240 steps with gravity | root moved 0 m, joints held (max speed 0) | root fell 20.0 m in 2.0 s, free fall (19.6 m plus the start offset) |
| mimic | follower -0.0250 for source 0.0250, multiplier -1 | the same |

- The isaacsim wheel reports its version as `6.2.0.0`; RDSA treats trailing zero parts as equal.
- `isaacsim.core.prims.Articulation` and `update_articulations_kinematic` exist in 6.2.
- With usd-core kept out of Isaac's venv (2027-01-01), every check passes with no `[Error]`
  line: the test arm fixed and floating, and the catalog UR10e with a Robotiq 2F-85 on its
  pedestal (12 DOF, largest error 6.9e-7 m and 8.4e-7 rad, root moved 7.8e-8 m, all five
  2F-85 mimic joints follow the knuckle). Pictures: `docs/images/pr/256-isaac-ur10e-*`.
- Isaac Lab v3.0.0 passes too (#259): two cloned environments, 120 steps. Lab 3.0's AppLauncher
  imports every physics backend (`isaaclab_newton`, `isaaclab_ov`, ...), so install the Lab
  checkout with `./isaaclab.sh --install`, not package by package; its package reports version
  28.0.0, and the release is the checkout's `VERSION`.
- GCP Ubuntu images update the kernel on their own: check that `linux-modules-nvidia-<branch>`
  exists for `uname -r` before a run, or `nvidia-smi` finds no driver.

## Not verified yet

- The offset sign: the importer writes `+offset`, which by the schema formula gives
  `q = multiplier q_ref - offset`. RDSA copies the importer; the runtime mimic check measures it.
- Whether Isaac Sim 6.2 with PhysX also authors `NewtonMimicAPI` (6.0's importer does), which
  would put two constraints on a follower.
