"""Optional verification jobs outside the process that asks for them (#269).

MuJoCo, Gazebo and Isaac Sim need different machines. The MCP server does not install or start
them: a JobManager hands a verification of an exported artifact to a runner and keeps serving.

- The default runner is ``local``: a subprocess on this machine, on the CPU. A container runner
  and an external runner (such as a rented GPU machine) exist only once configured. An external
  runner also needs each artifact approved for it before any file is sent.
- ``runners()`` probes each runner without starting a job, so they can be discovered.
- A job has an id, the artifact's digest, a verifier level, a runtime, capabilities, a timeout
  and resources (rdsa.jobs.contract.JobRequest). The worker's answer must name the same job and
  digest, and its report the same bytes: anything else is refused, and an answer that arrives
  after a cancel or a timeout is dropped.
- Only infrastructure errors are retried, at most ``max_retries`` times. Unavailable hardware
  is ``not_run``, never a pass.
- Reports are kept outside the artifact, in ``evidence_dir``, for the last ``retention`` jobs.

docs/jobs.md describes the runners, their configuration and the GPU runner contract.
"""
from __future__ import annotations

import json
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from .contract import FINAL, JobRequest, JobResponse, JobState, RunnerInfo
from .runners import ContainerRunner, ExternalRunner, JobFailure, LocalRunner, Runner

__all__ = ["Approvals", "ContainerRunner", "ExternalRunner", "JobManager", "JobRequest",
           "JobState", "LocalRunner", "Runner", "RunnerInfo", "manager_from", "new_job_id",
           "runners_from"]
RETRIED = frozenset({"JOB_INFRASTRUCTURE_ERROR"})
STATUS_OF = {"JOB_TIMEOUT": "timed_out", "JOB_CANCELLED": "cancelled",
             "JOB_HARDWARE_UNAVAILABLE": "not_run", "JOB_INFRASTRUCTURE_ERROR": "failed"}


def new_job_id() -> str:
    return f"job_{secrets.token_urlsafe(12)}"


def _refusal(code: str, message: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, **extra)])


@dataclass
class Approvals:
    """Which artifact digests the user allowed to go to which remote runner."""

    allowed: set[tuple[str, str]] = field(default_factory=set)

    def approve(self, runner: str, digest: str) -> None:
        self.allowed.add((runner, digest))

    def revoke(self, runner: str, digest: str) -> None:
        self.allowed.discard((runner, digest))

    def __contains__(self, item: tuple[str, str]) -> bool:
        return item in self.allowed


@dataclass
class _Job:
    request: JobRequest
    runner: str
    state: JobState
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    deadline: float = 0.0  # monotonic; past it and the grace, the job is timed out here too


