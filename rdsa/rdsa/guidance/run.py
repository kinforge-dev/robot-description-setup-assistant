"""Check and run the reviewed examples (#325), for CI and for `rdsa-guide check`.

check() lists what is wrong with the shipped guidance itself: an example whose schema digest or
arguments no longer fit its tool, a suggested call that no longer fits, a tool that is gone.
A runtime that is not installed is not a fault of the guidance; its example is not_run.

run() makes each example's call through the same MCP call path as a client, with the input
folder set to its input_root in the repository, and compares the answer with expect.
"""
from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any, Literal

from rdsa.contracts.diagnostics import Contract
from rdsa.guidance.index import Index

# Reasons that are faults of the guidance, not of the installation.
STALE = ("GUIDANCE_EXAMPLE_STALE", "GUIDANCE_CALL_STALE", "GUIDANCE_TOOL_ABSENT")


class Outcome(Contract):
    example: str
    version: int
    status: Literal["pass", "fail", "not_run"]
    detail: str


def check(index: Index) -> list[str]:
    problems = []
    for entry in index.entries.values():
        for reason in entry.availability.reasons:
            if reason.code in STALE:
                problems.append(f"{entry.id}: {reason.code}: {reason.message}")
    return problems


def run(index: Index, repo: Path, context_of: Any = None) -> list[Outcome]:
    from rdsa.operations import call, operations
    from rdsa.operations.session import Context

    TOOLS = operations()

    outcomes = []
    for example in index.examples.values():
        entry = index.entries[f"example:{example.id}"]
        if entry.availability.status != "available":
            why = "; ".join(r.message for r in entry.availability.reasons)
            outcomes.append(Outcome(example=example.id, version=example.version,
                                    status="not_run", detail=why))
            continue
        root = (repo / example.input_root) if example.input_root else None
        if root is not None and not root.is_dir():
            outcomes.append(Outcome(example=example.id, version=example.version,
                                    status="not_run", detail=f"{example.input_root} is not in "
                                    "this checkout"))
            continue
        with tempfile.TemporaryDirectory(prefix="rdsa-guide-") as scratch:
            if context_of is not None:
                context = context_of(root, Path(scratch))
            else:
                context = Context(load_catalog=lambda: (_ for _ in ()).throw(
                    RuntimeError("examples use no catalog")), inputs=root,
                    outputs=Path(scratch))
            answer = call(context, TOOLS[example.tool], example.arguments)
        wrong = []
        if answer.status != example.expect.status:
            wrong.append(f"status {answer.status}, expected {example.expect.status}")
        codes = {d.code for d in answer.diagnostics}
        result = answer.result
        for finding in getattr(result, "findings", ()) or ():
            codes.add(finding.code)
        for check_ in getattr(result, "checks", ()) or ():
            codes |= {d.code for d in getattr(check_, "diagnostics", ())}
        missing = [c for c in example.expect.codes if c not in codes]
        if missing:
            wrong.append(f"codes {', '.join(missing)} not reported")
        if example.expect.needs_field and (answer.needs is None or
                                           answer.needs.field != example.expect.needs_field):
            wrong.append(f"no question for {example.expect.needs_field}")
        if example.expect.status == "ok" and not example.expect.codes and \
                getattr(result, "status", "pass") != "pass":
            wrong.append(f"report status {getattr(result, 'status', None)}, expected pass")
        outcomes.append(Outcome(example=example.id, version=example.version,
                                status="fail" if wrong else "pass",
                                detail="; ".join(wrong) or answer.summary))
    return outcomes
