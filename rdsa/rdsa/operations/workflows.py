"""plan_workflow, run_workflow, workflow_status, list_workflows and cancel_workflow (#477):
the workflow plans of rdsa.workflow (#473, #474) for an agent, as thin adapters over the same
functions that the Python API and ``rdsa workflow`` call. There is no second state machine
and no batch tool that skips an approval: each step is the granular operation with its own
checks.

- plan_workflow, workflow_status and list_workflows write nothing. plan_workflow builds a
  plan (or checks one the caller wrote, or a recipe) and validates it: the same checks a run
  makes first.
- run_workflow runs or resumes a plan by its name, once the plan was given. The plan and its
  journal are kept in the output folder (.rdsa-workflows/), so a new conversation or a new
  server takes it up by name.
- Nothing here grants a permission. A verification level that builds or reaches the network is
  allowed only by how rdsa-mcp was started, and is refused before any step otherwise. An answer
  is a value the user gave: the agent must not invent one, just as for edit_draft.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import Envelope, Model, Needs, call, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.build import BuildInput
from rdsa.operations.session import Context

SHOWN = 30  # steps and diagnostics in one answer at most; workflow_status pages the rest


class TargetIn(Model):
    target: str
    id: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)
    output_name: str | None = None
    strict: bool = True
    allow_approximations: list[str] = Field(default_factory=list, description="Only losses "
                                            "the user agreed to")
    verify: list[str] = Field(default_factory=list)
    allow_network: bool = False


class ExportsIn(Model):
    resolve: dict[str, Any] = Field(description="resolve_assembly's arguments; a handle a step "
                                    "gives is {\"$from\": \"<step>.handle\"}")
    targets: list[TargetIn] = Field(min_length=1, max_length=20)
    policy: Literal["all", "subset"] = Field(default="all", description="all: every target's "
                                             "check must pass before anything is exported. "
                                             "subset: a refused or failed target is dropped")
    before: list[dict[str, Any]] = Field(default_factory=list, description="Steps before the "
                                         "resolve step, such as the draft and finalize steps")


class PlanInput(Model):
    name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$",
                      description="The plan's name: run_workflow and workflow_status take it")
    plan: dict[str, Any] | None = Field(default=None, description="A plan of your own "
                                        "(rdsa schema workflow), or a recipe")
    exports: ExportsIn | None = Field(default=None, description="Instead of plan: build one "
                                      "that exports one approved model to several targets")
    build: BuildInput | None = Field(default=None, description="Instead of plan: build one "
                                     "from local files, with the arguments build_robot takes "
                                     "(components, bodies, masses_file, edits, targets; not "
                                     "deliver): the same route, one step per tool. Each "
                                     "target is exported to <name>-<target>")


class StepOut(Model):
    id: str
    operation: str
    status: str
    group: str | None = None
    summary: str = ""


class WorkflowOut(Model):
    name: str
    plan: str = Field(description="The plan's digest: a changed plan is another plan")
    state: str = Field(description="planned, awaiting_input, blocked, running, cancelled, "
                       "interrupted or completed")
    next: dict[str, Any] = Field(description="What to do next: action none, answer (with "
                                 "field, question and options), resume, fix_plan, permission, "
                                 "confirm or restart")
    steps: list[StepOut] = Field(description="In plan order, at most 30 from offset")
    total_steps: int
    targets: dict[str, Any] = Field(default_factory=dict, description="Per group: state, "
                                    "artifact, model revision, checks and reasons")
    deferred: list[str] = Field(default_factory=list, description="Steps whose runtime "
                                "checks only a run can decide")
    plan_document: dict[str, Any] | None = Field(default=None, description="plan_workflow: the "
                                                 "plan, to read or edit and give to "
                                                 "run_workflow")
    journal: str | None = Field(default=None, description="Output-relative path of the "
                                "journal")


def _folder(context: Context) -> Path:
    context.folders(write=True)  # WORKSPACE_READ_ONLY without an output folder
    return Path(str(context.outputs))


def _plan_of(args: PlanInput, context: Context) -> Any:
    from rdsa import workflow
    from rdsa.operations.build import build_plan
    from rdsa.workflow.exports import exports_plan

    if sum(x is not None for x in (args.plan, args.exports, args.build)) != 1:
        raise DiagnosticError([Diagnostic(
            code="ARGUMENT_CONFLICT", path="plan",
            message="give plan, exports or build, one of them",
            next_action="Give a plan document, exports to export an approved model, or build "
                        "to plan a robot from local files.")])
    if args.build is not None:
        return build_plan(context, args.name, args.build)
    if args.exports is not None:
        e = args.exports
        return exports_plan(args.name, e.resolve, [t.model_dump() for t in e.targets], e.policy,
                            e.before)
    document = dict(args.plan or {})
    if document.get("schema") == "rdsa.recipe":
        document.setdefault("name", args.name)
        found = workflow.plan_of(document)
        return found.model_copy(update={"name": args.name})
    document["name"] = args.name
    return workflow.plan_of(document)


def _stored(outputs: Path, name: str, missing_ok: bool = False) -> Any:
    """The plan stored by name: in plans/ since #539, else where it was before."""
    from rdsa import workflow

    for path in (workflow.plan_path(outputs, name), workflow.legacy_plan_path(outputs, name)):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if workflow._is_plan(text):  # not the journal of a workflow named <name>.plan
                return workflow.WorkflowPlan.model_validate_json(text)
    if missing_ok:
        return None
    raise DiagnosticError([Diagnostic(
        code="WORKFLOW_NOT_FOUND", entity=name, path="name",
        message=f"there is no workflow {name} in the output folder",
        next_action="Give the plan to run_workflow once; later calls take its name.")])


