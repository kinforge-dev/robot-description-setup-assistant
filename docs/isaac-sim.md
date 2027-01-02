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

## Isaac Lab configuration (#259)

`isaac_lab_cfg` writes the `isaac_sim_usd` stage unchanged, and a folder `<name>_isaac_lab/`
beside it, so that the stage keeps its digest:

| File | What |
| --- | --- |
| `<name>_cfg.py` | `ROBOT_CFG`, an `ArticulationCfg` with prim path `{ENV_REGEX_NS}/Robot`, the USD by a path relative to the module, the initial root and joint state, one `ImplicitActuatorCfg` per group. On import it reads the digest of the stage folder again and raises if the bytes differ |
| `isaac_lab.json` | `rdsa.isaac-lab/1`: USD digest, runtime pair, joints with limits and mimics, bodies, initial state, groups with the DOFs each one drives, and for every value its source: `caller`, `model` or `rdsa` |

```json
{
  "isaac": {"drives": {"...": "the isaac_sim_usd options"}},
  "actuators": {
    "arm": {"joints": ["shoulder_.*", "elbow_joint", "wrist_[123]_joint"], "policy": "actuated",
            "stiffness": 800, "damping": 40},
    "gripper": {"joints": ["finger_joint"], "policy": "passive"}
  },
  "init_state": {"joint_pos": {"elbow_joint": 1.2}}
}
```

Refused before writing: an expression that matches no joint, a joint in two groups, a moving
joint (not a mimic follower) in none, an actuated group without stiffness and damping, an
actuated joint without an effort limit in the model or the group, and an initial value outside
the limits, including the default zero. `passive` means stiffness and damping 0, chosen.

Levels:

| Level | Checks | Needs |
| --- | --- | --- |
| `config` | `isaac_lab_config`: the stage beside it has the recorded digest, the runtime pair is 6.2.0 / 3.0, the groups cover every DOF once, gains are known, the joints are in `names.json`, the module compiles and names the digest | CPU |
| `runtime` | `isaac_lab_config`, then `isaac_stage` and `isaac_runtime` of #256 on the same stage, then `isaac_lab_runtime` | Isaac Sim 6.2.0 with Isaac Lab 3.0.x in the same Python, NVIDIA RTX GPU |

`isaac_lab_runtime` runs only after the Isaac Sim run passed on those bytes. Its runner
(`isaac_lab_runner.py`) builds a scene with two clones, resets twice, gives clone 1 alone a
target a quarter into each joint's range, and steps. The check passes when the clones have
distinct prim paths, the joint names are the model's, both resets give the same state at the
configured initial values, every state is finite, the untouched clone moves at most 1e-4, and
the driven one moves. Another Isaac Lab version is `not_run` (`RUNTIME_ISAAC_PAIR_MISMATCH`).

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
  2F-85 mimic joints follow the knuckle). Pictures: in [PR #336](https://github.com/tinfoilmoon/robot-description-setup-assistant/pull/336).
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
- Isaac Lab beyond this one arm and 2 clones (one run passed on an L4, above). Its API is checked against the source of the v3.0.0 tag, whose README
  pairs it with Isaac Sim 6.2: `ImplicitActuatorCfg` with `stiffness`, `damping`,
  `effort_limit_sim`, `velocity_limit_sim`; `InitialStateCfg` `pos`, `rot`, `joint_pos`,
  `joint_vel`; data as ProxyArray (`.torch`); `write_joint_*_to_sim_index`;
  `set_joint_position_target_index` (deprecated in 3.0, still there); `root_view.prim_paths`.
