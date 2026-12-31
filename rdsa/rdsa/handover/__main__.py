"""Write an engineering handover bundle for a URDF and its reports (#317).

    python3 -m rdsa.handover robot.urdf --report build.json --doctor doctor.json \\
        --baseline before.urdf --step "colcon build --parallel-workers 1" --out handover/

Nothing in the URDF is run. With --redacted, paths, secrets and the --private strings are left
out, and so are meshes that match --exclude. Exit status: 0 written, 3 bad input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from rdsa.changes.__main__ import mesh_digests
from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.contracts.evidence import VerificationReport
from rdsa.handover import Evidence, handover
from rdsa.handover.render import write
from rdsa.resolve import read_urdf


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m rdsa.handover", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("urdf", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--title")
    parser.add_argument("--report", action="append", default=[], type=Path,
                        help="A VerificationReport JSON file")
    parser.add_argument("--doctor", type=Path, help="A Robot Doctor report JSON file")
    parser.add_argument("--baseline", type=Path, help="The URDF of the baseline revision")
    parser.add_argument("--step", action="append", default=[], help="A reproduction step")
    parser.add_argument("--redacted", action="store_true")
    parser.add_argument("--exclude", action="append", default=[], metavar="PATTERN")
    parser.add_argument("--private", action="append", default=[], metavar="TEXT")
    args = parser.parse_args(argv)
    try:
        text = args.urdf.read_text()
        model = read_urdf(text, digests=mesh_digests(text, args.urdf.parent))
        evidence = [Evidence(report=VerificationReport.model_validate_json(p.read_text()),
                             location=p.name) for p in args.report]
        doctor = json.loads(args.doctor.read_text()) if args.doctor else None
        diff = None
        if args.baseline:
            from rdsa.changes import compare_models

            before = args.baseline.read_text()
            diff = compare_models(read_urdf(before, digests=mesh_digests(
                before, args.baseline.parent)), model)
        private = tuple(args.private) + ((str(args.urdf.resolve().parent),)
                                         if args.redacted else ())
        bundle = handover(model, title=args.title, evidence=evidence, doctor=doctor, diff=diff,
                          reproduce=args.step, mode="redacted" if args.redacted else "local",
                          exclude=args.exclude, private=private)
        for path in write(bundle, args.out, private=private):
            print(path)
    except DiagnosticError as error:
        print(json.dumps([d.model_dump(mode="json") for d in error.diagnostics], indent=2))
        return 3
    except (OSError, ValueError) as error:
        print(f"handover: {error}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
