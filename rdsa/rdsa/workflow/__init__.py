"""Workflow plans (#473): a versioned plan over the existing operations, validated before
anything is written, run step by step, and resumed after a question, a cancellation or a
restart without repeating a write.

A plan is portable: operation ids and typed arguments, with ``{"$from": "<step>.<field>"}``
where a step takes a value an earlier step returns, such as a part handle. It holds no live
handle and no absolute path. Its journal is kept beside the projects, in the output folder, as
``.rdsa-workflows/<name>.json``: the state of the plan and of each step, the answers given, and
for each finished step a stable reference (project and revision, approval id, model revision,
artifact path and digest, report binding) from which a later process rebuilds what it needs.
See docs/workflows.md.
"""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.evidence import digest_of

SCHEMA = "rdsa.workflow"
VERSION = "1.0"
JOURNALS = ".rdsa-workflows"
State = Literal["planned", "awaiting_input", "blocked", "running", "cancelled",
                "interrupted", "completed"]
StepStatus = Literal["pending", "running", "done", "awaiting_input", "blocked", "invalidated",
                     "refused", "failed", "skipped"]
Policy = Literal["all", "subset"]
# Levels that need a runtime this process may not have: named by validation, run last.
RUNTIME_LEVELS = ("build", "runtime", "simulation")
_HANDLE = re.compile(r"^(local|model|artifact|target|job)_[0-9A-Za-z_-]{6,}$")
_ID = r"^[a-z][a-z0-9_]{0,40}$"


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class WorkflowStep(Part):
    id: str = Field(pattern=_ID, description="Unique in the plan, such as finalize_arm")
    operation: str = Field(description="An operation id, such as edit_draft")
    arguments: dict[str, Any] = Field(default_factory=dict, description='Its arguments; '
                                      '{"$from": "<step>.<field>"} takes an earlier result')
    after: list[str] = Field(default_factory=list, description="Steps that must finish first, "
                             "beside those its arguments name")
    group: str | None = Field(default=None, pattern=_ID, description="The output it belongs "
                              "to, such as a target: under the policy subset, a refusal or "
                              "failure drops only its group")
    expect: dict[str, Any] = Field(default_factory=dict, description="Fields its result "
                                   "must have, such as a recorded revision or model_revision; "
                                   "another value is WORKFLOW_DIVERGED and nothing after it runs")


class WorkflowPlan(Part):
    schema_: Literal["rdsa.workflow"] = Field(default="rdsa.workflow", alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")
    steps: list[WorkflowStep] = Field(min_length=1, max_length=500)
    policy: Policy = Field(default="all", description="all: every group's preflight must pass "
                           "before anything is exported, and a failure stops the plan. "
                           "subset: a group that is refused or fails is dropped, with its "
                           "reasons, and the others go on (#474)")

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)

    @property
    def digest(self) -> str:
        return digest_of(self.model_dump(mode="json", by_alias=True))


class Next(BaseModel):
    """What to do next, for a program: answer a field, resume, give permission or nothing."""
    action: Literal["none", "answer", "resume", "fix_plan", "permission", "confirm", "restart"]
    step: str | None = None
    field: str | None = None
    question: str | None = None
    options: list[str] = Field(default_factory=list)
    detail: str | None = None


class StepRecord(BaseModel):
    status: StepStatus = "pending"
    group: str | None = None
    reference: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    drift: list[Diagnostic] = Field(default_factory=list)
    asked: dict[str, Any] = Field(default_factory=dict, description="The open question")
    answered: dict[str, Any] = Field(default_factory=dict, description="Field -> revision "
                                     "its answer made")
    attempts: int = 1


class Transition(BaseModel):
    state: State
    step: str | None = None
    at: str


class Journal(BaseModel):
    schema_: Literal["rdsa.workflow-journal"] = Field(default="rdsa.workflow-journal",
                                                      alias="schema")
    version: str = VERSION
    plan: str  # the digest of the plan it records
    name: str
    state: State = "planned"
    steps: dict[str, StepRecord] = Field(default_factory=dict)
    answers: dict[str, Any] = Field(default_factory=dict, description="Field path -> value")
    transitions: list[Transition] = Field(default_factory=list)
    writes: int = Field(default=0, description="Saves so far; the log's entries after the "
                        "snapshot's count are replayed on it (#542)")

    model_config = ConfigDict(populate_by_name=True)
    _saved: int = PrivateAttr(default=0)  # transitions already in the snapshot or the log
    _log: int = PrivateAttr(default=0)  # bytes in the log since the snapshot


class Validation(BaseModel):
    ok: bool
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    deferred: list[str] = Field(default_factory=list, description="Steps with runtime checks "
                                "that only a run can decide, such as verify build")
    order: list[str] = Field(default_factory=list)


class Outcome(BaseModel):
    """What a run or a resume came to."""
    name: str
    plan: str
    state: State
    steps: dict[str, StepRecord]
    next: Next
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    deferred: list[str] = Field(default_factory=list)
    targets: dict[str, Any] = Field(default_factory=dict, description="Per group: its state "
                                    "(planned, refused, failed, cancelled, exported, verified), "
                                    "artifact, model revision, losses and checks")


def _problem(code: str, message: str, **extra: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, **extra)


def _refs(value: Any) -> Iterator[str]:
    if isinstance(value, Mapping):
        if set(value) == {"$from"} and isinstance(value["$from"], str):
            yield value["$from"]
            return
        for item in value.values():
            yield from _refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _refs(item)


def _ref_paths(value: Any, path: str) -> Iterator[tuple[str, str]]:
    """Each reference with the path of the argument that takes it."""
    if isinstance(value, Mapping):
        if set(value) == {"$from"} and isinstance(value["$from"], str):
            yield path, value["$from"]
            return
        for key, item in value.items():
            yield from _ref_paths(item, f"{path}.{key}")
    elif isinstance(value, list):
        for k, item in enumerate(value):
            yield from _ref_paths(item, f"{path}[{k}]")


