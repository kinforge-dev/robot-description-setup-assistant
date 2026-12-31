"""RDSA's operations, without any transport (#467, docs/decisions/0003-shared-engineering-core.md).

An operation is a typed descriptor: a name, a title, a description, the input and result
models, whether it writes, whether it is slow, and the function that runs it. ``call`` is what
every interface answers for one set of arguments: the MCP server, the Python API, the CLI and
the tests. Each interface only turns the answer into its own form.

Every answer has the same envelope: a ``status``, a one-line ``summary``, the ``diagnostics``
and the operation's own ``result``:

- ``ok``: done; ``result`` holds the answer.
- ``needs_input``: the request is ambiguous; ``needs`` names the one field to give next and why.
  Not a failure: nothing was refused.
- ``blocked``: the request is understood and refused, such as a gripper too weak for the
  workpiece; the diagnostics say why and what to do. No artifact was made.
- ``error``: the arguments are wrong, a runtime is missing or RDSA broke.

Each group of operations has a module here; ``operations()`` loads them all, in the order of
the tool list (rdsa.operations.everything). ``rdsa.mcp.tools``, their home before, keeps every
old name as the same object (``Tool``, ``TOOLS``, ``Context``).
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

log = logging.getLogger("rdsa.mcp")  # the logger name callers already filter on
VERSION = "0.1.0"  # of the operations: one whose answer changes meaning gets a new version
SUMMARY = 300  # characters of a summary at most
Status = Literal["ok", "needs_input", "blocked", "error"]
T = TypeVar("T")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Needs(Model):
    field: str  # the field of the input to give next, such as task.workpiece_mass_kg
    question: str
    options: list[str] = Field(default_factory=list)


class Envelope(Model, Generic[T]):
    status: Status
    summary: str
    diagnostics: list[Diagnostic] = Field(default_factory=list)
    needs: Needs | None = None
    result: T | None = None
    _png: bytes | None = PrivateAttr(default=None)  # sent as image content, not in result


@dataclass
class Operation:
    name: str
    title: str
    description: str
    input: type[BaseModel]
    output: type[BaseModel]  # the result inside the envelope
    run: Callable[[Any, Any], Envelope]  # (the session's context, the validated input)
    read_only: bool = True
    slow: bool = False  # runs in a worker thread and can be cancelled


OPERATIONS: dict[str, Operation] = {}


def register(operation: Operation) -> Operation:
    if operation.name in OPERATIONS:
        raise ValueError(f"the tool {operation.name} is registered already")
    OPERATIONS[operation.name] = operation
    return operation


def operations() -> dict[str, Operation]:
    """Every operation, by name, in the order they were registered."""
    from rdsa.operations.everything import load

    load()
    return OPERATIONS


def short(text: str) -> str:
    return text if len(text) <= SUMMARY else text[: SUMMARY - 1] + "…"


def failure(status: str, diagnostics: Sequence[Diagnostic]) -> Envelope:
    first = diagnostics[0] if diagnostics else None
    return Envelope(status=status,  # type: ignore[arg-type]
                    summary=short(f"{first.code}: {first.message}" if first else status),
                    diagnostics=list(diagnostics))


def call(context: Any, operation: Operation, arguments: dict[str, Any] | None) -> Envelope:
    """One call, without any transport: what every adapter answers for these arguments."""
    try:
        args = operation.input.model_validate(arguments or {})
    except ValidationError as error:
        return failure("error", [Diagnostic(
            code="ARGUMENT_INVALID", path=".".join(map(str, item["loc"])) or None,
            message=item["msg"], observed=item.get("input") if isinstance(
                item.get("input"), (str, int, float, bool)) else None,
            next_action="Correct the argument; tools/list has the schema.")
            for item in error.errors()])
    try:
        return operation.run(context, args)
    except DiagnosticError as error:
        blocked = any(d.category in ("input", "policy") for d in error.diagnostics)
        return failure("blocked" if blocked else "error", error.diagnostics)
    except Exception as error:
        log.exception("the tool %s broke", operation.name)
        return failure("error", [Diagnostic(
            code="INTERNAL_TOOL_ERROR", category="internal", entity=operation.name,
            message=f"{type(error).__name__}: {str(error)[:300]}",
            next_action="Report this; the server keeps running and other calls work.")])
