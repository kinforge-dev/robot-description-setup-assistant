"""rdsa-readiness: what stored reports support for a target, as a matrix (#331).

    rdsa-readiness --target mjcf doctor.json verify-mjcf.json gate.json
    rdsa-readiness --target ros2_description report.json --artifact out/pkg --format markdown

--artifact, --subject, --options and --runtime say what is current; evidence about anything
else is shown as stale and not counted. Exit codes: 0 the matrix was written (whatever it
says), 2 a report or the target is not usable.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rdsa.contracts.diagnostics import DiagnosticError


def parser() -> argparse.ArgumentParser:
    from rdsa.readiness.profiles import PROFILES

    top = argparse.ArgumentParser(prog="rdsa-readiness", description="Project verification "
                                  "reports into a readiness matrix. Runs nothing.",
                                  epilog=__doc__.split("\n\n")[-1])
    top.add_argument("reports", nargs="*", type=Path, help="report JSON files")
    top.add_argument("--target", required=True, choices=sorted(PROFILES))
    top.add_argument("--feature", action="append", default=[],
                     help="a feature of the model, such as gripper")
    top.add_argument("--artifact", type=Path, action="append", default=[],
                     help="a current export; its digest is current")
    top.add_argument("--subject", action="append", default=[],
                     help="another current digest, such as a Doctor input_digest")
    top.add_argument("--options", help="the current export options of --target, as JSON")
    top.add_argument("--runtime", action="append", default=[], metavar="NAME=VERSION",
                     help="a runtime version installed now")
    top.add_argument("--format", choices=("text", "markdown", "json"), default="text")
    return top


def main(argv: Sequence[str] | None = None) -> int:
    from rdsa.contracts.evidence import digest_of, identify
    from rdsa.readiness.matrix import Current, from_reports
    from rdsa.readiness.render import markdown, text

    options = parser().parse_args(argv)
    try:
        reports = [(path.name, json.loads(path.read_text(encoding="utf-8")))
                   for path in options.reports]
    except (OSError, ValueError) as error:
        print(f"rdsa-readiness: {error}", file=sys.stderr)
        return 2
    current = Current(
        subjects=tuple(identify(p).digest for p in options.artifact) + tuple(options.subject),
        options_sha256={options.target: digest_of(json.loads(options.options))}
        if options.options else {},
        runtimes=dict(r.split("=", 1) for r in options.runtime if "=" in r))
    try:
        matrix = from_reports(options.target, reports, options.feature, current)
    except DiagnosticError as error:
        print(f"rdsa-readiness: {error}", file=sys.stderr)
        return 2
    if options.format == "json":
        print(matrix.model_dump_json(indent=2, by_alias=True))
    else:
        print(markdown(matrix) if options.format == "markdown" else text(matrix))
    return 0


def run() -> None:
    sys.exit(main())
