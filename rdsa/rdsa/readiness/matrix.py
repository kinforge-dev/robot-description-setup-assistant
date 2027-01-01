"""Project reports into a readiness matrix (#331): per capability, what the evidence supports.

project() is the one function every client uses (CLI, MCP, web), so the same reports give the
same matrix everywhere. It never runs a check and never changes a report.

Rules:
- A requirement is met only by current evidence that passed. Evidence about other bytes,
  options or runtime versions than the current ones is stale: shown, never counted.
- Evidence that does not say which bytes or options it is about, when the current ones are
  given, is unconfirmed (#468): shown with REPORT_IDENTITY_UNKNOWN, never counted.
- A capability passes only when it has at least one required requirement, every one of them
  passed, and every capability it depends on passed. Unknown and not_run never count as met.
- inapplicable is not a fifth check state: it says the capability does not apply to this
  target or model, and makes no claim either way.
"""
from __future__ import annotations

import fnmatch
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import Field, field_validator

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic, overall
from rdsa.contracts.evidence import digest_of
from rdsa.readiness.evidence import Evidence
from rdsa.readiness.profiles import BY_ID, CAPABILITIES, PROFILES, VERSION, Requirement

SCHEMA: Literal["rdsa.readiness"] = "rdsa.readiness"
State = Literal["pass", "fail", "unknown", "not_run", "inapplicable"]
Freshness = Literal["current", "stale", "unconfirmed", "unchecked", "none"]
NOTICE = ("Each row is scoped to the checks and versions it names. Nothing here approves "
          "hardware, certifies safety or says the real robot behaves like the model.")


class Current(Contract):
    """What the evidence must be about to count. Empty: freshness is not checked."""

    subjects: tuple[str, ...] = Field(default=(), description="Digests of the current input "
                                      "and exported artifacts")
    options_sha256: dict[str, str] = Field(default_factory=dict, description="Target -> "
                                           "digest of the current export options")
    runtimes: dict[str, str] = Field(default_factory=dict, description="Runtime -> version "
                                     "installed now")

    @field_validator("subjects")
    @classmethod
    def _sorted(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(value)))  # the same matrix whatever order they came in

    @property
    def given(self) -> bool:
        return bool(self.subjects or self.options_sha256 or self.runtimes)


class Seen(Contract):
    """One piece of evidence for a requirement."""

    key: str
    status: CheckStatus
    freshness: Freshness
    link: str
    stale: tuple[Diagnostic, ...] = ()


class Met(Contract):
    id: str
    title: str
    required: bool
    status: CheckStatus
    evidence: tuple[Seen, ...] = ()
    reason: str


class Row(Contract):
    capability: str
    title: str
    status: State
    means: str
    not_claimed: str
    reason: str
    freshness: Freshness
    evidence: tuple[str, ...] = Field(default=(), description="Links of the evidence that "
                                      "passed, exactly as stored: report#digest:check")
    requirements: tuple[Met, ...] = ()
    depends_on: tuple[str, ...] = ()
    next_action: str | None = None


class Matrix(Contract):
    schema_: Literal["rdsa.readiness"] = Field(default=SCHEMA, alias="schema")
    version: str = VERSION
    target: str
    title: str
    features: tuple[str, ...]
    reports: tuple[str, ...]
    rows: tuple[Row, ...]
    notice: str = NOTICE
    digest: str = ""


def _freshness(item: Evidence, current: Current) -> tuple[Freshness, list[Diagnostic]]:
    if not current.given:
        return "unchecked", []
    found = []
    if current.subjects and item.subjects and not set(item.subjects) & set(current.subjects):
        found.append(Diagnostic(
            code="REPORT_STALE_BYTES", entity=item.report, expected=list(current.subjects),
            observed=list(item.subjects), message="the report is about other bytes than the "
            "current ones", next_action="Verify the current export again."))
    if item.target and item.target in current.options_sha256 and item.options_sha256 and \
            item.options_sha256 != current.options_sha256[item.target]:
        found.append(Diagnostic(
            code="REPORT_PRODUCER_CHANGED", entity="options_sha256",
            expected=current.options_sha256[item.target], observed=item.options_sha256,
            message=f"the report was made with other {item.target} options",
            next_action="Export and verify again with these options."))
    for name, version in sorted(item.runtimes.items()):
        if name in current.runtimes and version != current.runtimes[name]:
            found.append(Diagnostic(
                code="REPORT_RUNTIME_CHANGED", entity=name, expected=current.runtimes[name],
                observed=version, message=f"the report used {name} {version}, installed now "
                f"is {current.runtimes[name]}", next_action=f"Verify again with this {name}."))
    if found:
        return "stale", found
    unknown = []
    if current.subjects and not item.subjects:
        unknown.append("the bytes it checked")
    if item.target and item.target in current.options_sha256 and not item.options_sha256:
        unknown.append(f"the {item.target} options it was made with")
    if unknown:
        return "unconfirmed", [Diagnostic(
            code="REPORT_IDENTITY_UNKNOWN", severity="warning", entity=item.report,
            message=f"the report does not name {' or '.join(unknown)}, so it cannot be "
            "confirmed for the current ones", next_action="Verify the current export again.")]
    return "current", []


