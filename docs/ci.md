# Robot regression checks in CI

`rdsa-ci` (#315, epic #289) checks the robot descriptions of a repository on every pull request and fails the job
when a change breaks a model or moves it away from its reviewed state. It composes Robot Doctor
([doctor.md](doctor.md)) and the mechanical diff ([model-diff.md](model-diff.md)); it adds no checks of its own.

For each model in the policy it:

1. runs Doctor's static checks (nothing of the description runs: no xacro, launch file or script);
2. compares the URDF and every mesh it uses with the **baseline**, the last reviewed state, and computes how far the
   policy's frames move at the policy's poses;
3. in trusted mode only, runs the model's execution profiles (such as `mujoco`), or reuses their earlier pass when the
   input digest is the same as in the baseline;
4. sorts each finding into new failures, accepted debt, resolved debt and required checks that did not run.

```bash
pip install 'rdsa @ git+https://github.com/sshaizkhan/robot-description-setup-assistant@<tag>#subdirectory=rdsa'
rdsa-ci --repo . check --base-rev origin/main --evidence rdsa-ci-evidence
```

The local command and the CI job are the same command; their `report.json` differ only in `run` (time, host, CI
provider), which `rdsa.ci.report.normalized()` drops.

## Policy: `rdsa-ci.yaml`

```yaml
version: 1
baseline: .rdsa/baseline          # folder of the reviewed state, relative to the repository
models:
  - name: arm_a                   # lower_snake_case, unique; names its baseline copy
    path: .                       # what Doctor reads: a package folder or the repository
    entry: arm_a/urdf/arm.urdf    # the URDF, relative to path; xacro is never expanded in CI
    target: ros2_description      # optional: also check what this target needs
    profiles: [mujoco]            # optional: execution profiles, trusted mode only
    frames: [tool0]               # frames whose pose is compared; default all
    relative_to: base_link        # optional: also compare relative to this frame
    poses:                        # named joint values, rad or m; the zero pose is always compared
      home: {joint_1: 0.5, joint_2: 1.0}
tolerances:
  position_m: 1.0e-6
  angle_rad: 1.0e-6
fail_on:
  changes: true                   # a mechanical change against the baseline fails until accepted
  warnings: false                 # a warning that is not accepted fails
```

A complete sample consumer, with two arms sharing one tool mesh package, is in
[`rdsa/test/fixtures/ci_consumer`](../rdsa/test/fixtures/ci_consumer). RDSA's own CI checks it on every push.

## Baseline

`rdsa-ci accept --reason "<why>"` writes `<baseline>/baseline.json` and a copy `<model>.urdf` of each URDF. The JSON
records per model the URDF and mesh digests, Doctor's input digest, the findings accepted as debt with the reason,
and, after `accept --mode trusted`, the profiles that passed. The reason is required (`CI_REASON_MISSING`).

Accepting is a commit like any other: it goes through review. A reviewer sees in the diff which finding ids were
accepted and why, and which digests changed.

## Trust model

A pull request, also one from a fork, must not be able to approve itself or run code on a machine that has secrets.

- **Policy and baseline come from the base revision** (`--base-rev`, in the reusable workflow the pull request's base
  commit). Edits to them in the pull request are reported as `baseline_update: proposed` (`CI_BASELINE_EDITED`) and do
  not count: a contribution that accepts its own failure still fails.
- `--allow-baseline-update` uses the working tree's edits (`applied`). Use it only in a reviewed, trusted run.
- **Untrusted mode** (the default) starts no runtime. A model's profiles are reported `not_run`
  (`CI_PROFILE_NOT_RUN`), and the run is `incomplete`, unless the baseline holds their pass for the same input digest.
- **Trusted mode** runs the profiles through the workspace runner, the declared operation `mujoco.compile` only. The
  reusable workflow uses it only when the caller passes `trusted: true`, which the example does for pushes to the
  default branch and manual runs, never for `pull_request`.
- The static job has `contents: read`, checks out with `persist-credentials: false`, reads no secrets and never uses
  `pull_request_target`.
- If the base revision has no policy yet (the pull request that adopts rdsa-ci), the head policy is used, but there is
  no trusted baseline: `CI_BASELINE_MISSING`, outcome `incomplete`. Merge the adoption with a reviewed baseline first.

## Outcomes and exit codes

| Outcome | Exit | When |
|---|---|---|
| `pass` | 0 | No new failure, every required check ran. Accepted debt is allowed |
| `new_failures` | 1 | A new error (also `CI_ENTRY_MISSING`), an unaccepted change (`fail_on.changes`) or pose move (`CI_POSE_MOVED`), or an unaccepted warning with `fail_on.warnings` |
| `invalid_config` | 2 | `CI_POLICY_MISSING`, `CI_POLICY_INVALID`, `CI_BASELINE_INVALID`, `CI_BASE_INVALID` (a base revision that is not a plain git name) |
| `incomplete` | 3 | A required check did not run: a profile in untrusted mode, a missing runtime, an unread mesh, no trusted baseline |
| `infrastructure_error` | 70 | rdsa-ci itself failed (`CI_INFRASTRUCTURE`) |

A missing runtime never passes. New failures win over incomplete: a run with both exits 1 and also lists what did
not run.

Each item names its model, code, severity, file, entity, a message and the next action. A pose move names the joint
it is attributed to (from [model-diff.md](model-diff.md)), for example a 15 mm shift of `tool0` at `home` caused by
the origin of `joint_2`.

## Evidence

`--evidence <folder>` writes:

- `report.json`: the `rdsa.ci-report/1` report (`rdsa/rdsa/ci/report.py`);
- `junit.xml`: one test suite per model with the cases `doctor`, `baseline` and `required checks`; each new failure
  or check that did not run is a failure of its case, and accepted debt goes to `system-out`;
- `summary.md`: the job summary, also appended to `$GITHUB_STEP_SUMMARY`.

`--annotations github` (the default on GitHub Actions) prints one `::error` or `::warning` per item, at the file.
The reusable workflow uploads the folder as an artifact, kept `retention-days` days.

A passing summary:

```markdown
## Robot regression checks: PASS

2 models pass

Mode `untrusted`, policy and baseline from `origin/main`.

### arm_a: Doctor pass, baseline equivalent

### arm_b: Doctor pass, baseline equivalent
```

A failing summary, after deleting one collision mesh of `arm_b`:

```markdown
## Robot regression checks: FAIL

1 new failures in 1 models

### arm_b: Doctor fail, baseline unknown

**New failures**

| Code | Where | What | Next |
|---|---|---|---|
| `MESH_MISSING` | `link:link_1` `arm_b/urdf/arm.urdf` | the collision mesh of link:link_1 does not exist | Add the file at that path or correct the filename. |

**Required checks not run**

| Code | Where | What | Next |
|---|---|---|---|
| `MESH_UNREAD` | `link_1` `arm_b/urdf/arm.urdf` | the content of the collision 0 mesh of link link_1 was not read in the candidate: it cannot be called unchanged | Make the input readable so it can be compared with the baseline. |
```

## Runners

| Runner | File | Exercised |
|---|---|---|
| GitHub Actions, reusable workflow | [`.github/workflows/rdsa-check.yml`](../.github/workflows/rdsa-check.yml) | Yes: job `robot-checks` of RDSA's CI runs it on the sample consumer, with the runtime job |
| GitHub Actions, consumer workflow | [`docs/ci-examples/github-consumer.yml`](ci-examples/github-consumer.yml) | Linted with actionlint in CI; calls the exercised reusable workflow |
| Command line, any CI | `rdsa-ci check` | Yes: the `mcp-install` CI step runs it on a copy of the consumer, expects exit 0, deletes a mesh and expects exit 1 (the negative control) |
| GitLab CI | [`docs/ci-examples/gitlab-ci.yml`](ci-examples/gitlab-ci.yml) | No. Same command; written, not run |
| Container | [`docs/ci-examples/Dockerfile`](ci-examples/Dockerfile) | No. Run it with `--network none` and the repository mounted at `/repo` |

Call the reusable workflow at a release tag of RDSA, not `@master`, so a consumer's results change only when it
updates. Inputs: `working-directory`, `policy`, `rdsa-version`, `use-pr-base` (keep `true`), `trusted`,
`runtime-runner`, `runtime-timeout-minutes`, `retention-days`, `expected-exit`.

A GPU runner is opt-in: pass `runtime-runner` (for example a self-hosted `gpu` label) on trusted runs. The default
runtime job is CPU only. Isaac Sim profiles do not exist yet; when they do, they report `not_run` on CPU runners.

## Pinned dependencies

- `mujoco==4.2.0` in the runtime job and the container.
- `actions/checkout` and `actions/upload-artifact` pinned to commits (checked by `tests/test_workflows.py`).
- The container starts from a pinned `python:3.12-slim` digest.
- rdsa itself at `rdsa-version`; pin it to a tag.
