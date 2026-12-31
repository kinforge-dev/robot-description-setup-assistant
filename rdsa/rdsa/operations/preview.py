"""render_preview (#244).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any

from rdsa.cancel import stop_requested
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    Envelope,
    Operation,
    register,
    short,
)
from rdsa.operations.artifacts import _incomplete
from rdsa.operations.session import (
    Context,
    _names_catalog,
)

Tool = Operation


# render_preview (#244) -------------------------------------------------------------------------

def render_preview(context: Context, args: Any) -> Envelope:
    from rdsa.service.preview import PreviewOut, preview

    if (args.model is None) == (args.spec is None):
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_INVALID", path="model", message="give either model (a handle) or "
            "spec", next_action="Pass the handle resolve_assembly gave.")])
    notes: list[Diagnostic] = []
    if args.model is not None:
        resolution = context.resolution(args.model)  # HANDLE_STALE if a mesh changed since
    else:
        resolution = context.service(catalog=_names_catalog(args.spec)).resolution(args.spec)
        notes += list(resolution.task.blocking) + _incomplete(resolution)
    held, found = preview(
        resolution, args, handle=args.model, workspace=context.workspace,
        session=context.session, cache=context.previews, renderer=context.renderer,
        locate=context.locate, stop=stop_requested().is_set,
        issue=lambda value: context.handles.issue("preview", value, session=context.session,
                                                  workspace=context.workspace))
    out = held.out
    envelope = Envelope[PreviewOut](status="ok", summary=short(out.description),
                                    diagnostics=[*notes, *found], result=out)
    envelope._png = held.png
    return envelope


def read_preview(context: Context, uri: str) -> bytes:
    """The PNG of a preview URI of this session and workspace, if the model it shows is still
    the one resolved: HANDLE_STALE, HANDLE_EXPIRED or REVISION_CONFLICT otherwise."""
    from rdsa.service.preview import URI

    if not uri.startswith(URI):
        raise DiagnosticError([Diagnostic(code="HANDLE_UNKNOWN", entity=uri[:80],
                                          message="not a preview of this server")])
    held = context.handles.resolve(uri[len(URI):], "preview", session=context.session,
                                   workspace=context.workspace)
    if held.out.model_handle:
        now = context.resolution(held.out.model_handle)
        if now.model.identity != held.resolution.model.identity:
            raise DiagnosticError([Diagnostic(
                code="REVISION_CONFLICT", entity=uri, expected=held.out.model_revision,
                observed=now.model.identity.model_revision,
                message="this picture shows another revision than the handle has now",
                next_action="Render the preview again.")])
    else:
        changed = context.service(catalog=_names_catalog(held.resolution.spec)).recheck(
            held.resolution)
        if changed:
            context.handles.revoke(uri[len(URI):])
            raise DiagnosticError(changed)
    return held.png


def _preview_tool() -> Tool:
    from rdsa.service.preview import PreviewInput, PreviewOut

    return Tool(
        name="render_preview", title="Render a preview of a resolved model",
        description="Draw a PNG of the exact model behind a resolve_assembly handle (or of a spec "
        "as it resolves now) at neutral or given joint positions, with visual and collision "
        "layers, mount, flange and TCP frames (x red, y green, z blue) and a floor grid. "
        "Returns the image, the model revision it shows, camera, pose, layers, the TCP and "
        "frame poses at that pose, and a text description. Missing meshes are drawn as magenta "
        "boxes in a magenta border and make it partial. Without a renderer it answers in text "
        "and the handle stays good. Fetches nothing.",
        input=PreviewInput, output=PreviewOut, run=render_preview, slow=True)


register(_preview_tool())
