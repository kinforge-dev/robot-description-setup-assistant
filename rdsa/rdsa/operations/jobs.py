"""list_runners, start_verification_job, job_status and cancel_job (#269).

A job verifies an exported artifact in a worker outside this process (rdsa.jobs). Starting one
returns at once, so the server keeps answering other calls while it runs. The default runner is
a local subprocess; others exist only when rdsa-mcp is started with ``--runners <file>``, and an
external runner gets an artifact only if that file approves its digest for it. No tool can
approve one: that is the user's decision, outside the chat.
"""
from __future__ import annotations

from typing import Any

from pydantic import Field

from rdsa.jobs.contract import JobState, Resources, RunnerInfo
from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.artifacts import artifact_of
from rdsa.operations.session import Context
from rdsa.service.artifacts import NETWORK_LEVELS, VerifyInput


def manager(context: Context) -> Any:
    if context.jobs is None:
        from rdsa.jobs import JobManager

        context.jobs = JobManager()
    return context.jobs


class RunnersInput(Model):
    pass


class Runners(Model):
    runners: list[RunnerInfo]
    default: str


def list_runners(context: Context, _args: RunnersInput) -> Envelope:
    jobs = manager(context)
    found = jobs.runners()
    shown = ", ".join(f"{r.id} ({'available' if r.available else 'unavailable'}"
                      f"{', needs approval' if r.needs_approval else ''})" for r in found)
    return Envelope[Runners](status="ok", summary=short(f"runners: {shown}"),
                             result=Runners(runners=found, default=jobs.default))


class JobInput(VerifyInput):
    runner: str | None = Field(default=None, description="From list_runners; default local")
    timeout_s: float = Field(default=600.0, gt=0, le=6 * 3600.0)
    runtime: str | None = Field(default=None, description="Image or version the job needs")
    capabilities: list[str] = Field(default_factory=lambda: ["cpu"],
                                    description="Such as cpu, or gpu for Isaac Sim")
    resources: Resources = Field(default_factory=Resources)


def start_verification_job(context: Context, args: JobInput) -> Envelope:
    from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

    if args.level in NETWORK_LEVELS and not args.allow_network:
        raise DiagnosticError([Diagnostic(
            code="NETWORK_NOT_ALLOWED", path="allow_network",
            message=f"the level {args.level} fetches the pinned sources from the network",
            next_action="Ask the user, then call again with allow_network true.")])
    if args.level in NETWORK_LEVELS and context.privacy is not None:
        context.privacy.authorize_network(f"start_verification_job {args.level}")  # (#319)
        context.privacy.authorize_execution(f"start_verification_job {args.level}")  # (#322)
    artifact = artifact_of(context, args)
    resources = args.resources.model_copy(update={"network": args.allow_network,
                                                  "gpu": args.resources.gpu
                                                  or "gpu" in args.capabilities})
    state = manager(context).submit({
        "artifact_digest": artifact.identity.digest, "artifact_path": str(artifact.path),
        "target": artifact.target, "options": artifact.options.model_dump(mode="json"),
        "level": args.level, "model_revision": artifact.model_revision,
        "recipe_sha256": artifact.recipe_sha256, "assets_sha256": artifact.assets_sha256,
        "runtime": args.runtime, "capabilities": tuple(args.capabilities),
        "timeout_s": args.timeout_s, "resources": resources}, runner=args.runner)
    return _answer(state)


class JobIdInput(Model):
    job_id: str


def job_status(context: Context, args: JobIdInput) -> Envelope:
    jobs = manager(context)
    return _answer(_still_current(jobs.status(args.job_id), jobs.request(args.job_id)))


def _still_current(state: JobState, request: Any) -> JobState:
    """A done job's report is about the bytes it was submitted with. If the artifact on disk is
    other bytes now, say so (#468): the report stays, for the record, and holds for those
    bytes only, never for the artifact as it is now. A remote path is not checked here."""
    from pathlib import Path

    from rdsa.contracts.diagnostics import Diagnostic
    from rdsa.contracts.evidence import identify

    if state.status != "done" or state.report is None:
        return state
    path = Path(request.artifact_path)
    if path.is_symlink() or not path.exists():
        now = None
    else:
        try:
            now = identify(path).digest
        except (OSError, ValueError):
            now = None
    if now == request.artifact_digest:
        return state
    return state.model_copy(update={"diagnostics": (*state.diagnostics, Diagnostic(
        code="ARTIFACT_CHANGED", severity="warning", entity=path.name,
        expected=request.artifact_digest, observed=now,
        message="the artifact is not the bytes this job verified any more; its report holds "
        "for those bytes only", next_action="Export again and verify the new artifact."))})


def cancel_job(context: Context, args: JobIdInput) -> Envelope:
    return _answer(manager(context).cancel(args.job_id))


def _answer(state: JobState) -> Envelope:
    if state.status == "done" and state.report is not None:
        text = f"{state.job_id} on {state.runner}: done, {state.level} {state.report.status}"
        if any(d.code == "ARTIFACT_CHANGED" for d in state.diagnostics):
            text += "; the artifact changed since, so this report is not about it"
    else:
        reason = f"; {state.diagnostics[0].code}" if state.diagnostics else ""
        text = f"{state.job_id} on {state.runner}: {state.status}{reason}"
    return Envelope[JobState](status="ok", summary=short(text), result=state,
                              diagnostics=list(state.diagnostics))


register(Tool(
    name="list_runners", title="List verification runners",
    description="The places a verification job can run: the local CPU worker, and containers "
    "or external GPU runners if this server was configured with them. Probes only; starts "
    "nothing. A runner that needs approval gets an artifact only if the user approved it in "
    "the runner configuration.",
    input=RunnersInput, output=Runners, run=list_runners))
register(Tool(
    name="start_verification_job", title="Start a verification job",
    description="STARTS a worker process outside this server (or a configured container or "
    "approved remote runner) that runs verify_artifact's checks for one level; it writes only "
    "in a temporary folder. Returns a job id at once; poll job_status. The job is bound to "
    "the artifact's digest; an answer for other bytes or another job is refused. Hardware a "
    "runner lacks gives not_run, never pass. Remote runners need the user's approval of the "
    "artifact.",
    input=JobInput, output=JobState, run=start_verification_job, read_only=False))
register(Tool(
    name="job_status", title="Status of a verification job",
    description="queued, running, done (with the VerificationReport), not_run, timed_out, "
    "cancelled, rejected or failed, with the reason.",
    input=JobIdInput, output=JobState, run=job_status))
register(Tool(
    name="cancel_job", title="Cancel a verification job",
    description="STOPS the job's worker process or container and removes what it made. A "
    "later answer is dropped.",
    input=JobIdInput, output=JobState, run=cancel_job, read_only=False))
