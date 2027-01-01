"""search_parts and describe_part (#241): reading the catalog. The first operations moved out
of rdsa.mcp.tools (#467)."""
from __future__ import annotations

from typing import Any

from rdsa.service.parts import DescribeQuery, Description, PartQuery, SearchResult

from . import Envelope, Operation, register, short


def search_parts(context: Any, query: PartQuery) -> Envelope:
    result, notes = context.service().search_parts(query)
    if result.total:
        shown = ", ".join(item.id for item in result.items[:8])
        more = f" and {len(result.items) - 8} more on this page" if len(result.items) > 8 else ""
        summary = f"{result.total} parts match: {shown}{more}"
        if result.next_cursor:
            summary += " (more pages)"
    else:
        summary = "no part meets every constraint; " + (notes[0].next_action or "")
    return Envelope[SearchResult](status="ok", summary=short(summary), diagnostics=notes,
                                  result=result)


def describe_part(context: Any, query: DescribeQuery) -> Envelope:
    result, notes = context.service().describe_part(query)
    known = {k: q.value for k, q in result.specifications.items() if q.value is not None}
    facts = ", ".join(f"{k} {v:g}" for k, v in known.items())
    summary = f"{result.name} ({result.type}): {facts or 'no data sheet values'}"
    if result.joints is not None:
        movable = sum(j.type != "fixed" for j in result.joints)
        summary += f"; {movable} movable joints, {len(result.meshes or [])} meshes"
    return Envelope[Description](status="ok", summary=short(summary), diagnostics=notes,
                                 result=result)


register(Operation(
    name="search_parts", title="Search catalog parts",
    description="Find arms, grippers and bases by kind, brand, rated payload, reach, axes and "
    "words. Unknown values never match a range. An empty result explains which constraint to "
    "change instead of dropping one. Pages are stable; pass next_cursor for the next.",
    input=PartQuery, output=SearchResult, run=search_parts))
register(Operation(
    name="describe_part", title="Describe a catalog part",
    description="Everything known about one part: data sheet values with their source, mass "
    "and rated payload apart, mount, flange and nominal TCP frames, joints with limits and "
    "mimics, mesh files, source commit and license, and what is unknown.",
    input=DescribeQuery, output=Description, run=describe_part, slow=True))
