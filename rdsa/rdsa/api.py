"""RDSA from Python: the MCP tools as methods, and recipes replayed without a chat (#264).

    from rdsa.api import Client

    client = Client(catalog_files=["rdsa_parts/catalog.yaml"], outputs="out")
    found = client.search_parts(kind="arm", min_rated_payload_kg=10)
    replay = client.replay("cell.recipe.yaml")
    print(replay.outcome, replay.exit_code)

Each method calls the same tool, with the same arguments and checks, as the MCP server
(rdsa.operations) and answers with the same envelope: ``status``, ``summary``, ``diagnostics``,
``needs`` and ``result``. A handle is good only in the Client that made it, as in one MCP
session; a recipe names no handle, so it can be replayed anywhere.

Importing this module imports neither the MCP SDK nor FastAPI nor ROS.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import sys
from collections.abc import Iterable, Mapping
from importlib import metadata
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.recipe import (
    DraftStep,
    Recipe,
    Sources,
    differences,
    drafted_components,
    finalized,
    with_handles,
)
from rdsa.operations import Envelope, call, short
from rdsa.operations import operations as _operations
from rdsa.operations.session import Context, load_catalog

TOOLS = _operations()  # every operation, by name, in the order of the tool list

# What a run came to, and the exit code of the CLI for it. One table, so a script, CI and the
# Python caller read the same thing.
OUTCOMES: dict[str, int] = {
    "ok": 0,
    "verification_failed": 1,  # checked, and a required check is fail or unknown
    "bad_input": 2,  # the request is wrong or refused, such as a gripper too weak
    "toolchain_unavailable": 3,  # a runtime, catalog or xacro is missing; checks not_run
    "artifact_problem": 4,  # the files read or written are wrong, such as a missing mesh
    "policy_refused": 5,  # the workspace or an approval refuses it
    "needs_input": 6,  # a question to answer first, such as what a load means
    "sources_changed": 7,  # the recipe's sources changed; replay with refresh to accept
    "internal_error": 70,  # a bug of RDSA
    "interrupted": 130,  # stopped by the user (Ctrl-C); nothing half-written is published
}
Outcome = Literal["ok", "verification_failed", "bad_input", "toolchain_unavailable",
                  "artifact_problem", "policy_refused", "needs_input", "sources_changed",
                  "internal_error", "interrupted"]
_BY_CATEGORY: dict[str | None, Outcome] = {
    "input": "bad_input", "environment": "toolchain_unavailable",
    "artifact": "artifact_problem", "policy": "policy_refused", "internal": "internal_error"}
_BY_CHECK: dict[str, Outcome] = {"pass": "ok", "fail": "verification_failed",
                                 "unknown": "verification_failed",
                                 "not_run": "toolchain_unavailable"}


def workflow_outcome(found: Any) -> Outcome:
    """The outcome of a workflow run (#473), as of one tool's answer."""
    if found.state == "awaiting_input":
        return "needs_input"
    if found.diagnostics:
        errors = [d for d in found.diagnostics if d.severity == "error"] or found.diagnostics
        return _BY_CATEGORY.get(errors[0].category, "internal_error")
    if found.state != "completed":
        return "ok"  # a dry run or a status: nothing was refused
    checks = [s.reference.get("status") for s in found.steps.values() if "level" in s.reference]
    return next((_BY_CHECK[c] for c in checks if c in _BY_CHECK and _BY_CHECK[c] != "ok"),
                "ok")


def outcome(envelope: Envelope) -> Outcome:
    """The outcome of one answer. A report (verification or inspection) counts by its status."""
    if envelope.status == "needs_input":
        return "needs_input"
    if envelope.status in ("blocked", "error"):
        errors = [d for d in envelope.diagnostics if d.severity == "error"] or \
            list(envelope.diagnostics)
        if any(d.code == "REPLAY_SOURCES_CHANGED" for d in errors):
            return "sources_changed"
        return _BY_CATEGORY.get(errors[0].category if errors else "internal", "internal_error")
    status = getattr(envelope.result, "status", None)
    return _BY_CHECK.get(status, "ok") if isinstance(status, str) else "ok"


def read_document(path: str | Path, text: str | None = None) -> Any:
    """A JSON or YAML document ('-': standard input). YAML is read safely; JSON is YAML too."""
    if text is None:
        text = sys.stdin.read() if str(path) == "-" else Path(path).read_text(encoding="utf-8")
    return yaml.safe_load(text)


def versions() -> dict[str, str | None]:
    """What a replay ran with, so it can be run again with the same."""
    def version(name: str) -> str | None:
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            return None

    from rdsa.operations import VERSION

    return {"rdsa_tools": VERSION, "python": platform.python_version(),
            "pydantic": version("pydantic"), "pyyaml": version("PyYAML"),
            "mcp": version("mcp"), "ros_distro": os.environ.get("ROS_DISTRO") or None,
            "xacro": shutil.which("xacro")}


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Step(Out):
    tool: str
    arguments: dict[str, Any]
    status: str
    outcome: Outcome
    summary: str
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    result: Any = None


class Replay(Out):
    """A recipe run once: each tool's answer in order, what the model was made from now, and
    what changed since the recipe was saved."""

    recipe: str | None
    dry_run: bool
    outcome: Outcome
    exit_code: int
    summary: str
    steps: list[Step]
    sources: Sources | None = Field(description="What this run found; None: not resolved")
    changes: list[Diagnostic] = Field(description="Sources other than the recipe's")
    refreshed: bool = Field(description="Changes were accepted with refresh")
    versions: dict[str, str | None]
    saved: Recipe | None = Field(default=None, description="The recipe with these sources")


class Client:
    """The MCP tools in this process. catalog_files: catalog.yaml files instead of the sourced
    ROS packages. inputs: the folder that may be read; outputs: where exports may go."""

    def __init__(self, catalog_files: Iterable[str | Path] = (), inputs: str | Path | None = None,
                 outputs: str | Path | None = None, *, context: Context | None = None,
                 target_plugins: Iterable[str] = ()) -> None:
        if context is None:
            from functools import partial

            from rdsa.targets.builtin import default_registry

            context = Context(load_catalog=partial(load_catalog, [Path(f) for f in catalog_files]),
                              registry=default_registry(plugins=target_plugins),
                              inputs=Path(inputs).resolve() if inputs else None,
                              outputs=Path(outputs).resolve() if outputs else None)
        self.context = context

    def close(self) -> None:
        """Remove the session's scratch folders and part copies; the folders given stay."""
        self.context.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def call(self, tool: str, arguments: Mapping[str, Any] | None = None) -> Envelope:
        found = TOOLS.get(tool)
        if found is None:
            raise ValueError(f"there is no tool {tool}; there are {', '.join(sorted(TOOLS))}")
        return call(self.context, found, dict(arguments or {}))

    def get_capabilities(self) -> Envelope:
        return self.call("get_capabilities")

    def search_parts(self, **arguments: Any) -> Envelope:
        return self.call("search_parts", arguments)

    def describe_part(self, **arguments: Any) -> Envelope:
        return self.call("describe_part", arguments)

    def resolve_assembly(self, **arguments: Any) -> Envelope:
        return self.call("resolve_assembly", arguments)

    def inspect_description(self, **arguments: Any) -> Envelope:
        return self.call("inspect_description", arguments)

    def export_model(self, **arguments: Any) -> Envelope:
        return self.call("export_model", arguments)

    def verify_artifact(self, **arguments: Any) -> Envelope:
        return self.call("verify_artifact", arguments)

    # Recipes ---------------------------------------------------------------------------------

    def workflow(self, plan: Any, *, answers: Mapping[str, Any] | None = None,
                 restart: bool = False, confirm: Iterable[str] = (), dry_run: bool = False,
                 cancel: bool = False, status: bool = False) -> Any:
        """Run or resume a workflow plan (#473, docs/workflows.md): a plan document, its file,
        or a recipe, which runs as the plan of its steps. The journal is kept in the output
        folder, so another process resumes where this one stopped. answers: field path ->
        value for the question the plan asked. confirm: steps that may run again (a write in
        flight at a stop, an approval of a draft that changed). dry_run: validate only.
        cancel: stop it until a run with restart. status: the journal, running nothing."""
        from rdsa import workflow as W

        try:
            parsed = W.plan_of(plan)
        except (OSError, yaml.YAMLError, ValueError) as error:
            problems = getattr(error, "diagnostics", None) or [Diagnostic(
                code="WORKFLOW_UNREADABLE", message=str(error)[:300],
                next_action="Give a workflow plan (rdsa schema workflow) or a recipe.")]
            return W.Outcome(name="", plan="", state="planned", steps={},
                             diagnostics=list(problems), next=W.Next(action="fix_plan"))
        ops = _operations()
        if dry_run:
            return W.refusal(parsed, W.validate(parsed, ops, self.context))
        try:
            self.context.folders(write=True)  # WORKSPACE_READ_ONLY without an output folder
        except DiagnosticError as error:
            return W.Outcome(name=parsed.name, plan=parsed.digest, state="planned", steps={},
                             diagnostics=list(error.diagnostics),
                             next=W.Next(action="permission"))
        outputs = Path(str(self.context.outputs))
        if cancel:
            return W.cancel(parsed, outputs)
        if status:
            return W.status(parsed, outputs)
        return W.run(parsed, self.call, ops, outputs, self.context, answers=answers,
                     restart=restart, confirm=tuple(confirm))

    def replay(self, recipe: Recipe | Mapping[str, Any] | str | Path, *, dry_run: bool = False,
               refresh: bool = False, output_name: str | None = None) -> Replay:
        """Run a recipe's steps through the tools: resolve, compare the sources, export, verify.
        dry_run: check the recipe, the spec, the task and the export's target and options, and
        write nothing. refresh: go on when the sources changed, and save the new ones."""
        name = str(recipe) if isinstance(recipe, (str, Path)) else None
        try:
            if isinstance(recipe, (str, Path)):
                recipe = read_document(recipe)
            parsed = recipe if isinstance(recipe, Recipe) else _recipe(recipe)
        except (OSError, yaml.YAMLError) as error:
            return _finish(name, dry_run, [_stop("read", "RECIPE_UNREADABLE", str(error),
                                                 "Give a JSON or YAML recipe file.")])
        except DiagnosticError as error:
            return _finish(name, dry_run, [_failed("read", error.diagnostics)])
        if output_name and parsed.export:
            parsed = parsed.model_copy(update={"export": parsed.export.model_copy(
                update={"output_name": output_name})})
        gaps = draft_gaps(parsed)
        if gaps:
            return _finish(name, dry_run, [_failed("read", gaps)])
        if dry_run:
            return _finish(name, True, [self._check(parsed)], recipe=parsed)
        steps: list[Step] = []
        spec = parsed.spec
        if parsed.verify and not parsed.draft:
            # A level this process may not run is refused before the export is written (#458);
            # with draft steps, the check below does it with the rest.
            try:
                self._may_verify(parsed)
            except DiagnosticError as error:
                return _finish(name, False, [_failed("validate", error.diagnostics)],
                               recipe=parsed)
        if parsed.draft:
            # The draft steps write a project before the spec is resolved: refuse what the dry
            # run refuses first, so a bad recipe leaves the output folder as it was (#454).
            checked = self._check(parsed)
            if checked.outcome != "ok":
                return _finish(name, False, [checked], recipe=parsed)
            handles = self._draft(parsed.draft, steps)
            if handles is None:
                return _finish(name, False, steps, recipe=parsed)
            spec = with_handles(parsed.spec, handles)
        resolve = {"spec": spec, "payload_kg": parsed.payload_kg,
                   "payload_meaning": parsed.payload_meaning}
        steps.append(_step("resolve_assembly", resolve, self.call("resolve_assembly", resolve)))
        if steps[-1].outcome != "ok":
            return _finish(name, False, steps, recipe=parsed)
        summary = steps[-1].result
        observed = Sources(
            catalog_revision=self.context.service().catalog_revision,
            model_revision=summary["model_revision"], urdf_sha256=summary["urdf_sha256"],
            assets_sha256=summary["assets_sha256"],
            packages={p["package"]: p["commit"] for p in summary["parts"] if p["package"]})
        changes = differences(parsed.sources, observed) if parsed.sources else []
        if changes and not refresh:
            steps.append(_failed("compare_sources", changes))
            return _finish(name, False, steps, observed, changes, recipe=parsed)
        artifact = None
        if parsed.export:
            export = {"model": summary["handle"], "expected_revision": summary["model_revision"],
                      **parsed.export.model_dump(mode="json", exclude_none=True)}
            steps.append(_step("export_model", export, self.call("export_model", export)))
            if steps[-1].outcome != "ok":
                return _finish(name, False, steps, observed, changes, refresh, parsed)
            artifact = steps[-1].result["artifact"]
        if parsed.verify:
            verify = {"artifact": artifact, **parsed.verify.model_dump(mode="json")}
            steps.append(_step("verify_artifact", verify, self.call("verify_artifact", verify)))
        return _finish(name, False, steps, observed, changes, refresh, parsed)

    def _draft(self, recorded: list[DraftStep], steps: list[Step]) -> dict[str, str] | None:
        """Run the recorded draft steps (#421); the handle of each finalized component, or None
        when a step did not do what it did when it was recorded."""
        handles: dict[str, str] = {}
        for k, step in enumerate(recorded):
            steps.append(_step(step.tool, step.arguments, self.call(step.tool, step.arguments)))
            if steps[-1].outcome != "ok":
                return None
            result = steps[-1].result or {}
            if step.tool == "finalize_draft":
                handles[str(step.arguments.get("component"))] = result["handle"]
            observed = result.get("revision")
            if step.revision is not None and observed != step.revision:
                steps.append(_failed(step.tool, [Diagnostic(
                    code="REPLAY_DRAFT_DIVERGED", path=f"draft[{k}].revision",
                    entity=step.arguments.get("project"), expected=step.revision,
                    observed=observed,
                    message="the draft step left another revision than when it was recorded",
                    next_action="Replay into an output folder without this project, or record "
                                "the steps again.")]))
                return None
        return handles

    def _may_verify(self, recipe: Recipe) -> None:
        """The operator's permission for the recipe's verification level, as verify_artifact
        checks it, without running anything. The recipe's allow_network only asks; the flags of
        this process (rdsa --allow-build, --allow-network, --offline-bundle) grant (#458)."""
        from rdsa.service.artifacts import NETWORK_LEVELS

        if recipe.verify:
            self.context.privacy.authorize_verification(
                recipe.verify.level, recipe.verify.allow_network, NETWORK_LEVELS)

    def _check(self, recipe: Recipe) -> Step:
        """The dry run, and the replay's first step when the recipe has draft steps (#454):
        everything that can be refused without xacro or writing a file. With draft steps, their
        arguments, the folders and the input files they name, and the spec's structure with
        each draft component standing in for the handle its finalize_draft step will give.
        What needs the finalized components (their frames, masses and meshes) is deferred to
        the replay and listed in the result."""
        from rdsa.operations import Needs
        from rdsa.operations.session import with_payload
        from rdsa.service.resolved import ResolveInput

        arguments = {"spec": recipe.spec, "payload_kg": recipe.payload_kg,
                     "payload_meaning": recipe.payload_meaning}
        deferred: list[str] = []
        try:
            service = self.context.service()
            if recipe.draft:
                draft_arguments(recipe.draft)
                draft_inputs(self.context, recipe.draft)
                self.context.folders()  # WORKSPACE_READ_ONLY: the steps write a project
                stand_in = with_handles(recipe.spec, {c: f"draft:{c}"
                                                      for c in finalized(recipe.draft)})
                spec = with_payload(ResolveInput.model_validate({**arguments,
                                                                 "spec": stand_in}))
                if isinstance(spec, Needs):
                    return Step(tool="validate", arguments=arguments, status="needs_input",
                                outcome="needs_input", summary=short(spec.question),
                                result={"needs": spec.model_dump(mode="json")})
                checked_spec = service.spec(spec)  # ids, parents, frames of catalog parts, loops
                drafted = frozenset(f"draft:{c}" for c in finalized(recipe.draft))
                deferred = ["frames of the draft components", "payload rules of the draft "
                            "components", "meshes and files of the draft components"]
            else:
                spec = with_payload(ResolveInput.model_validate(arguments))
                if isinstance(spec, Needs):
                    return Step(tool="validate", arguments=arguments, status="needs_input",
                                outcome="needs_input", summary=short(spec.question),
                                result={"needs": spec.model_dump(mode="json")})
                checked_spec = service.spec(spec)
                service.assembly_of_spec(checked_spec)  # parts and their order, no xacro
                drafted = frozenset()
                checked = service.check_task(spec)
                blocking = list(checked.blocking)
                if blocking:
                    return _failed("validate", blocking, "blocked")
            if recipe.export:
                if service.targets is None:
                    raise DiagnosticError([Diagnostic(
                        code="TARGET_UNKNOWN", entity=recipe.export.target,
                        message="no targets are registered here")])
                service.targets.options(recipe.export.target, recipe.export.options)
                # What export_model checks of the source first (#470): the same declaration.
                from rdsa.service.mixed import source_kind

                refused = service.targets.source_check(
                    recipe.export.target, source_kind(service, checked_spec, drafted))
                if refused:
                    raise DiagnosticError(list(refused))
                workspace = self.context.folders()  # WORKSPACE_READ_ONLY without one
                if recipe.export.output_name:  # OUTPUT_EXISTS, OUTPUT_NAME_INVALID
                    workspace.output_path(recipe.export.output_name)
            if recipe.verify:
                verifier = service.targets.get(recipe.export.target).verifier \
                    if recipe.export else None
                levels = list(verifier.levels) if verifier else []
                if recipe.verify.level not in levels:
                    raise DiagnosticError([Diagnostic(
                        code="RECIPE_VERIFY_LEVEL", path="verify.level",
                        observed=recipe.verify.level, expected=levels,
                        message="the export's target has no such verification level"
                        if recipe.export else "only an export of this recipe can be verified",
                        next_action="Use a level the target lists in get_capabilities.")])
                self._may_verify(recipe)
        except DiagnosticError as error:
            blocked = any(d.category in ("input", "policy") for d in error.diagnostics)
            return _failed("validate", error.diagnostics, "blocked" if blocked else "error")
        steps = [*(s.tool for s in recipe.draft or []), "resolve_assembly",
                 *(["export_model"] if recipe.export else []),
                 *(["verify_artifact"] if recipe.verify else [])]
        return Step(tool="validate", arguments=arguments, status="ok", outcome="ok",
                    summary=short(f"valid; a replay would run {', '.join(steps)}; nothing was "
                                  "written"),
                    result={"would_run": steps, **({"deferred": deferred} if deferred else {})})


def draft_gaps(recipe: Recipe) -> list[Diagnostic]:
    """RECIPE_DRAFT_COMPONENT for each draft source of the spec that no step finalizes."""
    made = set(finalized(recipe.draft or []))
    return [Diagnostic(
        code="RECIPE_DRAFT_COMPONENT", path=f"spec.instances[{i}].source.component",
        entity=component, expected=sorted(made), observed=component,
        message="no draft step of the recipe finalizes this component",
        next_action="Add its finalize_draft step to draft, or give the instance a catalog "
                    "source.") for i, component in drafted_components(recipe.spec)
        if component not in made]


def draft_arguments(steps: list[DraftStep]) -> None:
    """DiagnosticError RECIPE_INVALID when a step's arguments are not its tool's input."""
    found = []
    for k, step in enumerate(steps):
        try:
            TOOLS[step.tool].input.model_validate(step.arguments)
        except ValidationError as error:
            found += [Diagnostic(
                code="RECIPE_INVALID", entity=step.tool,
                path=".".join(map(str, (f"draft[{k}].arguments", *item["loc"]))),
                message=item["msg"], next_action=f"Correct the arguments; rdsa schema "
                f"{step.tool} has the tool's schema.") for item in error.errors()]
    if found:
        raise DiagnosticError(found)


def draft_inputs(context: Any, steps: list[DraftStep]) -> None:
    """DiagnosticError when a step reads a file or folder of the input root and there is no
    input root, or the file is not there: WORKSPACE_NO_INPUT, WORKSPACE_PATH_MISSING."""
    named = [(k, key, step.arguments[key]) for k, step in enumerate(steps)
             for key in ("file", "folder") if isinstance(step.arguments.get(key), str)]
    if not named:
        return
    if context.inputs is None:
        k, key, _ = named[0]
        raise DiagnosticError([Diagnostic(
            code="WORKSPACE_NO_INPUT", path=f"draft[{k}].arguments.{key}",
            message="the recipe's draft steps read files, and no input folder is given",
            next_action="Give --input <folder> holding the files the steps name.")])
    workspace = context.folders(write=False)
    found: list[Diagnostic] = []
    for k, key, value in named:
        try:
            workspace.input_path(value)
        except DiagnosticError as error:
            found += [d.model_copy(update={"path": f"draft[{k}].arguments.{key}"})
                      for d in error.diagnostics]
    if found:
        raise DiagnosticError(found)


def refused(name: str | None, diagnostics: Iterable[Diagnostic]) -> Replay:
    """A replay that stopped before its first step."""
    return _finish(name, False, [_failed("read", diagnostics)])


def _recipe(data: Any) -> Recipe:
    if not isinstance(data, Mapping):
        raise DiagnosticError([Diagnostic(code="RECIPE_INVALID", message="a recipe is a mapping",
                                          observed=type(data).__name__)])
    version = str(data.get("version", "1.0"))
    if not version.startswith("1."):
        raise DiagnosticError([Diagnostic(
            code="RECIPE_UNSUPPORTED_VERSION", path="version", observed=version,
            expected="1.x", message="this RDSA reads recipes of version 1.x",
            next_action="Use a newer RDSA, or write the recipe as version 1.x.")])
    try:
        return Recipe.model_validate(dict(data))
    except ValidationError as error:
        raise DiagnosticError([Diagnostic(
            code="RECIPE_INVALID", path=".".join(map(str, item["loc"])) or None,
            message=item["msg"], next_action="Correct the recipe; rdsa schema recipe has its "
            "schema.") for item in error.errors()]) from error


def _step(tool: str, arguments: dict[str, Any], envelope: Envelope) -> Step:
    data = envelope.model_dump(mode="json", by_alias=True)
    return Step(tool=tool, arguments=arguments, status=envelope.status,
                outcome=outcome(envelope), summary=envelope.summary,
                diagnostics=list(envelope.diagnostics), result=data.get("result"))


def _failed(tool: str, diagnostics: Iterable[Diagnostic], status: str = "blocked") -> Step:
    found = list(diagnostics)
    envelope: Envelope = Envelope(status=status,  # type: ignore[arg-type]
                                  summary=short(f"{found[0].code}: {found[0].message}"),
                                  diagnostics=found)
    return _step(tool, {}, envelope)


def _stop(tool: str, code: str, message: str, next_action: str) -> Step:
    return _failed(tool, [Diagnostic(code=code, message=message, next_action=next_action)])


def _finish(name: str | None, dry_run: bool, steps: list[Step], sources: Sources | None = None,
            changes: list[Diagnostic] | None = None, refreshed: bool = False,
            recipe: Recipe | None = None) -> Replay:
    last = steps[-1]
    worst = next((s for s in steps if s.outcome != "ok"), last)
    saved = recipe.model_copy(update={"sources": sources}) if recipe and sources else None
    summary = worst.summary if worst.outcome != "ok" else \
        "; ".join(f"{s.tool}: {s.summary}" for s in steps)
    if changes and refreshed:
        summary = f"{len(changes)} source(s) changed and were accepted; " + summary
    return Replay(recipe=name, dry_run=dry_run, outcome=worst.outcome,
                  exit_code=OUTCOMES[worst.outcome], summary=short(summary), steps=steps,
                  sources=sources, changes=changes or [], refreshed=bool(changes and refreshed),
                  versions=versions(), saved=saved)


def dump(model: BaseModel) -> str:
    data = model.model_dump(mode="json", by_alias=True)
    if isinstance(model, Recipe) and model.draft is None:
        data.pop("draft")  # a recipe without draft steps stays readable by RDSA that reads 1.0
    return json.dumps(data, indent=2, sort_keys=True)