def _store(outputs: Path, plan: Any) -> None:
    from rdsa import workflow

    text = json.dumps(plan.model_dump(mode="json", by_alias=True), indent=2) + "\n"
    before = _stored(outputs, plan.name, missing_ok=True)
    if before is not None:
        if before.digest != plan.digest:
            raise DiagnosticError([Diagnostic(
                code="WORKFLOW_PLAN_CHANGED", entity=plan.name, path="plan",
                message=f"a different plan is stored as {plan.name}",
                next_action="Give the plan another name, or run it by name without a plan.")])
        return  # the same plan, where it is
    workflow.read_journal(outputs, plan)  # refuses a name whose journal file is an old plan
    path = workflow.plan_path(outputs, plan.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(text, encoding="utf-8")
    scratch.replace(path)


def _answer(found: Any, plan: Any, offset: int = 0, document: bool = False) -> Envelope:
    from rdsa import workflow

    order = {s.id: s for s in plan.steps}
    steps = [StepOut(id=s.id, operation=s.operation, group=s.group,
                     status=found.steps[s.id].status if s.id in found.steps else "pending",
                     summary=found.steps[s.id].summary[:200] if s.id in found.steps else "")
             for s in plan.steps]
    result = WorkflowOut(
        name=found.name or plan.name, plan=found.plan or plan.digest, state=found.state,
        next=found.next.model_dump(mode="json"), steps=steps[offset:offset + SHOWN],
        total_steps=len(steps), targets=found.targets, deferred=found.deferred,
        plan_document=plan.model_dump(mode="json", by_alias=True) if document else None,
        journal=f"{workflow.JOURNALS}/{plan.name}.json")
    diagnostics = list(found.diagnostics)[:SHOWN]
    nxt = found.next
    where = f" at {nxt.step} ({order[nxt.step].operation})" if nxt.step in order else ""
    text = f"{plan.name}: {found.state}{where}"
    if nxt.action == "answer":
        return Envelope[WorkflowOut](
            status="needs_input", summary=short(f"{text}; {nxt.question}"),
            needs=Needs(field=nxt.field or "", question=nxt.question or "",
                        options=list(nxt.options)), diagnostics=diagnostics, result=result)
    if found.state in ("blocked", "cancelled") or (
            found.state == "planned" and diagnostics):
        first = diagnostics[0] if diagnostics else None
        blocked = first is None or first.category in ("input", "policy")
        return Envelope[WorkflowOut](
            status="blocked" if blocked else "error",
            summary=short(f"{text}: {first.code}: {first.message}" if first else text),
            diagnostics=diagnostics, result=result)
    done = sum(1 for s in steps if s.status == "done")
    dropped = [g for g, t in found.targets.items() if t.get("state") in ("refused", "failed")]
    tail = f"; {done} of {len(steps)} steps done" + (
        f"; dropped {', '.join(dropped)}" if dropped else "")
    return Envelope[WorkflowOut](status="ok", summary=short(text + tail),
                                 diagnostics=diagnostics, result=result)


def plan_workflow(context: Context, args: PlanInput) -> Envelope:
    from rdsa import workflow
    from rdsa.operations import operations

    plan = _plan_of(args, context)
    checked = workflow.validate(plan, operations(), context)
    return _answer(workflow.refusal(plan, checked), plan, document=True)


class RunInput(Model):
    name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")
    plan: dict[str, Any] | None = Field(default=None, description="The first time: the plan "
                                        "(plan_workflow's plan_document), or a recipe. Later, "
                                        "leave it out: the stored plan runs")
    exports: ExportsIn | None = Field(default=None, description="Instead of plan, the first "
                                      "time")
    build: BuildInput | None = Field(default=None, description="Instead of plan, the first "
                                     "time: plan_workflow's build")
    answers: dict[str, Any] = Field(default_factory=dict, description="Field path -> the "
                                    "value the user gave, for the question asked (needs.field)")
    confirm: list[str] = Field(default_factory=list, description="Steps the user agreed may "
                               "run again: a write that was running when a run stopped, or an "
                               "approval of a draft that changed since")
    restart: bool = Field(default=False, description="Run a cancelled plan again")


def run_workflow(context: Context, args: RunInput) -> Envelope:
    from rdsa import workflow
    from rdsa.operations import OPERATIONS, operations

    outputs = _folder(context)
    if args.plan is not None or args.exports is not None or args.build is not None:
        plan = _plan_of(PlanInput(name=args.name, plan=args.plan, exports=args.exports,
                                  build=args.build), context)
        checked = workflow.validate(plan, operations(), context)
        if not checked.ok:  # a refused plan is not stored: nothing is written
            return _answer(workflow.refusal(plan, checked), plan)
        _store(outputs, plan)
    else:
        plan = _stored(outputs, args.name)

    def step(name: str, arguments: dict[str, Any]) -> Envelope:
        return call(context, OPERATIONS[name], arguments)

    found = workflow.run(plan, step, operations(), outputs, context, answers=args.answers,
                         restart=args.restart, confirm=tuple(args.confirm))
    return _answer(found, plan)


class StatusInput(Model):
    name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")
    offset: int = Field(default=0, ge=0, description="The first step to show")


def workflow_status(context: Context, args: StatusInput) -> Envelope:
    from rdsa import workflow

    outputs = _folder(context)
    plan = _stored(outputs, args.name)
    return _answer(workflow.status(plan, outputs), plan, args.offset)


class ListInput(Model):
    pass


class WorkflowItem(Model):
    name: str
    state: str


class WorkflowsOut(Model):
    workflows: list[WorkflowItem]


def list_workflows(context: Context, _args: ListInput) -> Envelope:
    from rdsa import workflow

    outputs = _folder(context)
    folder = outputs / workflow.JOURNALS
    names = {p.name[: -len(".json")] for p in (folder / "plans").glob("*.json")} | {
        p.name[: -len(".plan.json")] for p in folder.glob("*.plan.json")
        if workflow._is_plan(p.read_text(encoding="utf-8"))} if folder.is_dir() else set()
    found = []
    for name in sorted(names):
        journal = folder / f"{name}.json"
        if journal.is_file() and workflow._is_plan(journal.read_text(encoding="utf-8")):
            found.append(WorkflowItem(name=name, state="name_collision"))
            continue
        state: str
        try:  # with the saves in its log since its snapshot (#542)
            loaded = workflow.load_journal(outputs, name)
            state = loaded.state if loaded is not None else "planned"
        except ValueError:
            state = "unreadable"
        found.append(WorkflowItem(name=name, state=state))
    return Envelope[WorkflowsOut](status="ok", summary=short(
        f"{len(found)} workflows" + (": " + ", ".join(f"{w.name} {w.state}" for w in found[:10])
                                     if found else "")), result=WorkflowsOut(workflows=found))


class CancelInput(Model):
    name: str = Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,80}$")


