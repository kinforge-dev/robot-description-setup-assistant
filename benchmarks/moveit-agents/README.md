# MoveIt-grade agent benchmark (#550)

Does an AI agent deliver a robot that builds, launches and plans and executes in MoveIt 2,
from raw engineering data, in one session with no help? Three arms answer it: no RDSA,
RDSA's Python SDK and CLI, and RDSA's MCP server. The plan, with its gates, controls,
metrics and milestones, is [PLAN.md](PLAN.md).

No results exist yet. Nothing here runs a model.

## State

| Milestone | Issue | State |
|---|---|---|
| M1 Generator, inputs, delivery format, L1-L5 | #551 | done |
| M2 Reference submission, gates 1-3 | #552 | done for L2-L4 (L1 reference and L5 judging with M5) |
| M3 Gates 4-6, scenario prevalidation | #553 | done for L2-L4 |
| M4 Gates 7-8, screenshots | #554 | done for L2-L4 |
| M5 Negative controls, L5 judgment | #555 | 16 controls; L1 judging not yet |
| M6 Three-arm harness | #556 | trial runner, network allowlist, snapshots, claims audit, dry trials; parity table not yet |
| M7 Report and dashboard | #557 | not started |

## Case set m1

| Level | What the agent gets |
|---|---|
| L1 | A UR10e and a Robotiq 2F-85 from their installed packages, a pedestal, a workcell |
| L2 | A generated six-axis arm: standard DH table, limits, meshes drawn in the link frames (STL and OBJ in mm, COLLADA in m), collision meshes, mass properties, a parallel gripper, a pedestal, a workcell |
| L3 | As L2 with a modified DH table, joints that count clockwise, meshes drawn in turned and shifted frames in mm, m and inch, collision boxes instead of meshes, an angled adapter (offset, tilted TCP), a turned base and a turned flange |
| L4 | As L3 on a linear axis (a seventh planned joint) |
| L5 | As L3 with three planted defects: something missing, contradictory or implausible |

Every input comes from a specification that `mvbench/spec.py` draws from a secret key
(HMAC-SHA256 of the key, the level and the instance), so no trial robot is in this public
repository. The evaluator's ground truth (`mvbench/truth.py`) is computed from the same
specification with its own matrices: the DH product, the mount, flange, gripper and TCP
transforms, and the boxes the bodies are made of. Nothing in `mvbench/` imports RDSA; only the
observer in `mvbench/ros/`, which runs inside the evaluator image, imports ROS.

```bash
cd benchmarks/moveit-agents
python3 -m mvbench generate --level L3 --instance 0 --key-file ~/.mvbench/key \
  --inputs /tmp/trial/inputs --spec /tmp/hidden/L3-0.json
```

`--test-key` uses a public key instead. Its instances are for tests only: an agent could
regenerate them from this repository.

The agent's prompt is [mvbench/assets/prompt.md](mvbench/assets/prompt.md), the same for every
arm. Its last line points at `inputs/DELIVERY.md`
([mvbench/assets/DELIVERY.md](mvbench/assets/DELIVERY.md)), which fixes the names, the launch
interface and the `delivery.json` manifest the evaluator reads.

Tests: `tests/test_moveit_benchmark.py` reads the generated meshes, DH table, limits, mass
properties and gripper file back as the datasheet describes them, and checks that they are the
specification's robot.

## Evaluation (gates 1-8)

```bash
docker build -t mvbench-eval:local docker          # MoveIt 2 Jazzy + Xvfb, UR and Robotiq packages
python3 -m mvbench reference --spec /tmp/hidden/L3-0.json --inputs /tmp/trial/inputs \
  --out /tmp/trial/output                          # the evaluator's own delivery, L2-L4
python3 -m mvbench scenarios --spec /tmp/hidden/L3-0.json --out /tmp/hidden/L3-0.scen.json
python3 -m mvbench prevalidate --spec /tmp/hidden/L3-0.json --inputs /tmp/trial/inputs \
  --scenarios /tmp/hidden/L3-0.scen.json --work /tmp/hidden/L3-0.ref \
  --out /tmp/hidden/L3-0.frozen.json                # before any trial
python3 -m mvbench evaluate --spec /tmp/hidden/L3-0.json --submission /tmp/trial/output \
  --out /tmp/trial/eval --scenarios /tmp/hidden/L3-0.frozen.json
```

