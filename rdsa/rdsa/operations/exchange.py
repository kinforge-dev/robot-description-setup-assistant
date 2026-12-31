"""MCP tools for handing a draft to the Robot Designer and back (#304): export it as a project
ZIP the page opens, and apply the change file the page writes.

See rdsa.authoring.exchange. The result carries the revision, the paths written and the
questions the file answered, never model contents or file bytes.
"""
from __future__ import annotations

from pydantic import Field

from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.authoring import DraftOut, _store
from rdsa.operations.session import Context


class ChangeInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    file: str = Field(description="Input-relative path of the rdsa.draft-change JSON file")


class ChangeOut(DraftOut):
    answered: list[str] = Field(default_factory=list,
                                description="Codes of the questions the file says it answers")


def apply_draft_change(context: Context, args: ChangeInput) -> Envelope:
    from rdsa.authoring import exchange

    change = exchange.read(context.folders(write=False).input_path(args.file))
    applied = exchange.apply(_store(context, write=True), args.project, change)
    answered = [str(a["code"]) for a in change.answers]
    return Envelope[ChangeOut](status="ok", summary=short(
        f"revision {applied.revision}: {len(applied.changed)} paths from the Designer"
        + (" (an identical retry)" if applied.reused else "")),
        diagnostics=list(applied.warnings), result=ChangeOut(
            project=args.project, revision=applied.revision,
            components=list(applied.components), changed=list(applied.changed),
            reused=applied.reused, answered=answered))


class ExportInput(Model):
    project: str = Field(description="Folder name of the draft under the output folder")
    output: str | None = Field(default=None, description="Output-relative ZIP name; default "
                               "<project>-r<revision>.zip")


class ExportOut(Model):
    project: str
    revision: int
    file: str = Field(description="Output-relative path of the new ZIP")
    sha256: str


def export_draft(context: Context, args: ExportInput) -> Envelope:
    from rdsa.project.archive import export_archive

    store = _store(context, write=True)
    opened = store.open(args.project)  # the one view the name, the answer and the ZIP use
    revision = opened.revision
    name = args.output or f"{args.project}-r{revision}.zip"
    published = export_archive(store, args.project, name, opened=opened)
    digest = published.inventory[0].sha256 if published.inventory else ""
    return Envelope[ExportOut](status="ok", summary=short(
        f"{args.project} revision {revision} as {name}: open it in the Robot Designer"),
        result=ExportOut(project=args.project, revision=revision, file=name, sha256=digest))


register(Tool(
    name="export_draft", title="Export a draft for the Robot Designer",
    description="WRITES a new ZIP of the draft's newest revision in the output folder, for the "
    "Robot Designer to open. Never overwrites a file.",
    input=ExportInput, output=ExportOut, run=export_draft, read_only=False))

register(Tool(
    name="apply_draft_change", title="Apply a change from the Robot Designer",
    description="WRITES one new revision of a draft from an rdsa.draft-change file under the "
    "input folder. Refused with PROJECT_REVISION_CONFLICT when the draft changed since the "
    "file's revision; then export the draft again and redo the change in the Designer.",
    input=ChangeInput, output=ChangeOut, run=apply_draft_change, read_only=False))
