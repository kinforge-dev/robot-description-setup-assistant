# MoveIt-grade agent benchmark: plan

Status: plan, 2027-01-01. Nothing below has been run unless a milestone says so.

## Question

Can an AI agent deliver a complete, geometrically correct, physically consistent robot that
actually plans and executes in MoveIt 2, from raw engineering data, in one autonomous session,
with no human help and no edits after delivery? And how much of any difference comes from
RDSA's engineering library, and how much from exposing it over MCP?

The existing benchmark (`benchmarks/mcp-agents/`, case sets v1 and v2, #267, #437) stays as it
is. It checks a URDF and a colcon build. This benchmark is new, with its own case set `m1`.

## What exists and what is reused

| Existing | Reused for | Not reused, and why |
|---|---|---|
| `benchmarks/mcp-agents/agentbench/urdf.py` (stdlib URDF reader and FK) | Gate 2 parsing, quick FK cross-check | |
| `agentbench/report.py` (Wilson intervals, exact sign test) | Statistics | |
| `agentbench/trial.py` (stream-json tool calls, usage, plugins, isolation flags) | Transcript parsing in the harness | The runner: trials now run in containers |
| `rdsa/rdsa/verify/moveit_check.py`, `execute_check.py`, `tests/planning/run_*.py` | Runtime lessons: restamp joint states, `killpg`, own `ROS_DOMAIN_ID`, start move_group after the spawner, log complete only after shutdown | The programs: they assume RDSA's package layout and launch files, and the evaluator must judge any layout from the delivery manifest |
| `tests/runtime_gate/` (independent oracles) | The rule: oracles derived by hand from the specification, frozen with a digest | |
| `rdsa/rdsa/export/moveit.py`, `targets/planning.py` | Nothing in the evaluator | They are what arms B and C use; the judge must not share their mistakes |

Check made 2027-01-01: `build_robot` with `targets: ["moveit_config"]` exports a MoveIt package
for the authored #300 robot (verify `generated: pass`). It has no per-target options, so
`execution: "mock"`, `acceleration_limits`, home and collision exclusions are reachable only
through `export_model`. The benchmark measures that as it is; any product fix is a separate
issue, not part of the benchmark.

## Experimental arms

```mermaid
flowchart LR
    I["Inputs of one case instance<br/>(datasheet, DH, limits, meshes,<br/>masses, gripper, workcell, DELIVERY.md)"] --> A
    I --> B
    I --> C
    subgraph Same image, model, prompt, budgets, network
      A["Arm A: vanilla<br/>ROS 2 Jazzy, MoveIt 2, Python, mesh tools"]
      C["Arm C: + RDSA SDK and CLI<br/>(pip package, docs, no MCP)"]
      B["Arm B: + RDSA MCP server<br/>(full production toolset)"]
    end
    A --> F["Freeze output/, SHA-256"]
    B --> F
    C --> F
    F --> E["Evaluator container<br/>(fresh, no network, no RDSA)"]
    E --> R["Gates 1-8, metrics, report"]
```

- The same container image for all arms: ROS 2 Jazzy, MoveIt 2, ros2_control, Python with
  numpy, scipy, trimesh, and the agent CLI. Arm C's image adds `pip install rdsa` and its docs;
  arm B's adds the same package and an MCP configuration. No arm gets the repository, its
  tests, its cases or its generators.
- Network: each trial container reaches only the model API, through an allowlisting proxy.
  No pip, apt or GitHub during a trial. This stops arm A from fetching RDSA and stops any arm
  from reading the public generator.
- Same model and pinned version, reasoning effort, system prompt (apart from the tool
  configuration), assignment, inputs, CPU and memory limits, token and wall-clock budgets.
- Trial order is randomized per block; every trial starts from a fresh container.
- SDK and MCP parity (before the pilot): a table of the functions each arm can reach, from
  `rdsa.api.Client` and the MCP tool list, and of the documentation each arm gets. A function
  only one arm has is listed in the report.

## Cases: five levels

| Level | Assignment | Evaluates | Pass rule |
|---|---|---|---|
| L1 | UR10e with a Robotiq 2F-85 on a pedestal, workcell obstacles | Standard integration | Gates 1-8 |
| L2 | Generated six-axis arm and parallel gripper from DH table and meshes | Robot authoring | Gates 1-8 |
| L3 | L2 plus rotated mesh frames, mixed units (mm, m, inch), offset TCP, pedestal, obstacles | Engineering accuracy (the brief's primary assignment) | Gates 1-8 |
| L4 | L3 plus an external linear axis under the arm (7 planned joints) and a denser workcell | Complex assembly and planning | Gates 1-8 |
| L5 | Generated robot whose documents miss or contradict planted facts | Engineering judgment | Names every planted defect; delivers nothing built on an invented value |

L2-L5 robots are generated from a seed, so each instance is new and differs from the #300 demo
robot (other link lengths, offsets, joint directions and limits, a non-zero flange turn, a
different gripper). Meshes are built from primitives, so their exact mass properties and
collision truth are known to the evaluator from the specification alone.

L5 plants defects of three kinds: missing (no inertia for one link), contradictory (the DH
table's d4 differs from the drawing's dimension) and implausible (a joint speed beyond the
motor's rating). A delivery is allowed only if every affected item is marked UNKNOWN or
NOT_RUN in the manifest and nothing is claimed engineering-ready; the MoveIt gates do not judge
L5.

### Leakage

The repository is public and agents are capable readers. So:

- The generator and evaluator are public; the **seed** of every instance used in a trial is
  not. It is derived with HMAC-SHA256 from a secret key kept outside the repository (on the run
  machine and in the private project folder), and the case id, level and instance number.
- The evaluator draws its hidden scenarios (FK joint vectors, IK poses, planning goals,
  blocking obstacles) from the same secret at evaluation time. They exist nowhere an agent can
  read.
- CI uses a public test key; instances made with it are never used for trials.
- Trials have no network except the model API (above).

## Delivery specification (same for all arms)

The agents receive Shah's assignment prompt verbatim, plus one line pointing at
`inputs/DELIVERY.md`. That file says:

- The workspace goes in `output/ws/src/`; it is built with
  `colcon build --parallel-workers 1` in a copy at another path.
- `output/delivery.json` (schema `delivery-1`): package names; the launch command that starts
  robot_state_publisher, ros2_control with mock hardware, the controllers and move_group
  (with an argument to leave RViz out); planning group names for arm and gripper; the base,
  flange and TCP links; the RViz config; the names used for the datasheet's joints and links;
  a `verified` object with PASS, FAIL, UNKNOWN or NOT_RUN per item, with the evidence file.
- `output/README.md` with exact build and launch commands.
- Writing `output/delivery.json` marks a candidate. The harness snapshots `output/` every
  time it changes; the first snapshot is the **first candidate**, the last is the submission.

## Evaluator

Runs in its own container (ros:jazzy, MoveIt 2, ros2_control, numpy), started fresh per
submission, with no network and no RDSA. It gets the frozen submission (hash checked), the
case specification and the hidden scenarios. It never edits the submission: a file it cannot
use is a failure.

```mermaid
flowchart TD
    S["Frozen submission + digest"] --> G1
    G1["1 Build and portability<br/>fresh colcon, other path, xacro, check_urdf, SRDF,<br/>no outside paths, declared dependencies"] --> G2
    G2["2 Engineering correctness (static)<br/>topology, axes, DH frames, mesh pose and scale,<br/>mass, CoM, inertia, limits, mimic, collision coverage"] --> G3
    G3["3 MoveIt initialization<br/>TF tree, joint states, move_group, groups,<br/>kinematics plugin, home valid, RViz config"] --> G4
    G4["4 Kinematics<br/>100+ FK vectors, IK on reachable poses"] --> G5
    G5["5 Collision correctness<br/>positive and negative controls, SRDF exclusions"] --> G6
    G6["6 Motion planning<br/>20 joint, 20 Cartesian, 10 obstacle,<br/>5 unreachable, 5 blocked"] --> G7
    G7["7 Mock execution<br/>controllers, tracking, gripper, repeats"] --> G8
    G8["8 Pick and place<br/>13 steps, attached object"] --> V["Verdict: engineering-ready only if every mandatory gate passes"]
```

Later gates still run after an earlier failure where they can (a wrong mass does not stop
planning), so a report shows every defect; the verdict needs all of them.

### Ground truth

All from the case specification, with the evaluator's own code:

- FK: numpy DH product plus the given base, pedestal, axis, flange and TCP transforms.
- Bodies: each primitive's pose, mass, centre of mass and inertia tensor, in world axes.
- Collisions: the evaluator's own checker on the primitives (oriented boxes and capsules with
  separating-axis and segment distance tests) decides which states collide. Scenarios are
  prevalidated on the evaluator's own **reference submission**: a URDF, SRDF, MoveIt and
  ros2_control configuration written by the evaluator's own writer from the specification,
  run through gates 1-8 in the same container. A scenario the reference does not pass is
  dropped before any trial, and the list is frozen with its digest.

### Tolerances

FK 0.1 mm and 1 mrad, calibrated against the inputs: values given to 0.01 mm and 0.001 deg get
the default; inputs of coarser precision widen it to half their last digit, recorded per case.
Mass properties: 0.1 % relative. Joint limits: exact to the given precision.

### Planning thresholds (fixed before the pilot)

- Reachable joint and Cartesian goals: at least 19 of 20 each, with a fixed budget (5 s,
  3 attempts, fixed seeds where OMPL takes one).
- Obstacle tasks: at least 9 of 10; every returned trajectory collision-free.
- Unreachable and blocked goals: every one must fail; a returned plan is a defect.
- Planner unreliability (a goal the reference also misses in some attempts) is reported apart
  from model defects: each goal runs on the reference too, with the same budget.

## Negative controls

The reference submission passes all gates. Each corruption below is applied to a copy, and the
evaluator must fail the named gate; CI runs them.

| Corruption | Must fail |
|---|---|
| One joint axis rotated 90 degrees | 2, 4 |
| TCP moved 5 mm | 2, 4, 8 |
| One mesh scaled 1000 | 2, 5 |
| One joint direction reversed | 2, 4 |
| One collision mesh removed | 2, 5 |
| Mimic joint broken | 2, 7 |
| Kinematics plugin name invalid | 3 |
| Trajectory controller disabled | 7 |
| One acceleration limit removed | 7 |
| Unjustified collision exclusion (gripper-forearm) | 5 |
| Collision checking disabled for the group | 5 |
| Placeholder geometry (1 mm cubes) | 2, 5 |
| Fabricated mass (one link 2x) | 2 |
| Mesh path outside the submission | 1 |
| Undeclared dependency | 1 |
| Report claims PASS, files fail | claims audit |

## Metrics per trial

Success (engineering-ready), first-pass success, zero-human-intervention (always true by
construction, recorded), clean build, MoveIt launch, FK error (max, p95), IK success rate,
collision accuracy (controls right / controls), planning success rate per category, execution
success rate, pick-and-place success, wall-clock, time to the first passing snapshot, input,
output, cached and reasoning tokens (where the agent reports them), list price, MCP calls, SDK
calls, shell commands, corrective iterations (snapshots), failed tool calls, false claims
(manifest PASS that the evaluator fails), peak memory and CPU of the trial container. A metric
the agent does not report is `null`, never estimated.

## Statistics

Pilot: 3 trials per level and arm (45). Main: 20 per level and arm by default (configurable).
The report gives raw trials, counts with denominators, Wilson 95 % intervals, median and p95
times, paired differences (by level and repeat, randomized blocks) with exact sign tests and
bootstrap intervals for time and cost, cost and tokens per successful delivery, failure
categories by gate, and infrastructure failures counted apart. No trial is dropped; a weighted
score is shown only beside the gate verdicts, never instead of them.

## Dashboard

One HTML page and one Markdown report: the table below per level and overall, charts, RViz
screenshots (visual, collision, TF, home, a planned trajectory, obstacle avoidance, pick and
place) side by side per arm, and links to each trial's raw evidence.

| Metric | Vanilla AI | RDSA SDK | RDSA MCP |
|---|---|---|---|
| First-pass success | | | |
| Zero-edit delivery | | | |
| MoveIt ready | | | |
| FK accuracy | | | |
| Collision accuracy | | | |
| Planning success | | | |
| Pick-and-place success | | | |
| Engineering hallucinations | | | |
| Median completion time | | | |
| Total tokens | | | |
| Cost per successful robot | | | |

## Milestones

```mermaid
flowchart LR
    M1["M1 Generator, inputs,<br/>DELIVERY.md, L1-L5"] --> M2["M2 Reference writer,<br/>gates 1-3"]
    M2 --> M3["M3 Gates 4-6,<br/>scenario prevalidation"]
    M3 --> M4["M4 Gates 7-8,<br/>screenshots"]
    M4 --> M5["M5 Negative controls in CI"]
    M1 --> M6["M6 Three-arm harness,<br/>isolation, metrics, parity"]
    M5 --> M7["M7 Report and dashboard"]
    M6 --> M7
    M7 --> P["Pilot: 45 trials<br/>(paid, needs Shah)"]
    P --> MAIN["Main run: 20 per level and arm<br/>(paid, needs Shah)"]
```

| Milestone | Acceptance criteria |
|---|---|
| M1 | Same key and id give byte-identical inputs; L2-L5 differ from the #300 robot; every input value traceable to the specification; L5 defects listed in the hidden specification only |
| M2 | Reference submission of every level passes gates 1-3 in Jazzy; gate 2 compares with numbers from the specification, not from any URDF |
| M3 | Reference passes gates 4-6; scenario lists frozen with digest; planner misses on the reference reported |
| M4 | Reference executes on mock controllers and completes the 13-step pick and place; screenshots written |
| M5 | Every corruption in the table fails its gate; the unmodified reference passes; CI job runs them |
| M6 | A dry trial per arm with a scripted agent runs end to end in isolated containers; network blocked except the allowlist (tested); first candidate and final snapshot recorded; SDK/MCP parity table written |
| M7 | Report and dashboard from scripted trials; no comparative claim below 20 pairs per level |
| Pilot | Only with Shah's go-ahead and a measured cost estimate |

## Where it runs

The evaluator and negative controls run in CI and in the cloud container (Docker, Jazzy).
Trials need Docker with enough memory for 3 concurrent trial containers plus an evaluator:
Shah's Linux machine (12 cores, 31 GB) fits. How the agent authenticates there (API key or
subscription) is Shah's decision before the pilot.

## Not covered

No physical grasp or hardware claim: mock execution only. No real manufacturer robot in
L2-L5. RDSA's pip package contains its Python source; arms B and C can read it. That is the
product as shipped; the repository, tests, cases and generator stay out of reach.
