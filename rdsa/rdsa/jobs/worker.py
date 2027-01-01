"""python3 -m rdsa.jobs.worker: one verification job, outside the process that asked for it.

Reads a JobRequest as JSON on stdin and writes one JobResponse as JSON on stdout. Logs and
whatever a verifier or its child processes print go to stderr. The worker runs the same
rdsa.service.artifacts.verify as an in-process verify_artifact, so the two give the same report
for the same bytes. It refuses bytes whose digest is not the one in the request.

``--registry module:function`` names the target registry (default
rdsa.targets.builtin:default_registry); it is set by whoever configures the runner, never by a
request.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import signal
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from .contract import JobRequest, JobResponse

DEFAULT_REGISTRY = "rdsa.targets.builtin:default_registry"


def load_registry(name: str) -> Any:
    module, _, function = name.partition(":")
    return getattr(importlib.import_module(module), function or "default_registry")()


def run(request: JobRequest, registry: Any, stop: threading.Event | None = None) -> JobResponse:
    """The job, in this process: what the worker answers."""
    from rdsa.contracts.evidence import identify, producer
    from rdsa.service.artifacts import Artifact, verify

    def refuse(code: str, message: str, **extra: Any) -> JobResponse:
        return JobResponse(job_id=request.job_id, artifact_digest=request.artifact_digest,
                           error=Diagnostic(code=code, message=message, **extra),
                           worker=worker_info())

    path = Path(request.artifact_path)
    if path.is_symlink() or not path.exists():
        return refuse("JOB_INPUT_REJECTED", "the artifact is not at the given path",
                      entity=request.artifact_path)
    try:
        target = registry.get(request.target)
        options = registry.options(target.id, request.options)
        identity = identify(path)
        if identity.digest != request.artifact_digest:
            return refuse("JOB_INPUT_REJECTED", "the bytes here are not the ones the job names",
                          expected=request.artifact_digest, observed=identity.digest)
        made_by = producer(target.id, getattr(options, "ros_distro", None)
                           or target.target_version, target.version,
                           options.model_dump(mode="json"))
        artifact = Artifact(path=path, relative=path.name, target=target.id, options=options,
                            made_by=made_by, identity=identity,
                            model_revision=request.model_revision,
                            recipe_sha256=request.recipe_sha256,
                            assets_sha256=request.assets_sha256, request=request.job_id)
        found = verify(registry, artifact, request.level, request.resources.network,
                       stop or threading.Event())
    except DiagnosticError as error:
        first = error.diagnostics[0]
        if first.code == "JOB_CANCELLED":
            return refuse("JOB_CANCELLED", first.message)
        return refuse("JOB_INPUT_REJECTED", f"{first.code}: {first.message}",
                      entity=first.entity, observed=first.code)
    return JobResponse(job_id=request.job_id, artifact_digest=request.artifact_digest,
                       report=found, worker=worker_info())


def worker_info() -> dict[str, str | None]:
    from rdsa.operations import VERSION

    return {"name": "rdsa.jobs.worker", "version": VERSION,
            "python": platform.python_version(), "ros_distro": os.environ.get("ROS_DISTRO")}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rdsa-job-worker",
                                     description="Run one RDSA verification job.")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY)
    options = parser.parse_args(argv)
    # The answer goes to the real stdout; prints of verifiers and their child processes go to
    # stderr, through descriptor 1 as well.
    sys.stdout.flush()
    real = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    text = sys.stdin.read()
    try:
        request = JobRequest.model_validate_json(text)
    except ValidationError as error:
        try:
            job = json.loads(text)
        except ValueError:
            job = {}
        job = job if isinstance(job, dict) else {}
        answer: dict[str, Any] = {
            "protocol": "rdsa.job/1", "job_id": str(job.get("job_id", "")),
            "artifact_digest": str(job.get("artifact_digest", "")),
            "error": Diagnostic(code="JOB_INPUT_REJECTED",
                                message=f"not a job request: {str(error)[:300]}"
                                ).model_dump(mode="json")}
        real.write(json.dumps(answer))
        real.flush()
        return 2
    response = run(request, load_registry(options.registry), stop)
    real.write(response.model_dump_json(by_alias=True))
    real.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
