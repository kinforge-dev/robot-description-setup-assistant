# Verification jobs outside the MCP process

MuJoCo, Gazebo and Isaac Sim each need their own runtime, and Isaac Sim needs an NVIDIA RTX GPU.
`rdsa-mcp` doesn't install or start any of them. A **job** hands one verification of an
exported artifact to a **runner** and returns at once, so the server keeps answering other
calls while the job runs. The code is in `rdsa/rdsa/jobs/` and the MCP tools are in
`rdsa/rdsa/mcp/jobs.py`.

```mermaid
flowchart TD
    A["start_verification_job"] --> B["Capability and policy check"]
    B -->|Default| C["local: CPU subprocess"]
    B -->|Configured and approved| D["container or external runner"]
    B -->|Hardware missing| E["not_run"]
    C --> F["Same job id and digest?"]
    D --> F
    F -->|yes| G["Report kept outside the artifact"]
    F -->|no, or late| H["Refused or dropped"]
```

## Tools

| Tool | What it does |
|---|---|
| `list_runners` | Probes each runner and starts nothing. Lists its capabilities (`cpu`, `gpu`), runtime, whether it is remote, whether it needs approval, and its estimated cost. |
| `start_verification_job` | Takes the arguments of `verify_artifact` (an artifact handle, or path, expected_digest and target, plus `level` and `allow_network`), along with `runner`, `timeout_s`, `runtime`, `capabilities` and `resources`. Returns the job id and its state. |
| `job_status` | Returns `queued`, `running`, `done` (with the VerificationReport), `not_run`, `timed_out`, `cancelled`, `rejected` or `failed`, and the reason. |
| `cancel_job` | Stops the worker and its process group, or the container, and removes what it made. An answer that arrives later is counted in `late_results_discarded` and is never used. |

The same calls work from Python through `rdsa.jobs.JobManager` (`runners()`, `submit()`,
`status()`, `wait()`, `cancel()`, `delete()`, `close()`).

## What a job is

A `JobRequest` ([schemas/job-request-1.schema.json](../schemas/job-request-1.schema.json))
names the job id, the artifact's digest and path, the target and options, the verifier level
(the profile), the model revision, the runtime image or version, the needed capabilities, a
timeout (at most 6 h) and resources (CPUs, memory, GPU, network). The network is off unless
the level needs it and the user allowed it.

A worker reads one request as JSON and writes one `JobResponse`
([schemas/job-response-1.schema.json](../schemas/job-response-1.schema.json)) of at most 1 MB.
The response holds a VerificationReport or an error diagnostic. The worker is
`python3 -m rdsa.jobs.worker`, which runs the same `rdsa.service.artifacts.verify` as
`verify_artifact`. A test checks that its report equals the in-process one, binding included.

