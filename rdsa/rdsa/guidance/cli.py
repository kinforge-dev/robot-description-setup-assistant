"""rdsa-guide: RDSA's guidance on the command line, offline (#325).

    rdsa-guide show MESH_MISSING          one entry (a bare code means its diagnostic)
    rdsa-guide search collision mesh      a page of entries; --kind, --limit, --cursor
    rdsa-guide check [--run --repo .]     shipped examples still fit; run those in the repo

Exit codes: 0 ok, 1 an example is stale or fails, 2 no such entry or a stale cursor.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from rdsa.contracts.diagnostics import DiagnosticError
from rdsa.guidance import build, default_installation
from rdsa.guidance.model import KINDS, Entry


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="rdsa-guide", description="Look up what RDSA's "
                                  "diagnostics mean, what each target keeps, and reviewed "
                                  "example calls. Reads no files and no network.",
                                  epilog=__doc__.split("\n\n")[-1])
    top.add_argument("--json", action="store_true", help="print JSON")
    sub = top.add_subparsers(dest="command", required=True)
    show = sub.add_parser("show", help="one entry")
    show.add_argument("id")
    search = sub.add_parser("search", help="a page of entries")
    search.add_argument("words", nargs="*")
    search.add_argument("--kind", choices=KINDS)
    search.add_argument("--available-only", action="store_true")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--cursor")
    check = sub.add_parser("check", help="check the shipped examples")
    check.add_argument("--run", action="store_true", help="also run the examples whose input "
                       "folder is in --repo")
    check.add_argument("--repo", type=Path, default=Path("."))
    return top


def _text(entry: Entry) -> str:
    lines = [f"{entry.id}  v{entry.version}  {entry.availability.status}  ({entry.source}, "
             f"{entry.source_revision})", entry.title, "", entry.summary]
    if entry.units:
        lines.append(f"Units: {', '.join(entry.units)}")
    for label, items in (("Recovery", entry.recovery), ("Verify", entry.verify)):
        if items:
            lines += ["", f"{label}:"] + [f"  - {item}" for item in items]
    if entry.losses:
        lines += ["", "Per target:"] + [f"  {s.target}: {s.support}" + (f" ({s.note})"
                                                                         if s.note else "")
                                        for s in entry.losses]
    if entry.next_calls:
        lines += ["", "Next calls:"]
        for call in entry.next_calls:
            fill = f"  fill {', '.join(call.fill)}" if call.fill else ""
            lines.append(f"  {call.tool} {json.dumps(call.arguments, sort_keys=True)}{fill}"
                         f"  # {call.why}")
    for reason in entry.availability.reasons:
        lines.append(f"Not here: {reason.code}: {reason.message}")
    if entry.related or entry.examples:
        lines += ["", "See: " + ", ".join((*entry.related, *entry.examples))]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    options = parser().parse_args(argv)
    index = build(default_installation())
    if options.command == "show":
        entry = index.get(options.id)
        if entry is None:
            near = index.near(options.id)
            print(f"rdsa-guide: no entry {options.id}" + (f"; did you mean "
                  f"{', '.join(near)}?" if near else ""), file=sys.stderr)
            return 2
        print(entry.model_dump_json(indent=2) if options.json else _text(entry))
        return 0
    if options.command == "search":
        try:
            page = index.search(" ".join(options.words), options.kind, options.available_only,
                                options.cursor, options.limit)
        except DiagnosticError as error:
            print(f"rdsa-guide: {error}", file=sys.stderr)
            return 2
        if options.json:
            print(page.model_dump_json(indent=2, by_alias=True))
        else:
            for card in page.entries:
                print(f"{card.id:48} {card.status:12} {card.title}")
            print(f"{page.total} entries" + (f"; next: --cursor {page.next_cursor}"
                                             if page.next_cursor else ""))
        return 0
    from rdsa.guidance.run import check, run

    problems = check(index)
    for problem in problems:
        print(f"stale: {problem}")
    outcomes = run(index, options.repo.resolve()) if options.run else []
    for outcome in outcomes:
        print(f"{outcome.status:8} example:{outcome.example} v{outcome.version}: "
              f"{outcome.detail}")
    failed = problems or any(o.status == "fail" for o in outcomes)
    print("guidance: " + ("FAIL" if failed else "ok") + f" ({len(index.entries)} entries, "
          f"{len(index.examples)} examples)")
    return 1 if failed else 0


def run_cli() -> None:
    sys.exit(main())
