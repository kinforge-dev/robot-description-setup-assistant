"""python3 benchmarks/mcp-agents/bench.py <command>: see benchmarks/mcp-agents/README.md."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import ARMS, ROUTES, cases, report, score, trial


def _trials(folders: list[Path]) -> list[Path]:
    found = []
    for folder in folders:
        found += [p.parent for p in sorted(folder.rglob("trial.json"))]
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench.py", description=__doc__)
    parser.add_argument("--case-set", type=int, default=2, help="version of the case set")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("cases", help="list the cases and the set's digest")

    p = sub.add_parser("run", help="run an agent on cases; never part of CI")
    p.add_argument("--case", action="append", default=[], help="a case id; default all")
    p.add_argument("--arm", choices=[*ARMS, "both"], default="both")
    p.add_argument("--route", choices=sorted(ROUTES), default="all", help="tools the MCP "
                   "arm's server keeps from the agent, to compare RDSA's routes (#477)")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--first-repeat", type=int, default=0)
    p.add_argument("--command", required=True, help="agent command template")
    p.add_argument("--model", required=True)
    p.add_argument("--agent", default="unnamed")
    p.add_argument("--time-budget", type=int, default=900, help="seconds per trial")
    p.add_argument("--catalog-file", type=Path, action="append", default=[])
    p.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                   help="an environment variable for the agent; {model} is replaced")
    p.add_argument("--no-containers", action="store_true",
                   help="hide Docker, Podman and nerdctl from the agent (#491)")
    p.add_argument("--claude-code-one-model", action="store_true",
                   help="pin Claude Code's advisor, subagents and model aliases to --model")
    p.add_argument("--claude-code-isolated", action="store_true",
                   help="leave the operator's user settings, plugins and skills out of Claude "
                   "Code: adds " + " ".join(trial.CLAUDE_CODE_ISOLATED) + " (#546)")
    p.add_argument("--capabilities", type=Path, help="a get_capabilities reply to judge "
                   "instead of starting the MCP server; for tests")
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("annotate", help="record retries, manual edits or an outage")
    p.add_argument("trial", type=Path)
    p.add_argument("--retries", type=int)
    p.add_argument("--manual-edits", type=int)
    p.add_argument("--infrastructure-error", action=argparse.BooleanOptionalAction)

    p = sub.add_parser("score", help="score trials from their files")
    p.add_argument("folders", type=Path, nargs="+")
    p.add_argument("--build", choices=["auto", "off"], default="auto")
    p.add_argument("--search", type=Path, action="append", default=[],
                   help="more folders with ROS packages for package:// meshes")
    p.add_argument("--build-command", help="build elsewhere, such as in a ROS 2 container: "
                   "a template with {workspace} and {package}")
    p.add_argument("--out", type=Path, required=True)

    p = sub.add_parser("report", help="count scored trials")
    p.add_argument("scores", type=Path)
    p.add_argument("--json", type=Path)
    p.add_argument("--markdown", type=Path)
    p.add_argument("--min-pairs", type=int, default=report.MIN_PAIRS)

    p = sub.add_parser("publish", help="copy trials without anything private")
    p.add_argument("folders", type=Path, nargs="+")
    p.add_argument("--to", type=Path, required=True)

    p = sub.add_parser("plan", help="trials and token cost of a full run")
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--input-mtok", type=float, help="million input tokens per trial")
    p.add_argument("--output-mtok", type=float, help="million output tokens per trial")
    p.add_argument("--price-input", type=float, help="USD per million input tokens")
    p.add_argument("--price-output", type=float, help="USD per million output tokens")
    options = parser.parse_args(argv)

    digest, found = cases.load(options.case_set)
    if options.action == "cases":
        print(f"case set v{options.case_set} {digest}")
        for case in found.values():
            print(f"  {case.id}: {case.data['title']}")
        return 0
    if options.action == "run":
        chosen = options.case or list(found)
        env = dict(trial.CLAUDE_CODE_ONE_MODEL) if options.claude_code_one_model else {}
        if options.no_containers:
            env.update(trial.NO_CONTAINERS)
        for item in options.env:
            name, _, value = item.partition("=")
            env[name] = value
        arms = list(ARMS) if options.arm == "both" else [options.arm]
        server = None
        if "mcp" in arms:  # before any agent runs, so a limited server costs nothing
            server = (trial.check_server(options.catalog_file) if options.capabilities is None
                      else trial.server_state(json.loads(options.capabilities.read_text())))
            if not server["ready"]:
                print("the MCP arm's server cannot do the cases' work, so nothing ran:\n  "
                      + "\n  ".join(server["problems"]), file=sys.stderr)
                return 2
        for case_id in chosen:
            for repeat in range(options.first_repeat, options.first_repeat + options.repeats):
                for arm in arms:  # alternate the arms, so drift hits both alike
                    path = trial.run(found[case_id], digest, arm, repeat, options.out,
                                     options.command, options.model, options.agent,
                                     options.time_budget, options.catalog_file, env,
                                     server, options.route if arm == "mcp" else "all",
                                     trial.CLAUDE_CODE_ISOLATED
                                     if options.claude_code_isolated else ())
                    print(path)
        return 0
    if options.action == "annotate":
        trial.annotate(options.trial, options.retries, options.manual_edits,
                       options.infrastructure_error)
        return 0
    if options.action == "score":
        rows = []
        for folder in _trials(options.folders):
            record = json.loads((folder / "trial.json").read_text(encoding="utf-8"))
            rows.append(score.score(folder, found[record["case"]], digest, options.build,
                                    options.search, options.build_command))
        options.out.write_text(json.dumps({"case_set": {"version": options.case_set,
                                                        "digest": digest,
                                                        "cases": sorted(found)},
                                           "trials": rows}, indent=2) + "\n")
        print(f"{len(rows)} trials scored into {options.out}")
        return 0
    if options.action == "report":
        data = json.loads(options.scores.read_text(encoding="utf-8"))
        result = report.report(data["trials"], data["case_set"], options.min_pairs)
        if options.json:
            options.json.write_text(json.dumps(result, indent=2) + "\n")
        text = report.markdown(result)
        if options.markdown:
            options.markdown.write_text(text)
        print(text)
        return 0
    if options.action == "publish":
        for folder in _trials(options.folders):
            record = json.loads((folder / "trial.json").read_text(encoding="utf-8"))
            clean = trial.anonymous(record, found[record["case"]])
            target = options.to / record["case"] / folder.name
            target.mkdir(parents=True)
            (target / "trial.json").write_text(json.dumps(clean, indent=2) + "\n")
            output = folder / "workspace" / "output"
            if output.is_dir():
                shutil.copytree(output, target / "workspace" / "output")
        return 0
    # plan
    count = len(found) * len(ARMS) * options.repeats
    print(f"{len(found)} cases x {len(ARMS)} arms x {options.repeats} repeats = {count} trials,"
          f" {len(found) * options.repeats} pairs")
    prices = (options.input_mtok, options.output_mtok, options.price_input, options.price_output)
    if None not in prices:
        each = prices[0] * prices[2] + prices[1] * prices[3]  # type: ignore[operator]
        print(f"about {each:.2f} USD a trial, {each * count:.2f} USD in all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
