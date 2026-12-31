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