class JobManager:
    def __init__(self, runners: Iterable[Runner] = (), *, approvals: Approvals | None = None,
                 max_retries: int = 1, evidence_dir: Path | None = None,
                 retention: int = 50, grace_s: float = 30.0) -> None:
        found = list(runners) or [LocalRunner()]
        self._runners: dict[str, Runner] = {r.id: r for r in found}
        self.default = "local" if "local" in self._runners else found[0].id
        self.approvals = approvals or Approvals()
        self.max_retries = max_retries
        self.evidence_dir = evidence_dir
        self.retention = retention
        self.grace_s = grace_s
        self._jobs: OrderedDict[str, _Job] = OrderedDict()
        self._lock = threading.Lock()

    # Discovery --------------------------------------------------------------------------------

    def runners(self) -> list[RunnerInfo]:
        """Each runner's probe; none of them starts a job."""
        found = []
        for runner in self._runners.values():
            try:
                found.append(runner.probe())
            except Exception as error:  # a broken probe makes its own runner unavailable
                found.append(RunnerInfo(id=runner.id, kind=runner.kind,  # type: ignore[arg-type]
                                        available=False, capabilities=(), missing=(Diagnostic(
                                            code="RUNTIME_PROBE_FAILED",
                                            message=f"{type(error).__name__}: {error}"),)))
        return found

    # Jobs -------------------------------------------------------------------------------------

    def submit(self, request: JobRequest | Mapping[str, Any], runner: str | None = None
               ) -> JobState:
        """Start a job and return at once. Refused before anything runs: an unknown runner,
        or a remote runner without approval of this artifact (nothing is sent)."""
        if not isinstance(request, JobRequest):
            data = {"job_id": new_job_id(), **dict(request)}
            try:
                request = JobRequest.model_validate(data)
            except ValidationError as error:
                raise DiagnosticError([Diagnostic(
                    code="JOB_INPUT_REJECTED", path=".".join(map(str, e["loc"])) or None,
                    message=e["msg"]) for e in error.errors()]) from error
        name = runner or self.default
        chosen = self._runners.get(name)
        if chosen is None:
            raise _refusal("JOB_RUNNER_UNKNOWN", f"there is no runner {name}", entity=name,
                           expected=sorted(self._runners),
                           next_action="Use a runner list_runners shows.")
        if chosen.remote and (name, request.artifact_digest) not in self.approvals:
            raise _refusal("JOB_REMOTE_NOT_APPROVED", f"{name} runs elsewhere, and this "
                           "artifact was not approved for it; nothing was sent", entity=name,
                           observed=request.artifact_digest,
                           next_action="Ask the user to approve sending this artifact to "
                                       f"{name}, or use the local runner.")
        with self._lock:
            if request.job_id in self._jobs:
                raise _refusal("JOB_INPUT_REJECTED", "this job id is taken",
                               entity=request.job_id)
            job = _Job(request, name, JobState(job_id=request.job_id, runner=name,
                                               status="queued",
                                               artifact_digest=request.artifact_digest,
                                               level=request.level))
            self._jobs[request.job_id] = job
            self._forget_old()
        info = next(i for i in self.runners() if i.id == name)
        missing = [c for c in request.capabilities if c not in info.capabilities]
        if request.resources.gpu and "gpu" not in info.capabilities:
            missing.append("gpu")
        if not info.available or missing:
            reasons = list(info.missing) or [Diagnostic(
                code="JOB_HARDWARE_UNAVAILABLE", category="environment",
                message=f"{name} has no {', '.join(sorted(set(missing)))}",
                expected=sorted(set(missing)), observed=list(info.capabilities),
                next_action="Configure a runner with this hardware; until then the check is "
                            "not run.")]
            return self._end(job, "not_run", reasons)
        job.thread = threading.Thread(target=self._work, args=(job, chosen), daemon=True,
                                      name=f"rdsa-{request.job_id}")
        job.deadline = time.monotonic() + request.timeout_s + self.grace_s
        self._set(job, status="running")
        job.thread.start()
        return job.state

    def request(self, job_id: str) -> JobRequest:
        """What the job was asked to do: the frozen identity it was submitted with."""
        return self._job(job_id).request

    def status(self, job_id: str) -> JobState:
        job = self._job(job_id)
        self._overdue(job)
        return job.state

    def wait(self, job_id: str, timeout_s: float | None = None) -> JobState:
        job = self._job(job_id)
        if job.thread is not None:
            end = None if timeout_s is None else time.monotonic() + timeout_s
            while job.thread.is_alive() and (end is None or time.monotonic() < end):
                job.thread.join(0.1)
                if self._overdue(job):
                    break
        return job.state

    def _overdue(self, job: _Job) -> bool:
        """A runner that ignores its timeout: the job ends here, and its answer is dropped."""
        if job.state.status == "running" and job.deadline and time.monotonic() > job.deadline:
            job.stop.set()
            self._end(job, "timed_out", [Diagnostic(
                code="JOB_TIMEOUT", expected=job.request.timeout_s, unit="s",
                message="the runner did not finish within the job's time and was told to stop")])
            return True
        return False

    def cancel(self, job_id: str) -> JobState:
        """Stop a job; its worker is stopped and what it made removed. A final job stays."""
        job = self._job(job_id)
        with self._lock:
            if job.state.status in FINAL:
                return job.state
        job.stop.set()
        self._end(job, "cancelled", [Diagnostic(code="JOB_CANCELLED",
                                                message="cancelled by the caller")])
        if job.thread is not None:
            job.thread.join(10)  # the runner stops its worker
        return job.state

    def delete(self, job_id: str) -> None:
        """Forget a job and remove its stored evidence."""
        with self._lock:
            job = self._jobs.pop(job_id, None)
        if job is not None:
            job.stop.set()
            self._remove_evidence(job_id)

    def close(self) -> None:
        """Stop every running job, such as when the server's client goes away."""
        for job_id in list(self._jobs):
            if self._jobs[job_id].state.status not in FINAL:
                self.cancel(job_id)

    # Inside -----------------------------------------------------------------------------------

    def _job(self, job_id: str) -> _Job:
        found = self._jobs.get(job_id)
        if found is None:
            raise _refusal("JOB_UNKNOWN", f"there is no job {job_id}", entity=job_id,
                           next_action="Start a verification job first.")
        return found

    def _work(self, job: _Job, runner: Runner) -> None:
        attempts = 0
        while True:
            attempts += 1
            self._set(job, attempts=attempts)
            try:
                raw = runner.run(job.request, job.stop)
            except JobFailure as failure:
                if failure.code in RETRIED and attempts <= self.max_retries and \
                        not job.stop.is_set():
                    continue
                status = STATUS_OF.get(failure.code, "rejected")
                if failure.code == "JOB_TIMEOUT":
                    job.stop.set()
                self._end(job, status, [failure.diagnostic])
                return
            except Exception as error:  # a runner that breaks fails its own job only
                self._end(job, "failed", [Diagnostic(
                    code="JOB_INFRASTRUCTURE_ERROR", category="environment",
                    message=f"{type(error).__name__}: {str(error)[:300]}")])
                return
            self._answer(job, raw)
            return

    def _answer(self, job: _Job, raw: bytes) -> None:
        request = job.request
        try:
            response = JobResponse.model_validate_json(raw)
        except ValidationError as error:
            self._end(job, "rejected", [Diagnostic(
                code="JOB_RESULT_MISMATCH", message=f"the worker's answer is not a job "
                f"response: {str(error)[:300]}")])
            return
        mismatch = None
        if response.job_id != request.job_id:
            mismatch = ("job_id", request.job_id, response.job_id)
        elif response.artifact_digest != request.artifact_digest:
            mismatch = ("artifact_digest", request.artifact_digest, response.artifact_digest)
        elif response.report is not None:
            subject = response.report.subject.artifact.digest
            if subject != request.artifact_digest:
                mismatch = ("report.subject.artifact.digest", request.artifact_digest, subject)
            elif response.report.level != request.level:
                mismatch = ("report.level", request.level, response.report.level)
        if mismatch:
            path, want, got = mismatch
            self._end(job, "rejected", [Diagnostic(
                code="JOB_RESULT_MISMATCH", path=path, expected=want, observed=got,
                message="the answer is for another job or other bytes; it verifies nothing",
                next_action="Check the runner; start the job again.")])
            return
        if response.error is not None:
            code = response.error.code
            status = "cancelled" if code == "JOB_CANCELLED" else "rejected"
            self._end(job, status, [response.error])
            return
        if response.report is None:
            self._end(job, "rejected", [Diagnostic(code="JOB_RESULT_MISMATCH",
                                                   message="the answer has no report")])
            return
        evidence = self._store(request.job_id, response)
        self._end(job, "done", [], report=response.report, evidence=evidence)

    def _set(self, job: _Job, **update: Any) -> None:
        with self._lock:
            if job.state.status not in FINAL:
                job.state = job.state.model_copy(update=update)

    def _end(self, job: _Job, status: str, diagnostics: list[Diagnostic],
             **extra: Any) -> JobState:
        """The final state, once. A result that comes after it is counted and dropped."""
        with self._lock:
            if job.state.status in FINAL:
                if extra.get("report") is not None:
                    job.state = job.state.model_copy(update={
                        "late_results_discarded": job.state.late_results_discarded + 1})
                    if extra.get("evidence"):
                        self._remove_evidence(job.request.job_id)
                return job.state
            job.state = job.state.model_copy(update={"status": status,
                                                     "diagnostics": tuple(diagnostics),
                                                     **extra})
            return job.state

    def _store(self, job_id: str, response: JobResponse) -> str | None:
        if self.evidence_dir is None:
            return None
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        path = self.evidence_dir / f"{job_id}.json"
        path.write_text(json.dumps(response.model_dump(mode="json", by_alias=True),
                                   indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return str(path)

    def _remove_evidence(self, job_id: str) -> None:
        if self.evidence_dir is not None:
            (self.evidence_dir / f"{job_id}.json").unlink(missing_ok=True)

    def _forget_old(self) -> None:  # with the lock held
        while len(self._jobs) > self.retention:
            old_id, old = next(iter(self._jobs.items()))
            if old.state.status not in FINAL:
                break
            self._jobs.popitem(last=False)
            self._remove_evidence(old_id)


def runners_from(config: Mapping[str, Any], send: Any = None) -> list[Runner]:
    """Runners from a configuration such as docs/jobs.md shows. The local runner is always
    there; a container or external runner only when it is listed."""
    found: list[Runner] = [LocalRunner()]
    for item in config.get("runners", []):
        kind = item.get("kind")
        if kind == "container":
            found.append(ContainerRunner(image=item.get("image"), id=item.get("id", "container"),
                                         engine=item.get("engine", "docker"),
                                         gpu=bool(item.get("gpu")), runtime=item.get("runtime"),
                                         cost=item.get("cost")))
        elif kind == "external":
            if not item.get("endpoint"):
                raise ValueError(f"the external runner {item.get('id')} has no endpoint")
            from .http import post

            found.append(ExternalRunner(id=item["id"], endpoint=item["endpoint"],
                                        send=send or post, runtime=item.get("runtime"),
                                        cost=item.get("cost"),
                                        capabilities=tuple(item.get("capabilities",
                                                                    ("cpu", "gpu")))))
        elif kind != "local":
            raise ValueError(f"unknown runner kind {kind}")
    return found


def manager_from(config: Mapping[str, Any], send: Any = None) -> JobManager:
    """A JobManager of a runner configuration (docs/jobs.md): its runners, the digests the user
    approved for each remote runner, retries, retention and where reports are kept."""
    approvals = Approvals()
    for item in config.get("runners", []):
        for digest in item.get("approved_digests", []):
            approvals.approve(item["id"], digest)
    evidence = config.get("evidence_dir")
    return JobManager(runners_from(config, send), approvals=approvals,
                      max_retries=int(config.get("max_retries", 1)),
                      evidence_dir=Path(evidence) if evidence else None,
                      retention=int(config.get("retention", 50)))
