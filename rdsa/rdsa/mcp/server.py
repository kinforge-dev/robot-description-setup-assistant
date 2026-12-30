"""The MCP tools of rdsa.mcp.tools over stdio, with the MCP SDK (``pip install mcp``).

stdout carries only protocol messages: the SDK points file descriptor 1 at stderr while it
serves, so a stray print or a child process cannot corrupt the stream. Logs go to stderr, each
line cut to a bounded length.
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from mcp.shared.exceptions import MCPError
from pydantic import ValidationError

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from .tools import (
    SERVER,
    TOOLS,
    VERSION,
    Context,
    Envelope,
    Tool,
    read_preview,
    run_with_stop,
    short,
)

log = logging.getLogger("rdsa.mcp")
LOG_LINE = 2000  # characters of one log line at most
STOP_GRACE = 5.0  # seconds a stopped tool gets to clean up when the client has gone
INSTRUCTIONS = (
    "RDSA builds robot descriptions from a catalog of industrial arms, grippers and bases. Call "
    "get_capabilities first. Every tool answers with status ok, needs_input (give the named "
    "field), blocked (refused, see diagnostics) or error. Never guess a payload, frame or mass: "
    "ask, or pass what the user said.")


class _Bounded(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record).replace("\n", " | ")
        return text if len(text) <= LOG_LINE else text[:LOG_LINE] + " …"


def _schema(model: type[Any]) -> dict[str, Any]:
    schema = model.model_json_schema()
    schema.setdefault("type", "object")
    return schema


def _listing(tool: Tool) -> types.Tool:
    return types.Tool(
        name=tool.name, title=tool.title, description=tool.description,
        input_schema=_schema(tool.input),
        output_schema=_schema(Envelope[tool.output]),  # type: ignore[name-defined]
        annotations=types.ToolAnnotations(read_only_hint=tool.read_only,
                                          destructive_hint=False, idempotent_hint=tool.read_only,
                                          open_world_hint=False))


def _result(envelope: Envelope) -> types.CallToolResult:
    data = envelope.model_dump(mode="json", by_alias=True)  # as _schema writes the fields
    content: list[Any] = [types.TextContent(type="text", text=envelope.summary)]
    if envelope._png is not None:  # render_preview: the picture itself, for the model to see
        import base64

        content.append(types.ImageContent(type="image", mime_type="image/png",
                                          data=base64.b64encode(envelope._png).decode()))
    return types.CallToolResult(
        content=content, structured_content=data,
        is_error=envelope.status in ("blocked", "error"))


def _failure(status: str, diagnostics: Sequence[Diagnostic]) -> Envelope:
    first = diagnostics[0] if diagnostics else None
    return Envelope(status=status,  # type: ignore[arg-type]
                    summary=short(f"{first.code}: {first.message}" if first else status),
                    diagnostics=list(diagnostics))


def call(context: Context, tool: Tool, arguments: dict[str, Any] | None) -> Envelope:
    """One call, without the SDK: what the server answers for these arguments."""
    try:
        args = tool.input.model_validate(arguments or {})
    except ValidationError as error:
        return _failure("error", [Diagnostic(
            code="ARGUMENT_INVALID", path=".".join(map(str, item["loc"])) or None,
            message=item["msg"], observed=item.get("input") if isinstance(
                item.get("input"), (str, int, float, bool)) else None,
            next_action="Correct the argument; tools/list has the schema.")
            for item in error.errors()])
    try:
        return tool.run(context, args)
    except DiagnosticError as error:
        blocked = any(d.category in ("input", "policy") for d in error.diagnostics)
        return _failure("blocked" if blocked else "error", error.diagnostics)
    except Exception as error:
        log.exception("the tool %s broke", tool.name)
        return _failure("error", [Diagnostic(
            code="INTERNAL_TOOL_ERROR", category="internal", entity=tool.name,
            message=f"{type(error).__name__}: {str(error)[:300]}",
            next_action="Report this; the server keeps running and other calls work.")])


_busy: set[threading.Event] = set()  # slow calls whose worker thread has not returned


def _in_worker(stop: threading.Event, work: Any) -> Envelope:
    _busy.add(stop)
    try:
        return run_with_stop(stop, work)
    finally:
        _busy.discard(stop)


def build(context: Context, running: set[threading.Event] | None = None) -> Server:
    running = set() if running is None else running

    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[_listing(TOOLS[name]) for name in sorted(TOOLS)])

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        tool = TOOLS.get(params.name)
        if tool is None:
            raise MCPError(types.INVALID_PARAMS, f"there is no tool {params.name}",
                           {"tools": sorted(TOOLS)})
        if tool.slow:
            # In a worker thread: the loop keeps reading, so a cancellation or the end of the
            # input is seen. Then the stop event is set and the tool stops what it started.
            stop = threading.Event()
            running.add(stop)
            try:
                envelope = await anyio.to_thread.run_sync(
                    partial(_in_worker, stop, partial(call, context, tool, params.arguments)),
                    abandon_on_cancel=True)
            finally:
                stop.set()
                running.discard(stop)
        else:
            envelope = call(context, tool, params.arguments)
        return _result(envelope)

    async def list_resources(_ctx: Any, _params: Any) -> types.ListResourcesResult:
        return types.ListResourcesResult(resources=[])  # previews are named by render_preview

    async def list_templates(_ctx: Any, _params: Any) -> types.ListResourceTemplatesResult:
        from rdsa.service.preview import URI

        return types.ListResourceTemplatesResult(resource_templates=[types.ResourceTemplate(
            name="preview", title="Preview of a resolved model", uri_template=URI + "{id}",
            mime_type="image/png",
            description="A PNG that render_preview made, while its model handle is good")])

    async def read_resource(_ctx: Any, params: types.ReadResourceRequestParams
                            ) -> types.ReadResourceResult:
        import base64

        uri = str(params.uri)
        try:
            png = read_preview(context, uri)
        except DiagnosticError as error:
            first = error.diagnostics[0]
            raise MCPError(types.INVALID_PARAMS, f"{first.code}: {first.message}",
                           {"diagnostics": [d.model_dump(mode="json")
                                            for d in error.diagnostics]}) from error
        return types.ReadResourceResult(ttl_ms=0, contents=[types.BlobResourceContents(
            uri=uri, mime_type="image/png", blob=base64.b64encode(png).decode())])

    return Server(SERVER, version=VERSION, title="Robot Description Setup Assistant",
                  instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool,
                  on_list_resources=list_resources, on_list_resource_templates=list_templates,
                  on_read_resource=read_resource)


async def serve(context: Context) -> None:
    from mcp.server.stdio import stdio_server

    running: set[threading.Event] = set()
    server = build(context, running)
    try:
        async with stdio_server() as (read, write):
            try:
                await server.run(read, write, server.create_initialization_options())
            finally:  # buffered prints go to the diverted descriptor, not to the wire
                sys.stdout.flush()
    finally:  # the client went away: stop what still runs
        for stop in list(running):
            stop.set()


def load_catalog(files: Sequence[Path]) -> Any:
    from rdsa.catalog import Catalog, read_file

    if files:
        brands, parts = [], []
        for path in files:
            new_brands, new_parts = read_file(path, package=path.parent.name)
            brands += new_brands
            parts += new_parts
        catalog = Catalog(brands, parts)
        catalog.source = ", ".join(map(str, files))  # type: ignore[attr-defined]
        return catalog
    return Catalog.installed()


def arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="rdsa-mcp", description="RDSA as a local MCP server over stdio.")
    parser.add_argument("--catalog-file", type=Path, action="append", default=[],
                        help="read the catalog from this catalog.yaml instead of the sourced ROS "
                             "packages; may be given more than once")
    parser.add_argument("--input", type=Path, help="folder the tools may read from")
    parser.add_argument("--output", type=Path,
                        help="folder exports may be published in; without it, read-only")
    parser.add_argument("--log-level", default="WARNING")
    return parser.parse_args(argv)


def context_of(options: argparse.Namespace) -> Context:
    from rdsa.targets.builtin import default_registry

    return Context(load_catalog=partial(load_catalog, options.catalog_file),
                   registry=default_registry(),
                   inputs=options.input.resolve() if options.input else None,
                   outputs=options.output.resolve() if options.output else None)


def main(argv: Sequence[str] | None = None) -> int:
    options = arguments(argv)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_Bounded("rdsa-mcp %(levelname)s %(message)s"))
    logging.basicConfig(level=options.log_level.upper(), handlers=[handler], force=True)
    try:
        anyio.run(serve, context_of(options))
    except KeyboardInterrupt:
        pass
    # The wire is closed; whatever a tool still prints goes to stderr.
    sys.stdout = sys.stderr
    os.dup2(2, 1)
    # A tool told to stop gets a moment to clean up; one that ignores it must not keep the
    # process alive after its client has gone.
    end = time.monotonic() + STOP_GRACE
    while _busy and time.monotonic() < end:
        time.sleep(0.05)
    if _busy:
        log.warning("%d tool call(s) did not stop within %s s; exiting without them",
                    len(_busy), STOP_GRACE)
        logging.shutdown()
        os._exit(0)
    return 0
