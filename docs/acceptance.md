# The first MCP release gate (#266)

What has to pass before the first release of `rdsa-mcp`, and where each check runs. Each row is a
test in CI, not a manual step. No hosted endpoint, physical robot or GPU is needed for any of them.

## The request

UR10e on `pedestal_large`, moved 0.1 m and turned 90° about z, with a Robotiq 2F-85 on its flange.
The task asks for an arm rating of at least 10 kg and a reach of 1,300 mm
(`rdsa/test/test_spec.py`, `REQUEST`). The expected poses of its frames come from
`tests/acceptance/expectations.py`, which works them out from the Denavit-Hartenberg table of
Universal Robots and never reads a URDF.

## What is checked, and where

| Criterion | Test | CI job |
| --- | --- | --- |
| All seven tools through a real stdio client, with the real catalog | `rdsa/test/test_acceptance_mcp.py` | `build-and-test` (artifact `mcp-acceptance-jazzy`) |
| One revision gives a ROS 2 package and a URDF bundle | same | `build-and-test` |
| Both are verified over MCP (`generated` for the package, `static` for the bundle) and pass |  same | `build-and-test` |
| A report is bound to the digest of the files it checked | same, and `test_artifacts.py` | `build-and-test` |
| An unclear "10 kg" asks; a 10 kg workpiece is `GRIPPER_PAYLOAD_EXCEEDED` with no handle; an unknown part is `PART_NOT_FOUND` | `test_acceptance_mcp.py`, `test_resolve_assembly.py` | `build-and-test` |
| An existing destination is `OUTPUT_EXISTS`; an unknown handle is `HANDLE_UNKNOWN`; a broken package is inspected, not run, and left unchanged | `test_acceptance_mcp.py`, `test_inspect_tool.py` | `build-and-test` |
| A lost collision mesh, a stale handle and a changed mesh of the same size and time are refused | `test_resolve_assembly.py`, `test_artifacts_ros.py` | `build-and-test` |
| Cancellation stops the job and publishes nothing; earlier artifacts stay | `test_artifacts.py`, `test_mcp.py` | `build-and-test` |
| A missing runtime is `not_run`, never `pass`, and does not block a ROS-only success | `test_artifacts.py`, `docs/development.md` | `build-and-test` |
| A clean Jazzy build and the TF poses of the delivered package, with and without the prefix `left_` | `tests/acceptance/ros_acceptance.py` | `clean-workspace` |
| A reversed turn keeps every frame name and fails on its poses (`FRAME_POSE_MISMATCH`) | same | `clean-workspace` |
| Each archive in a workspace of its own: a missing pin fails whatever was built first (#246) | same | `clean-workspace` |
| The portable bundle opens outside the source tree, without ROS | `tests/acceptance/check_bundle.py` | `clean-workspace` |
| `rdsa-mcp` installed with pip in a Python without ROS: initialize, tools, capabilities, inspection, a ROS call that fails cleanly (#265) | `tests/mcp_smoke.py --ros-free` | `mcp-install` (3.10, 3.12) |
| The image's `rdsa-mcp` as the caller's user, writing only to the mounted folder (#265) | `tests/mcp_smoke.py --catalog` | `docker` |

The tests of MCP itself (`test_mcp.py` and the in-memory tool tests) need no ROS and run apart from
the sourced ones, which skip without `ament_index_python`.

## Not in this gate

- Simulators: MuJoCo (#253), USD (#255) and Isaac Sim (#256) come later. Isaac Sim needs an NVIDIA
  GPU and stays `not_run` until a supported machine runs it.
- The comparison across runtimes (#252) and scheduled heavy jobs (#269).

## Run it yourself

```bash
source /opt/ros/jazzy/setup.bash && source ~/rdsa_ws/install/setup.bash   # bootstrap.sh's workspace
cd rdsa && RDSA_ACCEPTANCE_REPORT=/tmp/acceptance.json python3 -m pytest test/test_acceptance_mcp.py
```

The workspace must be built with `--symlink-install`, as `bootstrap.sh` builds it: the bundle
copies a mesh only where it finds its package's license, which a plain install does not carry.
The clean-workspace checks are in [development.md](development.md#acceptance-checks-of-exported-packages).
