"""diagnose(): inspection, the selected profile checks and one report for every caller (#311)."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic, overall
from rdsa.doctor.report import (
    EXIT_CODES,
    GROUPS,
    Comparison,
    DoctorReport,
    Finding,
    FindingChange,
    Group,
    GroupSummary,
    Outcome,
    ProfileRun,
    RepairRef,
)
from rdsa.inspection import InspectionReport, inspect_description
from rdsa.workspace.roots import Workspace

# Where the findings of each inspection check belong. values is split by what the number is.
CHECK_GROUPS: dict[str, Group] = {
    "discovery": "structure", "package.metadata": "structure", "xml": "structure",
    "tree": "structure", "values": "structure", "joints": "kinematics",
    "geometry.visual": "resources", "geometry.collision": "resources", "packages": "resources",
    "scale": "resources", "inertial": "physical", "xacro.expansion": "target"}
VALUE_GROUPS: dict[str, Group] = {
    "axis": "kinematics", "limit": "kinematics", "mimic": "kinematics", "dynamics": "kinematics",
    "mass": "physical", "inertia": "physical", "mesh": "resources", "box": "resources",
    "cylinder": "resources", "sphere": "resources"}
MESH_REPAIR = ("the file the URDF means (a mapping the user confirms), unless exactly one file "
               "in the folder has the same folder and file name")
INERTIAL_REPAIR = ("mass, inertia tensor, centre of mass and their source, from the "
                   "manufacturer or CAD; never estimated")
INERTIAL_CODES = ("INERTIAL_MISSING", "MASS_NOT_POSITIVE", "INERTIA_MISSING",
                  "INERTIA_NOT_POSITIVE_DEFINITE", "INERTIA_TRIANGLE_INEQUALITY")
# A finding of code -> (codes of findings that probably cause it, what they must share, whether
# a warning can be the cause). "" shares nothing: any such finding of the report.
CAUSES: dict[str, tuple[tuple[str, ...], str, bool]] = {
    "MULTIPLE_ROOTS": (("JOINT_LINK_MISSING", "NAME_MISSING", "NAME_DUPLICATE"), "", False),
    "LINK_MULTIPLE_PARENTS": (("NAME_DUPLICATE",), "entity", False),
    "PACKAGE_NOT_IN_WORKSPACE": (("PACKAGE_XML_INVALID", "PACKAGE_DUPLICATE"), "", False),
    "PACKAGE_DEPENDENCY_UNDECLARED": (("PACKAGE_XML_INVALID",), "", False),
    "MESH_NOT_RESOLVED": (("MESH_MISSING", "MESH_URI_EMPTY", "PACKAGE_NOT_IN_WORKSPACE",
                           "MESH_REMOTE_NOT_FETCHED", "MESH_URI_ABSOLUTE"), "observed", True),
    "MUJOCO_COMPILE_FAILED": (INERTIAL_CODES, "entity", True),
}
SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
Severity = Literal["error", "warning", "info"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class DoctorFilter(Model):
    """Which findings to show. The status, groups and primary faults stay those of all."""

    groups: tuple[Group, ...] = Field(default=(), description="Only these groups")
    min_severity: Severity = Field(default="info", description="error, warning or info")
    codes: tuple[str, ...] = Field(default=(), description="Only these codes")


class DoctorInput(Model):
    path: str = Field(description="A URDF, a package folder or a package ZIP, relative to the "
                      "input folder")
    entry: str | None = Field(default=None, description="Which description, when the folder "
                              "holds several (from entry_points)")
    target: str | None = Field(default=None, description="Also check what this target needs, "
                               "such as mujoco")
    ros_lookup: bool = Field(default=False, description="Look for package:// meshes in the "
                             "installed ROS packages (existence only)")
    profiles: tuple[str, ...] = Field(
        default=(), description="Execution profiles to run after the static checks, such as "
        "mujoco. None by default: nothing is started. A selected profile is required, so a missing "
        "runtime leaves the report not_run, never pass")
    compare_with: str | None = Field(
        default=None, description="A baseline under the input folder, such as the original of "
        "a staged repair: its findings are diagnosed too and listed as resolved, remaining "
        "and new")
    filter: DoctorFilter | None = None


def finding_id(d: Diagnostic, asked: str, packages: Iterable[tuple[str, str]] = ()) -> str:
    """The same finding of the same files has the same id in every report: a path in a
    package is taken as package://<name>/<path>, any other relative to what was asked for, so
    a copy elsewhere, a ZIP of it or another caller keeps its ids. packages: (folder as the
    report shows it, name)."""
    prefixes = sorted(((_folder(f), n) for f, n in packages), key=lambda p: -len(p[0]))

    def place(value: str | None, entity: bool = False) -> str | None:
        if value is None:
            return None
        for prefix, name in prefixes:
            if value.startswith(prefix) and (prefix or not entity):
                return f"package://{name}/{value[len(prefix):]}"
        if entity and not (value == asked or value.startswith(asked.rstrip("/") + "/")
                           or value.startswith(f"{asked}!/")):
            return value  # a link, joint or package name
        return _relative(value, asked)

    key = json.dumps([d.code, place(d.path), place(d.entity, entity=True), d.role, d.observed],
                     sort_keys=True, default=str)
    return "dx_" + hashlib.sha256(key.encode()).hexdigest()[:16]


def _folder(shown: str) -> str:
    """A folder as inspection shows it, as a prefix of the paths in it: "pkg" -> "pkg/",
    "x.zip!/." -> "x.zip!/", "." -> ""."""
    if shown in (".", ""):
        return ""
    if shown.endswith("/."):
        return shown[:-1]
    return shown.rstrip("/") + "/"


def inspection_id(d: Diagnostic) -> str:
    """The id rdsa.repair.plan (#250) gives the same finding, so plan_repair can take it."""
    key = json.dumps([d.code, d.path, d.entity, d.role, d.observed], sort_keys=True,
                     default=str)
    return "dg_" + hashlib.sha256(key.encode()).hexdigest()[:16]


def _relative(path: str | None, asked: str) -> str | None:
    if path is None:
        return None
    for prefix in (f"{asked}!/", f"{asked.rstrip('/')}/"):
        if path.startswith(prefix):
            return path[len(prefix):]
    if path == asked:
        return "."
    return path


def _group(check: str, d: Diagnostic) -> Group:
    if check.startswith("runtime."):
        return "target"
    if check == "values":
        if (d.entity or "").startswith("joint:"):
            return "kinematics"
        tag = d.message.split(" ", 1)[0]
        return VALUE_GROUPS.get(tag, "structure")
    if check == "inertial" and d.severity == "error" and d.code == "INERTIAL_MISSING":
        return "target"  # an error only because a simulator target was named
    return CHECK_GROUPS.get(check, "target")


def _assumptions(check: str, d: Diagnostic, target: str | None) -> tuple[str, ...]:
    found = []
    if d.evidence and d.evidence.startswith("heuristic"):
        found.append(f"Rule of thumb ({d.evidence}); the file may be right.")
    if d.code == "INERTIAL_MISSING" and d.severity == "warning":
        found.append("No simulator target was named: RViz shows the link without it.")
    if d.code == "PACKAGE_NOT_IN_WORKSPACE":
        found.append("Only packages inside the inspected folder were looked in.")
    if check.startswith("runtime.") and target:
        found.append(f"Runtime behaviour of {target} is not covered by static checks.")
    return tuple(found)


def _repair(d: Diagnostic) -> RepairRef | None:
    if d.code == "MESH_MISSING":
        return RepairRef(kind="set_mesh", needs=MESH_REPAIR, inspection_id=inspection_id(d))
    if d.code in INERTIAL_CODES:
        return RepairRef(kind="set_inertial", needs=INERTIAL_REPAIR,
                         inspection_id=inspection_id(d))
    return None


def _package_of(d: Diagnostic) -> str | None:
    observed = d.observed if isinstance(d.observed, str) else ""
    if observed.startswith("package://"):
        return observed[len("package://"):].split("/", 1)[0]
    return None


def _causes(finding: Finding, d: Diagnostic, all_found: list[tuple[Finding, Diagnostic]]
            ) -> tuple[str, ...]:
    if finding.code not in CAUSES:
        return ()
    codes, shared, warnings = CAUSES[finding.code]
    causes = []
    for other, _source in all_found:
        if other.id == finding.id or other.code not in codes:
            continue
        if other.severity != "error" and not (warnings and other.severity == "warning"):
            continue
        if shared and getattr(other, shared) != getattr(finding, shared):
            continue
        if other.code == "PACKAGE_DUPLICATE" and other.entity != f"package:{_package_of(d)}":
            continue
        causes.append(other.id)
    return tuple(sorted(set(causes)))


def findings_of(checks: Iterable[Check], asked: str, target: str | None, limit: int,
                packages: Iterable[tuple[str, str]] = ()) -> tuple[list[Finding], int]:
    packages = list(packages)
    pairs = [(check.id, d) for check in checks for d in check.diagnostics]
    dropped = max(0, len(pairs) - limit)
    built: list[tuple[Finding, Diagnostic]] = []
    seen: set[str] = set()
    for check, d in pairs[:limit]:
        identity = finding_id(d, asked, packages)
        if identity in seen:  # the same fact said twice by one check
            continue
        seen.add(identity)
        source = "profile" if check.startswith("runtime.") and check != f"runtime.{target}" \
            else "inspection"
        built.append((Finding(
            id=identity, group=_group(check, d), check=check, source=f"{source}/{check}",
            code=d.code, severity=d.severity, category=d.category, message=d.message,
            path=d.path, entity=d.entity, role=d.role, expected=d.expected, observed=d.observed,
            unit=d.unit, evidence=d.evidence, assumptions=_assumptions(check, d, target),
            next_action=d.next_action, repair=_repair(d)), d))
    done = []
    for finding, d in built:
        causes = _causes(finding, d, built)
        done.append(finding.model_copy(update={"caused_by": causes, "primary": not causes})
                    if causes else finding)
    done.sort(key=lambda f: (not f.primary, SEVERITY_ORDER[f.severity], GROUPS.index(f.group),
                             f.code, f.entity or "", f.id))
    return done, dropped


def _groups(checks: list[Check], findings: list[Finding]) -> tuple[GroupSummary, ...]:
    out = []
    blocking = [f.id for f in findings if f.severity == "error" and f.check in ("xml",
                                                                                "discovery")]
    for group in GROUPS:
        mine = [f for f in findings if f.group == group]
        homes = [c for c in checks if (CHECK_GROUPS.get(c.id) or
                                      ("target" if c.id.startswith("runtime.") else None))
                 == group]
        statuses: list[CheckStatus] = []
        for check in homes:
            if not check.required:
                continue
            if check.status == "fail":
                errors_here = [d for d in check.diagnostics if d.severity == "error"]
                if any(_group(check.id, d) == group for d in errors_here):
                    statuses.append("fail")
                else:
                    statuses.append("pass")
            else:
                statuses.append(check.status)
        if any(f.severity == "error" for f in mine):
            statuses.append("fail")
        status = overall([Check(id=f"{group}.{i}", status=s) for i, s in enumerate(statuses)])
        not_run = any(c.status == "not_run" for c in homes)
        out.append(GroupSummary(
            id=group, status=status, checks=tuple(c.id for c in homes),
            errors=sum(f.severity == "error" for f in mine),
            warnings=sum(f.severity == "warning" for f in mine),
            blocked_by=tuple(blocking) if not_run and group != "target" else ()))
    return tuple(out)


def _shown(findings: list[Finding], wanted: DoctorFilter | None) -> tuple[str, ...]:
    if wanted is None:
        return tuple(f.id for f in findings)
    limit = SEVERITY_ORDER[wanted.min_severity]
    return tuple(f.id for f in findings
                 if (not wanted.groups or f.group in wanted.groups)
                 and (not wanted.codes or f.code in wanted.codes)
                 and SEVERITY_ORDER[f.severity] <= limit)


def outcome_of(status: CheckStatus, needs_choice: bool) -> Outcome:
    if needs_choice:
        return "needs_input"
    return {"pass": "ok", "fail": "verification_failed", "unknown": "verification_failed",
            "not_run": "toolchain_unavailable"}[status]  # type: ignore[return-value]


def _summary(report: InspectionReport, status: CheckStatus, findings: list[Finding],
             groups: tuple[GroupSummary, ...]) -> str:
    if report.needs_choice:
        return (f"{report.input} holds {len(report.entry_points)} descriptions; choose one "
                "with entry")
    name = report.entry or report.input
    errors = [f for f in findings if f.severity == "error"]
    bad = [g.id for g in groups if g.status != "pass"]
    text = f"{name}: {status}"
    if errors:
        primary = [f for f in errors if f.primary]
        text += f", {len(errors)} errors ({len(primary)} primary)"
        first = (primary or errors)[0]
        text += f"; first {first.code} at {first.entity or first.path}"
    if bad:
        text += "; not passing: " + ", ".join(bad)
    return text


def _changes(findings: Iterable[Finding]) -> tuple[FindingChange, ...]:
    return tuple(FindingChange(id=f.id, code=f.code, group=f.group, severity=f.severity,
                               entity=f.entity) for f in findings)


def compare(baseline: DoctorReport, report: DoctorReport) -> Comparison:
    """What a change, such as a staged repair, resolved, kept and introduced. Every finding is
    compared, whatever the filter showed."""
    before = {f.id: f for f in baseline.findings}
    after = {f.id: f for f in report.findings}
    return Comparison(
        baseline=baseline.input, baseline_digest=baseline.input_digest,
        baseline_status=baseline.status, digest=report.input_digest, status=report.status,
        resolved=_changes(f for i, f in before.items() if i not in after),
        remaining=_changes(f for i, f in after.items() if i in before),
        new=_changes(f for i, f in after.items() if i not in before))


def diagnose(workspace: Workspace, args: DoctorInput, profiles: Any = None) -> DoctorReport:
    """Diagnose a URDF, package folder or package ZIP under the input root.

    Static by default: reads files and starts nothing. Each profile of args.profiles must be
    registered (rdsa.doctor.profiles) and runs only after the static checks; it is required,
    so a runtime that is missing makes the report not_run. Raises WorkspaceError for a path
    that is refused and DiagnosticError for an unknown profile.
    """
    from rdsa.doctor import profiles as registry

    chosen = registry.select(args.profiles, profiles)
    inspected = inspect_description(workspace, args.path, entry=args.entry, target=args.target,
                                    ros_lookup=args.ros_lookup)
    checks = list(inspected.checks)
    runs: list[ProfileRun] = []
    executed: list[str] = []
    if not inspected.needs_choice:
        for profile in chosen:
            check, run, started = profile.run(workspace, args, inspected)
            checks = [c for c in checks if c.id != check.id] + [check]
            runs.append(run)
            executed += started
    limit = workspace.limits.max_findings
    findings, dropped = findings_of(checks, args.path, args.target, limit,
                                    [(p.path, p.name) for p in inspected.packages])
    status = overall(checks)
    groups = _groups(checks, findings)
    outcome = outcome_of(status, inspected.needs_choice)
    report = DoctorReport(
        input=args.path, status=status, outcome=outcome, exit_code=EXIT_CODES[outcome],
        summary=_summary(inspected, status, findings, groups), entry=inspected.entry,
        entry_points=inspected.entry_points, needs_choice=inspected.needs_choice,
        groups=groups,
        checks=tuple(c.model_copy(update={"diagnostics": ()}) for c in checks),
        findings=tuple(findings), findings_dropped=dropped,
        primary=tuple(f.id for f in findings if f.primary and f.severity == "error"),
        shown=_shown(findings, args.filter),
        filter=args.filter.model_dump(mode="json") if args.filter else None,
        profiles=tuple(runs), packages=inspected.packages, inputs=inspected.inputs,
        input_digest=inspected.input_digest,
        tested_scope=" ".join(filter(None, [
            inspected.tested_scope.replace("Nothing was run or changed.", "Nothing of the "
                                           "package was run or changed.") if executed else
            inspected.tested_scope, *(r.scope for r in runs)])),
        not_tested=tuple(t for t in inspected.not_tested
                         if not any(t == f"{r.id} runtime" and r.status != "not_run"
                                    for r in runs)),
        next_checks=tuple(c.id for c in checks if c.status == "not_run"),
        executed=tuple(executed))
    if args.compare_with is not None:
        base = diagnose(workspace, args.model_copy(update={
            "path": args.compare_with, "compare_with": None, "filter": None}), profiles)
        report = report.model_copy(update={"comparison": compare(base, report)})
    return report
