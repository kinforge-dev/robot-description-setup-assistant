"""MCP tools for the datasheet review of a draft (#420 on #306): import cited values, read the
review with its conflicts and open claims, and record decisions.

The tools call rdsa.datasheet and nothing else. Importing and deciding write only append-only
evidence records of the project; a decision also writes one new revision of the component with
the approved values. Reading writes nothing. A document named by the caller is read on this
computer to compute its digest and look for each quote on its page; no part of it leaves except
the short quotes the proposal already carries, which the disclosure policy treats as file text.
"""
from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.authoring import _store
from rdsa.operations.session import Context

DECISION_SCHEMA = "rdsa.datasheet-decision"
DECISION_MAJOR = 1
MAX_DECISIONS = 200


def _refuse(code: str, message: str, next_action: str, **more: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, category="input",
                                       next_action=next_action, **more)])


def _read(context: Context, relative: str) -> bytes:
    folders = context.folders(write=False)
    path = folders.input_path(relative)
    if not path.is_file():
        raise _refuse("DATASHEET_FILE_INVALID", "this path is not a file",
                      "Give the input-relative path of one file.", entity=relative)
    if path.stat().st_size > folders.limits.max_file_bytes:
        raise _refuse("DATASHEET_FILE_INVALID", "the file is larger than allowed",
                      "Split the table or the proposal.", entity=relative,
                      expected=folders.limits.max_file_bytes, unit="byte")
    return path.read_bytes()


# Replies ---------------------------------------------------------------------------------------

class ProposalOut(Model):
    id: str
    component: str
    property: str
    value: float | str | dict[str, Any]
    unit: str | None
    original: dict[str, Any] = Field(description="As the document gives it (file text)")
    qualifier: str
    conditions: dict[str, Any] = Field(default_factory=dict, description="File text")
    document: str
    where: str = Field(description="page, sheet, cell or row")
    quote: str | None = Field(default=None, description="File text")
    extractor: str
    status: str
    locator_check: str | None = None
    conflicts: list[str] = Field(default_factory=list)


class ClaimOut(Model):
    proposal: str
    component: str
    property: str
    reason: Literal["undecided", "in_conflict", "locator_failed", "document_changed",
                    "conditions_missing", "not_measured"]


class ReviewOut(Model):
    project: str
    sequence: int = Field(description="Pass it as review_sequence when you decide")
    revision: int
    proposals: list[ProposalOut]
    conflicts: list[Diagnostic] = Field(default_factory=list,
                                        description="Each group of disagreeing values")
    open_claims: list[ClaimOut] = Field(
        default_factory=list, description="Values nobody approved yet, and approved values no "
        "one measured: what still needs a decision or a measurement")


class ImportOut(Model):
    project: str
    sequence: int
    added: list[str] = Field(description="Proposal ids, new or already in the review")
    document: str
    locator_checks: dict[str, int] = Field(default_factory=dict,
                                           description="pass, fail, unknown, not_run counts")


def _proposal_out(entry: Any) -> ProposalOut:
    from rdsa.datasheet import review as rv

    p = entry.proposal
    return ProposalOut(
        id=p.id, component=p.component, property=p.property,
        value=p.value.model_dump() if isinstance(p.value, rv.Curve) else p.value, unit=p.unit,
        original=p.original.model_dump(exclude_none=True), qualifier=p.qualifier,
        conditions={k: c.original or c.value for k, c in p.conditions.items()},
        document=p.locator.document, where=p.locator.text(), quote=p.locator.quote,
        extractor=p.extractor.name, status=entry.status,
        locator_check=p.checks.get("locator"), conflicts=list(entry.conflicts))


def claims(review: Any, component: str | None = None) -> list[ClaimOut]:
    from rdsa.datasheet import review as rv

    return [ClaimOut.model_validate(c) for c in rv.open_claims(review, component)]


def _import_out(project: str, review: Any, added: list[Any], document: str) -> ImportOut:
    counts: dict[str, int] = {}
    for p in added:
        status = p.checks.get("locator")
        if status:
            counts[status] = counts.get(status, 0) + 1
    return ImportOut(project=project, sequence=review.sequence, added=[p.id for p in added],
                     document=document, locator_checks=counts)


def _summary(added: list[Any], found: list[Diagnostic]) -> str:
    conflicts = sum(1 for d in found if d.code in ("DATASHEET_VALUES_DISAGREE",
                                                   "DATASHEET_CONDITIONS_DISAGREE"))
    refused = sum(1 for d in found if d.severity == "error")
    return short(f"{len(added)} proposals in review, {refused} refused, {conflicts} conflicts; "
                 "nothing is in the model until a person approves it")


