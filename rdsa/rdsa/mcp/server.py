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

from rdsa.contracts.diagnostics import DiagnosticError

from .tools import (  # noqa: F401  (call and _failure: for the tests and older callers)
    SERVER,
    TOOLS,
    VERSION,
    Context,
    Envelope,
    Tool,
    call,
    load_catalog,
    read_preview,
    run_with_stop,
    short,
)
from .tools import failure as _failure  # noqa: F401

log = logging.getLogger("rdsa.mcp")
LOG_LINE = 2000  # characters of one log line at most
STOP_GRACE = 5.0  # seconds a stopped tool gets to clean up when the client has gone
INSTRUCTIONS = (
    "RDSA builds robot descriptions from a catalog of industrial arms, grippers and bases. Call "
    "get_capabilities first. Every tool answers with status ok, needs_input (give the named "
    "field), blocked (refused, see diagnostics) or error. Never guess a payload, frame or mass: "
    "ask, or pass what the user said. To build a robot of your own from a DH table, gripper "
    "parameters and meshes, build_robot runs the whole route (draft, edits, approval, "
    "assembly, export and verification) in one call and stops at the first question: give "
    "its bodies (each mesh and the frame it is drawn in), masses_file and deliver (where the "
    "user wants the package and URDF), and send everything in the first call. It needs no "
    "get_capabilities call first: it checks what it needs itself. Its answer already checks "
    "the DH frames against the table and every mesh file the delivered URDF names, and gives "
    "each link's box in world, whether its meshes are closed, and the gaps and overlaps "
    "between neighbours.")
WORKFLOW = (  # in place of the build_robot sentence when the operator hides build_robot
    "To build a robot of your own from a DH table, gripper parameters and meshes, "
    "plan_workflow plans the whole route (draft, edits, approval, assembly, exports and "
    "verification) without writing: give it build, with the components (dh_table, "
    "parallel_jaws), bodies, masses_file and targets. run_workflow with the same name and build "
    "runs it and stops at the first question; workflow_status says where a run is, also "
    "after a restart.")
GRANULAR = (  # when the operator hides build_robot and the workflow tools
    "To build a robot of your own from a DH table, gripper parameters and meshes, take the "
    "route of the guidance entry example:author-robot-from-dh-table one tool at a time.")
WORKFLOW_TOOLS = ("plan_workflow", "run_workflow", "workflow_status", "list_workflows",
                  "cancel_workflow")


