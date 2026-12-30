"""Apply a repair plan to a copy, then check the copy as the original was checked (#250).

Applying is separate from planning and needs the plan by name. Right before anything is copied
the original is inspected again: if its files are not those the plan was made for, the plan is
stale and nothing is written. The folder is copied into a staging folder of the output root, the
chosen edits are made there, and the copy is inspected the same way. Its meaning is compared
with the original's: only what the plan said may differ. An unplanned change, a source that
changes during the copy, or a cancel publish nothing. The original is never written to: it is
under the input root, which RDSA only reads.

Residual findings stay visible; a runtime that is not installed leaves the verification
incomplete, never passed.
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.workspace.roots import Workspace

from .plan import Model, RepairPlan, _scope, diagnostic_id, edited

MAX_ATTEMPTS = 3  # applications of plans for one input in one session
SHOWN = 50


class ApplyInput(Model):
    plan: str = Field(description="Handle from plan_repair")
    decision: Literal["apply", "reject"] = Field(
        description="reject drops the plan and writes nothing")
    output_name: str | None = Field(default=None, description="A new name under the output "
                                    "folder for the repaired copy; required to apply")
    edits: list[str] | None = Field(default=None, description="Ids of the edits to apply; "
                                    "default all of the plan")


class Finding(Model):
    id: str
    code: str
    message: str


class Comparison(Model):
    status: Literal["pass", "fail", "unknown"]
    planned: list[str] = Field(description="What the plan changes")
    unplanned: list[str] = Field(description="Other differences in links and joints")


class RepairResult(Model):
    status: Literal["repaired", "residual", "rejected"]
    plan_id: str
    path: str | None = Field(description="Of the repaired copy, relative to the output folder")
    digest: str | None
    applied: list[str]
    removed: list[Finding] = Field(description="Findings the copy no longer has")
    remaining: list[Finding]
    new: list[Finding] = Field(description="Findings only the copy has")
    not_removed: list[str] = Field(description="Ids an applied edit should have removed")
    comparison: Comparison | None
    before: str | None = Field(description="Inspection status of the original")
    after: str | None
    verification: Literal["complete", "incomplete"] | None
    not_run: list[str] = Field(description="Checks that need a runtime that did not run")
    omitted: int


def _error(code: str, message: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, **extra)])


def _sha(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()


def _snapshot(workspace: Workspace, scope: Path) -> dict[str, str]:
    files, escaping = workspace.files(workspace.relative(scope))
    if escaping:
        raise _error("REPAIR_LINK_IN_INPUT", "the folder has links that leave the input folder, "
                     "so it cannot be copied whole", observed=escaping[:10],
                     next_action="Replace the links with the files.")
    return {f.relative_to(scope).as_posix(): _sha(f) for f in files}


def _meaning(text: str) -> dict[str, Any] | None:
    from rdsa.resolve import read_urdf, to_semantics

    try:
        return to_semantics(read_urdf(text))
    except (DiagnosticError, ValueError):
        return None


def expected_meaning(before: dict[str, Any], plan: RepairPlan, chosen: list[Any]
                     ) -> tuple[dict[str, Any], list[str]]:
    """The original's meaning with only the planned changes made."""
    import copy

    from rdsa.assembly.semantics import _round

    found = copy.deepcopy(before)
    planned = []
    for edit in chosen:
        if edit.kind == "set_mesh":
            for name, link in found["links"].items():
                for shape in link["geometry"]:
                    if shape.get("file") == edit.before:
                        shape["file"] = edit.after
                        planned.append(f"links {name} {shape['use']} mesh: {edit.before} -> "
                                       f"{edit.after}")
                link["geometry"].sort(key=lambda s: (s["use"], s["shape"] or "",
                                                     s.get("file") or "", s["origin"]))
        else:
            values = plan.inertials[edit.entity]
            link = found["links"].get(edit.entity)
            if link is not None:
                link["inertial"] = {"mass": values.mass_kg,
                                    "origin": _round([*values.origin_xyz_m,
                                                      *values.origin_rpy_rad]),
                                    "inertia": list(values.inertia)}
                planned.append(f"links {edit.entity} inertial: the values given")
    return found, planned


def _findings(report: Any, prefix: str) -> dict[str, Diagnostic]:
    found = {}
    for d in report.diagnostics:
        if prefix and d.path:
            d = d.model_copy(update={"path": f"{prefix}/{d.path}"})
        found[diagnostic_id(d)] = d
    return found


def _out(items: dict[str, Diagnostic], keys: set[str]) -> list[Finding]:
    return [Finding(id=k, code=items[k].code, message=items[k].message) for k in sorted(keys)]


