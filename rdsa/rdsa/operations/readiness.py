"""readiness_matrix (#331).

An operation of every interface (#467); rdsa.mcp.tools still names it."""
from __future__ import annotations

from typing import Any

from pydantic import Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.operations import (
    Envelope,
    Model,
    Operation,
    register,
    short,
)
from rdsa.operations.session import Context
from rdsa.readiness.matrix import Matrix

Tool = Operation


# readiness_matrix (#331) -----------------------------------------------------------------------

class ReadinessInput(Model):
    target: str = Field(max_length=60, description="Such as ros2_description, mjcf, usd_stage "
                        "or isaac_sim")
    reports: list[str] = Field(default_factory=list, max_length=20, description="Report JSON "
                               "files relative to the input folder: VerificationReport, "
                               "DoctorReport, physical audit or runtime gate report")
    features: list[str] = Field(default_factory=list, max_length=10,
                                description="Features of the model, such as gripper")
    artifact: str | None = Field(default=None, description="The current export, relative to "
                                 "the output folder: evidence about other bytes is stale")
    subjects: list[str] = Field(default_factory=list, max_length=20,
                                description="Other current digests, such as an input_digest")
    options: dict[str, Any] | None = Field(default=None, description="The current export "
                                           "options of target")
    runtimes: dict[str, str] = Field(default_factory=dict, description="Runtime versions "
                                     "installed now")


def readiness_matrix(context: Context, args: ReadinessInput) -> Envelope:
    import json

    from rdsa.contracts.evidence import digest_of, identify
    from rdsa.readiness.matrix import Current, from_reports
    from rdsa.workspace.roots import relative_parts

    workspace = context.folders(write=False) if args.reports else None
    reports = []
    for name in args.reports:
        path = workspace.input_path(name)  # type: ignore[union-attr]
        try:
            reports.append((name, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError) as error:
            raise DiagnosticError([Diagnostic(
                code="READINESS_REPORT_INVALID", category="input", entity=name,
                message=f"the report cannot be read as JSON: {type(error).__name__}",
                next_action="Give the JSON file a tool or CLI of RDSA wrote.")]) from error
    subjects = list(args.subjects)
    if args.artifact:
        path = context.folders().output_root.joinpath(*relative_parts(args.artifact,
                                                                      "artifact"))
        if path.is_symlink() or not path.exists():
            raise DiagnosticError([Diagnostic(
                code="ARTIFACT_NOT_FOUND", entity=args.artifact,
                message="nothing is at this path in the output folder",
                next_action="Give the path export_model reported.")])
        subjects.append(identify(path).digest)
    current = Current(subjects=tuple(subjects), runtimes=args.runtimes,
                      options_sha256={args.target: digest_of(args.options)}
                      if args.options is not None else {})
    matrix = from_reports(args.target, reports, args.features, current)
    counts: dict[str, int] = {}
    for row in matrix.rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    summary = f"{matrix.target}: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items()))
    return Envelope[Matrix](status="ok", summary=short(summary), result=matrix)


register(Tool(
    name="readiness_matrix", title="What the reports support, per capability",
    description="Projects stored reports (VerificationReport, DoctorReport, physical audit, "
    "runtime gate) for one target into a matrix: geometry, kinematics, planning inputs, "
    "passive and driven dynamics, runtime execution, paired runtimes and gripper motion, each "
    "pass, fail, unknown, not_run or inapplicable, with its scope, what it does not claim, the "
    "exact evidence and its freshness against the current artifact. Runs nothing.",
    input=ReadinessInput, output=Matrix, run=readiness_matrix))