# import_datasheet ------------------------------------------------------------------------------

class ImportInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    file: str = Field(description="Input-relative rdsa.datasheet-proposal file (.json, .yaml)")
    document: str | None = Field(default=None, description="Input-relative path of the source "
                                 "document: its digest is computed and each quote looked for "
                                 "on its page here. Without it the checks are not_run")


def import_datasheet(context: Context, args: ImportInput) -> Envelope:
    from rdsa.datasheet import ProjectReview
    from rdsa.datasheet import importers as im

    text = _read(context, args.file).decode("utf-8", errors="replace")
    fmt: Literal["json", "yaml"] = "json" if args.file.lower().endswith(".json") else "yaml"
    data, found = im.parse(text, fmt)
    if found:
        raise DiagnosticError(found)
    body = _read(context, args.document) if args.document else None
    store = _store(context, write=True)
    store.open(args.project)  # an unknown project is refused before anything is recorded
    review, (_, added, found) = ProjectReview(store, args.project).change(
        lambda r: im.propose(r, data, document_bytes=body))
    if not added and any(d.severity == "error" for d in found):
        raise DiagnosticError(found)
    document = added[0].locator.document if added else ""
    return Envelope[ImportOut](status="ok", summary=_summary(added, found), diagnostics=found,
                               result=_import_out(args.project, review, added, document))


register(Tool(
    name="import_datasheet", title="Submit cited datasheet values for review",
    description="WRITES evidence records only: the values of an rdsa.datasheet-proposal file "
    "become proposals in the draft's review, with their document digest, page and quote. "
    "Nothing changes the model until decide_datasheet_values approves it. Give document (the "
    "local file) to have its digest computed and the quotes checked here; it is never sent.",
    input=ImportInput, output=ImportOut, run=import_datasheet, read_only=False))


# import_engineering_table -----------------------------------------------------------------------

class TableInput(Model):
    project: str
    file: str = Field(description="Input-relative CSV, with values computed (no formulas)")
    mapping: dict[str, Any] = Field(description="Columns or constants: component(_column), "
                                    "property(_column), value_column, unit(_column), "
                                    "qualifier(_column), conditions, text_column, sheet")
    id: str = Field(description="Document id: lower case letters, digits and _")
    name: str = Field(description="A label for the table, such as its title")
    kind: Literal["table", "spreadsheet", "measurement"] = "table"


def import_engineering_table(context: Context, args: TableInput) -> Envelope:
    from rdsa.datasheet import ProjectReview
    from rdsa.datasheet import importers as im

    data = _read(context, args.file)
    store = _store(context, write=True)
    store.open(args.project)
    review, (_, added, found) = ProjectReview(store, args.project).change(
        lambda r: im.table(r, data, args.mapping, id=args.id, kind=args.kind, name=args.name))
    if not added and any(d.severity == "error" for d in found):
        raise DiagnosticError(found)
    return Envelope[ImportOut](status="ok", summary=_summary(added, found), diagnostics=found,
                               result=_import_out(args.project, review, added, args.id))


register(Tool(
    name="import_engineering_table", title="Submit the rows of a CSV table for review",
    description="WRITES evidence records only: each row becomes a proposal located by row and "
    "cell. Formulas, values that are not finite, missing units and repeated rows are reported "
    "and left out. Nothing changes the model until decide_datasheet_values approves it.",
    input=TableInput, output=ImportOut, run=import_engineering_table, read_only=False))


# datasheet_review --------------------------------------------------------------------------------

class ReviewInput(Model):
    project: str
    component: str | None = Field(default=None, description="Only this component's values")


def datasheet_review(context: Context, args: ReviewInput) -> Envelope:
    from rdsa.datasheet import ProjectReview
    from rdsa.datasheet import review as rv

    store = _store(context, write=False)
    revision = store.open(args.project).revision
    review = ProjectReview(store, args.project).load()
    entries = [e for e in rv.entries(review)
               if args.component is None or e.proposal.component == args.component]
    conflicts = [d for d in rv.conflicts(review)
                 if args.component is None or d.entity == args.component]
    open_claims = claims(review, args.component)
    out = ReviewOut(project=args.project, sequence=review.sequence, revision=revision,
                    proposals=[_proposal_out(e) for e in entries], conflicts=conflicts,
                    open_claims=open_claims)
    waiting = [c for c in open_claims if c.reason != "not_measured"]
    return Envelope[ReviewOut](status="ok", summary=short(
        f"{len(entries)} proposals, {len(conflicts)} conflicts, {len(waiting)} waiting for a "
        f"decision, {len(open_claims) - len(waiting)} approved but not measured"), result=out)


