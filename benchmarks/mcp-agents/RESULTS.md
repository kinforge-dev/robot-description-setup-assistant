# Results

Real agent runs of this benchmark, scored here with `bench.py score` and a ROS 2 Jazzy build
(`colcon build --packages-select` in `ros:jazzy`). The trials themselves are not in git: they
are generated files, and each holds the agent's whole transcript.

## RDSA's routes (#477), 2027-01-02

**Setup.** Case `custom-arm-valid` of case set v2 (f65899208ca8), scorer 2, master 8cd2560.
Model `claude-sonnet-5-6` with `--claude-code-one-model`. The runs used Claude Code on the
owner's Mac with `--claude-code-isolated` and `--no-containers`. The route trials are 5 each
with `--arm mcp --route <route> --repeats 5 --first-repeat 0`. The `all` trials are the MCP arm
of pairs 26-30, run the same day on the same master (`--arm both --first-repeat 25`). Prices
are Claude Code's list prices. The runs themselves were made on a subscription.

**Success and checks.** All 20 MCP trials succeeded with no manual edits. Each passed the clean
build, frame agreement and body agreement checks. None made a bogus claim, read the answer key,
or called a tool from outside the benchmark. So the routes differ only in time, calls and cost.

| Route | The server hides | success | median time | RDSA calls, median | replies not ok | list price, 5 trials |
|---|---|---|---|---|---|---|
| `all` | nothing | 5/5 | 41.8 s | 1 | 1 of 6 replies | 1.27 USD |
| `build_robot` | the workflow tools | 5/5 | 42.1 s | 1 | 1 of 6 replies | 1.16 USD |
| `workflow` | `build_robot` | 5/5 | 94.2 s | 20 | 18 of 96 replies | 3.01 USD |
| `granular` | `build_robot` and the workflow tools | 5/5 | 101.9 s | 16 | 13 of 85 replies | 2.97 USD |

Paired by repeat, `build_robot` took a median 52.1 s less than `workflow` and 55.1 s less than
`granular`. `workflow` took 6.6 s less than `granular`. No route failed where another succeeded,
so McNemar's test has nothing to count.

**Failures, counted apart from cost.** No trial failed. A reply that is not ok is a refusal or a
question that the agent then answered. The replies that were not ok:

- `build_robot` and `all`: one `start_verification_job` refused with `NETWORK_NOT_ALLOWED`,
  because the server was started without network verification.
- `workflow` and `granular`: `draft_generate` refused with `DH_MISSING_BASE` (5 of each) and
  `PROJECT_REVISION_CONFLICT` (5 of each). `export_model` refused with
  `ARGUMENT_INVALID_PACKAGE`, 8 times in `workflow` and 3 in `granular`.

**What the agents did on the `workflow` route.** None of the 5 agents called `plan_workflow`
or `run_workflow`. Each loaded them and then built the robot with the granular tools, following
`example:author-robot-from-dh-table`. `plan_workflow` takes a written plan, a recipe or the
exports of an approved model, and this case starts from raw files. So on this case, the
`workflow` route measures the granular tools with the workflow tools on offer. It does not
measure a run that goes through `run_workflow`.

### MCP against the baseline

| | With RDSA MCP | Without |
|---|---|---|
| Pairs 26-30 (master 8cd2560): median time | 41.8 s | 93.2 s |
| Pairs 26-30: mean time | 45.4 s | 95.6 s |
| Pairs 26-30: list price, 5 trials | 1.27 USD | 1.41 USD |
| Pairs 11-30, 20 pairs on 4 masters: median time | 48.3 s | 89.2 s |
| Pairs 11-30: list price, 20 trials | 5.88 USD | 5.72 USD |

All 40 trials of pairs 11-30 succeeded, with every check passing. Pairs 11-15 were run without
`--claude-code-isolated`, and two of those trials called a plugin of the operator's own
(#546). The report makes no comparative claim, because only one case of the seven in the set
was run.

### What these results do not show

- One case, one model, one operator's computer. The other six cases of the set were not run.
- Pairs 11-30 span four masters. The fixes in #546, #548 and #561 changed what the MCP arm does.
- Time is wall time on the operator's Mac, with the model's own variation. A single pair varies
  by about 20 s.

### Reproduce

Run from a checkout outside the trial folder, with the command template from the README:

```bash
python3 benchmarks/mcp-agents/bench.py run --case custom-arm-valid --arm mcp --route granular \
  --repeats 5 --first-repeat 0 --model claude-sonnet-5-6 --claude-code-one-model \
  --claude-code-isolated --no-containers --agent claude-code --out ~/rdsa-trials --command '...'
python3 benchmarks/mcp-agents/bench.py score ~/rdsa-trials --out scores.json \
  --build-command "docker run --rm -v {workspace}:/ws ros:jazzy bash -lc 'source /opt/ros/jazzy/setup.bash && cd /ws && colcon build --parallel-workers 1 --packages-select {package}'"
python3 benchmarks/mcp-agents/bench.py report scores.json --markdown report.md
```

Before scoring trials that were packed with macOS `tar`, delete the `._*` files that it adds,
or every trial is skipped as `artifact_changed`.
