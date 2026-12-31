"""The result of diagnose(), version 1 (#311)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Category, Check, CheckStatus, Contract, Severity
from rdsa.inspection.report import InputFile, PackageInfo

SCHEMA = "rdsa.doctor/1"
# The order in which a person reads them: can the file be read at all, are its files there, does
# it move right, does it weigh right, and is it ready for the chosen runtime.
Group = Literal["structure", "resources", "kinematics", "physical", "target"]
GROUPS: tuple[Group, ...] = ("structure", "resources", "kinematics", "physical", "target")
# What the exit code of rdsa-doctor says. The numbers are those of the rdsa command (#264).
Outcome = Literal["ok", "verification_failed", "bad_input", "toolchain_unavailable",
                  "needs_input", "internal_error"]
EXIT_CODES: dict[str, int] = {"ok": 0, "verification_failed": 1, "bad_input": 2,
                              "toolchain_unavailable": 3, "needs_input": 6,
                              "internal_error": 70}


class RepairRef(Contract):
    """Which repair of #250 (plan_repair) can address a finding, and what it needs."""

    tool: Literal["plan_repair"] = "plan_repair"
    kind: Literal["set_mesh", "set_inertial"]
    needs: str = Field(description="What the user has to give; nothing is guessed")
    inspection_id: str = Field(description="The id plan_repair gives this finding (dg_...)")


class Finding(Contract):
    id: str = Field(description="dx_...: the same finding of the same files has the same id, "
                    "whichever folder, copy or caller they were read from")
    group: Group
    check: str = Field(description="The check that found it")
    source: str = Field(description="The engine and check, such as inspection/joints")
    code: str
    severity: Severity
    category: Category | None = None
    message: str
    path: str | None = None
    entity: str | None = None
    role: str | None = None
    expected: Any = None
    observed: Any = None
    unit: str | None = None
    evidence: str | None = None
    assumptions: tuple[str, ...] = Field(default=(), description="What the finding rests on")
    next_action: str | None = None
    primary: bool = Field(default=True,
                          description="A probable cause, not a consequence of another")
    caused_by: tuple[str, ...] = Field(default=(), description="Ids of the findings that probably "
                                       "cause this one")
    repair: RepairRef | None = None


class GroupSummary(Contract):
    id: Group
    status: CheckStatus = Field(description="Of the required checks and findings of the group")
    checks: tuple[str, ...] = ()
    errors: int = 0
    warnings: int = 0
    blocked_by: tuple[str, ...] = Field(default=(), description="Ids of the findings that stopped "
                                        "checks of this group from running")


class ProfileRun(Contract):
    """An execution profile that was asked for, and the runtime it found."""

    id: str
    check: str
    status: CheckStatus
    runtime: dict[str, str] = Field(default_factory=dict, description="Name to version")
    scope: str = ""


class FindingChange(Contract):
    id: str
    code: str
    group: Group
    severity: Severity
    entity: str | None = None


class Comparison(Contract):
    """Findings of a baseline (such as the original) against these (such as a staged repair).
    Each side keeps the digest of its own files."""

    baseline: str = Field(description="The path the baseline was read from")
    baseline_digest: str
    baseline_status: CheckStatus
    digest: str
    status: CheckStatus
    resolved: tuple[FindingChange, ...] = ()
    remaining: tuple[FindingChange, ...] = ()
    new: tuple[FindingChange, ...] = ()


class DoctorReport(Contract):
    schema_version: Literal["rdsa.doctor/1"] = "rdsa.doctor/1"
    input: str = Field(description="The path that was asked for")
    status: CheckStatus = Field(description="pass only if every required check passed. A filter "
                                "never changes it")
    outcome: Outcome
    exit_code: int
    summary: str
    entry: str | None = None
    entry_points: tuple[str, ...] = ()
    needs_choice: bool = Field(default=False, description="True if the caller must pick an entry")
    groups: tuple[GroupSummary, ...] = ()
    checks: tuple[Check, ...] = Field(default=(), description="Every check, without its "
                                      "diagnostics, "
                                      "which are in findings")
    findings: tuple[Finding, ...] = Field(default=(),
                                          description="Every finding, primary faults first")
    findings_dropped: int = Field(default=0, description="Findings left out beyond the limit")
    primary: tuple[str, ...] = Field(default=(), description="Ids of the probable primary faults, "
                                     "errors first")
    shown: tuple[str, ...] = Field(default=(), description="Ids that match the filter")
    filter: dict[str, Any] | None = None
    profiles: tuple[ProfileRun, ...] = ()
    packages: tuple[PackageInfo, ...] = ()
    inputs: tuple[InputFile, ...] = Field(default=(),
                                          description="Every file read, with its digest")
    input_digest: str = ""
    tested_scope: str = ""
    not_tested: tuple[str, ...] = ()
    next_checks: tuple[str, ...] = ()
    executed: tuple[str, ...] = Field(default=(), description="Every process started, by "
                                      "operation id. "
                                      "Empty unless a profile was selected")
    comparison: Comparison | None = None
