"""Run only declared operations, with typed arguments, a time limit and bounded logs.

There is no general shell. An Operation names a fixed program and turns validated arguments
into its argument list; nothing reaches a shell, and no text of a package, the catalog or a log
becomes an argument unless an operation's own parameter type accepted it. The default policy
allows nothing, so reading and inspecting can never start a process by mistake.

Each job runs in its own process group, in a folder under the output root, with a small
environment. When it times out or is cancelled, or when it ends and left children behind, the
whole group is killed. Every attempt, allowed or refused, is recorded in Runner.invocations.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import CheckStatus, Diagnostic
from rdsa.workspace.errors import WorkspaceError, diagnostic
from rdsa.workspace.limits import Limits
from rdsa.workspace.roots import Workspace, relative_parts

IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{0,127}")
# Passed on from the environment of RDSA when set. ROS needs the AMENT/COLCON ones.
ENVIRONMENT = ("PATH", "LANG", "LC_ALL", "AMENT_PREFIX_PATH", "CMAKE_PREFIX_PATH",
               "COLCON_PREFIX_PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "ROS_DISTRO",
               "ROS_VERSION", "ROS_PYTHON_VERSION")


@dataclass(frozen=True)
class Param:
    """kind: identifier (such as a package name), integer, choice or path (relative, in the job
    folder)."""

    kind: str
    choices: tuple[str, ...] = ()
    minimum: int = 0
    maximum: int = 1 << 31

    def check(self, name: str, value: Any, folder: Path) -> Any:
        def bad(why: str) -> WorkspaceError:
            return WorkspaceError("ARGUMENT_INVALID", f"argument {name} {why}", entity=name,
                                  observed=str(value)[:100], next_action="Fix the argument.")
        if self.kind == "identifier":
            if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
                raise bad("is not a plain name")
            return value
        if self.kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise bad("is not a whole number")
            if not self.minimum <= value <= self.maximum:
                raise bad(f"is outside {self.minimum}..{self.maximum}")
            return value
        if self.kind == "choice":
            if value not in self.choices:
                raise bad(f"is not one of {', '.join(self.choices)}")
            return value
        if self.kind == "path":
            parts = relative_parts(value, f"argument {name}")
            return str(folder.joinpath(*parts))
        raise ValueError(f"parameter kind {self.kind}")


@dataclass(frozen=True)
class Operation:
    """A reviewed command. argv gets the checked arguments and returns the full argument list."""

    id: str
    params: Mapping[str, Param]
    argv: Callable[[Mapping[str, Any]], list[str]]
    timeout_s: float | None = None
    needs_network: bool = False
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionPolicy:
    """Which operations may run. The default allows none: read only."""

    allowed: frozenset[str] = frozenset()
    allow_network: bool = False

    @classmethod
    def read_only(cls) -> ExecutionPolicy:
        return cls()


@dataclass(frozen=True)
class JobResult:
    operation: str
    status: CheckStatus  # pass, or fail for a nonzero exit, a time-out or a cancellation
    returncode: int | None
    log: str  # with the roots of this computer replaced by <input> and <output>
    log_dropped_bytes: int
    seconds: float
    diagnostics: tuple[Diagnostic, ...] = ()


@dataclass(frozen=True)
class Invocation:
    operation: str
    arguments: Mapping[str, Any]
    allowed: bool
    argv: tuple[str, ...] = ()


class _Log:
    """The first and last half of max bytes of a stream, and how many were dropped between."""

    def __init__(self, maximum: int) -> None:
        self.half = maximum // 2
        self.head = bytearray()
        self.tail = bytearray()
        self.dropped = 0

    def add(self, block: bytes) -> None:
        room = self.half - len(self.head)
        if room > 0:
            self.head += block[:room]
            block = block[room:]
        self.tail += block
        if len(self.tail) > self.half:
            self.dropped += len(self.tail) - self.half
            del self.tail[:len(self.tail) - self.half]

    def text(self) -> str:
        middle = f"\n[... {self.dropped} bytes left out ...]\n" if self.dropped else ""
        return (bytes(self.head).decode(errors="replace") + middle
                + bytes(self.tail).decode(errors="replace"))


class Runner:
    def __init__(self, workspace: Workspace, operations: Mapping[str, Operation],
                 policy: ExecutionPolicy | None = None, limits: Limits | None = None) -> None:
        self.workspace = workspace
        self.operations = dict(operations)
        self.policy = policy or ExecutionPolicy.read_only()
        self.limits = limits or workspace.limits
        self.invocations: list[Invocation] = []

    def run(self, operation_id: str, arguments: Mapping[str, Any], folder: Path,
            cancel: threading.Event | None = None) -> JobResult:
        """Run in folder, which must be a staging folder under the output root."""
        operation = self.operations.get(operation_id)
        refusal = None
        if operation is None:
            refusal = WorkspaceError("OPERATION_UNKNOWN", "no such operation", entity=operation_id,
                                     next_action="Use an operation that get_capabilities lists.")
        elif operation_id not in self.policy.allowed:
            refusal = WorkspaceError("OPERATION_NOT_ALLOWED", "this operation is not allowed "
                                     "here", entity=operation_id,
                                     next_action="Ask the user to allow it for this workspace.")
        elif operation.needs_network and not self.policy.allow_network:
            refusal = WorkspaceError("NETWORK_NOT_ALLOWED", "this operation needs the network, "
                                     "which is not allowed here", entity=operation_id,
                                     next_action="Ask the user to allow network access, or "
                                                 "provide the sources locally.")
        real = folder.resolve()
        if refusal is None and (self.workspace.output_root / ".rdsa-staging") not in real.parents:
            refusal = WorkspaceError("WORKSPACE_OUTSIDE_ROOT", "a job runs only in a staging "
                                     "folder", next_action="Report this as a bug.")
        if refusal is None:
            assert operation is not None
            unknown = set(arguments) - set(operation.params)
            missing = set(operation.params) - set(arguments)
            if unknown or missing:
                refusal = WorkspaceError("ARGUMENT_INVALID", "unknown or missing arguments",
                                         expected=sorted(operation.params),
                                         observed=sorted(arguments),
                                         next_action="Give exactly the declared arguments.")
        if refusal is None:
            assert operation is not None
            try:
                checked = {name: param.check(name, arguments[name], real)
                           for name, param in operation.params.items()}
            except WorkspaceError as error:
                refusal = error
        if refusal is not None:
            self.invocations.append(Invocation(operation_id, dict(arguments), False))
            raise refusal
        assert operation is not None
        argv = [str(part) for part in operation.argv(checked)]
        self.invocations.append(Invocation(operation_id, dict(arguments), True, tuple(argv)))
        timeout = operation.timeout_s or self.limits.job_timeout_s
        return self._execute(operation, argv, real, timeout, cancel)

    def _environment(self, operation: Operation, folder: Path) -> dict[str, str]:
        environment = {name: os.environ[name] for name in ENVIRONMENT if name in os.environ}
        environment.update(HOME=str(folder), TMPDIR=str(folder), ROS_LOCALHOST_ONLY="1",
                           ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST", PYTHONDONTWRITEBYTECODE="1")
        environment.update(operation.environment)
        return environment

    def _execute(self, operation: Operation, argv: list[str], folder: Path, timeout: float,
                 cancel: threading.Event | None) -> JobResult:
        log = _Log(self.limits.max_log_bytes)
        start = time.monotonic()
        try:
            process = subprocess.Popen(argv, cwd=folder, env=self._environment(operation, folder),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        except OSError as error:
            return self._result(operation, "fail", None, log, start, diagnostic(
                "RUNTIME_UNAVAILABLE", f"the program could not start: "
                f"{os.strerror(error.errno) if error.errno else error}", entity=argv[0],
                next_action="Install the program, or run without this check."))
        assert process.stdout is not None
        stream = process.stdout

        def read() -> None:
            while block := os.read(stream.fileno(), 1 << 14):
                log.add(block)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        stopped = None
        while process.poll() is None:
            if time.monotonic() - start > timeout:
                stopped = "JOB_TIMEOUT"
            elif cancel is not None and cancel.is_set():
                stopped = "JOB_CANCELLED"
            if stopped:
                self._kill(process.pid, process)
                break
            time.sleep(0.02)
        self._kill(process.pid, None)  # children it left behind
        process.wait()
        reader.join(timeout=5)
        process.stdout.close()
        if stopped:
            return self._result(operation, "fail", process.returncode, log, start, diagnostic(
                stopped, message="the job took too long and was stopped"
                if stopped == "JOB_TIMEOUT" else "the job was cancelled",
                entity=operation.id, expected=timeout if stopped == "JOB_TIMEOUT" else None,
                unit="s" if stopped == "JOB_TIMEOUT" else None,
                next_action="Nothing was published. Run it again, with a longer time limit "
                            "if it needs one."))
        if process.returncode != 0:
            return self._result(operation, "fail", process.returncode, log, start, diagnostic(
                "JOB_FAILED", message=f"the job ended with exit code {process.returncode}",
                entity=operation.id, observed=process.returncode,
                next_action="Read the log of the job."))
        return self._result(operation, "pass", 0, log, start)

    @staticmethod
    def _kill(group: int, process: subprocess.Popen[bytes] | None) -> None:
        """SIGTERM to the whole group, a moment to end, then SIGKILL to what is left."""
        try:
            os.killpg(group, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        if process is not None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        else:
            time.sleep(0.1)
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def _result(self, operation: Operation, status: CheckStatus, returncode: int | None,
                log: _Log, start: float, diagnostic: Diagnostic | None = None) -> JobResult:
        text = log.text()
        for root, label in ((self.workspace.output_root, "<output>"),
                            (self.workspace.input_root, "<input>")):
            text = text.replace(str(root), label)
        return JobResult(operation.id, status, returncode, text, log.dropped,
                         round(time.monotonic() - start, 3),
                         (diagnostic,) if diagnostic else ())
