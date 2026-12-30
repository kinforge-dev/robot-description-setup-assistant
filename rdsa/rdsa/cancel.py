"""Stopping slow work when its caller gives up, without any transport in the way.

An adapter (the MCP server, a CLI, a CI job) runs slow work with ``run_with_stop(event, work)``
and sets the event when the caller cancels or disconnects. The work, however deep, calls
``stop_requested()`` and waits on it or polls it, and stops what it started (a child process, a
staging folder) once it is set. Outside such a run the event is never set.
"""
from __future__ import annotations

import contextvars
import threading
from collections.abc import Callable
from typing import TypeVar

R = TypeVar("R")
_stop: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "rdsa_stop", default=None)


def stop_requested() -> threading.Event:
    """The current run's stop event; a fresh event that is never set outside a run."""
    return _stop.get() or threading.Event()


def run_with_stop(stop: threading.Event, work: Callable[[], R]) -> R:
    token = _stop.set(stop)
    try:
        return work()
    finally:
        _stop.reset(token)
