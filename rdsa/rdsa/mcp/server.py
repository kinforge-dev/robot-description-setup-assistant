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

from .tools import SERVER, TOOLS, VERSION, Context, Envelope, Tool, run_with_stop, short

log = logging.getLogger("rdsa.mcp")
LOG_LINE = 2000  # characters of one log line at most
STOP_GRACE = 5.0  # seconds a stopped tool gets to clean up when the client has gone
INSTRUCTIONS = (
    "RDSA builds robot descriptions from a catalog of industrial arms, grippers and bases. Call "
    "get_capabilities first. Every tool answers with status ok, needs_input (give the named "
    "field), blocked (refused, see diagnostics) or error. Never guess a payload, frame or mass: "
    "ask, or pass what the user said.")


class _Bounded(logging.Formatter):
    """One line per record, cut to LOG_LINE, and redacted like a reply (#319)."""

    def __init__(self, fmt: str, policy: Any = None) -> None:
        super().__init__(fmt)
        self.policy = policy

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record).replace("\n", " | ")
        if self.policy is not None:
            text = self.policy.text(text)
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


def _result(envelope: Envelope, policy: Any = None,
            record: Any = None) -> types.CallToolResult:
    """The reply as it goes to the client: after the disclosure policy, if there is one."""
    data = envelope.model_dump(mode="json", by_alias=True)  # as _schema writes the fields
    if policy is not None:
        data = policy.disclose(data)
    if record is not None:  # what left, for the user to review (--record-replies)
        record(data)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=data["summary"])],
        structured_content=data, is_error=envelope.status in ("blocked", "error"))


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


def build(context: Context, running: set[threading.Event] | None = None,
          record: Any = None) -> Server:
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
        return _result(envelope, context.privacy, record and partial(record, params.name))

    return Server(SERVER, version=VERSION, title="Robot Description Setup Assistant",
                  instructions=INSTRUCTIONS, on_list_tools=list_tools, on_call_tool=call_tool)


def recorder(path: Path) -> Any:
    """Append each reply, as sent, to a JSON-lines file only the user reads."""
    import json

    lock = threading.Lock()
    path.parent.mkdir(parents=True, exist_ok=True)

    def record(tool: str, data: Any) -> None:
        line = json.dumps({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": tool,
                           "reply": data}, sort_keys=True)
        with lock, open(path, "a", encoding="utf-8") as out:
            out.write(line + "\n")
    return record


async def serve(context: Context, record: Any = None) -> None:
    from mcp.server.stdio import stdio_server

    running: set[threading.Event] = set()
    server = build(context, running, record)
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
    privacy = parser.add_argument_group(
        "privacy (docs/privacy.md)", "Nothing here is stored: each start uses only the flags "
        "given then.")
    privacy.add_argument("--release", action="append", default=[], metavar="CATEGORY=LEVEL",
                         help="let replies hold more or less of a category than the default, "
                              "such as path=release or label=opaque")
    privacy.add_argument("--private-term", action="append", default=[], metavar="TEXT",
                         help="replace this text, such as a part or customer name, with "
                              "<private> in every reply and log line")
    privacy.add_argument("--private-terms-file", type=Path, action="append", default=[],
                         help="one private term per line")
    privacy.add_argument("--grant", action="append", default=[],
                         metavar="OPERATION:CATEGORY:DESTINATION",
                         help="allow one operation to send one category to one destination "
                              "outside, such as render_preview:render:agent_provider")
    privacy.add_argument("--allow-network", action="store_true",
                         help="let RDSA reach other computers, for verification levels that "
                              "fetch sources; off by default, and enforced in this process")
    privacy.add_argument("--allow-build", action="store_true",
                         help="let verify_artifact build and launch exports here; separate "
                              "from --allow-network, which only allows downloads")
    privacy.add_argument("--offline-bundle", type=Path,
                         help="build and runtime verification from this prepared bundle, "
                              "with no network (docs/offline.md)")
    privacy.add_argument("--runner", action="append", default=[],
                         help="approve a runner besides local")
    privacy.add_argument("--record-replies", type=Path,
                         help="append every reply, as sent to the client, to this JSON-lines "
                              "file for review")
    return parser.parse_args(argv)


def _terms(options: argparse.Namespace) -> list[str]:
    terms = list(options.private_term)
    for path in options.private_terms_file:
        terms += [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
                  if line.strip() and not line.lstrip().startswith("#")]
    return terms


def context_of(options: argparse.Namespace) -> Context:
    from rdsa.privacy import DisclosurePolicy, local_roots
    from rdsa.targets.builtin import default_registry

    inputs = options.input.resolve() if options.input else None
    outputs = options.output.resolve() if options.output else None
    offline = None
    bundle = options.offline_bundle.resolve() if options.offline_bundle else None
    if bundle is not None:
        from rdsa.verify import Offline

        if not (bundle / "manifest.json").is_file():
            raise ValueError(f"--offline-bundle {options.offline_bundle} has no manifest.json")
        offline = Offline(sources=bundle)
    context = Context(load_catalog=partial(load_catalog, options.catalog_file),
                      registry=default_registry(offline), inputs=inputs, outputs=outputs,
                      offline=bundle)
    context.privacy = DisclosurePolicy.configured(
        release=options.release, private_terms=_terms(options), grants=options.grant,
        network=options.allow_network, execution=options.allow_build, runners=options.runner,
        salt=context.session, roots=local_roots(
            inputs, outputs, [p.resolve().parent for p in options.catalog_file]
            + ([bundle] if bundle else []) + [Path.cwd()]))
    return context


def main(argv: Sequence[str] | None = None) -> int:
    from rdsa.privacy import egress

    options = arguments(argv)
    try:
        context = context_of(options)
    except (ValueError, OSError) as error:
        print(f"rdsa-mcp: {error}", file=sys.stderr)
        return 2
    egress.install(block=not options.allow_network)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_Bounded("rdsa-mcp %(levelname)s %(message)s", context.privacy))
    logging.basicConfig(level=options.log_level.upper(), handlers=[handler], force=True)
    record = recorder(options.record_replies.resolve()) if options.record_replies else None
    try:
        anyio.run(serve, context, record)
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