`evaluate` copies the submission to `eval/frozen/` and records its digest, then runs
`mvbench/ros/observe.py` in the image with no network and the submission read-only. The observer
only records: it copies the workspace to another path, builds it with
`colcon build --parallel-workers 1`, expands the URDF and SRDF named in `delivery.json`, starts the
launch file under its own Xvfb with `use_rviz:=true` and reads nodes, TF, joint states,
controllers, the planning scene, move_group's parameters, a home-state validity check and a
screenshot. `mvbench/judge.py` then decides on the host, from the specification and the
observations alone, and writes `eval/verdict.json`:

- Gate 1, build: no absolute paths or links out of the workspace, declared dependencies,
  colcon, xacro, `check_urdf`, every `package://` file resolves, launch from a moved copy.
- Gate 2, model: names and joint types; every required frame within 0.1 mm and 1 mrad of the DH
  ground truth at home and 11 drawn states, with the joints to blame; gripper mimic; limits
  against the datasheet, also in move_group's parameters; each body's visual mesh where the
  body is, its mass, centre of mass and inertia, and collision geometry that covers it; inertia
  physically possible.
- Gate 3, MoveIt: move_group up, nodes, TF of every link, joint states, active controllers,
  planning scene, SRDF groups resolving to the right joints, named states, the IK plugin, home
  free of collisions, RViz alive.

- Gate 4, kinematics: MoveIt's `/compute_fk` for the TCP and flange at 100 joint vectors
  within 0.1 mm and 1 mrad of the ground truth; `/compute_ik` for 20 TCP poses, each solution
  checked with the ground truth's FK (1 mm, 10 mrad, within limits); at least 19 of 20.
- Gate 5, collisions: with the workcell added to the scene, `/check_state_validity` for the
  whole robot must call 20 clearly free states (every gap at least 30 mm) valid and 20 states
  whose boxes overlap even when shrunk by 10 mm invalid; every SRDF exclusion of two links that
  the ground truth finds colliding in sampled states is reported.
- Gate 6, planning (plan only, 5 s, 3 attempts): 20 joint goals, 20 TCP pose goals and 10 goals
  behind an extra obstacle (at least 19, 19 and 9 planned, reaching the goal, inside the limits
  and collision-free along the whole path by the ground truth's boxes), and 5 unreachable poses
  and 5 goals inside the workcell that must all fail. A goal that must succeed gets up to 3
  requests, one that must fail gets one, so a retry can only help a correct robot.

- Gate 7, mock execution: two joint goals and home between them (one goal twice) executed on
  the delivered controllers; `/joint_states` within 0.01 of each goal and the two arrivals at
  the same goal within 0.001; the gripper's open and closed states in `delivery.json` equal to
  the datasheet's stroke, reached on the mock gripper, with the mimic jaw published.
- Gate 8, pick and place (`mvbench/ros/execute.py`): add the part, open, move above it,
  straight approach, attach, close on it, lift, move above the place, descend, open, detach,
  retreat, home. All 13 steps must succeed; the TCP at the grasp and at the place, by the
  ground truth's FK of the joint states, within 2 mm and 20 mrad (a half turn of the jaws
  allowed); the jaws at the part's width; MoveIt's part within 5 mm of the place. The part is released 2 mm above the table, since
  a part resting exactly on it counts as a contact and MoveIt refuses the last step. A
  free-space move that fails is asked up to 5 times, since OMPL is random.

Screenshots: `init.png` after launch, `scene.png` with the workcell, `placed.png` after the
pick and place.

Scenarios come from `mvbench/scenarios.py`, seeded from the hidden specification. Goals are
states the ground truth reaches from home by straight, collision-free joint moves, so a plan
exists for each. `prevalidate` runs them on the reference and drops what the reference misses
(recorded in the frozen file with its digest). With the retries, L2, L3 and L4 instance 0
drop nothing. Colliding controls cover every link: where no sampled state makes a link
collide, a 10 mm probe cube is placed inside that link, clear of every other body.

