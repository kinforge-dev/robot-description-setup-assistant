"""The result of inspect_description(), version 1."""
from __future__ import annotations

from typing import Literal

from pydantic import Field

from rdsa.contracts.diagnostics import Check, CheckStatus, Contract, Diagnostic

SCHEMA = "rdsa.inspection/1"


class InputFile(Contract):
    path: str = Field(description="Relative to the input root")
    size: int
    sha256: str
    role: str = Field(description="urdf, xacro, package.xml or mesh")


class PackageInfo(Contract):
    name: str
    path: str = Field(description="Folder of its package.xml, relative to the input root")
    version: str | None = None
    dependencies: tuple[str, ...] = ()


class InspectionReport(Contract):
    schema_version: Literal["rdsa.inspection/1"] = "rdsa.inspection/1"
    input: str = Field(description="The path that was asked for")
    status: CheckStatus = Field(description="pass only if every required check passed")
    entry: str | None = Field(None, description="The description that was inspected")
    entry_points: tuple[str, ...] = Field((), description="Every plausible description found")
    needs_choice: bool = Field(False, description="True if the caller must pick an entry")
    packages: tuple[PackageInfo, ...] = ()
    checks: tuple[Check, ...] = ()
    diagnostics: tuple[Diagnostic, ...] = Field((), description="All findings, bounded")
    diagnostics_dropped: int = 0
    inputs: tuple[InputFile, ...] = Field((), description="Every file read, with its digest")
    input_digest: str = Field("", description="sha256: of the inputs, as in workspace.staging")
    tested_scope: str = ""
    not_tested: tuple[str, ...] = ()
    next_checks: tuple[str, ...] = ()