def apply(workspace: Workspace, plan: RepairPlan, args: ApplyInput,
          stop: threading.Event | None = None, attempts: int = 0) -> RepairResult:
    """One attempt. ``attempts``: how many were made for this input in this session before."""
    from rdsa.assembly.semantics import differences
    from rdsa.inspection import inspect_description
    from rdsa.workspace.staging import publish_directory

    if args.decision == "reject":
        return RepairResult(status="rejected", plan_id=plan.id, path=None, digest=None,
                            applied=[], removed=[], remaining=[], new=[], not_removed=[],
                            comparison=None, before=None, after=None, verification=None,
                            not_run=[], omitted=0)
    if not args.output_name:
        raise _error("ARGUMENT_INVALID", "applying a plan needs a new output name",
                     path="output_name", next_action="Give a name that is not in the output "
                     "folder yet; the repaired copy goes there.")
    if attempts >= MAX_ATTEMPTS:
        raise _error("REPAIR_ATTEMPTS_EXCEEDED", f"{attempts} repairs of {plan.input} were "
                     "applied in this session already", expected=MAX_ATTEMPTS,
                     next_action="Read the residual findings with the user; each needs input "
                                 "that no further automatic attempt can give.")
    by_id = {e.id: e for e in plan.edits}
    wanted = list(by_id) if args.edits is None else args.edits
    unknown = [e for e in wanted if e not in by_id]
    if unknown or not wanted:
        raise _error("ARGUMENT_INVALID", "choose edits of this plan" if unknown else
                     "the plan has no edit to apply", path="edits", observed=unknown or None,
                     expected=sorted(by_id), next_action="Give the user what the plan's needs "
                     "ask for and plan again." if not by_id else "Use the ids of plan.edits.")
    chosen = [by_id[e] for e in wanted]
    scope = _scope(workspace, plan.input)
    is_folder = workspace.input_path(plan.input).is_dir()
    entry = plan.entry if is_folder else None
    # Right before anything is written: are these still the files of the plan?
    now = inspect_description(workspace, plan.input, entry=entry, target=plan.target)
    if now.input_digest != plan.input_digest:
        raise _error("REPAIR_PLAN_STALE", "the files changed since the plan was made, so its "
                     "edits may no longer fit them; nothing was written", entity=plan.input,
                     expected=plan.input_digest, observed=now.input_digest,
                     next_action="Plan the repair again and review the new plan.")
    before = _snapshot(workspace, scope)
    original = (scope / plan.entry).read_text(encoding="utf-8")
    if _sha(scope / plan.entry) != plan.files[plan.entry]:
        raise _error("REPAIR_PLAN_STALE", "the URDF is not the one the plan was made for",
                     entity=plan.entry, next_action="Plan the repair again.")
    repaired = edited(original, tuple(chosen), plan.inertials)
    held: dict[str, Any] = {}

    def build(folder: Path) -> None:
        folder.mkdir()
        for relative, digest in sorted(before.items()):
            if stop is not None and stop.is_set():
                raise _error("JOB_CANCELLED", "the repair was cancelled; nothing was published")
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(scope / relative, target)
            if _sha(target) != digest:
                raise _error("REPAIR_SOURCE_CHANGED", f"{relative} changed while it was copied",
                             entity=relative, next_action="Plan the repair again once the "
                             "files no longer change; nothing was published.")
        (folder / plan.entry).write_text(repaired, encoding="utf-8")
        if _snapshot(workspace, scope) != before:
            raise _error("REPAIR_SOURCE_CHANGED", "the original changed during the repair",
                         entity=plan.input, next_action="Plan the repair again; nothing was "
                         "published.")
        with tempfile.TemporaryDirectory(prefix="rdsa-repair-") as scratch:
            copy = Workspace(folder, scratch, workspace.limits)
            held["after"] = inspect_description(copy, ".", entry=plan.entry, target=plan.target)
        staged = (folder / plan.entry).read_text(encoding="utf-8")
        old, new = _meaning(original), _meaning(staged)
        if old is None or new is None:
            held["comparison"] = Comparison(status="unknown", planned=[], unplanned=[
                "the URDF cannot be read whole, so its meaning was not compared"])
            return
        expected, planned = expected_meaning(old, plan, chosen)
        unplanned = differences(expected, new)
        held["comparison"] = Comparison(status="fail" if unplanned else "pass",
                                        planned=planned, unplanned=unplanned[:SHOWN])
        if unplanned:
            raise DiagnosticError([Diagnostic(
                code="REPAIR_UNPLANNED_CHANGE", category="internal", entity=plan.entry,
                observed=unplanned[:SHOWN],
                message=f"the copy differs from the original in {len(unplanned)} ways the "
                        "plan does not name; nothing was published",
                next_action="Report this: the edits did more than the plan says.")])

    published = publish_directory(workspace, args.output_name, build)
    after = held["after"]
    prefix = workspace.relative(scope)
    earlier = _findings(now, "")
    later = _findings(after, "" if prefix == "." else prefix)
    removed = set(earlier) - set(later)
    new = set(later) - set(earlier)
    remaining = set(earlier) & set(later)
    expected_gone = {k for e in chosen for k in e.addresses}
    not_removed = sorted(expected_gone - removed)
    failing = [c for c in after.checks if c.required and c.status == "fail"]
    not_run = [c.id for c in after.checks if c.required and c.status == "not_run"]
    shown = [*sorted(removed), *sorted(remaining), *sorted(new)]
    return RepairResult(
        status="residual" if failing or not_removed or new else "repaired",
        plan_id=plan.id, path=published.name, digest=published.digest, applied=wanted,
        removed=_out(earlier, removed)[:SHOWN],
        remaining=_out(later, remaining)[:SHOWN], new=_out(later, new)[:SHOWN],
        not_removed=not_removed, comparison=held.get("comparison"), before=now.status,
        after=after.status, verification="incomplete" if not_run else "complete",
        not_run=not_run, omitted=max(0, len(shown) - 3 * SHOWN))
