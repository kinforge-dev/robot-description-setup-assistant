"""rdsa-ci: robot regression checks in CI (#315).

    rdsa-ci check                                   # policy rdsa-ci.yaml, untrusted mode
    rdsa-ci check --base-rev origin/master --evidence rdsa-evidence
    rdsa-ci check --mode trusted --base-rev "$BASE"  # also runs the policy's profiles
    rdsa-ci accept --reason "TICKET-12: approved"   # writes the baseline; review it like code

check writes report.json (rdsa.ci-report/1), junit.xml and summary.md to --evidence, appends
the summary to $GITHUB_STEP_SUMMARY, and prints GitHub annotations under GitHub Actions.

Exit codes: 0 pass (accepted debt allowed), 1 new failures, 2 invalid configuration, 3
incomplete (a required check did not run, such as a profile in untrusted mode or a missing
runtime), 70 infrastructure error.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from rdsa.ci.check import CheckOptions, accept, check
from rdsa.ci.report import CiReport, junit, markdown, workflow_commands
from rdsa.contracts.diagnostics import DiagnosticError


def _provider() -> str:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return "github"
    if os.environ.get("GITLAB_CI") == "true":
        return "gitlab"
    return "local"


def _commit(repo: Path) -> str | None:
    for name in ("GITHUB_SHA", "CI_COMMIT_SHA"):
        if os.environ.get(name):
            return os.environ[name]
    try:
        done = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL)
    except OSError:  # no git, such as in a slim container
        return None
    return done.stdout.strip() or None


def run_metadata(repo: Path) -> dict[str, object]:
    from importlib.metadata import PackageNotFoundError, version

    try:
        rdsa = version("rdsa")
    except PackageNotFoundError:
        rdsa = "source"
    return {"time": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "provider": _provider(), "commit": _commit(repo), "rdsa": rdsa,
            "python": sys.version.split()[0]}


def write_evidence(report: CiReport, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.json").write_text(json.dumps(report.model_dump(mode="json"), indent=2,
                                                   sort_keys=True) + "\n")
    (folder / "junit.xml").write_text(junit(report))
    (folder / "summary.md").write_text(markdown(report))


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="rdsa-ci", description=__doc__.split("\n\n")[0],
                                  epilog=__doc__.split("\n\n")[-1],
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument("--repo", type=Path, default=Path("."), help="the repository (default .)")
    top.add_argument("--policy", default="rdsa-ci.yaml", help="relative to the repository")
    commands = top.add_subparsers(dest="command", required=True)
    run = commands.add_parser("check", help="check the working tree against the baseline")
    run.add_argument("--base-rev", help="read policy and baseline from this git revision, "
                     "such as the pull request's base")
    run.add_argument("--mode", choices=("untrusted", "trusted"), default="untrusted",
                     help="untrusted (default) starts no runtime; trusted runs the profiles")
    run.add_argument("--allow-baseline-update", action="store_true",
                     help="use the working tree's baseline edits: only for a reviewed, trusted "
                          "run")
    run.add_argument("--no-reuse", action="store_true",
                     help="run every profile, also where the baseline's pass applies")
    run.add_argument("--evidence", type=Path, help="folder for report.json, junit.xml and "
                     "summary.md")
    run.add_argument("--annotations", choices=("auto", "github", "none"), default="auto")
    run.add_argument("--json", action="store_true", help="print the report as JSON")
    take = commands.add_parser("accept", help="write the baseline of the working tree")
    take.add_argument("--reason", required=True, help="why the current state is accepted")
    take.add_argument("--mode", choices=("untrusted", "trusted"), default="untrusted",
                      help="trusted also records profiles that pass")
    return top


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "accept":
        try:
            baseline = accept(repo, args.policy, args.reason, args.mode)
        except DiagnosticError as error:
            for d in error.diagnostics:
                print(f"{d.code}: {d.message}", file=sys.stderr)
            return 2
        print(f"Wrote the baseline of {len(baseline.models)} models. Review and commit it.")
        return 0
    report = check(repo, CheckOptions(
        policy=args.policy, base_rev=args.base_rev, mode=args.mode,
        allow_baseline_update=args.allow_baseline_update, reuse_runtime=not args.no_reuse,
        run=run_metadata(repo)))
    if args.evidence:
        try:
            write_evidence(report, args.evidence)
        except OSError as error:
            print(f"CI_INFRASTRUCTURE: the evidence could not be written: {error}",
                  file=sys.stderr)
            return 70
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(markdown(report))
    style = args.annotations if args.annotations != "auto" else (
        "github" if _provider() == "github" else "none")
    for line in workflow_commands(report, style):  # stderr with --json: stdout stays JSON
        print(line, file=sys.stderr if args.json else sys.stdout)
    if args.json:
        print(json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True))
    else:
        print(markdown(report))
    return report.exit_code


def run() -> None:
    sys.exit(main())