register(Tool(
    name="datasheet_review", title="Read the datasheet review of a draft",
    description="READS ONLY: every proposal with its status, citation and the proposals it "
    "disagrees with, each conflict side by side, and the open claims: undecided, conflicting or "
    "stale values, and approved values that no one measured. sequence goes into "
    "decide_datasheet_values.",
    input=ReviewInput, output=ReviewOut, run=datasheet_review))


# decide_datasheet_values -------------------------------------------------------------------------

class DecisionIn(Model):
    proposal: str
    action: Literal["approve", "reject", "reconfirm"]
    note: str = Field(default="", max_length=2000)
    supersedes: list[str] = Field(default_factory=list, description="Proposals set aside")
    page: int | None = Field(default=None, ge=1, description="reconfirm: page on the new version")
    quote: str | None = Field(default=None, max_length=500)


class DecideInput(Model):
    project: str
    component: str
    expected_revision: int = Field(description="The draft revision these decisions start from")
    review_sequence: int = Field(description="datasheet_review's sequence the person saw")
    by: str = Field(min_length=1, max_length=200, description="Who decided: a person's name")
    decisions: list[DecisionIn] = Field(min_length=1, max_length=MAX_DECISIONS)


class DecideOut(Model):
    project: str
    component: str
    revision: int
    sequence: int
    changed: list[str] = Field(default_factory=list, description="Fields that took a value")
    cleared: list[str] = Field(default_factory=list,
                               description="Fields unknown again: their approval was withdrawn")
    statuses: dict[str, str] = Field(default_factory=dict, description="Of the decided proposals")
    reused: bool = Field(default=False, description="An identical retry: nothing new was written")


def _comparable(decision: Any) -> dict[str, Any]:
    data = decision.model_dump(mode="json", exclude_none=True)
    data.pop("at", None)
    return data


def decide(context: Context, args: DecideInput) -> Envelope:
    """All decisions or none: each is checked on the review as the previous ones leave it, then
    the approved values are written to the component as one revision, then the decisions are
    recorded."""
    from datetime import datetime, timezone

    from rdsa.datasheet import ProjectReview, Review, apply
    from rdsa.datasheet import review as rv
    from rdsa.datasheet.project import KIND
    from rdsa.project.store import ProjectError

    store = _store(context, write=True)
    opened = store.open(args.project)
    reviewed = ProjectReview(store, args.project)
    review = reviewed.load()
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def made(base: Review) -> Review:
        for decision in args.decisions:
            base = rv.decide(base, decision.proposal, decision.action, by=args.by,
                             note=decision.note, supersedes=decision.supersedes,
                             page=decision.page, quote=decision.quote, at=at)
        return base

    if args.review_sequence != review.sequence:
        older = Review(review.events[:args.review_sequence]) \
            if args.review_sequence < review.sequence else None
        if older is not None:
            try:
                again = made(older)
            except DiagnosticError:
                again = None
            if again is not None and [_comparable(e.decision) for e in again.events[
                    older.sequence:]] == [_comparable(e.decision) for e in review.events[
                    older.sequence:again.sequence]] and again.sequence <= review.sequence:
                return Envelope[DecideOut](status="ok", summary=short(
                    "these decisions were already recorded (an identical retry)"),
                    result=DecideOut(project=args.project, component=args.component,
                                     revision=opened.revision, sequence=review.sequence,
                                     statuses=_statuses(review, args), reused=True))
        raise _refuse("DATASHEET_REVIEW_STALE", "the review changed since you read it",
                      "Read datasheet_review again and decide on what it shows.",
                      expected=args.review_sequence, observed=review.sequence)
    if opened.revision != args.expected_revision:
        raise ProjectError("PROJECT_REVISION_CONFLICT", "the draft changed since this revision",
                           entity=args.project, expected=args.expected_revision,
                           observed=opened.revision,
                           next_action="Open the draft again and decide on the new revision.")
    component = opened.head.components.get(args.component)
    if component is None:
        raise _refuse("DATASHEET_UNKNOWN_ENTITY", "the draft has no such component",
                      "Name a component of the draft.", entity=args.component)
    decided = made(review)  # raises, with nothing written, if any decision is refused
    applied = apply(component, decided)
    revision = opened.revision
    if applied.definition != component:
        saved = store.save(args.project, args.expected_revision, components=[
            applied.definition], message=f"datasheet decisions by {args.by}")
        revision = saved.revision.number
    for event in decided.events[review.sequence:]:
        store.append_evidence(args.project, {"kind": KIND} | event.dump())
    return Envelope[DecideOut](status="ok", summary=short(
        f"{len(args.decisions)} decisions by {args.by}; revision {revision}: "
        f"{len(applied.changed)} fields set, {len(applied.cleared)} unknown again"),
        diagnostics=list(applied.diagnostics), result=DecideOut(
            project=args.project, component=args.component, revision=revision,
            sequence=decided.sequence, changed=list(applied.changed),
            cleared=list(applied.cleared), statuses=_statuses(decided, args)))


