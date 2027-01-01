# Engineering handover bundle (#317)

`python3 -m rdsa.handover` writes what a receiving engineer needs to check a robot description later, without asking
anyone: the source revision, components and asset terms, mounting transforms, the kinematic graph, limits, masses,
collision shapes, named frames, what each target declares, every check of every report with its status, the Robot
Doctor findings (#311), the mechanical changes from a baseline (#312) and the reproduction steps.

```bash
python3 -m rdsa.handover robot.urdf --out handover/ \
  --report reports/build.json --doctor doctor.json --baseline before.urdf \
  --step "colcon build --parallel-workers 1 --packages-select robot_bringup"
```

From Python: `rdsa.handover.handover(model, evidence=..., doctor=..., diff=..., reproduce=...)` returns a `Handover`
([schema](../schemas/handover-1.schema.json)), and `rdsa.handover.render.write(bundle, folder)` writes the files.

## The files

| File | What |
|---|---|
| `index.html` | One page, styles inline, no script, image, font or link outside the bundle: it opens offline and prints. The kinematic graph is inline SVG with a text title, and every table has headers and a caption |
| `handover.json` | The same data, for machines |
| `bom.csv` | One row per component and per asset, with its license and sha256 |

Write the bundle beside the package it describes, never into it, so that the package's digest stays the one its
reports name.

## What it claims

Nothing stronger than the evidence. Each check row is copied from its VerificationReport: status, whether it is
required, level, target and version, runtimes, the artifact digest and the report's binding. Rows go failed first,
then unknown, not run and passed. With no report at all, the overall status is `not_run`, never pass. "Declared"
support of a target is its preflight on the model's features, labelled as not a verification. **Open items** is at the
top, in a thick frame that prints: failed, unknown and unrun checks, a failing Doctor, a change from the baseline,
links without mass, unknowns, withheld assets and missing reproduction steps.

No renderer or GPU is needed. Pictures from #244 can be added later; the page is useful without them.

## Bound to one workflow (#475)

A set of passing exports does not show that every runtime kept an off-axis TCP, a joint limit or the opening direction
of a gripper. `rdsa.handover.engineering.bind(model, artifacts=..., reports=..., approvals=..., workflow=...)` gives one
answer for one workflow, bound to its exact inputs and outputs, in `handover.json#engineering` (schema 1.1, additive):

| Field | What |
|---|---|
| `approvals` | The approval records of #466 (snapshot id, component, profile, revision, still current or why not) |
| `workflow` | The workflow's identity, plan digest and steps, as the caller names them |
| `artifacts` | Per target, the identity of the exported bytes and of what made them (target, version, exporter, options digest) |
| `evidence` | Every report, or every runtime of a gate report, with `applies` and the reason when it does not |
| `conventions` | From the frozen oracle, before any runtime ran: frames and their names per runtime, units, orientation convention, joint mapping and couplings, tolerances, sampled vectors and which are asymmetric |
| `stages` | `static`, `build`, `launch`, `runtime` and `physical`, each with its status, what it means and what it does not |
| `findings` | Each failed check with the joint or frame, the sample, the expected and measured values, the deviation and the tolerance |
| `outstanding`, `approved_losses`, `unapproved_losses` | What the model does not know, and which approximations of each exported target were approved |
| `summary` | The short answer for an agent, with links into `evidence/` |

Rules:

- A VerificationReport applies only to the artifact of its target with the same bytes and producer (`applies_to` of
  #236) and the approved model revision. A runtime gate report (#316) applies per runtime only where that runtime loaded
  the exported bytes, on the approved revision, with the oracle planned for. Anything else stays in the bundle with
  `applies: false` and its reason (`REPORT_STALE_BYTES`, `REPORT_PRODUCER_CHANGED`, `REPORT_STALE_REVISION`,
  `REPORT_NO_ARTIFACT`, `ORACLE_CHANGED`) and is never counted, in the stages, the check rows or the overall status.
- Stages are kept apart. Levels map to stages as follows: `generated`, `static`, `files`, `compile`, `stage`, `reload` are
  static; `build` is the ROS build; `runtime`, `load`, `kinematics`, `simulation`, `articulation`, `planning`, `mock` and
  `pybullet` are launch (a runtime loaded the artifact and compared it with the model it came from); the gate's
  `<runtime>.ran` is launch and its other checks are runtime observation, against poses worked out without any exporter.
  A physical audit is the physical stage. A stage with no applicable evidence is `not_run`, so a static pass next to a
  runtime that did not run gives `not_run`, never a runtime pass. The engineering status passes only when every stage
  passed.
- Reports stay outside the artifact digest: `write_evidence(bundle, folder, reports)` copies them into `evidence/` of
  the bundle, which is written beside the artifact, and writes `agent.txt`. In redacted mode the copies are scrubbed like
  the rest of the bundle, keys included, and writing refuses if a private string is still in a file.

From the command line, `--artifact TARGET=PATH` binds the bundle (the bytes are read then), and `--report` also takes
gate reports and physical audits:

```bash
python3 -m rdsa.handover robot.urdf --out handover/ --redacted \
  --artifact ros2_description=out/demo-ros2 --artifact mjcf=out/demo-mjcf \
  --report generated.json --report gate.json --oracle tests/runtime_gate/oracles/demo_cell.json \
  --approvals approvals.json --workflow export/demo --approve-loss geometry.mesh.collision
```

`tests/runtime_gate/run_gate.py` writes this bundle for every case of the gate matrix (`OUT/handover`), and
`ci_matrix.py` checks it: see [runtime-gate.md](runtime-gate.md#handover). Nothing in it certifies the real robot:
agreement of simulated runtimes with an oracle says nothing about hardware safety or dynamics.

## Redacted mode

`--redacted` (or `mode="redacted"`) makes a bundle to share:

- secrets in the environment and the home folder are removed (`redact` of #236), and so are absolute paths and
  `file://` addresses;
- every `--private` string, such as a customer's name, becomes `[private]`;
- meshes that match an `--exclude` pattern, or whose address is private, are left out and only counted;
- writing refuses, and writes nothing, if a private string would still be in any file.

Every name is escaped as text in the page, and a CSV cell that a spreadsheet would read as a formula (`=`, `+`, `-`,
`@`) starts with `'`.

## Stability

The same inputs give the same files. `generated_at` is the only metadata that can differ, and it is left out of the
bundle's `digest`.

## Limits

- The PDF is the browser's print of `index.html`. No PDF library is added.
- Doctor reports are read as JSON (`rdsa.doctor/1`). Only status, summary, groups, findings and what was not tested are
  taken.