def cancel_workflow(context: Context, args: CancelInput) -> Envelope:
    from rdsa import workflow

    outputs = _folder(context)
    plan = _stored(outputs, args.name)
    found = workflow.cancel(plan, outputs)
    return _answer(found, plan)


register(Tool(
    name="plan_workflow", title="Plan a workflow",
    description="Read-only: build a workflow plan, or check one, without writing anything. "
    "Give build (a robot from local files: components from a DH table or gripper "
    "parameters, bodies for the meshes, masses_file and targets; the plan is the authoring "
    "route, one step per tool, each with its own checks), or exports (one approved model "
    "to several targets: resolve arguments, targets with their options, losses the user "
    "agreed to and verification levels, and the policy all or subset), or a plan of your "
    "own of existing operations, or a recipe. Steps take values of earlier steps as "
    "{\"$from\": \"<step>.<field>\"}. The answer has the plan, the checks that only a run "
    "can decide, and what would refuse it: duplicate instances, missing parents, unknown "
    "operations, live handles or absolute paths, and verification levels the operator does "
    "not allow.",
    input=PlanInput, output=WorkflowOut, run=plan_workflow))
register(Tool(
    name="run_workflow", title="Run or resume a workflow",
    description="Run a workflow plan step by step through the granular tools, or resume it "
    "by name after a question, a cancellation or a restart. The first call gives the plan; "
    "later calls give only the name. Finished steps are taken up from the journal (approval "
    "id, model revision, artifact digest), never repeated; a step whose work changed runs "
    "again with the steps after it. It stops at a missing fact (needs.field: ask the user, "
    "then call again with answers), at a refusal, or at a step to confirm. Per target it "
    "reports refused, failed, exported or verified, and a level that cannot run is not_run, "
    "never passed.", input=RunInput, output=WorkflowOut, run=run_workflow, read_only=False,
    slow=True))
register(Tool(
    name="workflow_status", title="Show a workflow",
    description="Read-only: the state of a workflow by name, its steps (30 at a time from "
    "offset), targets and what to do next.",
    input=StatusInput, output=WorkflowOut, run=workflow_status))
register(Tool(
    name="list_workflows", title="List the workflows",
    description="Read-only: the workflows in the output folder, with their states.",
    input=ListInput, output=WorkflowsOut, run=list_workflows))
register(Tool(
    name="cancel_workflow", title="Cancel a workflow",
    description="Stop a workflow where it is: run_workflow runs nothing more of it until it is "
    "called with restart. Finished work stays, with its references.",
    input=CancelInput, output=WorkflowOut, run=cancel_workflow, read_only=False))
