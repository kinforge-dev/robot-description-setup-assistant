# Diagnostics and verification reports (#236)

Every problem RDSA reports, through MCP, the HTTP API, the CLI or a test, is a `Diagnostic`
(`rdsa/rdsa/contracts/diagnostics.py`), and every result of a check is a `VerificationReport`
(`rdsa/rdsa/contracts/evidence.py`). Their JSON Schemas are in [`schemas/`](../schemas), and
[`schemas/examples/verification-report/`](../schemas/examples/verification-report) has one report
of each kind: only generated, built with ROS, a runtime that is not installed, a mesh that was not
looked at, and bytes that changed.

## A diagnostic

| Field | Meaning |
| --- | --- |
| `code` | Stable, `UPPER_SNAKE_CASE`, such as `GRIPPER_PAYLOAD_EXCEEDED` |
| `severity` | `error`, `warning` or `info` |
| `category` | What can be done about it: `input` (change the request), `environment` (a runtime or tool is missing), `artifact` (the files are wrong), `policy` (the workspace refuses it), `internal` (a bug). Filled in from the start of the code |
| `path` | The field of the input, such as `instances[1].parent.frame` |
| `entity`, `role` | The part, link, joint, file or URI, and what it is used as, such as `collision mesh` |
| `expected`, `observed`, `unit` | The values, in SI units |
| `evidence` | Where the observed value comes from, with secrets and the home folder hidden |
| `next_action` | What the user or agent can do |

## A check

Each check is `pass`, `fail`, `unknown` (looked, but cannot say) or `not_run` (not looked at,
such as for a runtime that is not installed). A level names the checks it requires. A report
passes only if every required check passed: a failure blocks it, and an unknown or a check that
did not run never counts as success. A required check that is not in the report is added as
`not_run`. `blocking` names the first reason, and every other finding stays. A check that breaks
becomes a failed check with `INTERNAL_CHECK_ERROR`, and the checks after it still run.

The `checks` of `assembly.json` v1 map as they mean: `true` is pass, `false` fail, `null` unknown
with the meshes that were not looked at, and a key that is not there `not_run`.

## Which bytes

A report names its subject by content, and is kept outside it:

- a file: `sha256:` of its bytes; its name does not count;
- a directory: `sha256:` of its inventory, the lines `<sha256> <size> <path>\n` sorted by path,
  `/` between folders. Links and special files are refused.

It also keeps the model revision, the recipe and assets digests, the target and its version, the
exporter, the options with their digest, and the runtimes with their versions. `binding` is the
digest of all of these. `applies_to(report, artifact, producer, runtimes)` says why an earlier
report does not hold: `REPORT_STALE_BYTES`, `REPORT_PRODUCER_CHANGED` (target, target version,
exporter or options), `REPORT_RUNTIME_CHANGED`, or `REPORT_TAMPERED`. A digest says which bytes a
report is about; it never gives permission to run them.
