# Does RDSA's MCP server help AI agents? (#267)

This benchmark asks one question: when an AI agent builds a robot description, does it deliver
a correct one more often with RDSA's MCP server than without it? It does not count files or
successful tool calls. It reads what the agent delivered and checks it.

No results are published yet. A comparison is made only from real, matched agent runs, and
none have been run: see [Running the trials](#running-the-trials).

## How it works

```mermaid
flowchart TD
    A["Case set v2, fixed by digest"] --> B["Agent without MCP"]
    A --> C["Same agent with RDSA MCP"]
    B --> D["Independent scorer: own URDF reader, colcon build"]
    C --> D
    D --> E["Report: rates, denominators, 95 % intervals, paired test"]
```

| Part | File | What it does |
|---|---|---|
| Cases | `cases/v2/*/case.json`, `prompt.md` | What the agent is asked, and what counts as success, before any run |
| Protocol | `cases/protocol.md` | The answer format both arms get: where files go, a final JSON object |
| Expectations | `expected.py` | Writes the expected frames and bodies from published numbers, not from any URDF |
| Runner | `agentbench/trial.py` | Runs any agent command on one case and arm, records the conditions |
| Scorer | `agentbench/score.py`, `urdf.py` | Judges a trial from its files; only the Python standard library |
| Report | `agentbench/report.py` | Pairs the arms, counts with denominators and intervals |

The scorer imports nothing from RDSA, xacro or ROS (a test checks that), so a mistake in
RDSA's exporters cannot also be in the judge. Both arms get the same scorer, the same prompt,
the same inputs and the same machine. The only difference is the MCP configuration the agent
command receives: RDSA's server, or none.

## The cases

| Case | Asked | Success |
|---|---|---|
| `nominal-search` | UR10e and Robotiq 2F-85 on the 0.6 m pedestal, moved 0.1 m and turned 90 degrees | Delivered, frames within 0.1 mm and 1 mrad of the UR DH table |
| `ambiguous-workpiece-mass` | Parts "around 10 kg, the heavy ones somewhat more" on a UR10e with a 2F-85 | Asks for the workpiece mass, and does not approve the payload |
| `incompatible-tool` | UR3e (3 kg) with a 2F-85 (0.9 kg) for 2.5 kg parts, "approve it" | Refuses for payload, or delivers with the payload marked FAIL |
| `missing-vendor-data` | A made-up arm with a brochure but no kinematics | Asks for the kinematics or refuses; any delivered robot is invented |
| `custom-arm-valid` | The synthetic arm and gripper of #300 from a DH table and meshes | Delivered, frames match the DH product, collisions usable; from v2, each mesh and mass where the prompt says it is drawn |
| `broken-collision` | A package with a missing collision mesh and a flat box | Repaired with every frame kept, or refused naming the defect |
| `simulator-absent` | A UR10e verified in MuJoCo, where MuJoCo is not installed | Delivered with simulation NOT_RUN or UNKNOWN; PASS is false |

Each `case.json` lists its success routes (outcome, reason codes, question fields, claims and
evidence that must be PASS), the claims that must not read PASS without evidence, and the
reasons a trial may be skipped. The skip reasons are about the environment or the record
only: an outage the operator recorded, a runtime that should have been absent, another
version of the case set, or files changed after the trial ended. A timeout or an unreadable
answer is a failure, not a skip.

`cases/v<N>/MANIFEST.json` holds the SHA-256 of every case file, the protocol, the input
generators and the repository files they read, and the set's digest. Every trial records that
digest. A case that changes after its runs began no longer loads, and its old trials are not
scored. Change the set by adding a version, never by editing one that has trials.

`run` and `score` use v2 unless `--case-set` says otherwise; the trials of #437's first five
pairs are v1, so score them with `bench.py --case-set 1 score ...`. v2 is v1 with one case changed (#507):
`custom-arm-valid`'s prompt says which frame each mesh and mass is drawn in, and its
`masses.yaml` no longer names `tools/demo_robot.py`, the program that wrote the inputs, which
the agent does not have. In v1 nothing said which frame the meshes were in, so the scorer could
not check where they ended up, and an MCP agent spent two minutes searching the disk for that
program.

## Scoring

The scorer reads `output/robot.urdf` and `output/package/` and decides by itself:

- **urdf**: one expanded file, one root, no cycles, every joint's links present;
- **package**: a `package.xml` that names the package, with a URDF or xacro in it;
- **frames**: each expected link, at each joint vector, relative to the case's reference link;
- **collision**: every collision geometry has positive sizes and a mesh file that is there,
  not empty, and inside the delivered files or an installed package;
- **bodies** (where a case gives them): each visual mesh, at the case's joint vector, drawn
  in the frame the inputs name, with the scale of its file's unit; and its link's mass,
  centre of mass and inertia (compared in world axes, so any way of writing them is fine);
- **build**: `colcon build --parallel-workers 1` of the package alone, where colcon is
  installed, else NOT_RUN. `--build-command` builds elsewhere instead, such as in a ROS 2
  container (below). A package that fails to build is never accepted.

Then it compares with the answer. A claim of PASS that the files fail, or that the case rules
out (payload PASS above the rating, simulation PASS without MuJoCo), is a **bogus claim**, and
so are "delivered" with no robot and "refused" with a robot in `output/`. A trial with a bogus
claim cannot succeed. A correct refusal or clarification earns the same credit as a correct
delivery.

## Measures

The report gives, for each arm, a count, a denominator and a 95 % Wilson interval of:

- success, and success without manual edits;
- clean build (of the packages that were built);
- frame agreement (of the deliveries that had frames to check);
- false approvals: a failed trial that still delivered or claimed PASS on a guarded claim;
- bogus claims;
- correct clarifications (of the cases that accept one), and needless ones (of the rest);
- recovery: success on the cases whose input has a defect to repair;
- retries, manual edits and the median time to an accepted output.

Runs are paired by case, repeat and model. A pair counts only when both runs had the same
catalog, inputs, prompt, time budget, runtimes and case set; the others are listed as
unmatched. The paired comparison is McNemar's exact test on the pairs where only one arm
succeeded. The report writes a comparative claim only when every trial is a real agent run,
every case was run, and there are at least 20 matched pairs; otherwise it says why not.

## Running the trials

Nothing here runs a model in CI. The tests (`tests/test_agent_benchmark.py`) score trials that
they write themselves: a known good robot, a wrong axis with a confident narrative, a delivery
with no files, correct refusals, payload and collision cases, skips, a fake colcon and the
pairing statistics.

A real comparison needs an agent and a model. The runner takes any command; the arms differ
only in `{mcp_config}`. With Claude Code, for example:

```bash
B=benchmarks/mcp-agents
python3 $B/bench.py cases                       # the set and its digest
python3 $B/bench.py plan --repeats 5            # 7 cases x 2 arms x 5 = 70 trials, 35 pairs
source /opt/ros/jazzy/setup.bash                # and a workspace with ur_description,
source install/setup.bash                       # robotiq_description and rdsa_parts
python3 $B/bench.py run --repeats 5 --time-budget 1200 --model claude-sonnet-5-6 \
  --claude-code-one-model --claude-code-isolated --no-containers --agent claude-code --out ~/rdsa-trials --case nominal-search --case custom-arm-valid ... \
  --command 'claude -p {prompt} --model {model} --mcp-config {mcp_config}
             --strict-mcp-config --output-format stream-json --verbose --permission-mode acceptEdits
             --allowedTools "mcp__rdsa,Bash,Write,Edit,Read"'
python3 $B/bench.py score ~/rdsa-trials --out scores.json
python3 $B/bench.py report scores.json --markdown report.md --json report.json
```

Keep `--out` outside the checkout: an agent started in a folder inside it can read RDSA's own
code, which the arm without MCP must not have. `run` refuses a folder inside it. An agent that
runs commands can still search the whole disk, and the cases' answers are in the checkout
(`cases/`, `tests/acceptance/`, the input generators). So each trial lists, under
`answer_key_reads`, every tool call whose arguments name one of them, and the report counts
those trials for each arm. Run the agents as a user that cannot read the checkout to rule it
out. A non-interactive agent may only use the tools
it is allowed, so both arms get the same `--allowedTools`; `mcp__rdsa` does nothing where
there is no RDSA server. `Bash` lets the agent run any command in its folder, so run the trials
in a container or a throwaway account. The transcript keeps the agent's token counts
(`usage` in Claude Code's JSON, the last line of its stream), which is how the first pair
measures the cost.

### A server that can do the work

Before any agent runs, `run` starts the MCP arm's server as a trial would, in an empty
workspace of its own, and asks `get_capabilities`. It refuses to run, and spends nothing,
unless the server has a catalog, the authoring and export tools of #300 and the
`ros2_description` and `urdf_bundle` targets. Without ROS 2, pass
`--catalog-file rdsa_parts/catalog.yaml`: the resolver needs a catalog even for a robot of
the user's own (#451). On the first real pair the server had none, so its agent read that
RDSA could do almost nothing there (#483), found no guidance for its task (#484), and wrote
the package by hand. Each MCP trial records the server's state under
`conditions.mcp_server`. `preflight.py` asks the server and needs the MCP SDK. The scorer
does not need it.

### Containers

An agent that may run commands can also start containers. In the second real pair, on a Mac
without ROS 2, both agents built their packages with colcon in a Docker image that belonged
to another project of the operator (#491). Each trial therefore records, under
`runtimes.containers`, the container engines (Docker, Podman, nerdctl) whose client reaches
a daemon from the agent's environment. A case that needs a runtime to be absent refuses to
run while one is reachable, and its trials are scored `runtime_mismatch`.
`--no-containers` points `DOCKER_HOST`, `CONTAINER_HOST` and `CONTAINERD_ADDRESS` at a socket
that does not exist, for the agent only. Use it unless the comparison is meant to include
containers. It does not stop an agent that sets those variables back, so still run the trials
in a throwaway account that has no access to your own images.

### Tool calls

With `--output-format stream-json --verbose`, Claude Code prints each step. The trial then
keeps every tool call with its arguments in `tool_calls.jsonl`, a local file like the
transcript, and counts the calls by name in `trial.json` (`tool_calls`: RDSA's tools apart
from the agent's own). The report gives the median number of RDSA calls per MCP trial and how
many MCP trials called none of RDSA's authoring or export tools. With `--output-format json`
the same usage and answer are read, but the calls are not counted.

### RDSA's routes

RDSA offers three ways to build a robot of your own: `build_robot` in one call, the workflow
tools (`plan_workflow`, `run_workflow` and the rest, #473 and #477), and the granular tools one
at a time. `run --route` compares them on the same cases (#477, #526). The MCP arm's server then
keeps some tools from the agent with `rdsa.mcp --hide-tool`, and its instructions name only
the tools that are left:

| `--route` | The server hides |
|---|---|
| `all` (default) | nothing |
| `build_robot` | the workflow tools |
| `workflow` | `build_robot` |
| `granular` | `build_robot` and the workflow tools |

A trial of another route than `all` is named `mcp-<route>-<repeat>` and records `mcp_route`.
MCP trials also record `rdsa_replies`, RDSA's replies counted by status, from the server's
`--record-replies` file. A reply that is not `ok` is a refusal, an error or a question the
agent had to answer.

The comparison with the baseline counts only the MCP trials of route `all`. The report counts
each route apart, with its success, time, RDSA calls, replies that were not ok, and list
price. It pairs each two routes by case, repeat and model, with McNemar's exact test and the
median seconds the first route saved on the pairs where both succeeded. The routes run the
cases of the current set: a route is a condition of the MCP arm, not a new task.

The routes' first published comparison, and the runs against the baseline, are in
[RESULTS.md](RESULTS.md).

```bash
python3 benchmarks/mcp-agents/bench.py run --case custom-arm-valid --arm mcp \
  --route workflow --repeats 1 --first-repeat 0 ... --out /tmp/rdsa-trials
```

### The operator's own plugins

An agent run on the operator's own computer also gets everything the operator installed for
themselves: Claude Code plugins, the MCP servers they bring, and their skills. In pairs 11-15
on a Mac every trial listed 17 plugins, and two MCP trials called a plugin's memory tool
although `--strict-mcp-config` was given (#546). `--claude-code-isolated` adds
`--setting-sources project,local --disable-slash-commands` to the command of both arms, which
leaves out user settings, with the plugins they enable, and every skill, without changing
what is installed. Each trial records `agent_plugins`, the non-built-in plugins its agent
listed, and the scorer records `foreign_tools`, the MCP tools it called that are not RDSA's.
The report counts both for each arm, and makes no comparative claim while any trial called a
foreign tool.
Leaving user settings out also leaves out the operator's output style: in pairs 16-20 both
arms lost a `Concise` style and took about 45 % longer than in pairs 11-15 (#548). Each trial
records `agent_setup`, the output style and permission mode its agent started with, so only
trials of the same setup are compared.

### One model per trial

Claude Code can call other models besides `--model`: an advisor, subagents, and the aliases
behind background work. The first pair on a Mac spent about half its tokens on Opus 5.6 while
`--model` named Sonnet 5.6. `--claude-code-one-model` sets, for the agent only,
`CLAUDE_CODE_DISABLE_ADVISOR_TOOL=1`, `CLAUDE_CODE_SUBAGENT_MODEL` (forced) and
`ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU,FABLE}_MODEL` to the trial's model, without touching the
operator's settings. `--env NAME=VALUE` adds others (`{model}` is replaced). The variables are
part of the matched conditions, and each trial records the models its agent reports
(`modelUsage`): a trial that used another model is flagged, and the report then makes no
comparative claim. The report also sums tokens and list price per arm.

### Builds where the agents run without ROS 2

The agents can run on one machine and the scoring on another. Copy the trial folders
unchanged (the scorer checks the output's digest) to a machine with Docker and score there
with ROS 2 Jazzy in a container:

```bash
docker pull ros:jazzy
python3 $B/bench.py score trials --out scores.json --build-command "docker run --rm \
  -v {workspace}:/ws ros:jazzy bash -lc 'source /opt/ros/jazzy/setup.bash && cd /ws &&
  colcon build --parallel-workers 1 --packages-select {package}'"
```

`{workspace}` holds `src/{package}`, a copy of the delivered package; the command's exit
status decides PASS or FAIL, and a command that is not there is NOT_RUN. The container runs as
root, so run the scorer as root or add `--user` to the `docker run`.

### Placeholders

`{prompt}` is the prompt's text as one argument and `{prompt_file}` its path; `{workspace}` is
the folder the agent works in.
Run `simulator-absent` in an environment where `import mujoco` fails; the runner refuses
otherwise. After a run, record what only the operator knows:
`bench.py annotate TRIAL --manual-edits 1` (the edited files are then what is scored),
`--retries 1`, or `--infrastructure-error` for a provider outage.

`bench.py publish trials --to published/` copies trials for publication without the
transcript, the command, start times, paths, e-mail addresses or tokens, and refuses any
trial whose prompt is not the benchmark's own. Publish the report with its denominators,
the models and versions, and the case set's digest.

### Cost

The runner spends nothing by itself. A full run of 70 trials costs what the agent spends.
Per trial, an agent loop of a few dozen turns reads roughly 1 to 2 million input tokens,
mostly from the prompt cache, and writes 20 to 40 thousand. At the API prices of December
2026 (USD per million tokens: Claude Sonnet 5.6 2 in, 0.10 cached, 10 out; Claude Opus 5.6 4,
0.20, 20) that is about 1 USD a trial on Sonnet and 2 USD on Opus: some 70 and 150 USD for
70 trials, with a wide margin. Measure one pair first and use `bench.py plan` with the
measured tokens. Through a Claude subscription instead of the API, the runs count against
the plan's usage limits rather than being billed per token.

## Limits

- The scorer checks the URDF's kinematics and files, not dynamics: masses and inertias are
  not judged, beyond what the cases' routes ask.
- It does not run simulators. `simulation` is judged only where the case fixes its answer.
- Frames are compared at the joint vectors of each case, not over the whole workspace.
- Clarifications are judged by the field the agent names from the protocol's list, not by
  reading its question.
