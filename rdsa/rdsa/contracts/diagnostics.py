"""One shape for every problem RDSA reports, and the status of one check (#236).

A diagnostic says what is wrong, where (a field path, a link, a file), what was expected and what
was found, in which unit, on what evidence, and what to do next. The same objects go to MCP, the
HTTP API, the CLI and test reports, so a code means the same thing everywhere.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Severity = Literal["error", "warning", "info"]
# pass: checked and true. fail: checked and false. unknown: looked, but the evidence is not
# enough to say. not_run: not looked at, such as for a runtime that is not installed.
CheckStatus = Literal["pass", "fail", "unknown", "not_run"]
# What an agent can do about it, without reading the message. input: change the request.
# environment: a runtime, tool or file is not there; install it or run elsewhere. artifact: the
# delivered or supplied files are wrong. policy: the workspace or the approvals refuse it.
# internal: a bug of RDSA.
Category = Literal["input", "environment", "artifact", "policy", "internal"]
# The category of a code by its start, where a diagnostic does not name one.
CATEGORIES: tuple[tuple[str, Category], ...] = (
    ("SPEC_", "input"), ("DEFINITION_", "input"), ("DH_", "input"), ("MANIFEST_", "input"),
    ("PART_", "input"), ("TASK_", "input"),
    ("PAYLOAD_", "input"), ("GRIPPER_", "input"), ("ARM_", "input"), ("FRAME_", "input"),
    ("LOCAL_PART_", "input"), ("ARGUMENT_", "input"), ("CLARIFICATION_", "input"),
    ("ATTACHMENT_", "input"),
    ("RUNTIME_", "environment"), ("JOB_", "environment"), ("NETWORK_", "policy"),
    ("TOOL_", "environment"), ("VERIFIER_", "environment"),
    ("WORKSPACE_", "policy"), ("OUTPUT_", "policy"), ("HANDLE_", "policy"),
    ("OPERATION_", "policy"), ("ARCHIVE_", "artifact"), ("XML_", "artifact"),
    ("URDF_", "artifact"), ("MESH_", "artifact"), ("INERTIAL_", "artifact"),
    ("KINEMATIC_", "artifact"), ("JOINT_", "artifact"), ("LINK_", "artifact"),
    ("PACKAGE_", "artifact"), ("ARTIFACT_", "artifact"), ("INVENTORY_", "artifact"),
    ("REPORT_", "input"), ("STAGING_", "environment"), ("INTERNAL_", "internal"),
    ("TARGET_", "input"), ("REVISION_", "input"), ("REPAIR_", "input"), ("RECIPE_", "input"),
    ("REPLAY_", "input"), ("DRAFT_", "input"), ("SCENE_", "input"),
)
CODE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Diagnostic(Contract):
    code: str = Field(description="Stable, such as GRIPPER_PAYLOAD_EXCEEDED")
    severity: Severity = "error"
    message: str = Field(description="One readable sentence")
    # Field of the input, such as instances[1].parent
    path: str | None = Field(default=None)
    # Part, instance, link, joint, file or URI
    entity: str | None = Field(default=None)
    # What the entity is used as, such as collision mesh, visual mesh or inertial
    role: str | None = Field(default=None)
    category: Category | None = Field(default=None, description="Filled in from the code")
    expected: Any = None
    observed: Any = None
    unit: str | None = Field(default=None, description="SI unit, such as kg")
    evidence: str | None = Field(default=None, description="Where observed comes from")
    next_action: str | None = Field(default=None, description="What to do about it")

    @field_validator("code")
    @classmethod
    def _code(cls, value: str) -> str:
        if not CODE.fullmatch(value):
            raise ValueError("a code is UPPER_SNAKE_CASE")
        return value

    @model_validator(mode="after")
    def _category(self) -> Diagnostic:
        if self.category is None:
            found = next((c for start, c in CATEGORIES if self.code.startswith(start)), None)
            if found is not None:
                object.__setattr__(self, "category", found)
        return self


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
