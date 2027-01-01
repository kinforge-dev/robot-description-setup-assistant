"""inspect_description (#248): a robot package, read without building it.

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from pydantic import Field

from rdsa.inspection.report import InspectionReport
from rdsa.operations import (
    Envelope,
    Model,
    Needs,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context

Tool = Operation


# inspect_description (#248) --------------------------------------------------------------------

class InspectInput(Model):
    path: str = Field(description="A URDF, a package folder or a package ZIP, relative to the "
                      "input folder")
    entry: str | None = Field(default=None, description="Which description, when the folder "
                              "holds several (from entry_points)")
    target: str | None = Field(default=None, description="Also list what this target needs, "
                               "such as mujoco")
    ros_lookup: bool = Field(default=False, description="Look for package:// meshes in the "
                             "installed ROS packages (existence only)")


def inspect_description(context: Context, args: InspectInput) -> Envelope:
    from rdsa.inspection import inspect_description as inspect

    found = inspect(context.folders(write=False), args.path, entry=args.entry,
                    target=args.target, ros_lookup=args.ros_lookup)
    if found.needs_choice:
        question = (f"{args.path} holds {len(found.entry_points)} descriptions; which one should "
                    "be inspected?")
        return Envelope[InspectionReport](
            status="needs_input", summary=short(question), result=found,
            needs=Needs(field="entry", question=question, options=list(found.entry_points)))
    failed = [d for c in found.checks if c.required and c.status == "fail"
              for d in c.diagnostics]
    first = f"; {failed[0].code}: {failed[0].message}" if failed else ""
    return Envelope[InspectionReport](
        status="ok", summary=short(f"{found.entry or args.path}: {found.status}{first}"),
        diagnostics=failed[:20], result=found)


register(Tool(
    name="inspect_description", title="Inspect a robot description",
    description="Reads a URDF, a ROS 2 package folder or ZIP under the input folder without "
    "running anything from it: XML, tree, joints, inertials, mesh references and package "
    "metadata. Returns an InspectionReport with each check, every file read with its digest, "
    "and what was not tested.",
    input=InspectInput, output=InspectionReport, run=inspect_description, slow=True))