RDSA refuses an answer (`rejected`, `JOB_RESULT_MISMATCH`) when its `job_id`, its
`artifact_digest`, its report's subject digest or its level differ from the request. A worker
refuses bytes that are not the ones the request names (`JOB_INPUT_REJECTED`). So a mixed-up
or late answer can never verify another artifact. When a done job is read with `job_status`,
the artifact is identified again: if its bytes changed after the job was submitted, the answer
keeps the report, which holds for the bytes the job verified, and adds the warning
`ARTIFACT_CHANGED`, so the report never stands for the artifact as it is now (#468).

| Final state | Code | Meaning |
|---|---|---|
| `done` | none | The report exists. It can still be `fail`, which is a model failure. |
| `not_run` | JOB_HARDWARE_UNAVAILABLE, RUNTIME_CONTAINER_UNAVAILABLE, JOB_RUNNER_NOT_CONFIGURED | The runner or its hardware is not here. The job was never started, and it never counts as a pass. |
| `timed_out` | JOB_TIMEOUT | The worker ran past `timeout_s` and was stopped. If a runner ignores its timeout, the manager ends the job after a grace period. |
| `cancelled` | JOB_CANCELLED | The caller stopped it. |
| `rejected` | JOB_INPUT_REJECTED, JOB_RESULT_MISMATCH, JOB_EVIDENCE_TOO_LARGE | The request or the answer was refused. |
| `failed` | JOB_INFRASTRUCTURE_ERROR | The worker didn't start, crashed or lost its machine. These are the only errors that are retried, `max_retries` times (default 1). |

Submitting refuses `JOB_RUNNER_UNKNOWN` and `JOB_REMOTE_NOT_APPROVED` before anything runs.

## Runners

- **local** is always there and is the default. It runs a subprocess in its own process group
  on this machine's CPU. A cancel or timeout sends SIGTERM to the whole group, then SIGKILL two
  seconds later.
- **container** exists only when configured with an image. It runs
  `docker run --rm -i --read-only --network none --cpus N --memory M` with the artifact mounted
  read-only at `/job/<name>`, and `--gpus all` only for a GPU job on a runner configured with
  `gpu: true`. On a cancel the container is removed with `docker rm -f`.
- **external** exists only when configured with an `https://` endpoint. It is remote. RDSA
  sends it an artifact only when the user approved that artifact's digest for that runner in
  the configuration. No MCP tool can approve, so an agent cannot approve for the user. After
  the approval, the runner receives a ZIP of the artifact's regular files and the request, and
  nothing else: no input folder, catalog or other artifacts.

By default `rdsa-mcp` has only the local runner, so it provisions no paid infrastructure and
sends nothing anywhere.

### Configuration

```yaml
# runners.yaml, used as: rdsa-mcp --output out --runners runners.yaml
max_retries: 1
retention: 50                 # jobs remembered; older reports are deleted
evidence_dir: /var/lib/rdsa/evidence   # optional: reports as <job_id>.json, outside artifacts
runners:
  - id: sim
    kind: container
    image: ghcr.io/example/rdsa-sim:2026.12   # holds rdsa and the simulator
    runtime: mujoco 3.3
  - id: isaac
    kind: external
    endpoint: https://gpu.example.org/rdsa/jobs
    capabilities: [cpu, gpu]
    runtime: isaac-sim 5.1
    cost: "about 1 USD per job on a rented RTX 4090 (estimate)"
    approved_digests:            # the user's approval, one artifact each
      - sha256:3f0c...
```

**Enabling the GPU profile**: add an external runner (or a container runner with `gpu: true`
on a GPU host), approve each artifact's digest, and restart `rdsa-mcp --runners runners.yaml`.
**Disabling it**: remove the entry or the `--runners` option. Jobs that ask for `gpu` then give
`not_run` with JOB_HARDWARE_UNAVAILABLE.

### Retention and deletion

Reports are kept in memory for the last `retention` jobs, and in `evidence_dir` if it is set,
never inside the artifact they describe. `JobManager.delete(job_id)` removes a job and its
file. Workers write only to temporary folders, which they remove. A container has a read-only
root and a tmpfs `/tmp`.

## The GPU runner contract (#256, #259)

An external runner implements one HTTPS endpoint (`rdsa/rdsa/jobs/http.py`):

```
POST <endpoint>
Content-Type: application/zip           the artifact's files
RDSA-Job-Request: <base64url of the JobRequest JSON>   artifact_path is "bundle.zip"

200 OK, application/json                a JobResponse with the same job_id and digest
DELETE <endpoint>/<job_id>              cancel; the runner stops and deletes the job
```

The runner must:

- unpack the bundle, check that its inventory digest (`rdsa.contracts.evidence.identify`)
  equals `artifact_digest`, and refuse with JOB_INPUT_REJECTED if it differs;
- run `python3 -m rdsa.jobs.worker` (or the same `verify`) with a registry that includes the
  simulator target, within `timeout_s` and the requested resources;
- answer `not_run` checks, never `pass`, when its runtime or GPU is missing;
- delete the bundle and any intermediate files once it has answered or been cancelled, and keep
  nothing of the user's files;
- state the device it needs. NVIDIA lists an RTX 4080 with 16 GB VRAM, 32 GB RAM and Ubuntu
  or Windows as the minimum for Isaac Sim. The cloud container used for CI has no GPU.

## CI

The required CPU checks don't depend on any GPU job. They run the local worker against a test
target and fake runners (`rdsa/test/test_jobs.py`): late answers, mismatched ids and digests,
retries, outages, missing GPUs, timeouts and cancels that leave no worker process, oversized
answers, retention, approval of remote runners, and the MCP tools over a real stdio client
while a job runs. GPU checks stay `not_run` until a runner exists. No workflow provisions one.