def _requirement(req: Requirement, evidence: list[Evidence], current: Current) -> Met:
    if not req.any_of:
        return Met(id=req.id, title=req.title, required=req.required, status="not_run",
                   reason=f"RDSA has no check for {req.title}; it is not claimed")
    seen = []
    for item in evidence:
        if any(fnmatch.fnmatchcase(item.key, pattern) for pattern in req.any_of):
            freshness, stale = _freshness(item, current)
            seen.append(Seen(key=item.key, status=item.status, freshness=freshness,
                             link=item.link, stale=tuple(stale)))
    counted = [s.status for s in seen if s.freshness not in ("stale", "unconfirmed")]
    if not seen:
        return Met(id=req.id, title=req.title, required=req.required, status="not_run",
                   reason=f"no report has {' or '.join(req.any_of)}")
    if not counted:
        return Met(id=req.id, title=req.title, required=req.required, status="not_run",
                   evidence=tuple(seen), reason=f"only stale or unconfirmed evidence for "
                   f"{req.title}")
    for status in ("fail", "unknown", "pass", "not_run"):
        if status in counted:
            break
    reason = {"fail": "failed", "unknown": "could not be decided", "pass": "passed",
              "not_run": "did not run"}[status]
    return Met(id=req.id, title=req.title, required=req.required,
               status=status,  # type: ignore[arg-type]
               evidence=tuple(seen), reason=f"{req.title} {reason}")


def project(target: str, reports: Iterable[Evidence], features: Iterable[str] = (),
            current: Current | None = None, labels: Iterable[str] = ()) -> Matrix:
    from rdsa.contracts.diagnostics import DiagnosticError

    profile = PROFILES.get(target)
    if profile is None:
        raise DiagnosticError([Diagnostic(
            code="READINESS_TARGET_UNKNOWN", category="input", observed=target,
            expected=sorted(PROFILES), message=f"there is no readiness profile for {target}",
            next_action="Use one of expected.")])
    evidence = list(reports)
    current = current or Current()
    have = set(features)
    if any(fnmatch.fnmatchcase(e.key, "gate.*.jaw_opening") for e in evidence):
        have.add("gripper")
    rows: dict[str, Row] = {}
    for capability in CAPABILITIES:  # in dependency order
        base: dict[str, Any] = dict(
            capability=capability.id, title=capability.title, means=capability.means,
            not_claimed=capability.not_claimed, depends_on=capability.depends_on)
        why_not = profile.inapplicable.get(capability.id)
        if why_not is None and capability.features and not have & set(capability.features):
            why_not = f"the model has no {' or '.join(capability.features)}"
        if why_not is None and capability.id not in profile.requirements:
            why_not = f"{target} has no requirements for it"
        if why_not is not None:
            rows[capability.id] = Row(status="inapplicable", reason=why_not, freshness="none",
                                      **base)
            continue
        met = [_requirement(r, evidence, current) for r in profile.requirements[capability.id]]
        required = [m for m in met if m.required]
        blocking = [dep for dep in capability.depends_on
                    if rows[dep].status not in ("pass", "inapplicable")]
        first = next((m for m in required if m.status != "pass"), None)
        if not required:  # no applicable checks: never a positive claim
            status: State = "not_run"
            reason = "no required check applies"
        else:
            from rdsa.contracts.diagnostics import Check

            status = overall([Check(id=m.id, status=m.status) for m in required])
            if status == "pass" and blocking:
                # Its own checks passed, but what it stands on did not: no claim either way.
                status = "unknown"
                names = ", ".join(BY_ID[d].title for d in blocking)
                reason = f"its own checks passed, but {names} did not pass"
            elif status == "pass":
                reason = "; ".join(m.reason for m in required)
            else:
                reason = first.reason if first is not None else ""
        passed = sorted({s.link for m in required for s in m.evidence
                         if s.status == "pass" and s.freshness not in ("stale", "unconfirmed")})
        kinds = {s.freshness for m in met for s in m.evidence}
        freshness: Freshness = next((k for k in ("stale", "unconfirmed", "current", "unchecked")
                                     if k in kinds), "none")  # type: ignore[assignment]
        rows[capability.id] = Row(
            status=status, reason=reason, freshness=freshness,
            evidence=tuple(passed) if status == "pass" else (), requirements=tuple(met),
            next_action=_next(status, first, blocking, freshness), **base)
    matrix = Matrix(target=target, title=profile.title, features=tuple(sorted(have)),
                    reports=tuple(sorted(set(labels) | {e.report for e in evidence})),
                    rows=tuple(rows[c.id] for c in CAPABILITIES))
    return matrix.model_copy(update={"digest": digest_of(
        matrix.model_dump(mode="json", by_alias=True, exclude={"digest"}))})


def _next(status: str, first: Met | None, blocking: list[str], freshness: str) -> str | None:
    if status == "pass":
        return None
    if freshness in ("stale", "unconfirmed") and first is not None and \
            first.status == "not_run" and first.evidence:
        return "Verify the current export again: the earlier report is about other bytes, " \
               "options or runtime versions, or does not say which."
    if first is not None and first.status == "not_run" and not first.evidence:
        if "no check" in first.reason:
            return "Nothing in RDSA checks this yet; treat it as unverified."
        return f"Run the check that gives {first.title}."
    if first is not None and first.status in ("fail", "unknown"):
        return f"Read the failing report for {first.title} and fix the model."
    if blocking:
        return f"Get {', '.join(BY_ID[d].title for d in blocking)} to pass first."
    return None


def from_reports(target: str, reports: Iterable[tuple[str, Any]], features: Iterable[str] = (),
                 current: Current | Mapping[str, Any] | None = None) -> Matrix:
    """project() of stored reports, each with its label (a file name)."""
    from rdsa.readiness.evidence import read_all

    pairs = list(reports)
    if current is not None and not isinstance(current, Current):
        current = Current.model_validate(current)
    return project(target, read_all(pairs), features, current, [label for label, _ in pairs])
