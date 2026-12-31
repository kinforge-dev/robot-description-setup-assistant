"""Where a job runs: a local subprocess (the default), a container, or an external runner (#269).

A runner's ``probe()`` says whether it could run a job here, and with what, without starting
anything. ``run(request, stop)`` runs one attempt and returns the worker's raw answer as bytes;
it raises JobFailure for what went wrong around the worker. Each runner stops its worker when
``stop`` is set or the job's time is up, and removes what it made.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from rdsa.contracts.diagnostics import Diagnostic

from .contract import MAX_RESPONSE_BYTES, JobRequest, RunnerInfo

POLL_S = 0.05
KILL_GRACE_S = 2.0  # between SIGTERM and SIGKILL


class JobFailure(Exception):
    """An attempt that gave no answer. ``code`` is one of JOB_TIMEOUT, JOB_CANCELLED,
    JOB_INFRASTRUCTURE_ERROR, JOB_EVIDENCE_TOO_LARGE, JOB_HARDWARE_UNAVAILABLE."""

    def __init__(self, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.diagnostic = Diagnostic(code=code, message=message, **extra)

    @property
    def code(self) -> str:
        return self.diagnostic.code


class Runner(Protocol):
    id: str
    kind: str
    remote: bool

    def probe(self) -> RunnerInfo: ...

    def run(self, request: JobRequest, stop: threading.Event) -> bytes: ...


def run_process(command: Sequence[str], stdin: bytes, timeout_s: float, stop: threading.Event,
                env: dict[str, str] | None = None, cwd: str | None = None,
                on_stop: Callable[[], None] | None = None) -> bytes:
    """A worker process with its own process group, its stdout read up to MAX_RESPONSE_BYTES,
    and the whole group stopped on a cancel or at the timeout."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            process = subprocess.Popen(list(command), stdin=subprocess.PIPE, stdout=out,
                                       stderr=err, env=env, cwd=cwd, start_new_session=True)
        except OSError as error:
            raise JobFailure("JOB_INFRASTRUCTURE_ERROR", f"the worker did not start: {error}",
                             entity=command[0]) from error
        try:
            assert process.stdin is not None
            try:
                process.stdin.write(stdin)
                process.stdin.close()
            except BrokenPipeError:
                pass
            end = time.monotonic() + timeout_s
            while process.poll() is None:
                if stop.is_set():
                    raise JobFailure("JOB_CANCELLED", "the job was cancelled; its worker was "
                                     "stopped")
                if time.monotonic() > end:
                    raise JobFailure("JOB_TIMEOUT", f"the worker took longer than {timeout_s:g}"
                                     " s and was stopped", expected=timeout_s, unit="s")
                time.sleep(POLL_S)
        finally:
            if process.poll() is None:
                _stop_group(process)
                if on_stop is not None:
                    on_stop()
        out.seek(0)
        answer = out.read(MAX_RESPONSE_BYTES + 1)
        if len(answer) > MAX_RESPONSE_BYTES:
            raise JobFailure("JOB_EVIDENCE_TOO_LARGE", "the worker answered with more than "
                             f"{MAX_RESPONSE_BYTES} bytes; nothing of it is kept",
                             expected=MAX_RESPONSE_BYTES, unit="B")
        if process.returncode not in (0, 2) or not answer.strip():
            err.seek(0)
            tail = err.read()[-500:].decode(errors="replace")
            raise JobFailure("JOB_INFRASTRUCTURE_ERROR", f"the worker exited with "
                             f"{process.returncode} and no answer: {tail}",
                             observed=process.returncode)
        return answer


