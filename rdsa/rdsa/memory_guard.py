"""One memory-heavy step in a worker process under a memory budget (#333).

Decoding meshes is the step of RDSA that grows with its input. Run in the service's own
process, a folder larger than the memory there is stopped by the kernel, which kills the whole
service: every open draft and job with it, and the caller gets no answer. Run here, the step is
a forked child. The parent watches it and stops it when:

- its resident memory grows past the budget (Linux: /proc/<pid>/statm, every 20 ms, less what
  it shared with the service when it was forked), or it dies
  by the kernel's out-of-memory kill, or raises MemoryError: it raises MEMORY_LIMIT_REACHED
  naming the file it was reading, with a recovery action, and nothing was written. A caller
  can run the step again without that file (rdsa.operations.authoring.inspect_geometry does);
- the run is cancelled (rdsa.cancel): the child is killed at once, which frees what it held.

The budget is RDSA_MEMORY_LIMIT_MB if set, else what the control group allows this process
(cgroup v2 memory.max, or v1 memory.limit_in_bytes) less what the service already holds and a
headroom, else none: with no limit known, the step still runs in a child, so an out-of-memory
kill takes the child and not the service. Where fork is not available (macOS, Windows) the step
runs in process as before.
"""
from __future__ import annotations

import multiprocessing
import os
import resource
import signal
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from rdsa.cancel import stop_requested
from rdsa.workspace.errors import WorkspaceError

R = TypeVar("R")
POLL_S = 0.02
HEADROOM = 128 * 1024 * 1024  # bytes left for the service itself under a control group
FLOOR = 64 * 1024 * 1024  # the smallest budget given to a step
CGROUP_FILES = (Path("/sys/fs/cgroup/memory.max"),
                Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"))
UNLIMITED = 1 << 60  # cgroup v1 writes a huge number for "no limit"


def cgroup_limit() -> int | None:
    """The memory limit of this process's control group, in bytes, or None."""
    for path in CGROUP_FILES:
        try:
            text = path.read_text().strip()
        except OSError:
            continue
        if text and text != "max" and text.isdigit() and int(text) < UNLIMITED:
            return int(text)
    return None


def own_rss() -> int:
    """Resident memory of this process now, in bytes (peak where /proc is missing)."""
    try:
        return _statm(os.getpid())
    except OSError:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024


def budget() -> int | None:
    """The bytes a step may hold, or None when no limit is known."""
    given = os.environ.get("RDSA_MEMORY_LIMIT_MB")
    if given:
        return max(int(float(given) * 1024 * 1024), FLOOR)
    limit = cgroup_limit()
    if limit is None:
        return None
    return max(limit - own_rss() - HEADROOM, FLOOR)


def _statm(pid: int) -> int:
    with open(f"/proc/{pid}/statm") as stream:
        return int(stream.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")


def available() -> bool:
    return sys.platform.startswith("linux") and "fork" in multiprocessing.get_all_start_methods()


def _child(work: Callable[[Callable[[str], None]], Any], pipe: Any) -> None:
    def progress(path: str) -> None:
        pipe.send(("at", path))

    try:
        result = work(progress)
    except MemoryError:
        pipe.send(("memory", None))
        os._exit(3)
    except BaseException as error:  # handed back to the parent and raised there
        try:
            pipe.send(("error", error))
        except Exception:  # an exception that cannot be pickled
            pipe.send(("failed", "".join(traceback.format_exception(error))[-2000:]))
        os._exit(2)
    pipe.send(("ok", result))
    os._exit(0)


def memory_error(what: str, at: str | None, limit: int | None, peak: int) -> WorkspaceError:
    size = f"{limit / 2**20:.0f} MB" if limit else "the memory this computer has"
    where = f" while reading {at}" if at else ""
    return WorkspaceError(
        "MEMORY_LIMIT_REACHED",
        f"{what} needed more than {size}{where}, so it was stopped. Nothing was written, and "
        "open drafts and the service are unchanged.",
        category="environment", entity=at or what, unit="byte", expected=limit,
        observed=peak or None, next_action=(
            f"Simplify {at or 'the largest mesh'} (fewer triangles), split the folder, or give "
            "RDSA more memory: RDSA_MEMORY_LIMIT_MB, or the container's limit."))


def run(work: Callable[[Callable[[str], None]], R], *, what: str, limit: int | None = None
        ) -> R:
    """work(progress) in a watched child; its result, or its exception raised here."""
    if not available():
        return work(lambda _path: None)
    limit = limit if limit is not None else budget()
    context = multiprocessing.get_context("fork")
    parent_end, child_end = context.Pipe(duplex=False)
    process = context.Process(target=_child, args=(work, child_end), daemon=True)
    process.start()
    child_end.close()
    at: str | None = None
    peak = 0  # growth of the child's resident memory since the fork
    shared = own_rss()
    stop = stop_requested()
    try:
        while True:
            while parent_end.poll(POLL_S if process.is_alive() else 0):
                try:
                    kind, value = parent_end.recv()
                except EOFError:
                    break
                if kind == "at":
                    at = value
                elif kind == "ok":
                    return value  # type: ignore[no-any-return]
                elif kind == "error":
                    raise value
                elif kind == "memory":
                    raise memory_error(what, at, limit, peak)
                else:
                    raise RuntimeError(f"{what} failed in its worker: {value}")
            if not process.is_alive():
                process.join()
                if process.exitcode is not None and process.exitcode < 0:
                    # A signal: the kernel's out-of-memory kill is SIGKILL.
                    raise memory_error(what, at, limit, peak) \
                        if process.exitcode == -signal.SIGKILL else RuntimeError(
                            f"{what} stopped by signal {-process.exitcode}")
                raise RuntimeError(f"{what} ended without an answer "
                                   f"(exit code {process.exitcode})")
            if stop.is_set():
                raise WorkspaceError("JOB_CANCELLED", f"{what} was cancelled", entity=at or what,
                                     next_action="Start it again when you are ready.")
            try:
                peak = max(peak, _statm(process.pid) - shared)  # type: ignore[arg-type]
            except OSError:
                continue
            if limit is not None and peak > limit:
                raise memory_error(what, at, limit, peak)
    finally:
        if process.is_alive():
            process.kill()
        process.join(timeout=5)
        parent_end.close()