def result_fields(operation: Any) -> set[str] | None:
    """The fields of an operation's result, by name and alias; None where they are not fixed
    (no output model, or one that takes any field)."""
    model: Any = getattr(operation, "output", None)
    fields = getattr(model, "model_fields", None)
    if not fields or (model.model_config or {}).get("extra") == "allow":
        return None
    return {n for name, f in fields.items() for n in (name, f.alias) if n}


def _literals(value: Any, path: str) -> Iterator[tuple[str, str]]:
    if isinstance(value, Mapping):
        if set(value) == {"$from"}:
            return
        for key, item in value.items():
            yield from _literals(item, f"{path}.{key}")
    elif isinstance(value, list):
        for k, item in enumerate(value):
            yield from _literals(item, f"{path}[{k}]")
    elif isinstance(value, str):
        yield path, value


def _placeheld(value: Any) -> Any:
    """The arguments with each reference replaced by a stand-in, for validation."""
    if isinstance(value, Mapping):
        if set(value) == {"$from"}:
            return "local_placeholder0"
        return {k: _placeheld(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_placeheld(v) for v in value]
    return value


def _under_ref(location: tuple[Any, ...], arguments: Any) -> bool:
    value = arguments
    for key in location:
        if isinstance(value, Mapping) and set(value) == {"$from"}:
            return True
        try:
            value = value[key]
        except (KeyError, IndexError, TypeError):
            return False
    return isinstance(value, Mapping) and set(value) == {"$from"}


def validate(plan: WorkflowPlan, operations: Mapping[str, Any], context: Any = None
             ) -> Validation:
    """Everything that can be known before a step runs: ids, operations, references, each
    step's arguments against its operation, every assembly spec's structure, portability and,
    with a context, the operator's permission for each verification level. Writes nothing."""
    from pydantic import ValidationError

    from rdsa.contracts.spec import validate as validate_spec

    found: list[Diagnostic] = []
    deferred: list[str] = []
    seen: dict[str, int] = {}
    for k, step in enumerate(plan.steps):
        at = f"steps[{k}]"
        if step.id in seen:
            found.append(_problem("WORKFLOW_STEP_DUPLICATE", f"steps[{seen[step.id]}] already "
                                  f"has the id {step.id}", path=f"{at}.id", entity=step.id,
                                  next_action="Give each step its own id."))
            continue
        operation = operations.get(step.operation)
        if operation is None:
            found.append(_problem("WORKFLOW_OPERATION_UNKNOWN", f"there is no operation "
                                  f"{step.operation}", path=f"{at}.operation",
                                  entity=step.operation, expected=sorted(operations)[:60],
                                  next_action="Use an operation get_capabilities lists."))
        for ref in [*_refs(step.arguments), *_refs(step.expect),
                    *(f"{a}." for a in step.after)]:
            source = ref.split(".", 1)[0]
            if source not in seen:
                found.append(_problem(
                    "WORKFLOW_REFERENCE_UNKNOWN", f"{step.id} takes {ref!r}, but no earlier "
                    f"step is {source}", path=f"{at}.arguments", entity=step.id,
                    observed=ref, next_action="Name a step that comes before this one."))
        for path, ref in [*_ref_paths(step.arguments, f"{at}.arguments"),
                          *_ref_paths(step.expect, f"{at}.expect")]:
            source, _, field = ref.partition(".")
            producer = operations.get(plan.steps[seen[source]].operation) \
                if source in seen else None
            known = result_fields(producer) if producer is not None else None
            if producer is not None and known is not None and \
                    field.split(".", 1)[0] not in known:
                found.append(_problem(  # #540: it was null at run time, after writes
                    "WORKFLOW_REFERENCE_FIELD_UNKNOWN", f"{step.id} takes {ref!r}, but the "
                    f"result of {source} ({producer.name}) has no field "
                    f"{field.split('.', 1)[0] or '(none)'}", path=path, entity=step.id,
                    observed=ref, expected=sorted(known)[:60],
                    next_action=f"Name a field of {producer.name}'s result, such as "
                                f"{source}.{sorted(known)[0]}."))
        if operation is not None and step.expect:
            known = result_fields(operation)
            for key in step.expect:
                if known is not None and key not in known:
                    found.append(_problem(
                        "WORKFLOW_REFERENCE_FIELD_UNKNOWN", f"{step.id} expects a field {key} "
                        f"that the result of {step.operation} does not have",
                        path=f"{at}.expect.{key}", entity=step.id, observed=key,
                        expected=sorted(known)[:60],
                        next_action=f"Expect a field of {step.operation}'s result."))
        for path, text in _literals(step.arguments, f"{at}.arguments"):
            if _HANDLE.match(text) or text.startswith("/") or re.match(r"^[A-Za-z]:[\\/]",
                                                                         text):
                found.append(_problem(
                    "WORKFLOW_NOT_PORTABLE", "a plan holds no live handle and no absolute "
                    "path", path=path, entity=step.id, next_action='Use {"$from": '
                    '"<step>.handle"} for a handle, and paths relative to the input or '
                    "output folder."))
        if operation is not None:
            arguments = _placeheld(step.arguments)
            try:
                operation.input.model_validate(arguments)
            except ValidationError as error:
                for item in error.errors():
                    if _under_ref(item["loc"], step.arguments):
                        continue
                    found.append(_problem(
                        "WORKFLOW_ARGUMENT_INVALID", item["msg"], entity=step.id,
                        path=".".join(map(str, (f"{at}.arguments", *item["loc"]))),
                        next_action=f"Correct the arguments; rdsa schema {step.operation} "
                                    "has the schema."))
            spec = step.arguments.get("spec")
            if isinstance(spec, Mapping):
                _, problems = validate_spec(_placeheld(spec))
                found += [d.model_copy(update={"path": f"{at}.arguments.spec.{d.path}"
                                               if d.path else f"{at}.arguments.spec",
                                               "entity": d.entity or step.id})
                          for d in problems]
            level = step.arguments.get("level")
            if step.operation in ("verify_artifact", "start_verification_job") and \
                    isinstance(level, str):
                if level in RUNTIME_LEVELS:
                    deferred.append(step.id)
                if context is not None:
                    from rdsa.service.artifacts import NETWORK_LEVELS

                    try:
                        context.privacy.authorize_verification(
                            level, bool(step.arguments.get("allow_network")), NETWORK_LEVELS)
                    except DiagnosticError as error:
                        found += [d.model_copy(update={"entity": step.id,
                                                       "path": f"{at}.arguments.level"})
                                  for d in error.diagnostics]
        seen[step.id] = k
    return Validation(ok=not found, diagnostics=found, deferred=deferred,
                      order=[s.id for s in plan.steps])


# The journal ------------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def journal_path(outputs: Path, name: str) -> Path:
    return outputs / JOURNALS / f"{name}.json"


def plan_path(outputs: Path, name: str) -> Path:
    """Where the MCP tools store a plan by name (#539): a folder of its own, so that no name's
    plan is another name's journal. Before #539 the plan of arm was arm.plan.json, which is
    also the journal of a workflow called arm.plan; such files are still read (legacy_plan)."""
    return outputs / JOURNALS / "plans" / f"{name}.json"


def legacy_plan_path(outputs: Path, name: str) -> Path:
    return outputs / JOURNALS / f"{name}.plan.json"


def _is_plan(text: str) -> bool:
    try:
        return json.loads(text).get("schema") == SCHEMA
    except (ValueError, AttributeError):
        return False


def log_path(outputs: Path, name: str) -> Path:
    """What changed since the journal's snapshot, one JSON line per save (#542)."""
    return outputs / JOURNALS / f"{name}.log"


def _replayed(journal: Journal, outputs: Path) -> Journal:
    """The snapshot with the log's later saves made on it. A line cut short by an interrupted
    write ends the replay: every save before it stands."""
    path = log_path(outputs, journal.name)
    if not path.is_file():
        journal._saved = len(journal.transitions)
        return journal
    size = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
            if entry.get("w", 0) <= journal.writes:
                continue  # in the snapshot already: it was written after this line
            steps = {k: StepRecord.model_validate(v) for k, v in entry["steps"].items()}
            moved = [Transition.model_validate(t) for t in entry["transitions"]]
        except (ValueError, KeyError, TypeError, AttributeError):
            break
        journal.steps.update(steps)
        journal.state = entry["state"]
        journal.answers = entry["answers"]
        journal.transitions = journal.transitions[:entry["tn"] - len(moved)] + moved
        journal.writes = entry["w"]
        size += len(line) + 1
    journal._saved, journal._log = len(journal.transitions), size
    return journal


def load_journal(outputs: Path, name: str) -> Journal | None:
    """The journal of a name as it stands, without checking which plan it records."""
    path = journal_path(outputs, name)
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    if _is_plan(text):
        return None
    return _replayed(Journal.model_validate_json(text), outputs)


def read_journal(outputs: Path, plan: WorkflowPlan) -> Journal | None:
    path = journal_path(outputs, plan.name)
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    if _is_plan(text):  # a plan stored before #539 under this name's journal file
        raise DiagnosticError([_problem(
            "WORKFLOW_NAME_COLLISION", f"{JOURNALS}/{path.name} is the stored plan of the "
            f"workflow {plan.name.removesuffix('.plan')}, from before RDSA kept plans apart, "
            f"so {plan.name} cannot keep its journal there", entity=plan.name, path="name",
            category="policy", next_action="Give this plan a name that does not end in .plan; "
            "the stored plan is left as it is.")])
    journal = _replayed(Journal.model_validate_json(text), outputs)
    if journal.plan != plan.digest:
        raise DiagnosticError([_problem(
            "WORKFLOW_PLAN_CHANGED", "the journal of this name records another plan",
            entity=plan.name, expected=journal.plan, observed=plan.digest,
            next_action="Give the plan another name, or remove its journal to start over.")])
    return journal


def write_journal(outputs: Path, journal: Journal) -> None:
    """The whole journal as one snapshot; the log it replaces goes."""
    path = journal_path(outputs, journal.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    journal.writes += 1
    scratch = path.with_suffix(".json.tmp")
    scratch.write_text(journal.model_dump_json(by_alias=True, indent=2) + "\n",
                       encoding="utf-8")
    scratch.replace(path)  # one write: a reader sees the old journal or the new one
    log_path(outputs, journal.name).unlink(missing_ok=True)  # its saves are all in it now
    journal._saved, journal._log = len(journal.transitions), 0


SNAPSHOT_BYTES = 64 * 1024  # a log shorter than this, or than the snapshot, is not compacted


def save(outputs: Path, journal: Journal, changed: set[str]) -> None:
    """A save during a run (#542): the step records in ``changed``, the state and the new
    transitions, appended to the log. Rewriting the whole journal before and after each step
    wrote 51 MB for 400 steps; this writes what changed, and a snapshot once the log is as
    long as the journal, so the bytes grow with the steps, not with their square."""
    if not journal_path(outputs, journal.name).is_file():
        write_journal(outputs, journal)
        changed.clear()
        return
    journal.writes += 1
    moved = journal.transitions[journal._saved:]
    line = json.dumps({
        "w": journal.writes, "state": journal.state, "answers": journal.answers,
        "tn": len(journal.transitions),
        "transitions": [t.model_dump(mode="json") for t in moved],
        "steps": {k: journal.steps[k].model_dump(mode="json") for k in sorted(changed)
                  if k in journal.steps}}, separators=(",", ":")) + "\n"
    with log_path(outputs, journal.name).open("a", encoding="utf-8") as log:
        log.write(line)
    journal._saved, journal._log = len(journal.transitions), journal._log + len(line)
    changed.clear()
    if journal._log > max(SNAPSHOT_BYTES, journal_path(outputs, journal.name).stat().st_size):
        write_journal(outputs, journal)


def _move(journal: Journal, state: State, step: str | None = None) -> None:
    journal.state = state
    journal.transitions.append(Transition(state=state, step=step, at=_now()))


# Running ----------------------------------------------------------------------------------


Call = Callable[[str, dict[str, Any]], Any]  # operation, arguments -> Envelope
# Operations that may run again after an interruption without a second write: edit_draft
# carries an idempotency key, create_draft is reconciled with open_draft first, and the same
# approved content gives the same approval id. Any other writing step that was running when
# the process stopped waits for the caller to confirm it (WORKFLOW_UNCERTAIN_WRITE).
MAX_QUESTIONS = 50  # answered questions one step may save in one run
# export_model runs again with adopt: it takes up the folder it published, if its bytes are
# what the request writes, and never replaces anything (#474).
SAFE_AGAIN = ("create_draft", "edit_draft", "draft_generate", "finalize_draft", "export_model")


def _resolved(value: Any, live: Mapping[str, Mapping[str, Any]],
              called: set[str] | frozenset[str] = frozenset()) -> Any:
    """The arguments with each reference replaced by its value. A field missing from the whole
    result of a step that ran in this process is refused, where it used to become null (#540);
    a field that is null stays null. A step taken up from its journal reference has only part
    of its result, so a field it lacks is still null, as before."""
    if isinstance(value, Mapping):
        if set(value) == {"$from"}:
            step, _, field = value["$from"].partition(".")
            result = live.get(step, {})
            if field not in result and step in called:
                raise DiagnosticError([_problem(
                    "WORKFLOW_REFERENCE_FIELD_UNKNOWN", f"the result of {step} has no field "
                    f"{field}", observed=value["$from"], expected=sorted(result)[:60],
                    next_action="Name a field the step's result has.")])
            return result.get(field)
        return {k: _resolved(v, live, called) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolved(v, live, called) for v in value]
    return value


def _result(answer: Any) -> dict[str, Any]:
    result = getattr(answer, "result", None)
    if result is None:
        return {}
    return result.model_dump(mode="json") if hasattr(result, "model_dump") else dict(result)


def _reference(operation: str, arguments: Mapping[str, Any], result: Mapping[str, Any]
               ) -> dict[str, Any]:
    """What a later process needs to find this step's work again: no handle, no absolute
    path."""
    if operation in ("create_draft", "edit_draft", "draft_generate"):
        return {"project": result.get("project") or arguments.get("project"),
                "revision": result.get("revision")}
    if operation == "finalize_draft":
        return {"project": arguments.get("project"), "component": arguments.get("component"),
                "profile": arguments.get("profile", "urdf"),
                "folder": arguments.get("folder", "."), "approval": result.get("approval"),
                "identity": result.get("identity"), "revision": result.get("revision")}
    if operation == "resolve_assembly":
        return {"model_revision": result.get("model_revision")}
    if operation == "check_export":
        return {"model_revision": result.get("model_revision"),
                "exportable": result.get("exportable")}
    if operation == "export_model":
        return {"path": result.get("path"), "digest": result.get("digest"),
                "target": result.get("target"), "options": dict(arguments.get("options") or {}),
                "model_revision": result.get("model_revision"),
                "producer": result.get("producer"), "adopted": bool(result.get("reused")),
                "assumptions": list(result.get("assumptions") or ()),
                "losses": [f"{loss.get('kind')}: {loss.get('feature')}"
                           for loss in result.get("losses") or ()],
                "unresolved": list(result.get("unresolved") or ())}
    if operation in ("verify_artifact", "start_verification_job"):
        return {"level": arguments.get("level"), "status": result.get("status")}
    return {}


def _keyed(plan: WorkflowPlan, step: WorkflowStep, attempt: int) -> dict[str, Any]:
    """edit_draft and draft_generate get a key of their own in the plan: a retry after an
    interruption returns the first answer instead of editing twice."""
    arguments = dict(step.arguments)
    if step.operation in ("edit_draft", "draft_generate") and "idempotency_key" not in arguments:
        arguments["idempotency_key"] = f"wf-{plan.digest[7:23]}-{step.id}"
    if step.operation == "export_model" and attempt > 1:  # the first folder is not ours now
        arguments["output_name"] = f"{arguments.get('output_name') or plan.name + '-' + step.id}" \
            f"-{attempt}"
    return arguments


def _dependents(plan: WorkflowPlan, of: str) -> set[str]:
    found = {of}
    for step in plan.steps:
        names = {r.split(".", 1)[0] for r in _refs(step.arguments)} | set(step.after)
        if names & found:
            found.add(step.id)
    return found - {of}


def _rebuild(call: Call, step: WorkflowStep, record: StepRecord,
             live: dict[str, dict[str, Any]], outputs: Path) -> list[Diagnostic] | None:
    """A finished step taken up again from its reference, in this process or a later one.
    None: it still holds, and live has what later steps take from it. Otherwise why not."""
    ref = record.reference
    if step.operation in ("create_draft", "edit_draft", "draft_generate"):
        live[step.id] = {"project": ref.get("project"), "revision": ref.get("revision")}
        return None
    if step.operation == "finalize_draft":
        answer = call("finalize_draft", {k: ref[k] for k in ("project", "component", "profile",
                                                              "folder", "approval")
                                         if ref.get(k) is not None})
        result = _result(answer)
        if answer.status != "ok":
            return [d.model_copy(update={"entity": step.id}) for d in answer.diagnostics] or [
                _problem("WORKFLOW_DRIFT", f"{step.id} could not be taken up again",
                         entity=step.id)]
        live[step.id] = result
        if result.get("current") is False:
            return [_problem(
                "APPROVAL_NOT_CURRENT", f"the draft changed {ref.get('component')} after "
                f"revision {ref.get('revision')} was approved", entity=step.id,
                category="policy", expected=ref.get("revision"),
                next_action=f"Review the newest revision, then run again with {step.id} in "
                            "confirm to approve it; nothing after it runs until then.")]
        return None
    if step.operation == "resolve_assembly":
        answer = call("resolve_assembly", _resolved(step.arguments, live))
        result = _result(answer)
        live[step.id] = result
        if answer.status != "ok" or result.get("model_revision") != ref.get("model_revision"):
            return [_problem(
                "WORKFLOW_DRIFT", f"{step.id} resolves to another model than before",
                entity=step.id, expected=ref.get("model_revision"),
                observed=result.get("model_revision"),
                next_action="The steps that use this model run again.")]
        return None
    if step.operation == "export_model":
        from rdsa.contracts.evidence import identify

        path = outputs / str(ref.get("path") or "")
        try:
            now = identify(path).digest if ref.get("path") and path.exists() and \
                not path.is_symlink() else None
        except (OSError, ValueError):
            now = None
        if now != ref.get("digest"):
            return [_problem(
                "ARTIFACT_CHANGED", f"the artifact of {step.id} is not the bytes exported",
                entity=step.id, expected=ref.get("digest"), observed=now,
                next_action="It is exported again under another name; the steps that use it "
                            "run again.")]
        live[step.id] = {"artifact": None, **ref}
        return None
    if step.operation in ("verify_artifact", "start_verification_job"):
        return None
    return []  # a read-only step: run it again


def _path_form(step: WorkflowStep, arguments: dict[str, Any],
               live: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """A verification of an export taken up after a restart names it by path and digest."""
    if step.operation in ("verify_artifact", "start_verification_job") and \
            arguments.get("artifact") is None:
        source = next((r.split(".", 1)[0] for r in _refs(step.arguments)), None)
        found = live.get(source or "", {})
        arguments.pop("artifact", None)
        if found.get("path"):
            arguments.update(path=found["path"], expected_digest=found["digest"],
                             target=found["target"], options=found.get("options") or {})
    return arguments


def cancel_path(outputs: Path, name: str) -> Path:
    """The cancellation a caller asked for, apart from the journal (#538): the runner rewrites
    its journal after each step, and a cancellation written into it during a step was lost."""
    return outputs / JOURNALS / "cancel" / f"{name}.json"


def _cancelled(outputs: Path, name: str) -> bool:
    """A journal cancelled before #538 has no marker: its state says it, and run reads that."""
    return cancel_path(outputs, name).is_file()


def _held(outputs: Path, journal: Journal) -> Outcome:
    """Stop for a cancellation: what finished stays in the journal, nothing more runs."""
    _move(journal, "cancelled")
    write_journal(outputs, journal)
    return _outcome(journal, Next(action="restart", detail="the plan was cancelled; run it "
                                  "again with restart"))


def _answer(call: Call, journal: Journal, step: WorkflowStep, record: StepRecord
            ) -> Any | None:
    """The answer to the question a finalize step asked, saved as an edit of the draft: the
    envelope of a refused edit, or None when it was saved (or nothing was asked)."""
    field = record.asked.get("field") if record.asked else None
    if field is None or field not in journal.answers:
        return None
    project = step.arguments.get("project")
    opened = call("open_draft", {"project": project})
    if opened.status != "ok":
        return opened
    value = journal.answers[field]
    edit = call("edit_draft", {
        "project": project, "expected_revision": _result(opened).get("revision"),
        "edits": [{"op": "set", "path": field, "value": value}],
        "idempotency_key": f"wf-{journal.plan[7:23]}-{step.id}-"
                           f"{digest_of({'field': field, 'value': value})[7:23]}"})
    if edit.status != "ok":
        return edit
    record.asked = {}
    record.answered[field] = _result(edit).get("revision")
    return None


def refusal(plan: WorkflowPlan, checked: Validation, journal: Journal | None = None
            ) -> Outcome:
    """What validation found, as an outcome: nothing ran and nothing was written."""
    policy = [d for d in checked.diagnostics if d.category == "policy"]
    first = next(iter(policy or checked.diagnostics), None)
    nxt = Next(action="permission" if policy else "fix_plan" if checked.diagnostics
               else "resume", step=policy[0].entity if policy else None,
               detail=first.next_action if first else None)
    return Outcome(name=plan.name, plan=plan.digest,
                   state=journal.state if journal else "planned",
                   steps=journal.steps if journal else {}, diagnostics=checked.diagnostics,
                   deferred=checked.deferred, next=nxt)


def run(plan: WorkflowPlan, call: Call, operations: Mapping[str, Any], outputs: Path,
        context: Any = None, answers: Mapping[str, Any] | None = None,
        restart: bool = False, confirm: Sequence[str] = ()) -> Outcome:
    """Run or resume the plan: validate it, take up what an earlier run finished and still
    holds, and run the rest in order until a step asks, is blocked, or all are done.

    answers: field path -> value, for the question a step asked. restart: run a cancelled
    plan again. confirm: steps the caller agrees may run again, such as a write that was in
    flight when the process stopped, or an approval of a draft that changed since."""
    journal = read_journal(outputs, plan)
    checked = validate(plan, operations, context)
    if not checked.ok:  # before anything is written, on every run: permissions change too
        return refusal(plan, checked, journal)
    journal = journal or Journal(plan=plan.digest, name=plan.name)
    if restart:  # takes back the cancellations asked for until now, and only those
        cancel_path(outputs, plan.name).unlink(missing_ok=True)
    elif _cancelled(outputs, plan.name) and journal.state != "cancelled":
        _move(journal, "cancelled")  # asked while no process ran the plan
    if journal.state == "cancelled" and not restart:
        return _outcome(journal, Next(action="restart", detail="the plan was cancelled; run "
                                      "it again with restart"), [_problem(
                                          "WORKFLOW_CANCELLED", "this plan was cancelled",
                                          entity=plan.name, category="policy")])
    if journal.state == "running":  # the last process stopped in the middle of a step
        _move(journal, "interrupted")
    if answers:
        journal.answers.update(answers)
    live: dict[str, dict[str, Any]] = {}
    called: set[str] = set()  # steps whose whole result is in live: they ran in this process
    changed: set[str] = set()  # records changed since the last save
    invalid: set[str] = set()
    dropped: dict[str, list[Diagnostic]] = {}  # group -> why (policy subset)
    refused: list[Diagnostic] = []  # preflight refusals (policy all)
    unavailable: dict[tuple[str, str], Diagnostic] = {}  # (group, level) -> why not here
    for step in plan.steps:
        record = journal.steps.setdefault(step.id, StepRecord())
        record.group = step.group
        changed.add(step.id)
        again = step.id in confirm
        if step.group is not None and step.group in dropped and record.status != "done":
            record.status, record.diagnostics = "skipped", []
            continue
        level = str(step.arguments.get("level"))
        if step.group is not None and (step.group, level) in unavailable:
            record.status, record.reference = "skipped", {"level": level, "status": "not_run"}
            record.diagnostics = [unavailable[(step.group, level)]]
            continue
        if record.status == "done" and step.id not in invalid:
            drift = _rebuild(call, step, record, live, outputs)
            if drift is None:
                continue
            record.drift = drift
            if any(d.code == "APPROVAL_NOT_CURRENT" for d in drift) and not again:
                record.diagnostics = drift
                return _stop(outputs, journal, step, record, "blocked")
            record.status = "invalidated"
            if drift:  # its work changed: so does the work of every step that uses it
                record.attempts += 1
                invalid |= _dependents(plan, step.id)
        elif record.status == "done":
            record.status = "invalidated"
        adopt = record.status == "running" and step.operation == "export_model"
        if record.status == "running":  # in flight when the last process stopped
            if step.operation == "create_draft":
                opened = call("open_draft", {"project": step.arguments.get("project")})
                if opened.status == "ok":  # it was written: take it
                    result = _result(opened)
                    live[step.id] = result
                    record.status = "done"
                    record.reference = _reference(step.operation, step.arguments, result)
                    continue
            elif step.operation not in SAFE_AGAIN and not again and \
                    not getattr(operations.get(step.operation), "read_only", False):
                record.diagnostics = [_problem(
                    "WORKFLOW_UNCERTAIN_WRITE", f"{step.id} ({step.operation}) was running "
                    "when the last process stopped; it may have written", entity=step.id,
                    category="policy", next_action=f"Check what it wrote, then run again with "
                    f"{step.id} in confirm to run it once more.")]
                return _stop(outputs, journal, step, record, "blocked")
        if record.status == "awaiting_input":
            saved = _answer(call, journal, step, record)
            if saved is not None:
                record.diagnostics = list(saved.diagnostics)
                return _stop(outputs, journal, step, record, "blocked")
            if record.asked:  # still not answered
                return _stop(outputs, journal, step, record, "awaiting_input")
        writes = not getattr(operations.get(step.operation), "read_only", False)
        if refused and writes:  # policy all: every preflight passed, or nothing is written
            record.diagnostics = [_problem(
                "WORKFLOW_PREFLIGHT_REFUSED", f"{len(refused)} preflight refusals; under the "
                "policy all nothing is exported until each group passes", entity=plan.name,
                category=refused[0].category or "input", next_action="Fix each refusal, or "
                "use the policy subset to export the groups that pass."), *refused]
            return _stop(outputs, journal, step, record, "blocked", "pending")
        if _cancelled(outputs, plan.name):
            return _held(outputs, journal)
        arguments = _keyed(plan, step, record.attempts)
        if step.operation == "finalize_draft" and record.answered:
            arguments.pop("expected_revision", None)  # the answer made a newer revision
        try:
            arguments = _path_form(step, _resolved(arguments, live, called), live)
        except DiagnosticError as error:
            record.diagnostics = [d.model_copy(update={"entity": step.id})
                                  for d in error.diagnostics]
            return _stop(outputs, journal, step, record, "blocked")
        if adopt:
            arguments["adopt"] = True
        record.status = "running"
        _move(journal, "running", step.id)
        save(outputs, journal, changed)
        for _ in range(MAX_QUESTIONS):  # questions answered already are saved, then again
            answer = call(step.operation, arguments)
            record.summary = getattr(answer, "summary", "")
            record.diagnostics = list(getattr(answer, "diagnostics", []))
            if answer.status == "blocked" and step.operation == "finalize_draft":
                answer = _question(call, step, answer)
            if answer.status != "needs_input":
                break
            needs = answer.needs
            record.asked = {"field": needs.field, "question": needs.question,
                            "options": list(needs.options)} if needs else {}
            if not needs or needs.field not in journal.answers or needs.field in record.answered:
                return _stop(outputs, journal, step, record, "awaiting_input")
            saved = _answer(call, journal, step, record)
            if saved is not None:
                record.diagnostics = list(saved.diagnostics)
                return _stop(outputs, journal, step, record, "blocked")
            arguments.pop("expected_revision", None)
        else:
            return _stop(outputs, journal, step, record, "awaiting_input")
        if answer.status != "ok":
            if step.group is not None and plan.policy == "subset":
                record.status = "failed"
                dropped[step.group] = record.diagnostics
                changed.add(step.id)
                save(outputs, journal, changed)
                continue
            return _stop(outputs, journal, step, record, "blocked",
                         "failed" if step.group is not None else "blocked")
        result = _result(answer)
        live[step.id] = result
        called.add(step.id)
        if step.operation == "check_export":
            problems, levels = _preflight(plan, step, result, outputs, journal)
            unavailable.update(levels)
            record.reference = {"model_revision": result.get("model_revision")}
            if problems:
                record.status, record.diagnostics = "refused", problems
                if step.group is not None and plan.policy == "subset":
                    dropped[step.group] = problems
                else:
                    refused.extend(problems)
                changed.add(step.id)
                save(outputs, journal, changed)
                continue
        diverged = [_problem(
            "WORKFLOW_DIVERGED", f"{step.id} gave another {key} than the plan expects",
            entity=step.id, path=f"result.{key}", expected=value, observed=result.get(key),
            next_action="Run the plan into an output folder without this project, or write "
                        "the plan again from what is there now.")
            for key, value in _resolved(step.expect, live).items() if result.get(key) != value]
        if diverged:
            record.diagnostics = diverged
            return _stop(outputs, journal, step, record, "blocked")
        record.status = "done"
        record.reference = _reference(step.operation, arguments, result)
        if _cancelled(outputs, plan.name):  # asked during this step: it stays done (#538)
            return _held(outputs, journal)
        changed.add(step.id)
        save(outputs, journal, changed)
    if refused:  # policy all, and the preflight steps were the last ones
        last = plan.steps[-1]
        record = journal.steps[last.id]
        record.diagnostics = refused
        return _stop(outputs, journal, last, record, "blocked", record.status)
    _move(journal, "completed")
    write_journal(outputs, journal)
    return _outcome(journal, Next(action="none"),
                    [d for problems in dropped.values() for d in problems])


def _preflight(plan: WorkflowPlan, step: WorkflowStep, result: Mapping[str, Any],
               outputs: Path, journal: Journal
               ) -> tuple[list[Diagnostic], dict[tuple[str, str], Diagnostic]]:
    """What check_export found, as refusals of its group before anything is written: the
    export refused, its runtime missing, or its output name taken by something that is not
    this plan's. And each verification level the group asks for that cannot run here: those
    are not run, and never count as passed."""
    group = step.group or step.id
    problems = [Diagnostic.model_validate(d) for d in result.get("blocked") or ()]
    if not result.get("exportable") and not problems:
        problems.append(_problem("TARGET_NOT_EXPORTABLE", f"{result.get('target')} refuses "
                                 "this model", entity=group))
    probe = result.get("export") or {}
    if probe and probe.get("available") is False:
        problems += [Diagnostic.model_validate(d) for d in probe.get("missing") or ()] or [
            _problem("TARGET_RUNTIME_UNAVAILABLE", f"the exporter of {result.get('target')} "
                     "cannot run here", entity=group, category="environment")]
    levels: dict[tuple[str, str], Diagnostic] = {}
    known = {v.get("level"): v for v in result.get("verify") or ()}
    for other in plan.steps:
        if other.group != step.group or other.group is None:
            continue
        name = other.arguments.get("output_name")
        mine = journal.steps.get(other.id)
        if other.operation == "export_model" and isinstance(name, str) and \
                os.path.lexists(outputs / name) and \
                (mine is None or mine.status not in ("done", "running", "invalidated")):
            problems.append(_problem(
                "OUTPUT_EXISTS", f"something is already at {name}", entity=group,
                path=f"{other.id}.arguments.output_name", category="artifact",
                next_action="Choose another output_name; RDSA never replaces what is there."))
        level = other.arguments.get("level")
        if other.operation in ("verify_artifact", "start_verification_job") and \
                isinstance(level, str):
            state = known.get(level)
            if state is None or not state.get("available") or not state.get("permitted"):
                why = [*(state or {}).get("missing", ()), *(state or {}).get("refused", ())]
                levels[(group, level)] = _problem(
                    "VERIFY_LEVEL_UNAVAILABLE", f"{result.get('target')} cannot be verified "
                    f"at {level} here; it is not run, and does not count as passed",
                    entity=group, path=f"{other.id}.arguments.level", category="environment",
                    observed=[d.get("code") for d in why] or None,
                    next_action="Run it where its runtime is, or drop the level.")
    return problems, levels


def _question(call: Call, step: WorkflowStep, refused: Any) -> Any:
    """A finalize refused for a missing fact becomes the question that fact answers."""
    asked = call("draft_questions", {k: step.arguments[k] for k in ("project", "component",
                                                                     "profile")
                                     if k in step.arguments})
    return asked if asked.status == "needs_input" else refused


def _stop(outputs: Path, journal: Journal, step: WorkflowStep, record: StepRecord,
          state: State, status: StepStatus | None = None) -> Outcome:
    record.status = status or ("awaiting_input" if state == "awaiting_input" else "blocked")
    _move(journal, state, step.id)
    write_journal(outputs, journal)
    return _outcome(journal, _next(step.id, record, state), list(record.diagnostics))


def _next(step: str, record: StepRecord, state: State) -> Next:
    """What to do about a step that stopped the plan: from its record, so that a status read
    later, in another process, says the same as the run did (#541)."""
    if state == "awaiting_input" and record.asked:
        return Next(action="answer", step=step, field=record.asked.get("field"),
                    question=record.asked.get("question"),
                    options=list(record.asked.get("options") or ()))
    first = record.diagnostics[0] if record.diagnostics else None
    action: Any = "confirm" if first is not None and first.code in (
        "WORKFLOW_UNCERTAIN_WRITE", "APPROVAL_NOT_CURRENT") else "permission" \
        if first is not None and first.category == "policy" else "resume"
    return Next(action=action, step=step, detail=first.next_action if first else None)


def _outcome(journal: Journal, nxt: Next, diagnostics: list[Diagnostic] | None = None
             ) -> Outcome:
    return Outcome(name=journal.name, plan=journal.plan, state=journal.state,
                   steps=journal.steps, next=nxt, diagnostics=diagnostics or [],
                   targets=targets(journal))


def targets(journal: Journal) -> dict[str, Any]:
    """Each group's outcome, from its steps: refused (at preflight), failed (during the run),
    cancelled, exported (no level passed) or verified, with what it made and what it checked."""
    found: dict[str, Any] = {}
    for record in journal.steps.values():
        if record.group is None:
            continue
        entry = found.setdefault(record.group, {"state": "planned", "artifact": None,
                                                "checks": {}, "reasons": []})
        if record.status in ("refused", "failed"):
            entry["state"] = record.status
            entry["reasons"] += [f"{d.code}: {d.message}" for d in record.diagnostics]
        elif "digest" in record.reference and record.status == "done":
            entry["artifact"] = record.reference
            if entry["state"] == "planned":
                entry["state"] = "exported"
        elif "level" in record.reference:
            entry["checks"][record.reference["level"]] = record.reference.get("status")
            entry["reasons"] += [f"{d.code}: {d.message}" for d in record.diagnostics
                                 if d.code == "VERIFY_LEVEL_UNAVAILABLE"]
    for entry in found.values():
        if entry["state"] == "exported" and entry["checks"] and \
                all(v == "pass" for v in entry["checks"].values()):
            entry["state"] = "verified"
        if entry["state"] == "planned" and journal.state == "cancelled":
            entry["state"] = "cancelled"
    return found


def cancel(plan: WorkflowPlan, outputs: Path) -> Outcome:
    """Stop the plan where it is: nothing more runs until it is run with restart. Work that
    finished stays, with its references."""
    marker = cancel_path(outputs, plan.name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"name": plan.name, "plan": plan.digest, "at": _now()}) + "\n",
                      encoding="utf-8")
    journal = read_journal(outputs, plan) or Journal(plan=plan.digest, name=plan.name)
    if journal.state == "running":  # the running process moves it itself, after its step
        journal = journal.model_copy(deep=True)
        _move(journal, "cancelled")
    else:
        _move(journal, "cancelled")
        write_journal(outputs, journal)
    return _outcome(journal, Next(action="restart", detail="the plan was cancelled; run it "
                                  "again with restart"))


def status(plan: WorkflowPlan, outputs: Path) -> Outcome:
    """The journal as it stands, without running anything."""
    journal = read_journal(outputs, plan) or Journal(plan=plan.digest, name=plan.name)
    if journal.state == "completed":
        return _outcome(journal, Next(action="none"))
    if journal.state == "cancelled" or (_cancelled(outputs, plan.name)
                                        and journal.state != "running"):
        return _outcome(journal.model_copy(update={"state": "cancelled"}), Next(
            action="restart", detail="the plan was cancelled; run it again with restart"),
            [_problem("WORKFLOW_CANCELLED", "this plan was cancelled", entity=plan.name,
                      category="policy")])
    last = next((t.step for t in reversed(journal.transitions) if t.step), None)
    record = journal.steps.get(last or "")
    if journal.state in ("blocked", "awaiting_input") and record is not None:
        return _outcome(journal, _next(last, record, journal.state),  # type: ignore[arg-type]
                        list(record.diagnostics))
    return _outcome(journal, Next(action="resume"))


def plan_of(document: Any) -> WorkflowPlan:
    """A plan from a WorkflowPlan, a mapping, or a JSON or YAML file ('-' standard input). A
    recipe (schema rdsa.recipe) becomes the plan of its steps, named after the recipe."""
    from pydantic import ValidationError

    if isinstance(document, WorkflowPlan):
        return document
    if isinstance(document, (str, Path)):
        import sys

        import yaml

        name = Path(str(document)).name.split(".")[0] or "plan"
        text = sys.stdin.read() if str(document) == "-" else \
            Path(document).read_text(encoding="utf-8")
        document = yaml.safe_load(text)  # JSON is YAML too; read safely
    else:
        name = "plan"
    if not isinstance(document, Mapping):
        raise ValueError("a workflow plan is a JSON or YAML object")
    try:
        if document.get("schema") == "rdsa.recipe":
            from rdsa.contracts.recipe import Recipe

            recipe = Recipe.model_validate(dict(document))
            return from_recipe(recipe, re.sub(r"[^A-Za-z0-9_.-]", "_", recipe.name or name))
        return WorkflowPlan.model_validate(dict(document))
    except ValidationError as error:
        raise DiagnosticError([_problem(
            "WORKFLOW_INVALID", item["msg"], path=".".join(map(str, item["loc"])) or None,
            next_action="Correct the plan; rdsa schema workflow has its schema.")
            for item in error.errors()]) from None


# Recipes ----------------------------------------------------------------------------------


def from_recipe(recipe: Any, name: str) -> WorkflowPlan:
    """A recipe 1.x (rdsa.contracts.recipe.Recipe) as a plan of the same operations, in the
    order replay runs them. Its draft components become references to their finalize step."""
    steps: list[WorkflowStep] = []
    finals: dict[str, str] = {}
    for k, draft in enumerate(recipe.draft or ()):
        ident = f"draft_{k}_{draft.tool}"
        steps.append(WorkflowStep(id=ident, operation=draft.tool,
                                  arguments=dict(draft.arguments),
                                  expect={} if draft.revision is None
                                  else {"revision": draft.revision}))
        if draft.tool == "finalize_draft":
            finals[str(draft.arguments.get("component"))] = ident
    spec = json.loads(json.dumps(recipe.spec))
    for instance in spec.get("instances", []):
        source = instance.get("source") or {}
        if source.get("kind") == "draft" and source.get("component") in finals:
            instance["source"] = {"kind": "local",
                                  "handle": {"$from": f"{finals[source['component']]}.handle"}}
    resolve: dict[str, Any] = {"spec": spec, "payload_meaning": recipe.payload_meaning}
    if recipe.payload_kg is not None:
        resolve["payload_kg"] = recipe.payload_kg
    recorded = recipe.sources.model_revision if recipe.sources else None
    steps.append(WorkflowStep(id="resolve", operation="resolve_assembly", arguments=resolve,
                              expect={"model_revision": recorded} if recorded else {}))
    if recipe.export:
        steps.append(WorkflowStep(id="export", operation="export_model", arguments={
            "model": {"$from": "resolve.handle"},
            "expected_revision": {"$from": "resolve.model_revision"},
            **recipe.export.model_dump(mode="json", exclude_none=True)}))
    if recipe.verify:
        steps.append(WorkflowStep(id="verify", operation="verify_artifact", arguments={
            "artifact": {"$from": "export.artifact"},
            **recipe.verify.model_dump(mode="json")}))
    return WorkflowPlan(name=name, steps=steps)