def instructions(hidden: frozenset[str] = frozenset()) -> str:
    """INSTRUCTIONS, naming only tools a client can call (#477)."""
    if "build_robot" not in hidden:
        return INSTRUCTIONS
    first = INSTRUCTIONS[:INSTRUCTIONS.index("To build a robot")]
    if not hidden & set(WORKFLOW_TOOLS):
        return first + WORKFLOW
    return first + GRANULAR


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
    content: list[Any] = [types.TextContent(type="text", text=data["summary"])]
    shown = policy is None or policy.levels.get("render") == "release"
    if envelope._png is not None and shown:  # render_preview: the picture, for the model
        import base64

        content.append(types.ImageContent(type="image", mime_type="image/png",
                                          data=base64.b64encode(envelope._png).decode()))
    return types.CallToolResult(
        content=content, structured_content=data,
        is_error=envelope.status in ("blocked", "error"))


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

    shown = sorted(set(TOOLS) - context.hidden)
    listed: dict[str, tuple[Tool, types.Tool]] = {}  # name -> (tool, its descriptor)

    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        # The descriptors of 57 tools took 0.3-0.4 s to build and were built on every request
        # (#543). Each is built once per server, again only when a tool of that name is
        # registered anew, and every answer gets copies, so no request changes another's.
        tools = []
        for name in shown:
            tool = TOOLS[name]
            kept = listed.get(name)
            if kept is None or kept[0] is not tool:
                kept = listed[name] = (tool, _listing(tool))
            tools.append(kept[1].model_copy(deep=True))
        return types.ListToolsResult(tools=tools)

    async def call_tool(_ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        tool = TOOLS.get(params.name) if params.name in shown else None
        if tool is None:
            raise MCPError(types.INVALID_PARAMS, f"there is no tool {params.name}",
                           {"tools": shown})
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
            if context.privacy is not None and context.privacy.levels.get("render") != "release":
                from rdsa.contracts.diagnostics import Diagnostic

                raise DiagnosticError([Diagnostic(
                    code="OPERATION_RENDER_WITHHELD", category="policy", entity=uri,
                    message="pictures are withheld from replies on this server",
                    next_action="The user can restart rdsa-mcp with --release render=release.")])
            png = read_preview(context, uri)
        except DiagnosticError as error:
            first = error.diagnostics[0]
            raise MCPError(types.INVALID_PARAMS, f"{first.code}: {first.message}",
                           {"diagnostics": [d.model_dump(mode="json")
                                            for d in error.diagnostics]}) from error
        return types.ReadResourceResult(ttl_ms=0, contents=[types.BlobResourceContents(
            uri=uri, mime_type="image/png", blob=base64.b64encode(png).decode())])

    return Server(SERVER, version=VERSION, title="Robot Description Setup Assistant",
                  instructions=instructions(context.hidden), on_list_tools=list_tools,
                  on_call_tool=call_tool,
                  on_list_resources=list_resources, on_list_resource_templates=list_templates,
                  on_read_resource=read_resource)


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
        if context.jobs is not None:
            context.jobs.close()
        if context.local is not None:  # and the parts of this session go with it
            context.local.close()


def arguments(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="rdsa-mcp", description="RDSA as a local MCP server over stdio.")
    parser.add_argument("--catalog-file", type=Path, action="append", default=[],
                        help="read the catalog from this catalog.yaml instead of the sourced ROS "
                             "packages; may be given more than once")
    parser.add_argument("--input", type=Path, help="folder the tools may read from")
    parser.add_argument("--output", type=Path,
                        help="folder exports may be published in; without it, read-only")
    parser.add_argument("--runners", type=Path,
                        help="YAML of verification runners besides the local one, and the "
                             "artifacts approved for remote ones (docs/jobs.md)")
    parser.add_argument("--component-registry", action="append", default=[],
                        metavar="NAME=FOLDER", help="a directory registry of components; NAME "
                        "is what locks record (#320); may be given more than once")
    parser.add_argument("--hide-tool", action="append", default=[], metavar="TOOL",
                        help="keep this tool from clients, such as build_robot, to compare "
                             "routes (benchmarks/mcp-agents); may be given more than once")
    parser.add_argument("--target-plugin", action="append", default=[], metavar="ID",
                        help="load the export target ID from an installed adapter package "
                             "(docs/target-adapters.md); may be given more than once")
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

    jobs = None
    if getattr(options, "runners", None):
        import yaml

        from rdsa.jobs import manager_from

        jobs = manager_from(yaml.safe_load(options.runners.read_text(encoding="utf-8")) or {})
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
                      registry=default_registry(offline, options.target_plugin),
                      inputs=inputs, outputs=outputs,
                      jobs=jobs, offline=bundle,
                      components=_registries(options.component_registry),
                      hidden=_hidden(getattr(options, "hide_tool", [])))
    context.privacy = DisclosurePolicy.configured(
        release=options.release, private_terms=_terms(options), grants=options.grant,
        network=options.allow_network, execution=options.allow_build, runners=options.runner,
        salt=context.session, roots=local_roots(
            inputs, outputs, [p.resolve().parent for p in options.catalog_file]
            + ([bundle] if bundle else []) + [Path.cwd()]))
    return context


def _hidden(names: Sequence[str]) -> frozenset[str]:
    unknown = sorted(set(names) - set(TOOLS))
    if unknown:
        raise ValueError(f"--hide-tool names no tool: {', '.join(unknown)}")
    if "get_capabilities" in names:
        raise ValueError("--hide-tool get_capabilities: clients start with it")
    return frozenset(names)


def _registries(entries: Sequence[str]) -> dict[str, Path]:
    found = {}
    for entry in entries:
        name, _, folder = entry.partition("=")
        if not name or not folder or name in found:
            raise SystemExit(f"--component-registry takes NAME=FOLDER with distinct names, "
                             f"not {entry!r}")
        found[name] = Path(folder).resolve()
    return found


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
    finally:
        context.close()  # the session's scratch folders and part copies (#457)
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
