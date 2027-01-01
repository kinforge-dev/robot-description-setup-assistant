"""rdsa: the MCP tools and recipe replay on the command line (#264).

    rdsa --catalog-file rdsa_parts/catalog.yaml search --set kind=arm \
        --set min_rated_payload_kg=10
    rdsa --output out replay cell.recipe.yaml --save cell.recipe.yaml
    rdsa validate cell.recipe.yaml          # the dry run: checks, writes nothing
    rdsa schema resolve                     # the input schema MCP clients get
    rdsa --output out workflow cell.plan.yaml --answer <field>=mm   # run or resume a plan

Each command prints one JSON document on stdout and nothing else; logs and anything a tool or
child process prints go to stderr. The exit code says what happened (rdsa.api.OUTCOMES): 0 ok,
1 verification failed, 2 bad input, 3 toolchain unavailable, 4 artifact problem, 5 refused by
policy, 6 needs input, 7 sources changed, 70 internal error, 130 interrupted. The JSON holds
the same as ``outcome`` and ``exit_code``.

The commands, their help and their schemas come from the operations of rdsa.operations, so the CLI,
the Python API and the MCP server cannot drift apart.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic

# Command name to tool. export goes through a recipe: a handle lives only as long as a process.
COMMANDS = {"capabilities": "get_capabilities", "search": "search_parts",
            "describe": "describe_part", "resolve": "resolve_assembly",
            "inspect": "inspect_description", "verify": "verify_artifact"}
EPILOG = ("Exit codes: 0 ok, 1 verification failed, 2 bad input, 3 toolchain unavailable, "
          "4 artifact problem, 5 refused by policy, 6 needs input, 7 sources changed, "
          "70 internal error, 130 interrupted. stdout holds one JSON document; logs go to stderr.")


def _fields(model: Any) -> str:
    schema = model.model_json_schema()
    lines = []
    for name, field in schema.get("properties", {}).items():
        required = " (required)" if name in schema.get("required", []) else ""
        text = field.get("description") or field.get("title") or ""
        lines.append(f"  {name}{required}: {text}")
    return "\n".join(lines) or "  (none)"


def parser() -> argparse.ArgumentParser:
    from rdsa.operations import operations

    TOOLS = operations()

    top = argparse.ArgumentParser(
        prog="rdsa", description="RDSA's MCP tools and recipe replay, without a chat.",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument("--catalog-file", type=Path, action="append", default=[],
                     help="read the catalog from this catalog.yaml instead of the sourced ROS "
                          "packages; may be given more than once")
    top.add_argument("--input", type=Path, help="folder the tools may read from")
    top.add_argument("--output", type=Path,
                     help="folder exports may be published in; without it, read-only")
    top.add_argument("--allow-build", action="store_true",
                     help="let verify and replay build and launch exports here (verification "
                          "levels build and runtime); off by default, as in rdsa-mcp")
    top.add_argument("--allow-network", action="store_true",
                     help="let verification levels that fetch sources reach the network; "
                          "separate from --allow-build. A recipe's allow_network only asks")
    top.add_argument("--offline-bundle", type=Path,
                     help="build and runtime verification from this prepared bundle, with no "
                          "network (docs/offline.md)")
    top.add_argument("--target-plugin", action="append", default=[], metavar="ID",
                     help="load the export target ID from an installed adapter package "
                          "(docs/target-adapters.md); may be given more than once")
    top.add_argument("--log-level", default="WARNING")
    commands = top.add_subparsers(dest="command", required=True, metavar="command")
    for name, tool_name in COMMANDS.items():
        tool = TOOLS[tool_name]
        command = commands.add_parser(
            name, help=tool.title, formatter_class=argparse.RawDescriptionHelpFormatter,
            description=f"{tool.description}\n\nArguments (the MCP tool {tool.name}):\n"
                        f"{_fields(tool.input)}", epilog=EPILOG)
        _arguments(command)
    export = commands.add_parser(
        "export", help="Resolve a spec and export it", epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="A recipe of one spec, one export and optionally one verification, run at "
        "once: resolve_assembly, then export_model with its handle, then verify_artifact. "
        "Arguments: spec, payload_kg, payload_meaning and an 'export' and 'verify' mapping, as "
        "in a recipe (rdsa schema recipe).")
    _arguments(export)
    for name, text in (("replay", "Run a saved recipe: resolve, compare sources, export, "
                                  "verify"),
                       ("validate", "Check a recipe without writing anything (a dry run)")):
        command = commands.add_parser(name, help=text, description=text, epilog=EPILOG)
        command.add_argument("recipe", help="JSON or YAML recipe file; - for standard input")
        if name == "replay":
            command.add_argument("--dry-run", action="store_true",
                                 help="only check, as rdsa validate")
            command.add_argument("--refresh", action="store_true",
                                 help="go on when the recorded sources changed")
            command.add_argument("--save", type=Path,
                                 help="write the recipe with the sources this run found")
            command.add_argument("--output-name", help="export under this name instead")
    flow = commands.add_parser(
        "workflow", help="Run or resume a workflow plan, or a recipe as one", epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Run a workflow plan (rdsa schema workflow) step by step, keeping its "
        "journal in the output folder: a later run resumes where this one stopped, after a "
        "question, a cancellation or a restart, and never repeats a write (docs/workflows.md). "
        "A recipe file runs as the plan of its steps.")
    flow.add_argument("plan", help="JSON or YAML plan or recipe file; - for standard input")
    flow.add_argument("--answer", action="append", default=[], metavar="FIELD=VALUE",
                      help="answer the question the plan asked; VALUE is JSON or text")
    flow.add_argument("--confirm", action="append", default=[], metavar="STEP",
                      help="let this step run again: a write in flight when a run stopped, "
                           "or an approval of a draft that changed since")
    flow.add_argument("--restart", action="store_true", help="run a cancelled plan again")
    what = flow.add_mutually_exclusive_group()
    what.add_argument("--dry-run", action="store_true", help="only validate, writing nothing")
    what.add_argument("--cancel", action="store_true", help="stop the plan where it is")
    what.add_argument("--status", action="store_true", help="show the journal, running nothing")
    schema = commands.add_parser(
        "schema", help="Print a JSON schema",
        description="The input schema of a command or tool, as MCP clients get it, or of "
                    "'recipe', 'replay' (this CLI's answer to replay), 'workflow' (a plan) or "
                    "'workflow-outcome' (this CLI's answer to workflow).")
    schema.add_argument("name")
    return top


def _arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument("--args", dest="arguments", metavar="JSON|@FILE",
                         help="the arguments as a JSON object, or @file of JSON or YAML "
                              "(@- for standard input)")
    command.add_argument("--set", dest="values", action="append", default=[],
                         metavar="KEY=VALUE", help="one argument; dotted keys nest; the value "
                                                   "is read as JSON, else as text")


def arguments_of(options: argparse.Namespace) -> dict[str, Any]:
    """--args, then each --set over it. ValueError: they are not a mapping."""
    from rdsa.api import read_document

    found: Any = {}
    if options.arguments:
        text = options.arguments
        found = read_document(text[1:]) if text.startswith("@") else json.loads(text)
    if not isinstance(found, dict):
        raise ValueError("the arguments are a JSON object")
    for item in options.values:
        key, sep, raw = item.partition("=")
        if not sep or not key:
            raise ValueError(f"--set {item}: write KEY=VALUE")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        place = found
        *parents, last = key.split(".")
        for part in parents:
            place = place.setdefault(part, {})
            if not isinstance(place, dict):
                raise ValueError(f"--set {item}: {part} is not a mapping")
        place[last] = value
    return found


@contextlib.contextmanager
def _quiet_stdout() -> Iterator[Any]:
    """Point file descriptor 1 at stderr while tools run, so that a print or a child process
    cannot add to the JSON; yield a writer to the real stdout."""
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    real = os.fdopen(saved, "w", encoding="utf-8")
    previous, sys.stdout = sys.stdout, sys.stderr
    try:
        yield real
    finally:
        sys.stdout.flush()
        real.flush()
        os.dup2(saved, 1)
        real.close()
        sys.stdout = previous


def schema_of(name: str) -> dict[str, Any] | None:
    from rdsa.api import Replay
    from rdsa.contracts.recipe import Recipe
    from rdsa.operations import operations

    TOOLS = operations()

    if name == "recipe":
        return Recipe.model_json_schema(by_alias=True)
    if name == "replay":
        return Replay.model_json_schema(by_alias=True)
    if name in ("workflow", "workflow-outcome"):
        from rdsa.workflow import Outcome, WorkflowPlan

        return (WorkflowPlan if name == "workflow" else Outcome).model_json_schema(by_alias=True)
    tool = TOOLS.get(COMMANDS.get(name, name))
    return tool.input.model_json_schema(by_alias=True) if tool else None


def run(options: argparse.Namespace, client: Any) -> dict[str, Any]:
    """The JSON document of one command."""
    from rdsa.api import OUTCOMES, outcome
    from rdsa.operations import failure

    if options.command in COMMANDS:
        try:
            arguments = arguments_of(options)
        except (ValueError, OSError) as error:
            envelope = failure("error", [Diagnostic(
                code="ARGUMENT_INVALID", message=str(error)[:300],
                next_action="Give --args a JSON object, or KEY=VALUE to --set.")])
        else:
            envelope = client.call(COMMANDS[options.command], arguments)
        found = outcome(envelope)
        return {"command": options.command, "outcome": found, "exit_code": OUTCOMES[found],
                **envelope.model_dump(mode="json", by_alias=True)}
    if options.command == "workflow":
        from rdsa.api import OUTCOMES, workflow_outcome

        answers: dict[str, Any] = {}
        for item in options.answer:
            field, sep, text = item.partition("=")
            if not sep:
                return {"command": "workflow", "outcome": "bad_input", "exit_code": 2,
                        "diagnostics": [Diagnostic(
                            code="ARGUMENT_INVALID", path="--answer", observed=item,
                            message="an answer is FIELD=VALUE",
                            next_action="Give the field the plan asked for, =, and the value."
                        ).model_dump(mode="json")]}
            try:
                answers[field] = json.loads(text)
            except ValueError:
                answers[field] = text
        found = client.workflow(options.plan, answers=answers, restart=options.restart,
                                confirm=options.confirm, dry_run=options.dry_run,
                                cancel=options.cancel, status=options.status)
        kind = workflow_outcome(found)
        return {"command": "workflow", "outcome": kind, "exit_code": OUTCOMES[kind],
                **found.model_dump(mode="json", by_alias=True)}
    if options.command == "export":
        from rdsa.api import refused

        try:
            replay = client.replay(arguments_of(options))
        except (ValueError, OSError) as error:
            replay = refused("export", [Diagnostic(
                code="ARGUMENT_INVALID", message=str(error)[:300],
                next_action="Give --args a JSON object, or KEY=VALUE to --set.")])
    else:
        dry = options.command == "validate" or options.dry_run
        replay = client.replay(options.recipe, dry_run=dry,
                               refresh=getattr(options, "refresh", False),
                               output_name=getattr(options, "output_name", None))
        save = getattr(options, "save", None)
        if save and replay.saved is not None and replay.outcome == "ok":
            from rdsa.api import dump

            text = dump(replay.saved)
            save.write_text(text + "\n", encoding="utf-8")
    return {"command": options.command, **replay.model_dump(mode="json", by_alias=True)}


def context_of(options: argparse.Namespace) -> Any:
    """The tools' context with this command's operator flags, as rdsa-mcp builds it from its
    own (#458): nothing in a recipe or an argument can grant a build or the network."""
    from functools import partial

    from rdsa.operations.session import Context, load_catalog
    from rdsa.privacy import DisclosurePolicy, local_roots
    from rdsa.targets.builtin import default_registry

    offline, bundle = None, None
    if options.offline_bundle is not None:
        from rdsa.verify import Offline

        bundle = options.offline_bundle.resolve()
        if not (bundle / "manifest.json").is_file():
            raise ValueError(f"--offline-bundle {options.offline_bundle} has no manifest.json")
        offline = Offline(sources=bundle)
    context = Context(load_catalog=partial(load_catalog, [Path(f) for f in options.catalog_file]),
                      registry=default_registry(offline, options.target_plugin),
                      inputs=options.input.resolve() if options.input else None,
                      outputs=options.output.resolve() if options.output else None,
                      offline=bundle)
    context.privacy = DisclosurePolicy.configured(
        network=options.allow_network, execution=options.allow_build, program="rdsa",
        salt=context.session, roots=local_roots(context.inputs, context.outputs))
    return context


def _replay_command(argv: Sequence[str]) -> str:
    import shlex

    return " ".join(["rdsa", *map(shlex.quote, argv)])


def main(argv: Sequence[str] | None = None, client: Any = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    options = parser().parse_args(argv)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("rdsa %(levelname)s %(message)s"))
    logging.basicConfig(level=options.log_level.upper(), handlers=[handler], force=True)
    if options.command == "schema":
        document = schema_of(options.name)
        if document is None:
            print(json.dumps({"outcome": "bad_input", "exit_code": 2, "diagnostics": [
                Diagnostic(code="ARGUMENT_INVALID", entity=options.name,
                           message=f"no schema {options.name}").model_dump(mode="json")]}))
            return 2
        print(json.dumps(document, indent=2, sort_keys=True))
        return 0
    if client is None:
        from rdsa.api import Client

        try:
            client = Client(context=context_of(options))
        except ValueError as error:
            print(json.dumps({"command": options.command, "outcome": "bad_input", "exit_code": 2,
                              "diagnostics": [Diagnostic(
                                  code="ARGUMENT_INVALID", message=str(error)[:300],
                                  next_action="Give the folder of a prepared offline bundle."
                              ).model_dump(mode="json")]}))
            return 2
    with _quiet_stdout() as out:
        try:
            document = run(options, client)
        except KeyboardInterrupt:
            document = {"command": options.command, "outcome": "interrupted",
                        "exit_code": 130, "summary": "interrupted; nothing was published"}
        document["replay_command"] = _replay_command(argv)
        out.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
    return int(document["exit_code"])


def console() -> int:
    """The console script rdsa (rdsa/pyproject.toml)."""
    return main()


if __name__ == "__main__":
    sys.exit(console())
