# Isaac Sim target and runner (#256) — EXPERIMENTAL

Status: the code is written and its CPU side is tested. **No run on a real Isaac Sim has
happened yet**, so nothing here says that Isaac Sim loads or moves these robots. Until a
headless transcript from a supported machine is attached to #256, the target stays
experimental and every runtime result from the cloud or CI is `not_run`.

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
| Python | `RDSA_ISAAC_SIM_PYTHON=/path/to/isaac-sim/python.sh`, or a Python with `pip install isaacsim==6.2.0`; else `$ISAAC_PATH/python.sh` |
| Wall time | first start 2-10 min (shader cache), later runs about 1-2 min for one arm (estimate, not measured yet) |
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

## Not verified yet (needs the RTX machine)

- Any run in Isaac Sim: the runner has never executed.
- The offset sign: the importer writes `+offset`, which by the schema formula gives
  `q = multiplier q_ref - offset`. RDSA copies the importer; the runtime mimic check measures it.
  Every catalog gripper so far has offset 0.
- Whether `update_articulations_kinematic` exists in 6.2; the runner falls back to one step.
- Whether Isaac Sim 6.2 with PhysX also authors `NewtonMimicAPI` (6.0's importer does), which
  would put two constraints on a follower.
