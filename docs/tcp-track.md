# A recorded TCP path against the model

`rdsa/rdsa/applications/tracking.py` (#330, epic #291) compares observed tool poses, paired with
joint states by [`recording.align`](recordings.md) (#329), with the model's forward kinematics.
It is offline and advisory: it never connects to a robot, never changes a model, a mapping or a
controller, and never approves a calibration.

```bash
python3 -m rdsa.applications.tracking --urdf arm.urdf --mapping mapping.json \
  --joints joints.csv --observations tcp.csv \
  --holdout-joints joints2.csv --holdout-observations tcp2.csv \
  --calibration calibration.json --position-mm 1 --angle-mrad 5 --out track.json
```

Exit 0: the report passes; 1: it fails; 2: unknown or not run; 3: bad input. `--redacted` writes
the result without a recorded value. The server has the same as `POST /api/track`, and the
browser shows it under **Recorded path** (`#/track`).

## Frames

The observations are given in `reference_frame` and are of `observed_frame`; the model frame is
`model_frame`, in the model's base (its root link). `calibration.reference_in_base` is where the
reference is in the base, and `calibration.observed_in_model` where the observed frame is on the
model frame, such as a marker on the flange. A frame left out counts as the same only where the
mapping gives both the same name. Otherwise `frames_aligned` is unknown with
`CALIBRATION_MISSING`, no residual is computed, and the recording cannot earn the independent
verification badge.

## Residuals

Per sample: `observed - predicted` in the base and in the predicted tool frame, its length, and
the shortest rotation angle between the orientations (q and -q are the same turn). Over all
samples, for position and angle: median with a 95% interval from order statistics, p95 (nearest
rank), max, rms and the worst sample, with its row in the recording. A sample farther above the
median than six robust deviations (and three tolerances) is an `outlier`: it stays in the
statistics and in the list, and is left out of the hypotheses. `exclusions` counts what was not
paired, the rows the readers refused, the outliers and the samples without orientation.

`tcp_residuals` passes when p95 of position and of angle are within the declared tolerance.

## Hypotheses

Each one is fitted on the fit samples and judged on the holdout: a second recording, or else the
last third of the samples in time.

| id | kind | the residual is |
| --- | --- | --- |
| `world_offset` | position | one vector in the base: the reference is off |
| `tool_offset` | position | one vector in the tool frame: the TCP is off |
| `world_and_tool` | position | both at once, only where they can be separated |
| `timing` | position, orientation | the velocity times a delay: the clock is off |
| `tool_rotation`, `world_rotation` | orientation | one turn in the tool frame, or in the base |

`separability` is 1 minus the largest singular value of the mean tool rotation: 0 when the tool
keeps one orientation, or turns about one axis only, so that in some direction a base shift and
a tool offset are the same. A hypothesis is supported when it is identifiable, leaves at most
half of the holdout residual, and does at least twice as well there as the next. The conclusion,
per kind: `within_tolerance`, `supported`, `ambiguous`, `underdetermined` (record more
orientations), `unexplained` (look at joint conventions, link lengths or the recording),
`no_data` or `unaligned`. Each estimate has a 95% half width from the fit's residual spread.

A supported hypothesis gives a draft: a TCP move in the model's source, a calibration of the
reference, or the mapping's observation clock offset, with its holdout residual before and after.
A draft is `status: draft`, `applied: false`, `needs_review: true`; nothing applies it.

## Warnings

Kept apart from model errors: `timing` (nearest-sample pairing, unpaired observations,
`TRACK_CLOCK_OFFSET`), `frames` (`CALIBRATION_MISSING`, `TRACK_FRAME_SHIFT`) and `evidence`
(`REPORT_CIRCULAR_EVIDENCE` for poses computed from the model, `TRACK_CONTROLLER_DERIVED`).

## The report

A `rdsa.verification-report` at level `recording` with the required checks `frames_aligned`,
`independent_evidence` and `tcp_residuals`. Its binding covers the model's sha256, the recordings'
sha256, the calibration revision, the mapping and the tolerance, so a report of one recording
never holds for another model or calibration. `independent` is the badge: the report passes.

Schema: `schemas/tcp-track-1.schema.json`. Tests: `rdsa/test/test_tracking.py`, on synthetic
ground truth (a 15 mm tool offset, a 12 mm base shift, 20 ms late stamps, a wrong joint zero, one
orientation only, an outlier, flipped quaternion signs).