def _statuses(review: Any, args: DecideInput) -> dict[str, str]:
    from rdsa.datasheet import review as rv

    wanted = {d.proposal for d in args.decisions} | {s for d in args.decisions
                                                     for s in d.supersedes}
    return {e.proposal.id: e.status for e in rv.entries(review) if e.proposal.id in wanted}


register(Tool(
    name="decide_datasheet_values", title="Approve or reject datasheet values",
    description="WRITES evidence records and at most one new revision: records a person's "
    "decisions (by names them) and writes the approved values into the component with their "
    "citations. All decisions or none. An approval that leaves a disagreeing value undecided "
    "is refused with DATASHEET_REVIEW_CONFLICT until supersedes names it. Refused with "
    "DATASHEET_REVIEW_STALE or PROJECT_REVISION_CONFLICT if the review or draft moved on; an "
    "identical retry answers reused.",
    input=DecideInput, output=DecideOut, run=decide, read_only=False))


# apply_datasheet_decisions: the file the Robot Designer writes ------------------------------

class DecisionFileInput(Model):
    project: str
    file: str = Field(description="Input-relative rdsa.datasheet-decision JSON file")


def parse_decision_file(data: Any) -> DecideInput:
    if not isinstance(data, dict) or data.get("schema") != DECISION_SCHEMA:
        raise _refuse("DATASHEET_DECISION_INVALID", "this is not an rdsa.datasheet-decision file",
                      "Give the file the Robot Designer wrote.", path="schema")
    version = str(data.get("version", ""))
    if not version.split(".")[0].isdigit() or int(version.split(".")[0]) != DECISION_MAJOR:
        raise _refuse("DATASHEET_UNSUPPORTED_VERSION", f"this reader takes {DECISION_MAJOR}.x",
                      "Write the file with an RDSA of this version.", path="version",
                      observed=version)
    known = {"schema", "version", "project_id", "component", "expected_revision",
             "review_sequence", "by", "decisions", "created_by"}
    extra = sorted(set(data) - known)
    if extra:
        raise _refuse("DATASHEET_DECISION_INVALID", f"unknown field {extra[0]!r}",
                      "Remove it.", path=extra[0], expected=sorted(known))
    try:
        return DecideInput.model_validate({k: data[k] for k in (
            "component", "expected_revision", "review_sequence", "by", "decisions")
            if k in data} | {"project": "_"})
    except Exception as error:  # pydantic's message names the field
        raise _refuse("DATASHEET_DECISION_INVALID", str(error).splitlines()[0][:200],
                      "Write the file again from the Robot Designer.") from None


def apply_datasheet_decisions(context: Context, args: DecisionFileInput) -> Envelope:
    raw = _read(context, args.file)
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise _refuse("DATASHEET_DECISION_INVALID", "the file is not JSON",
                      "Give the file the Robot Designer wrote.", entity=args.file) from None
    parsed = parse_decision_file(data)
    opened = _store(context, write=False).open(args.project)
    if data.get("project_id") not in (None, opened.id):
        raise _refuse("DATASHEET_DECISION_INVALID", "the file is for another project",
                      "Apply it to the project it was written for.",
                      expected=opened.id, observed=data.get("project_id"))
    return decide(context, parsed.model_copy(update={"project": args.project}))


register(Tool(
    name="apply_datasheet_decisions", title="Apply datasheet decisions from the Robot Designer",
    description="WRITES what decide_datasheet_values writes, from an rdsa.datasheet-decision "
    "file under the input folder: the decisions a person made in the Robot Designer's review "
    "panel, with the revision and review sequence they were made on.",
    input=DecisionFileInput, output=DecideOut, run=apply_datasheet_decisions, read_only=False))