def _stop_group(process: subprocess.Popen) -> None:
    for sig, wait in ((signal.SIGTERM, KILL_GRACE_S), (signal.SIGKILL, KILL_GRACE_S)):
        try:
            os.killpg(process.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(wait)
            return
        except subprocess.TimeoutExpired:
            continue


@dataclass
class LocalRunner:
    """The default: python3 -m rdsa.jobs.worker on this machine, on the CPU."""

    id: str = "local"
    registry: str = "rdsa.targets.builtin:default_registry"
    python: str = sys.executable
    env: dict[str, str] | None = None
    kind: str = "local"
    remote: bool = False
    capabilities: tuple[str, ...] = ("cpu",)

    def probe(self) -> RunnerInfo:
        return RunnerInfo(id=self.id, kind="local", available=True,
                          capabilities=self.capabilities,
                          runtime=f"python {sys.version.split()[0]}", cost="local CPU time")

    def command(self) -> list[str]:
        return [self.python, "-m", "rdsa.jobs.worker", "--registry", self.registry]

    def run(self, request: JobRequest, stop: threading.Event) -> bytes:
        return run_process(self.command(), request.model_dump_json().encode(),
                           request.timeout_s, stop, env=self.env)


@dataclass
class ContainerRunner:
    """The worker in a container of ``image``, with the artifact mounted read-only, no network
    unless the job asks for it, and the job's CPU and memory limits. Off until an image is
    configured. ``gpu``: the image and host can run GPU jobs (docker --gpus all)."""

    image: str | None = None
    id: str = "container"
    engine: str = "docker"
    gpu: bool = False
    runtime: str | None = None
    cost: str | None = None
    kind: str = "container"
    remote: bool = False
    which: Callable[[str], str | None] = field(default=shutil.which)

    @property
    def capabilities(self) -> tuple[str, ...]:
        return ("cpu", "gpu") if self.gpu else ("cpu",)

    def probe(self) -> RunnerInfo:
        missing = []
        if not self.image:
            missing.append(Diagnostic(code="JOB_RUNNER_NOT_CONFIGURED", category="environment",
                                      message="no container image is configured",
                                      next_action="Configure an image for this runner."))
        if self.which(self.engine) is None:
            missing.append(Diagnostic(code="RUNTIME_CONTAINER_UNAVAILABLE",
                                      category="environment",
                                      message=f"{self.engine} is not on the PATH",
                                      next_action=f"Install {self.engine}, or use the local "
                                                  "runner."))
        return RunnerInfo(id=self.id, kind="container", available=not missing,
                          capabilities=self.capabilities, runtime=self.runtime or self.image,
                          cost=self.cost, missing=tuple(missing))

    def command(self, request: JobRequest, name: str) -> list[str]:
        assert self.image
        source = Path(request.artifact_path)
        inside = f"/job/{source.name}"
        command = [self.engine, "run", "--rm", "-i", "--name", name,
                   "--network", "bridge" if request.resources.network else "none",
                   "--cpus", f"{request.resources.cpus:g}",
                   "--memory", f"{request.resources.memory_mb}m",
                   "--read-only", "--tmpfs", "/tmp",
                   "--mount", f"type=bind,source={source},target={inside},readonly"]
        if request.resources.gpu:
            command += ["--gpus", "all"]
        return [*command, self.image, "python3", "-m", "rdsa.jobs.worker"]

    def run(self, request: JobRequest, stop: threading.Event) -> bytes:
        name = f"rdsa-{request.job_id}"
        inside = request.model_copy(update={
            "artifact_path": f"/job/{Path(request.artifact_path).name}"})

        def remove() -> None:  # the client was stopped; the container may still run
            subprocess.run([self.engine, "rm", "-f", name], capture_output=True, check=False,
                           timeout=30)
        return run_process(self.command(request, name), inside.model_dump_json().encode(),
                           request.timeout_s, stop, on_stop=remove)


Send = Callable[[str, bytes, bytes, float, threading.Event], bytes]


@dataclass
class ExternalRunner:
    """A runner elsewhere, such as a GPU machine for Isaac Sim (#256, #259), reached by
    ``send(endpoint, request_json, bundle, timeout_s, stop)``. It only exists once someone
    configures it, and the JobManager sends it nothing for an artifact that was not approved
    for it. The bundle holds the artifact's files only (a ZIP), made after the approval."""

    id: str
    endpoint: str
    send: Send
    capabilities: tuple[str, ...] = ("cpu", "gpu")
    runtime: str | None = None
    cost: str | None = None
    kind: str = "external"
    remote: bool = True
    max_bundle_bytes: int = 512 * 1024 * 1024

    def probe(self) -> RunnerInfo:
        return RunnerInfo(id=self.id, kind="external", available=True,
                          capabilities=self.capabilities, runtime=self.runtime, remote=True,
                          needs_approval=True, cost=self.cost)

    def run(self, request: JobRequest, stop: threading.Event) -> bytes:
        bundle = zip_folder(Path(request.artifact_path), self.max_bundle_bytes)
        remote = request.model_copy(update={"artifact_path": "bundle.zip"})
        try:
            return self.send(self.endpoint, remote.model_dump_json().encode(), bundle,
                             request.timeout_s, stop)
        except JobFailure:
            raise
        except TimeoutError as error:
            raise JobFailure("JOB_TIMEOUT", f"the runner did not answer in time: {error}"
                             ) from error
        except Exception as error:
            raise JobFailure("JOB_INFRASTRUCTURE_ERROR",
                             f"{type(error).__name__}: {str(error)[:300]}",
                             entity=self.id) from error


def zip_folder(path: Path, limit: int) -> bytes:
    """The artifact's regular files, by relative path, and nothing else."""
    import io
    import zipfile

    buffer = io.BytesIO()
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file()
                                                 and not p.is_symlink())
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            archive.write(file, file.name if path.is_file() else file.relative_to(path)
                          .as_posix())
            if buffer.tell() > limit:
                raise JobFailure("JOB_INPUT_REJECTED", f"the artifact is larger than the "
                                 f"{limit} bytes this runner accepts", expected=limit,
                                 unit="B")
    return buffer.getvalue()
