# Recorded joint and tool poses

`rdsa/rdsa/applications/recording.py` (#329, epic #291) reads recorded joint states and TCP
observations offline, so that a later comparison (#330) knows exactly which samples it may
pair. It never connects to a robot or driver, never publishes, never plays a bag back.

## The mapping

An `rdsa.recording-mapping` says what a recording cannot say by itself:

| Field | Meaning |
| --- | --- |
| `joints` | Column or controller name to model joint. Column order is never used |
| `model_joints` | The model's joints, in its order; samples come out in it |
| `joint_unit` | `rad` or `deg` |
| `continuous` | Model joints that wrap; they are unwrapped, so ±π is crossed the short way |
| `clock`, `observation_clock` | Column, whose clock (`controller`, `recorder`, `sensor`, `ros`), unit and offset in s |
| `observed_frame`, `reference_frame`, `model_frame`, `calibration_revision` | What an observation is, in which frame, aligned to which model frame |
| `origin` | `independent_measurement`, `controller_derived` or `model_derived` |
| `gaps`, `max_interval_s`, `max_skew_s` | Declared gaps, the longest span interpolated, the farthest pairing |

`requirements` lists what must be answered first: an unmapped model joint
(`CLARIFICATION_JOINT_MAPPING`), an ambiguous or unnamed time column, two clocks without an
offset (`CLARIFICATION_CLOCK`), and the origin (`CLARIFICATION_ORIGIN`).

## Reading

CSV rows stream through `joint_samples` and `observations`; memory does not grow with the file.
Every sample keeps its raw row. Rejected rows are counted by reason (`duplicate`,
`out_of_order`, `missing_joint`, `not_a_number`, `in_gap`) with their row numbers. A file out
of order is not re-sorted.

`bag_joint_rows` reads `sensor_msgs/JointState` of one topic from a rosbag2 file with
`rosbag2_py`, without `rclpy.init` or a node. Without ROS, `bag_available` is `not_run` and CSV
still works. Export other topics to CSV.

## Pairing

`align` pairs each observation with joint state: exact at the same time, else interpolated
between two samples at most `max_interval_s` apart with no declared gap between them, else the
nearest sample within `max_skew_s`. Anything else is not paired and is counted as `skew` or
`gap`. Its checks: `frames_aligned` (unknown until the three frames are named) and
`independent_evidence`, which fails with `REPORT_CIRCULAR_EVIDENCE` for poses computed from
the model itself and is unknown for poses from the controller's own kinematics.

## Sharing

`summary` gives counts, spans, settings and check statuses without one recorded value.
Recordings stay on this machine.

## Comparing

[tcp-track.md](tcp-track.md) (#330) compares the paired observations with the model.
