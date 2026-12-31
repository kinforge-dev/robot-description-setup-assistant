"""rdsa-doctor: Robot Doctor on the command line (#311).

    rdsa-doctor my_robot_description            # a package folder, a .urdf or a package .zip
    rdsa-doctor robot.zip --entry urdf/arm.urdf --json
    rdsa-doctor pkg --target mujoco --profile mujoco
    rdsa-doctor staged/pkg --compare-with pkg   # what a repair resolved, kept and introduced

Text for people by default, the DoctorReport (rdsa.doctor/1) as JSON with --json; the same
report the MCP tool diagnose_description and POST /api/doctor return. --group, --min-severity
and --code choose the findings shown, never the status or the exit code.

Exit codes, those of the rdsa command (#264): 0 every required check passed, 1 a required check
failed or could not be decided, 2 bad input (a path refused, an unknown profile), 3 a required
check was not run (such as a runtime that is not installed, or xacro that was not expanded), 6
a choice is needed (several descriptions; give --entry), 70 internal error.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.doctor.diagnose import DoctorFilter, DoctorInput, diagnose
from rdsa.doctor.report import EXIT_CODES, GROUPS, DoctorReport, Finding
from rdsa.workspace.roots import Workspace

LABELS = {"pass": "PASS", "fail": "FAIL", "unknown": "UNKNOWN", "not_run": "NOT_RUN"}
MEANING = {0: "every required check passed", 1: "a required check failed or could not be "
           "decided", 3: "a required check was not run", 6: "choose a description with --entry"}


def parser() -> argparse.ArgumentParser:
    from rdsa.doctor.profiles import PROFILES

    top = argparse.ArgumentParser(
        prog="rdsa-doctor", description="Diagnose a URDF, a ROS package folder or a package "
        "ZIP without running anything from it.", epilog=__doc__.split("\n\n")[-1],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument("path", type=Path, help="the .urdf, package folder or .zip")
    top.add_argument("--root", type=Path, help="the folder Doctor may read; by default the "
                     "current folder if path is inside it, else the folder that holds path")
    top.add_argument("--entry", help="which description, when the folder holds several")
    top.add_argument("--target", help="also check what this target needs, such as mujoco")
    top.add_argument("--profile", action="append", default=[], choices=sorted(PROFILES),
                     help="run this execution profile after the static checks; required, so "
                          "a missing runtime gives not_run. May be given more than once")
    top.add_argument("--ros-lookup", action="store_true",
                     help="look for package:// meshes in installed ROS packages")
    top.add_argument("--compare-with", type=Path, help="a baseline, such as the original of a "
                     "staged repair, to compare the findings with")
    top.add_argument("--group", action="append", default=[], choices=GROUPS,
                     help="show only findings of this group")
    top.add_argument("--min-severity", default="info", choices=("error", "warning", "info"),
                     help="show only findings at least this severe")
    top.add_argument("--code", action="append", default=[], help="show only this code")
    top.add_argument("--json", action="store_true", help="print the DoctorReport as JSON")
    return top


def _root_and_relative(path: Path, root: Path | None, *others: Path | None
                       ) -> tuple[Path, list[str | None]]:
    paths = [p.resolve() for p in (path, *others) if p is not None]
    if root is None:
        here = Path.cwd().resolve()
        inside = all(p == here or here in p.parents for p in paths)
        root = here if inside else Path(os.path.commonpath([p.parent for p in paths]))
    root = root.resolve()
    shown: list[str | None] = []
    for p in (path, *others):
        shown.append(None if p is None else
                     (os.path.relpath(p.resolve(), root).replace(os.sep, "/")))
    return root, shown


def _line(finding: Finding) -> list[str]:
    where = " ".join(filter(None, [finding.entity, finding.role]))
    lines = [f"  {finding.severity.upper():7} {finding.code}  {where}".rstrip(),
             f"          {finding.message}",
             f"          id {finding.id}  ({finding.group}, {finding.source})"]
    if finding.observed not in (None, "", []):
        lines.append(f"          observed {json.dumps(finding.observed, default=str)[:160]}"
                     + (f" {finding.unit}" if finding.unit else ""))
    if finding.caused_by:
        lines.append("          probably caused by " + ", ".join(finding.caused_by))
    for assumption in finding.assumptions:
        lines.append(f"          assumes: {assumption}")
    if finding.next_action:
        lines.append(f"          next: {finding.next_action}")
    if finding.repair:
        lines.append(f"          repair: {finding.repair.tool} {finding.repair.kind} "
                     f"({finding.repair.inspection_id}), needs {finding.repair.needs}")
    return lines


def _count(number: int, noun: str) -> str:
    return "" if not number else f"{number} {noun}" + ("s" if number != 1 else "")


def text(report: DoctorReport) -> str:
    """The report for a terminal: groups, then the findings that were asked for."""
    out = [f"Robot Doctor  {report.entry or report.input}  {LABELS[report.status]}"]
    if report.input_digest:
        out.append(f"  {len(report.inputs)} files read, {report.input_digest[:23]}...")
    if report.needs_choice:
        out.append(f"  {len(report.entry_points)} descriptions found; choose one with --entry:")
        out += [f"    {name}" for name in report.entry_points]
    out.append("")
    for group in report.groups:
        counts = ", ".join(filter(None, [_count(group.errors, "error"),
                                         _count(group.warnings, "warning")]))
        out.append(f"  {group.id:11} {LABELS[group.status]:8} {counts}".rstrip())
    shown = set(report.shown)
    by_id = {f.id: f for f in report.findings}
    primary = [by_id[i] for i in report.primary if i in shown]
    rest = [f for f in report.findings if f.id in shown and f.id not in report.primary]
    if primary:
        out += ["", "Probable primary faults"]
        for finding in primary:
            out += _line(finding)
    if rest:
        out += ["", "Other findings"]
        for finding in rest:
            out += _line(finding)
    hidden = len(report.findings) - len(shown)
    if hidden:
        out += ["", f"{_count(hidden, 'finding')} not shown by the filter; the status "
                    "covers them all."]
    if report.findings_dropped:
        out.append(f"{report.findings_dropped} findings beyond the limit were left out.")
    for run in report.profiles:
        out += ["", f"Profile {run.id}: {LABELS[run.status]} "
                    + ", ".join(f"{k} {v}" for k, v in run.runtime.items())]
    if report.comparison:
        c = report.comparison
        out += ["", f"Compared with {c.baseline} ({LABELS[c.baseline_status]}, "
                    f"{c.baseline_digest[:23]}...)",
                f"  resolved {len(c.resolved)}, remaining {len(c.remaining)}, new {len(c.new)}"]
        for kind, items in (("resolved", c.resolved), ("remaining", c.remaining),
                            ("new", c.new)):
            out += [f"  {kind:9} {item.code} {item.entity or ''} {item.id}".rstrip()
                    for item in items]
    if report.next_checks:
        out += ["", "Not run: " + ", ".join(report.next_checks)]
    if report.tested_scope:
        out += ["", report.tested_scope]
    out += ["", f"Exit {report.exit_code}: {MEANING.get(report.exit_code, report.outcome)}."]
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    root, (path, baseline) = _root_and_relative(args.path, args.root, args.compare_with)
    wanted = None
    if args.group or args.code or args.min_severity != "info":
        wanted = DoctorFilter(groups=tuple(args.group), codes=tuple(args.code),
                              min_severity=args.min_severity)
    request = DoctorInput(path=path or ".", entry=args.entry, target=args.target,
                          ros_lookup=args.ros_lookup, profiles=tuple(args.profile),
                          compare_with=baseline, filter=wanted)
    with tempfile.TemporaryDirectory(prefix="rdsa-doctor-out-") as scratch:
        try:
            report = diagnose(Workspace(root, scratch), request)
        except DiagnosticError as error:
            problems = [d.model_dump(mode="json", exclude_none=True) for d in error.diagnostics]
            if args.json:
                print(json.dumps({"outcome": "bad_input", "exit_code": EXIT_CODES["bad_input"],
                                  "diagnostics": problems}, indent=2))
            else:
                for d in error.diagnostics:
                    print(f"{d.code}: {d.message}" + (f"\n  next: {d.next_action}"
                                                      if d.next_action else ""), file=sys.stderr)
            return EXIT_CODES["bad_input"]
    if args.json:
        print(json.dumps(report.model_dump(mode="json"), indent=2, sort_keys=True))
    else:
        print(text(report))
    return report.exit_code


def run() -> None:
    sys.exit(main())
