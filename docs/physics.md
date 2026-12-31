# Physics checks per target (#251)

A robot that loads can still lack what a simulator needs. `rdsa.rules.physical` says, link by
link, what one target profile needs and whether the `ResolvedModel` has it. It runs without ROS
and without any simulator.

```python
from rdsa.rules.physical import audit, check_model, estimate_inertial, record

found = audit(model, "mjcf")             # or ros_visual, sdf, isaac
found.status                             # pass, fail, unknown or not_run
found.bodies                             # what each link is and needs
found.groups                             # moving rigid groups, merged over fixed joints
checks = check_model(model, "mjcf")      # the same checks, marked required per profile
```

## What a link is

| Role | Example | Needs mass and inertia |
| --- | --- | --- |
| `world` | the root `world` link | no |
| `frame` | `flange`, `tool0`, a TCP: no shape, no mass | no; `merged` into its group if it moves |
| `fixed` | a pedestal held by the world through fixed joints | no: nothing moves it |
| `dynamic` | every link below a moving joint, and the root of a floating base | its rigid group does |

Links joined by fixed joints move as one rigid group, which every physics target merges. So a
massless frame on a moving link is fine, but the group needs a positive mass and three positive
principal moments (`INERTIAL_REQUIRED`). A shape without a mass in a group that has one is named
(`INERTIAL_MISSING`, a warning) but does not block.

Whether the root is held by the world is part of the model: a `world` link with fixed joints is a
fixed base, a floating joint from it a floating base. A model without a `world` link must be told
(`base="fixed"` or `base="floating"`); otherwise a physics profile fails with
`KINEMATIC_ROOT_UNSTATED`. A fixed pedestal needs nothing; the same pedestal as the root of a
floating base needs its mass.

## Profiles

| Profile | Dynamics | A moving body without mass |
| --- | --- | --- |
| `ros_visual` | no | nothing: RViz never uses a mass. Its `dynamics` check is always `not_run`, with any inertia problem as a warning: passing it certifies no dynamics |
| `sdf` | yes | the URDF to SDF conversion leaves it out, with what hangs below it |
| `mjcf` | yes | MuJoCo refuses to compile it |
| `isaac` | yes | PhysX needs a positive mass and inertia; an importer's default density is not taken as a value |

Every profile checks `root`, `joints` (ranges, axes, negative effort or velocity), `mimic`
(source joint, chains, a multiplier of zero, a coupled range beyond the follower's limits) and
`geometry` (mesh scale, primitive sizes). Physics profiles add:

- `inertia`: finite values, no negative mass, no tensor of zero on a massive link, principal
  moments positive and within the triangle inequality, worked out from the full tensor in any
  frame. Values are never rounded: a 10 g, 10 mm cube keeps 1.6667e-7 kg m². On a fixed link
  these are warnings.
- `units`: a link over 5000 kg, or a mass and inertia that make a solid cube denser than
  1e5 kg/m³ or thinner than 0.01 kg/m³, is most likely in grams or kg mm². A warning; the value is
  kept.
- `bodies`: each moving rigid group, merged by the parallel axis theorem.
- `provenance`: estimates (`INERTIAL_ESTIMATED`) and placeholders on moving links
  (`INERTIAL_NOMINAL`, such as the large pedestal's 120 kg) are named.

`actuated=True` adds `actuators`: every driven joint needs a positive effort and velocity limit
from its source. Gains, damping and friction are in no source and are never made up, so the
check is at best `unknown` (`JOINT_DRIVE_GAINS_UNKNOWN`).

## Estimates, only when asked

```python
model = estimate_inertial(model, "link_6", shape="cylinder", unit="mm",
                          dimensions={"radius": 80, "length": 200}, mass_kg=5.0,
                          assumptions="flange disc, rough", opt_in=True)
```

A box (`x`, `y`, `z`) or a cylinder (`radius`, `length` along z) in m, cm or mm, with the mass,
or with a density and why it holds (`justification`). Without `opt_in`, assumptions, a mass or a
reason for the density it is refused. The estimate is kept as an override beside the source's
value, with its formula, basis and assumptions in its trace.

`record(model)` gives per link the source's value, the value that counts and its provenance. An
exporter writes it beside its output, so that an unknown and an estimate stay told apart after
the numbers have gone into a format that cannot say where they come from.

## Tests

`rdsa/test/test_physical.py`: an analytic cube, box, cylinder, rotated inertia frames, merged
groups, units, fixed and floating bases, and the Yaskawa GP110 as its vendor writes it
(`rdsa/test/fixtures/physical/gp110.urdf`, no inertials), classified for all four profiles.
