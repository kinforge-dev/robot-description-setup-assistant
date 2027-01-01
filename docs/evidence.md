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

## When an earlier result is used again (#468)

Every result names what it is about, and is used again only after that is checked:

| Reference | Names | Checked before reuse | Otherwise |
|---|---|---|---|
| Approved snapshot | project, revision and its digest, component identity, profile, asset and mesh digests ([authoring.md](authoring.md)) | the newest revision holds the same component and asset bytes | `current: false` with `component_changed`, `component_removed` or `asset_changed` |
| Resolved model | `model_revision`, `recipe_sha256`, `assets_sha256`, the mesh and source digests | the meshes and sources still hash the same | `HANDLE_STALE` |
| Export request | the model identity, target, target version, exporter version, options as the target normalizes them, output name, strictness, approved losses | `expected_revision` first, then the earlier artifact's inventory on disk | `REVISION_CONFLICT`; `ARTIFACT_CHANGED` when the earlier folder was changed |
| Published artifact | the inventory digest | the bytes on disk, by a live handle or, after a restart, by path, `expected_digest` and target (one resolver, `artifact_of`) | `ARTIFACT_CHANGED`, `ARGUMENT_CONFLICT` for a selector that does not match the handle |
| Verification subject | the artifact digest with the producer and runtimes, bound by `binding` | `applies_to`; a job's answer must name the same job, digest and level, and `job_status` identifies the artifact again | `REPORT_STALE_BYTES`, `REPORT_PRODUCER_CHANGED`, `REPORT_RUNTIME_CHANGED`, `JOB_RESULT_MISMATCH`, `ARTIFACT_CHANGED` |

What one change invalidates:

- A changed option changes the export request, so the earlier artifact is not reused. A report
  made with the earlier options is `REPORT_PRODUCER_CHANGED`. Reports about the new bytes are
  unaffected.
- A changed exporter or target version changes the export request, and an earlier report is
  `REPORT_PRODUCER_CHANGED`. The same bytes stay the same artifact.
- A changed runtime version leaves the artifact as it is, and a report made with the other
  version is `REPORT_RUNTIME_CHANGED`.
- Changed bytes invalidate every report about the earlier bytes (`REPORT_STALE_BYTES`). The
  reports are kept for the record and never count for the new bytes.

A report that does not say which bytes or options it is about is never confirmed for the
current ones: the readiness matrix shows it as UNCONFIRMED ([readiness.md](readiness.md)).
After a restart, a retained artifact is verified by its path and digest. No live handle is
needed or stored.

