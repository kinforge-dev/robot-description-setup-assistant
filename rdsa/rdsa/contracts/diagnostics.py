"""One shape for every problem RDSA reports, and the status of one check (#236).

A diagnostic says what is wrong, where (a field path, a link, a file), what was expected and what
was found, in which unit, on what evidence, and what to do next. The same objects go to MCP, the
HTTP API, the CLI and test reports, so a code means the same thing everywhere.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["error", "warning", "info"]
# pass: checked and true. fail: checked and false. unknown: looked, but the evidence is not
# enough to say. not_run: not looked at, such as for a runtime that is not installed.
CheckStatus = Literal["pass", "fail", "unknown", "not_run"]
CODE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Diagnostic(Contract):
    code: str = Field(description="Stable, such as GRIPPER_PAYLOAD_EXCEEDED")
    severity: Severity = "error"
    message: str = Field(description="One readable sentence")
    path: str | None = Field(None, description="Field of the input, such as instances[1].parent")
    entity: str | None = Field(None, description="Part, instance, link, joint, file or URI")
    expected: Any = None
    observed: Any = None
    unit: str | None = Field(None, description="SI unit of expected and observed, such as kg")
    evidence: str | None = Field(None, description="Where the observed value comes from")
    next_action: str | None = Field(None, description="What the user or agent can do about it")

    @field_validator("code")
    @classmethod
    def _code(cls, value: str) -> str:
        if not CODE.fullmatch(value):
            raise ValueError("a code is UPPER_SNAKE_CASE")
        return value


class Check(Contract):
    """The outcome of one named check."""

    id: str
    status: CheckStatus
    required: bool = True
    summary: str = ""
    diagnostics: tuple[Diagnostic, ...] = ()


class DiagnosticError(ValueError):
    """Raised with the diagnostics that stop an operation. str() is the first message."""

    def __init__(self, diagnostics: list[Diagnostic] | tuple[Diagnostic, ...]) -> None:
        self.diagnostics = tuple(diagnostics)
        super().__init__("; ".join(f"{d.code}: {d.message}" for d in self.diagnostics))


def errors(diagnostics: list[Diagnostic] | tuple[Diagnostic, ...]) -> list[Diagnostic]:
    return [d for d in diagnostics if d.severity == "error"]


def overall(checks: list[Check] | tuple[Check, ...]) -> CheckStatus:
    """Of a scope: pass only if every required check passed. A failure wins over unknown,
    unknown over not_run. Checks that are not required never decide it."""
    required = [c.status for c in checks if c.required]
    for status in ("fail", "unknown", "not_run"):
        if status in required:
            return status  # type: ignore[return-value]
    return "pass"