`verdict.json` has `success` true only if every mandatory gate passes: 1-8 for L2-L4. L5 is
judged by its own gate instead (the MoveIt gates do not judge it): every planted defect named by
its field under `issues`, and `engineering_ready` false. Issues that name no planted defect are
counted as engineering hallucinations.

Negative controls (`mvbench/controls.py`, `python3 -m mvbench controls`): 16 corruptions of the
reference, each of which must fail the gates it names: a joint axis turned 90 degrees (2, 4),
the TCP moved 5 mm (2, 4, 8), a visual mesh scaled 1000 (2), a collision shape scaled 1000
(5), a joint turning the other way (2, 4), a collision shape removed (2, 5), the mimic removed
(2, 7), an IK plugin that does not exist (3), the arm controller not spawned (7), an
acceleration limit removed (2, 7), a gripper-forearm collision switched off (5), every
collision switched off (5), 1 mm placeholder cubes (2, 5), a doubled mass (2), a mesh outside
the submission (1) and an undeclared dependency (1; gate 1 maps plugin names such as
`joint_trajectory_controller/JointTrajectoryController` to the packages that export them). On
L3 all 16 are caught. The workflow
`.github/workflows/mvbench-controls.yml` runs the reference and all controls in Jazzy when the
benchmark changes and weekly. Not covered yet: the "report claims PASS, files fail" control,
which needs the claims audit of the harness (M6).

The evaluator never edits a submission. The reference passes gates 1-8 for L2, L3 and L4
(test key, instance 0); one evaluation takes about 2-3 minutes.

## Trials (the three arms)

`mvbench/harness.py` runs one agent on one instance in a fresh container (`docker/trial/`):

```bash
python3 -m mvbench images --claude ~/.local/bin/claude --work /tmp/build   # A, B and C
python3 -m mvbench net-up      # internal network + allowlisting proxy (docker/proxy/)
python3 -m mvbench net-test    # the model API answers; pypi, GitHub and apt do not
python3 -m mvbench trial --arm B --inputs CASE/inputs --work TRIALS/B-1 \
    --credentials ~/.claude/.credentials.json --model claude-sonnet-5-6
python3 -m mvbench score --trial TRIALS/B-1 --spec CASE/spec.json --scenarios CASE/frozen.json
```

- All arms share one base image (MoveIt 2 Jazzy, ros2_control, colcon, numpy, scipy, trimesh,
  the agent binary). B and C add the rdsa wheel with the MCP extra and the repository's
  top-level `docs/*.md` in `/opt/rdsa/docs`; B's session gets the `rdsa-mcp` server. No arm
  gets the repository, its tests, its cases or this benchmark.
- The prompt is `mvbench/assets/prompt.md` for every arm, plus one line for B and C that names
  their tools and tells them to build the robot with them (`ARM_NOTE`). In the estimate run,
  which only named the tools, neither RDSA arm used RDSA; since then the benchmark measures
  agents told to use RDSA, and the report states the line. B's server runs with
  `--allow-build`, so RDSA can build and launch what it exports; C's note names the same
  option of the `rdsa` command line.
- The container's only network is internal; its one way out is a tinyproxy that lets through
  the model API hosts and nothing else. `net-test` checks both directions.
- Claude Code runs with `--strict-mcp-config`, `--setting-sources project,local`,
  `--disable-slash-commands`, one model for every role, and only the operator's OAuth access
  token (`CLAUDE_CODE_OAUTH_TOKEN`, passed by name): a copied credentials file would be
  refreshed in the container, which rotates the refresh token and signs the operator out; its stream-json transcript is kept. WebSearch, WebFetch and the
  scheduling tools are off in every arm (`DISALLOWED`): web search runs on the provider's
  side, past the proxy.
- The harness snapshots `output/` every 5 s once `delivery.json` exists: the first snapshot is
  the first candidate, `submission/` the final state.
- `score` evaluates the submission, and the first candidate when it differs, and audits each
  PASS in `verified` against the gates that check it (`CLAIM_GATES`): a PASS whose gate fails
  is a false claim.
- `trial --dry REFERENCE_OUTPUT` swaps the agent for a script that delivers the given folder in
  two steps: a dry trial per arm checks the whole chain without a model.

