"""preflight_offline (#322).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.artifacts import _pins_of
from rdsa.operations.session import Context

Tool = Operation


# preflight_offline (#322) ----------------------------------------------------------------------

class PreflightInput(Model):
    artifact: str | None = Field(default=None, description="Also check the pins of this "
                                 "export_model handle")


class PreflightItem(Model):
    kind: str
    name: str
    status: str
    expected: str | None = None
    observed: str | None = None
    reason: str | None = None
    supply: str | None = None


class PreflightOut(Model):
    bundle: str | None
    status: str  # PASS, FAIL, UNKNOWN or NOT_RUN
    items: list[PreflightItem]
    missing: list[PreflightItem]


def preflight_offline(context: Context, args: PreflightInput) -> Envelope:
    from rdsa.offline import preflight

    if context.offline is None:
        raise DiagnosticError([Diagnostic(
            code="OFFLINE_BUNDLE_MISSING", category="environment",
            message="this server was started without an offline bundle",
            next_action="Restart rdsa-mcp with --offline-bundle <folder> (docs/offline.md).")])
    repos: list[str] = []
    if args.artifact:
        held = context.handles.resolve(args.artifact, "artifact", session=context.session,
                                       workspace=context.workspace)
        repos = _pins_of(held.path)
    from rdsa.offline.bundle import available_docker

    found = preflight(context.offline, repos=repos, docker=available_docker())
    result = PreflightOut.model_validate(found.to_json())
    first = f"; {result.missing[0].kind} {result.missing[0].name}: {result.missing[0].reason}" \
        if result.missing else ""
    return Envelope[PreflightOut](status="ok", summary=short(
        f"{result.bundle}: {result.status}, {len(result.items)} items{first}"), result=result)


register(Tool(
    name="preflight_offline", title="Check the offline bundle",
    description="Reads the offline bundle the server was started with and says what is "
    "missing for build and runtime verification without a network: each file's digest, the "
    "pinned sources (of an artifact, if given), ROS, colcon, rosdep, the Python and pinned "
    "images, with the approved way to supply each. Runs nothing and fetches nothing.",
    input=PreflightInput, output=PreflightOut, run=preflight_offline, slow=True))
