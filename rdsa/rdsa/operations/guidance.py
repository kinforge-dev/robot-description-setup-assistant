"""search_guidance and get_guidance (#325).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.guidance.model import Entry, Page
from rdsa.operations import (
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


# search_guidance and get_guidance (#325) -------------------------------------------------------

class GuidanceSearch(Model):
    query: str = Field(default="", max_length=200, description="Words or a sentence, such as "
                       "collision mesh, mimic or build a robot from a DH table; any word finds "
                       "an entry, those with more of them come first")
    kind: Literal["diagnostic", "question", "feature", "target", "profile", "frame",
                  "example"] | None = None
    available_only: bool = Field(default=False, description="Only what this installation can "
                                 "do now")
    cursor: str | None = Field(default=None, max_length=40,
                               description="next_cursor of the page before")
    limit: int = Field(default=20, ge=1, le=50)


class GuidanceGet(Model):
    id: str = Field(max_length=120, description="An entry id such as diagnostic:MESH_MISSING, "
                    "feature:joint.mimic or example:payload-meaning-question; a bare code "
                    "means its diagnostic")


def _guidance(context: Context) -> Any:
    from rdsa.guidance import build, default_installation

    return build(default_installation(context))


def search_guidance(context: Context, args: GuidanceSearch) -> Envelope:
    page = _guidance(context).search(args.query, args.kind, args.available_only, args.cursor,
                                     args.limit)
    more = f"; next_cursor {page.next_cursor}" if page.next_cursor else ""
    if not page.total:  # a hint instead of an empty page (#484)
        more = ("; search with other words, an empty query lists everything, and "
                "example:author-robot-from-dh-table is the route for a robot of your own")
    return Envelope[Page](status="ok", summary=short(
        f"{page.total} entries, {len(page.entries)} shown{more}"), result=page)


def get_guidance(context: Context, args: GuidanceGet) -> Envelope:
    index = _guidance(context)
    entry = index.get(args.id)
    if entry is None:
        near = index.near(args.id)
        return Envelope[Entry](status="error", summary=short(
            "no guidance has this id" + (f"; did you mean {', '.join(near)}?" if near else "")),
            diagnostics=[Diagnostic(
                code="GUIDANCE_NOT_FOUND", category="input", path="id", expected=near,
                message="no guidance entry has this id",
                next_action="Use one of expected, or search_guidance; a code RDSA reports but "
                            "has no curated text for yet is not invented here.")])
    state = entry.availability.status
    return Envelope[Entry](status="ok", summary=short(f"{entry.id} v{entry.version} "
                                                      f"({state}): {entry.title}"), result=entry)


register(Tool(
    name="search_guidance", title="Search RDSA's guidance",
    description="Lists reviewed guidance of this installation: what a diagnostic code means and "
    "how to recover, the questions RDSA asks, what each target does with a model feature, "
    "targets, execution profiles, named frames and reviewed example calls, such as "
    "example:author-robot-from-dh-table, the route from a DH table and meshes to a verified "
    "URDF bundle or ROS 2 package (create_draft to verify_artifact). Each entry says "
    "whether it is available here. Pages of at most 50, with a cursor. Offline; reads no files.",
    input=GuidanceSearch, output=Page, run=search_guidance))
register(Tool(
    name="get_guidance", title="Read one guidance entry",
    description="One entry by id (or a bare diagnostic code): meaning, units, recovery steps, "
    "next calls that fit the tools' schemas here, verification commands, related entries and "
    "examples, its version and source revision, and why it is unavailable here if it is. "
    "Curated text only; nothing from user files.",
    input=GuidanceGet, output=Entry, run=get_guidance))
