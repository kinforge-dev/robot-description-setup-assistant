"""What a verification job is, what a worker is sent and what it must answer (#269).

The same request and response go to every kind of worker: a local subprocess, a container, or
an external runner that someone configured and approved. A worker that answers for another job
or other bytes is refused, so a late or mixed-up result can never verify another artifact.

    request  = JobRequest   (schemas/job-request-1.schema.json)
    response = JobResponse  (schemas/job-response-1.schema.json)

A worker reads one request as JSON and writes one response as JSON, at most MAX_RESPONSE_BYTES.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.evidence import VerificationReport

PROTOCOL = "rdsa.job/1"
MAX_RESPONSE_BYTES = 1_000_000  # of a worker's answer; more is refused, not cut
MAX_TIMEOUT_S = 6 * 3600.0


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Resources(Contract):
    """What a job may use. A runner refuses a job that asks for more than it offers."""

    cpus: float = Field(default=1.0, gt=0, le=64)
    memory_mb: int = Field(default=2048, gt=0, le=262_144)
    gpu: bool = False
    network: bool = Field(default=False, description="Fetch pinned sources; off by default")


class JobRequest(Contract):
    """One verification of one artifact at one level."""

    protocol: Literal["rdsa.job/1"] = "rdsa.job/1"
    job_id: str = Field(pattern=r"^job_[A-Za-z0-9_-]{8,64}$")
    artifact_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    artifact_path: str = Field(description="Where the worker finds the bytes: a local path, a "
                               "path in the container, or the name of the uploaded bundle")
    target: str
    options: dict[str, Any] = Field(default_factory=dict)
    level: str = Field(description="The verifier profile, such as generated or runtime")
    model_revision: str | None = None
    recipe_sha256: str | None = None
    assets_sha256: str | None = None
    runtime: str | None = Field(default=None, description="Image or version the job needs, "
                                "such as an Isaac Sim release; None: what the worker has")
    capabilities: tuple[str, ...] = Field(default=("cpu",), description="Such as cpu, gpu")
    timeout_s: float = Field(default=600.0, gt=0, le=MAX_TIMEOUT_S)
    resources: Resources = Field(default_factory=Resources)


class JobResponse(Contract):
    """A worker's answer: a report bound to the same job and bytes, or why there is none."""

    protocol: Literal["rdsa.job/1"] = "rdsa.job/1"
    job_id: str
    artifact_digest: str
    report: VerificationReport | None = None
    error: Diagnostic | None = None
    worker: dict[str, str | None] = Field(default_factory=dict, description="Name, version, "
                                          "host kind: no user data")


JobStatus = Literal["queued", "running", "done", "not_run", "timed_out", "cancelled",
                    "rejected", "failed"]
FINAL: frozenset[str] = frozenset({"done", "not_run", "timed_out", "cancelled", "rejected",
                                   "failed"})


class JobState(Contract):
    """What a caller sees of a job. ``done`` has a report, which may pass or fail (a model
    failure). Every other final state has no report and says why in ``diagnostics``:

    - not_run: the runner or its hardware is not available here (JOB_HARDWARE_UNAVAILABLE);
    - timed_out: the worker took longer than timeout_s and was stopped (JOB_TIMEOUT);
    - cancelled: the caller stopped it (JOB_CANCELLED);
    - rejected: the request or the worker's answer was refused (JOB_INPUT_REJECTED,
      JOB_RESULT_MISMATCH, JOB_REMOTE_NOT_APPROVED, JOB_EVIDENCE_TOO_LARGE);
    - failed: the infrastructure broke, after the allowed retries (JOB_INFRASTRUCTURE_ERROR).
    """

    job_id: str
    runner: str
    status: JobStatus
    artifact_digest: str
    level: str
    attempts: int = 0
    report: VerificationReport | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    evidence: str | None = Field(default=None, description="Where the report is kept, outside "
                                 "the artifact")
    late_results_discarded: int = 0


class RunnerInfo(Contract):
    """A runner as get_capabilities and list_runners show it, from a probe that starts nothing."""

    id: str
    kind: Literal["local", "container", "external"]
    available: bool
    capabilities: tuple[str, ...]
    runtime: str | None = None
    remote: bool = False
    needs_approval: bool = Field(default=False, description="Each artifact must be approved "
                                 "for this runner before any file is sent")
    cost: str | None = Field(default=None, description="Estimated cost of a job, when known")
    missing: tuple[Diagnostic, ...] = ()
