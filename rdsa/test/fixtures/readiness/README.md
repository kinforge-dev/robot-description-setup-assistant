Runtime gate reports of #316 (PR 375), written by `tests/runtime_gate/run_gate.py OUT
--without tf` on the demo_cell fixture with MuJoCo 4.2.0 and no ROS: `gate-ok.json` with no
fault (TF withheld, so paired is not_run), `gate-yaw.json` with `--fault wrong_yaw`. Only
`rows` was emptied and `worst_failing` shortened to keep them small; the readiness readers do
not use either.
