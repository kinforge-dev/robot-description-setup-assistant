# MoveIt-grade agent benchmark (#550)

Does an AI agent deliver a robot that builds, launches and plans and executes in MoveIt 2,
from raw engineering data, in one session with no help? Three arms answer it: no RDSA,
RDSA's Python SDK and CLI, and RDSA's MCP server. The plan, with its gates, controls,
metrics and milestones, is [PLAN.md](PLAN.md).

No results exist yet. Nothing here runs a model.

## State

| Milestone | Issue | State |
|---|---|---|
| M1 Generator, inputs, delivery format, L1-L5 | #551 | this folder |
| M2 Reference submission, gates 1-3 | #552 | not started |
| M3 Gates 4-6 | #553 | not started |
| M4 Gates 7-8 | #554 | not started |
| M5 Negative controls | #555 | not started |
| M6 Three-arm harness | #556 | not started |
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
transforms, and the boxes the bodies are made of. Nothing in `mvbench/` imports RDSA or ROS.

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
