"""A handover bound to one approved snapshot, one workflow and its exact artifacts (#475).

A group of passing exports says nothing about whether every runtime kept an off-axis TCP, a joint
limit or the opening direction of a gripper. ``bind`` answers that for one workflow, from
evidence that already exists, and computes nothing stronger than it says:

- **What was approved and made.** The approval record of #466 (the snapshot id and whether it is
  still current), the workflow's identity, and per target the identity of the bytes exported
  and of what made them (target, version, exporter, options).
- **Which report applies.** A VerificationReport applies only to the artifact of its target with
  the same bytes and producer (``applies_to`` of #236). A runtime-gate report (#316) applies per
  runtime only where the bytes that runtime loaded are the exported ones, the model revision is
  the approved one, and its oracle is the one planned for. Anything else is listed with the
  reason and never counted: an unrelated or changed artifact cannot borrow a report.
- **Stages, kept apart.** Static inspection, ROS build, launch (a runtime loaded the artifact),
  runtime observation (what the runtimes computed, against poses worked out without any
  exporter) and physical assumptions. A stage with no applicable evidence is ``not_run``, so a
  valid static check next to a runtime that is not installed never gives a runtime pass.
- **Conventions, before any test.** From the frozen oracle: frames and their names in each
  runtime, units, orientation convention, joint mapping and couplings, tolerances, and every
  sampled vector, including the asymmetric ones.
- **Findings.** Each failed measured check names the joint or frame, the sample, the measured
  value and deviation, and the tolerance.
- **Outstanding facts and losses.** What the model does not know, and which approximations of
  each target were approved and which were not.

Reports stay outside the artifact digest: ``write`` copies them into ``evidence/`` of the
bundle, which is written beside the artifact, never into it. The redaction of
``rdsa.handover`` applies to them too. Simulation agreement is no claim about the real robot.
"""
from __future__ import annotations

import json
import math
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic
from rdsa.contracts.evidence import (
    ArtifactIdentity,
    Producer,
    VerificationReport,
    applies_to,
    digest_of,
)

VERSION = "1.0"
StageId = Literal["static", "build", "launch", "runtime", "physical"]
NOTICE = ("Every claim here is limited to the checks listed, on the bytes named. Agreement "
          "between simulated runtimes and an oracle is not a certification of the real robot, "
          "its safety or its dynamics.")

# (id, title, what a pass means, what it does not mean)
STAGES: tuple[tuple[StageId, str, str, str], ...] = (
    ("static", "Static inspection",
     "The exported files were read and checked without running a runtime.",
     "Not that anything builds, loads or moves."),
    ("build", "ROS build",
     "The ROS 2 package built in a fresh workspace.",
     "Not that it launches or that its frames are right."),
    ("launch", "Launch and load",
     "A runtime loaded the exported artifact (robot_state_publisher, MuJoCo, a planner, ...).",
     "Not that what it computed agrees with the engineering numbers."),
    ("runtime", "Runtime observation",
     "Each required runtime computed frames, joint directions, limits and the jaw opening that "
     "agree with an oracle worked out without any exporter, within the stated tolerances.",
     "Not dynamics, contact, control, or the physical robot."),
    ("physical", "Physical assumptions",
     "A physical audit of masses and inertias passed for its profile.",
     "Not measured masses, friction or a safe robot."),
)
STAGE_OF_LEVEL: dict[str, StageId] = {
    # files read and checked, no runtime
    "generated": "static", "static": "static", "files": "static", "compile": "static",
    "stage": "static", "reload": "static",
    "build": "build",
    # a runtime loaded the artifact; a comparison with the model it came from, not an oracle
    "runtime": "launch", "load": "launch", "kinematics": "launch", "simulation": "launch",
    "articulation": "launch", "planning": "launch", "mock": "launch", "pybullet": "launch",
}
GATE_TARGETS = {"tf": "ros2_description", "mujoco": "mjcf"}  # runtime -> export it loads
GATE_STAGE: dict[str, StageId] = {"ran": "launch"}  # other gate checks: runtime observation


class Made(Contract):
    """One exported artifact of the workflow."""

    target: str
    artifact: ArtifactIdentity
    producer: Producer | None = Field(default=None, description="None: not known; then only "
                                      "the bytes and the target are matched")
    model_revision: str | None = None
    location: str | None = Field(default=None, description="Where it is, as the caller says")


class Approved(Contract):
    """One approval record of #466: one component of one revision."""

    id: str = Field(description="The snapshot id of the approval")
    component: str | None = None
    profile: str | None = None
    revision: int | None = None
    current: bool | None = None
    reason: str | None = Field(default=None, description="Why it is not current")
    snapshot: dict[str, Any] | None = None


class Workflow(Contract):
    id: str = Field(description="The workflow's identity, as its plan names it")
    kind: str = "export"
    plan_sha256: str | None = None
    steps: tuple[str, ...] = ()


class Applies(Contract):
    """One report, or one runtime of a gate report, as evidence here."""

    report: str = Field(description="Label, such as its file in evidence/")
    schema_: str = Field(alias="schema")
    reference: str = Field(description="The report's binding or verdict digest")
    target: str | None = None
    runtime: str | None = None
    level: str | None = None
    stages: tuple[StageId, ...] = ()
    status: CheckStatus
    applies: bool
    why_not: tuple[Diagnostic, ...] = ()


class Finding(Contract):
    """A failed check, with what was measured where."""

    stage: StageId
    report: str
    runtime: str | None = None
    target: str | None = None
    check: str
    code: str
    entity: str | None = Field(default=None, description="The joint, frame or case at fault")
    sample: str | None = Field(default=None, description="The joint vector it was seen at")
    expected: Any = None
    observed: Any = None
    deviation: float | None = None
    tolerance: float | None = None
    unit: str | None = None
    message: str


class Stage(Contract):
    id: StageId
    title: str
    status: CheckStatus
    means: str
    not_claimed: str
    reason: str
    evidence: tuple[str, ...] = Field(default=(), description="report#check of what counted")


class Engineering(Contract):
    version: str = VERSION
    approvals: tuple[Approved, ...] = Field(description="Empty: no approval was recorded")
    workflow: Workflow | None = None
    artifacts: tuple[Made, ...]
    evidence: tuple[Applies, ...]
    conventions: tuple[dict[str, Any], ...] = Field(
        default=(), description="Per oracle: frames, units, joint mapping, tolerances, samples")
    stages: tuple[Stage, ...]
    findings: tuple[Finding, ...]
    outstanding: tuple[str, ...] = Field(description="Facts the model does not know")
    approved_losses: tuple[str, ...] = Field(default=(), description="target: feature: kind; "
                                             "approved by feature or target:feature")
    unapproved_losses: tuple[str, ...] = ()
    status: CheckStatus = Field(description="pass only if every stage that applies passed")
    summary: dict[str, Any] = Field(description="The short answer for an agent")
    notice: str = NOTICE


# Applicability ------------------------------------------------------------------------------


def _verification_applies(r: VerificationReport, made: Mapping[str, Made],
                          revision: str | None) -> list[Diagnostic]:
    mine = made.get(r.producer.target)
    if mine is None:
        return [Diagnostic(code="REPORT_NO_ARTIFACT", entity=r.producer.target,
                           message=f"this workflow exported nothing for {r.producer.target}",
                           next_action="Give the artifact it is about, or leave it out.")]
    # Without a known producer, only the bytes (and the target) are matched.
    found = applies_to(r, mine.artifact, mine.producer or r.producer)
    want = mine.model_revision or revision
    if want and r.subject.model_revision and r.subject.model_revision != want:
        found.append(Diagnostic(code="REPORT_STALE_REVISION", entity="model_revision",
                                expected=want, observed=r.subject.model_revision,
                                message="the report is about another model revision",
                                next_action="Verify the approved revision's export again."))
    return found


def _gate_sections(data: Mapping[str, Any], label: str, made: Mapping[str, Made],
                   revision: str | None, oracles: set[str]) -> list[tuple[Applies, dict]]:
    subject = data.get("subject") or {}
    exported = subject.get("artifacts") or {}
    oracle = (data.get("oracle") or {}).get("digest")
    reference = str(data.get("verdict_sha256") or digest_of(dict(data)))
    common: list[Diagnostic] = []
    if str(data.get("version", "")).split(".")[0] != "1":
        common.append(Diagnostic(code="REPORT_VERSION_UNKNOWN", observed=data.get("version"),
                                 message="not a runtime gate report of version 1.x"))
    if oracles and oracle not in oracles:
        common.append(Diagnostic(code="ORACLE_CHANGED", entity="oracle", observed=oracle,
                                 expected=sorted(oracles), message="the gate compared with "
                                 "another oracle than the one planned for",
                                 next_action="Run the gate with the frozen oracle."))
    if revision and subject.get("model_revision") and subject["model_revision"] != revision:
        common.append(Diagnostic(code="REPORT_STALE_REVISION", entity="model_revision",
                                 expected=revision, observed=subject["model_revision"],
                                 message="the gate ran on another model revision",
                                 next_action="Run the gate on the approved revision."))
    found = []
    for section in data.get("runtimes") or ():
        runtime = str(section.get("runtime"))
        target = GATE_TARGETS.get(runtime)
        why = list(common)
        loaded = (section.get("artifact") or {}).get("digest")
        if loaded is not None or section.get("status") not in ("not_run",):
            mine = made.get(target or "")
            digests = {d for d in (loaded, exported.get(target or "")) if d}
            if mine is None:
                why.append(Diagnostic(code="REPORT_NO_ARTIFACT", entity=target or runtime,
                                      message=f"this workflow exported nothing that {runtime} "
                                              "loads"))
            elif mine.artifact.digest not in digests:
                why.append(Diagnostic(code="REPORT_STALE_BYTES", entity=target,
                                      expected=mine.artifact.digest, observed=sorted(digests),
                                      message=f"{runtime} loaded other bytes than the "
                                              f"exported {target}",
                                      next_action="Run the gate on this export."))
        stages = sorted({GATE_STAGE.get(str(c["id"]).split(".", 1)[-1], "runtime")
                         for c in section.get("checks") or ()})
        found.append((Applies(
            report=label, schema=str(data.get("schema")), reference=reference, target=target,
            runtime=runtime, level="paired-runtime gate", stages=tuple(stages),  # type: ignore[arg-type]
            status=section.get("status", "not_run"), applies=not why, why_not=tuple(why)),
            section))
    return found


# Findings ------------------------------------------------------------------------------------


def _row(data: Mapping[str, Any], runtime: str, case: str | None, frame: str | None
         ) -> dict[str, Any] | None:
    return next((r for r in data.get("rows") or () if r.get("runtime") == runtime and
                 r.get("case") == case and r.get("frame") == frame), None)


def _gate_findings(data: Mapping[str, Any], section: Mapping[str, Any], label: str
                   ) -> list[Finding]:
    runtime = str(section.get("runtime"))
    target = GATE_TARGETS.get(runtime)
    conv = data.get("conventions") or {}
    tol = (conv.get("tolerance") or {}).get(runtime) or {}
    found = []
    for check in section.get("checks") or ():
        if check.get("status") != "fail" or not check.get("required", True):
            continue
        kind = str(check["id"]).split(".", 1)[-1]
        stage: StageId = GATE_STAGE.get(kind, "runtime")
        for d in check.get("diagnostics") or ():
            if d.get("severity", "error") != "error":
                continue
            code = d.get("code", "")
            entity, sample = d.get("entity"), d.get("path")
            deviation = tolerance = None
            unit = d.get("unit")
            if code in ("FRAME_POSITION_MISMATCH", "FRAME_ORIENTATION_MISMATCH"):
                row = _row(data, runtime, sample, entity) or {}
                if code == "FRAME_POSITION_MISMATCH":
                    deviation, tolerance, unit = row.get("position_m"), tol.get("position_m"), \
                        "m"
                else:
                    deviation, tolerance, unit = row.get("angle_rad"), tol.get("angle_rad"), \
                        "rad"
            elif code == "JAW_OPENING_MISMATCH":
                sample, entity = d.get("entity"), " and ".join(
                    (conv.get("jaw") or {}).get("pads") or ("pads",))
                if isinstance(d.get("observed"), (int, float)) and \
                        isinstance(d.get("expected"), (int, float)):
                    deviation = abs(float(d["observed"]) - float(d["expected"]))
                tolerance, unit = (conv.get("jaw") or {}).get("tolerance_m"), "m"
            elif code in ("JOINT_DIRECTION_REVERSED", "JOINT_MOTION_MISMATCH"):
                sample = f"only {entity} + against only {entity} -"
                if isinstance(d.get("observed"), (int, float)):
                    deviation = round(1.0 - float(d["observed"]), 12)
                tolerance = round(1.0 - float(conv.get("direction_cosine_min", 0.5)), 12)
                unit = "1 - cosine of the motions"
            elif code == "JOINT_LIMIT_MISMATCH":
                if isinstance(d.get("observed"), (int, float)):
                    deviation = abs(float(d["observed"]) - float(d["expected"]))
                tolerance = conv.get("limit_tolerance")
            elif code == "ROOT_POSE_MISMATCH":
                sample = (conv.get("samples") or [None])[0]
            found.append(Finding(
                stage=stage, report=label, runtime=runtime, target=target, check=check["id"],
                code=code, entity=entity, sample=sample, expected=d.get("expected"),
                observed=d.get("observed"),
                deviation=None if deviation is None or not math.isfinite(deviation)
                else float(deviation),
                tolerance=None if tolerance is None else float(tolerance), unit=unit,
                message=str(d.get("message", ""))))
    return found


def _report_findings(r: VerificationReport, label: str, stage: StageId) -> list[Finding]:
    return [Finding(stage=stage, report=label, target=r.producer.target, check=c.id,
                    code=d.code, entity=d.entity, sample=d.path, expected=d.expected,
                    observed=d.observed, unit=d.unit, message=d.message)
            for c in r.checks if c.required and c.status == "fail"
            for d in c.diagnostics if d.severity == "error"]


# Binding -------------------------------------------------------------------------------------


def _worst(statuses: Iterable[CheckStatus]) -> CheckStatus | None:
    found = list(statuses)
    for wanted in ("fail", "unknown", "not_run", "pass"):
        if wanted in found:
            return wanted  # type: ignore[return-value]
    return None


def _label(item: Any, number: int) -> tuple[str, Any]:
    if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str):
        return item
    return f"report-{number}.json", item


def bind(model: Any, *, artifacts: Iterable[Made], reports: Iterable[Any] = (),
         approvals: Iterable[Any] = (), workflow: Workflow | None = None,
         oracles: Iterable[Mapping[str, Any]] = (), approved_losses: Iterable[str] = (),
         doctor: Mapping[str, Any] | None = None, diff: Any = None,
         reproduce: Iterable[str] = (), title: str | None = None, mode: str = "local",
         exclude: Iterable[str] = (), private: Iterable[str] = (),
         generated_at: str | None = None) -> Any:
    """The handover of one workflow. reports: (label, report) pairs or bare reports, each a
    VerificationReport, a runtime gate report (dict, rdsa.runtime-gate) or a physical audit
    (dict, rdsa.physical-audit). approvals: rdsa.project.approval.Approval records, or dicts as
    list_approvals gives them. oracles: the frozen oracles the gates were planned against."""
    from rdsa.handover import Evidence, handover, scrub, seal
    from rdsa.readiness.evidence import PHYSICAL_SCHEMA

    made = {m.target: m for m in artifacts}
    revision = model.identity.model_revision
    oracle_digests = {str(o["digest"]) for o in oracles}
    pairs = [_label(item, n) for n, item in enumerate(reports, 1)]
    rows: list[Applies] = []
    findings: list[Finding] = []
    verification: list[Evidence] = []
    stale: list[str] = []
    gates: list[Mapping[str, Any]] = []
    by_stage: dict[StageId, list[tuple[CheckStatus, str]]] = {s[0]: [] for s in STAGES}
    for label, data in pairs:
        if isinstance(data, Mapping) and data.get("schema") == "rdsa.verification-report":
            data = VerificationReport.model_validate(data)
        if isinstance(data, VerificationReport):
            why = _verification_applies(data, made, revision)
            stage = STAGE_OF_LEVEL.get(data.level)
            rows.append(Applies(report=label, schema="rdsa.verification-report",
                                reference=data.binding, target=data.producer.target,
                                level=data.level, stages=(stage,) if stage else (),
                                status=data.status, applies=not why, why_not=tuple(why)))
            verification.append(Evidence(report=data, location=f"evidence/{label}"))
            if why:
                stale.append(data.binding)
                continue
            if stage is None:
                continue  # a level RDSA does not place in a stage counts for none
            for check in data.checks:
                if check.required:
                    by_stage[stage].append((check.status, f"{label}#{check.id}"))
            findings += _report_findings(data, label, stage)
        elif isinstance(data, Mapping) and data.get("schema") == "rdsa.runtime-gate":
            gates.append(data)
            for applies, section in _gate_sections(data, label, made, revision,
                                                   oracle_digests):
                rows.append(applies)
                if not applies.applies:
                    continue
                for check in section.get("checks") or ():
                    if check.get("required", True):
                        kind = str(check["id"]).split(".", 1)[-1]
                        by_stage[GATE_STAGE.get(kind, "runtime")].append(
                            (check["status"], f"{label}#{check['id']}"))
                findings += _gate_findings(data, section, label)
        elif isinstance(data, Mapping) and data.get("schema") == PHYSICAL_SCHEMA:
            subject = (data.get("subject") or {}).get("model_revision")
            why = [] if not (revision and subject and subject != revision) else [Diagnostic(
                code="REPORT_STALE_REVISION", expected=revision, observed=subject,
                message="the audit is about another model revision")]
            required = set(data.get("required") or ())
            statuses = [c.get("status", "not_run") for c in data.get("checks") or ()
                        if c.get("id") in required]
            rows.append(Applies(report=label, schema=PHYSICAL_SCHEMA,
                                reference=digest_of(dict(data)), level=str(data.get("profile")),
                                stages=("physical",), status=_worst(statuses) or "not_run",
                                applies=not why, why_not=tuple(why)))
            if not why:
                by_stage["physical"] += [(c.get("status", "not_run"), f"{label}#{c['id']}")
                                         for c in data.get("checks") or ()
                                         if c.get("id") in required]
        else:
            from rdsa.contracts.diagnostics import DiagnosticError

            raise DiagnosticError([Diagnostic(
                code="HANDOVER_REPORT_INVALID", category="input", entity=label,
                message="not a VerificationReport, runtime gate report or physical audit",
                next_action="Give reports RDSA wrote.")])
    # Every required runtime of every gate must have applying evidence, or the stage is open.
    for data in gates:
        label = next(lb for lb, d in pairs if d is data)
        counted = {(r.report, r.runtime) for r in rows if r.applies}
        for section in [x for x in data.get("runtimes") or () if x.get("required", True)]:
            if (label, section.get("runtime")) not in counted:
                by_stage["runtime"].append(("not_run", f"{label}#{section.get('runtime')}"))
    stages: list[Stage] = []
    for sid, title, means, not_claimed in STAGES:
        seen = by_stage[sid]
        status = _worst(s for s, _ in seen)
        if status is None:
            status, reason = "not_run", "no applicable evidence for this stage"
        elif status == "pass":
            reason = f"{len(seen)} required check{'s' if len(seen) > 1 else ''} passed"
        else:
            bad = [link for s, link in seen if s == status]
            reason = f"{status}: {', '.join(bad[:4])}" + (" ..." if len(bad) > 4 else "")
        stages.append(Stage(id=sid, title=title, status=status, means=means,
                            not_claimed=not_claimed, reason=reason,
                            evidence=tuple(link for s, link in seen if s == "pass")
                            if status == "pass" else ()))
    status = _worst(s.status for s in stages) or "not_run"
    approved = tuple(_approval(a) for a in approvals)
    conventions = []
    for data in gates:
        conv = data.get("conventions")
        if isinstance(conv, Mapping) and conv not in conventions:
            conventions.append(dict(conv))
    outstanding = tuple(f"{d.code}: {d.message}" for d in (*model.unknowns, *model.unsupported))
    outstanding += tuple(f"no mass or inertia for {link.name}" for link in model.links
                         if link.inertial is None and any(
                             j.child == link.name and j.type != "fixed" for j in model.joints))
    allowed = set(approved_losses)
    losses = _losses(model, made)

    def approved_loss(loss: tuple[str, str, str]) -> bool:
        return loss[1] in allowed or f"{loss[0]}:{loss[1]}" in allowed
    engineering = Engineering(
        approvals=approved, workflow=workflow, artifacts=tuple(made.values()),
        evidence=tuple(rows), conventions=tuple(conventions), stages=tuple(stages),
        findings=tuple(findings), outstanding=outstanding,
        approved_losses=tuple(": ".join(x) for x in losses if approved_loss(x)),
        unapproved_losses=tuple(": ".join(x) for x in losses if not approved_loss(x)),
        status=status, summary={})
    engineering = engineering.model_copy(update={"summary": summary(engineering)})
    if mode == "redacted":
        engineering = Engineering.model_validate(_scrubbed(
            engineering.model_dump(mode="json", by_alias=True),
            lambda text: scrub(text, "redacted", private)))
    bundle = handover(model, title=title, evidence=verification, doctor=doctor, diff=diff,
                      reproduce=reproduce, mode=mode, exclude=exclude,  # type: ignore[arg-type]
                      private=private, stale=stale)
    opened = list(bundle.open_items)
    for done in stages:
        if done.status != "pass":
            opened.append(f"{done.title}: {done.status.upper().replace('_', ' ')}")
    if not approved:
        opened.append("No approval is recorded for this model")
    for a in approved:
        if a.current is False:
            opened.append(f"The approval of {a.component} is not current: {a.reason}")
    if engineering.unapproved_losses:
        opened.append(f"{len(engineering.unapproved_losses)} loss"
                      f"{'es' if len(engineering.unapproved_losses) > 1 else ''} not approved")
    borrowed = sum(not r.applies for r in rows)
    if borrowed:
        opened.append(f"{borrowed} report{'s' if borrowed > 1 else ''} or runtime"
                      f"{'s' if borrowed > 1 else ''} do not apply to these artifacts")
    return seal(bundle.model_copy(update={"engineering": engineering,
                                          "open_items": tuple(dict.fromkeys(opened))}),
                generated_at)


def _approval(approval: Any) -> Approved:
    if isinstance(approval, Approved):
        return approval
    if isinstance(approval, Mapping):
        return Approved.model_validate({k: approval.get(k) for k in Approved.model_fields
                                        if k in approval})
    snap = approval.snapshot
    return Approved(id=approval.id, component=snap.component, profile=snap.profile,
                    revision=snap.revision, current=approval.current, reason=approval.reason,
                    snapshot=snap.model_dump(mode="json"))


def _losses(model: Any, made: Mapping[str, Made]) -> list[tuple[str, str, str]]:
    """(target, feature, kind) of what each exported target approximates, does not support or
    does not check. A feature it maps to its own form is kept, so it is no loss."""
    from rdsa.targets.builtin import default_registry

    registry = default_registry()
    found: list[tuple[str, str, str]] = []
    for target in sorted(made):
        if target not in registry.ids():
            continue
        pre = registry.preflight(model, target, strict=False)
        found += [(target, x.feature, x.kind) for x in pre.losses
                  if x.kind not in ("preserved", "mapped")]
    return found


def _scrubbed(value: Any, clean: Any) -> Any:
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [_scrubbed(v, clean) for v in value]
    if isinstance(value, dict):
        return {clean(k) if isinstance(k, str) else k: _scrubbed(v, clean)
                for k, v in value.items()}
    return value


# The short answer ----------------------------------------------------------------------------


def summary(e: Engineering, limit: int = 5) -> dict[str, Any]:
    """What an agent needs first: the verdict per stage, the first findings, and where to look.
    Links point into the bundle (handover.json, evidence/)."""
    # One finding of each check and code first, so that a reversed joint is not hidden behind
    # the frames it moves; then the rest, in stage order.
    order = sorted(e.findings, key=lambda f: ([s[0] for s in STAGES].index(f.stage),
                                              f.report, f.runtime or "", f.check))
    seen: set[tuple[str | None, str, str]] = set()
    lead: list[Finding] = []
    rest: list[Finding] = []
    for f in order:
        key = (f.runtime or f.target, f.check, f.code)
        (rest if key in seen else lead).append(f)
        seen.add(key)
    first = (lead + rest)[:limit]
    return {
        "status": e.status,
        "approvals": [{"id": a.id, "component": a.component, "current": a.current}
                      for a in e.approvals],
        "workflow": e.workflow.id if e.workflow else None,
        "stages": {s.id: s.status for s in e.stages},
        "findings": [{
            "where": f"{f.runtime or f.target}: {f.check}", "code": f.code,
            "entity": f.entity, "sample": f.sample, "deviation": f.deviation,
            "tolerance": f.tolerance, "unit": f.unit,
            "evidence": f"evidence/{f.report}"} for f in first],
        "more_findings": max(0, len(e.findings) - limit),
        "not_applicable": [f"{r.report}{'#' + r.runtime if r.runtime else ''}: "
                           f"{r.why_not[0].code}" for r in e.evidence if not r.applies],
        "outstanding": len(e.outstanding),
        "unapproved_losses": list(e.unapproved_losses),
        "read": "handover.json#engineering, index.html#engineering",
        "notice": NOTICE,
    }


def agent_text(h: Any) -> str:
    """A few lines for an agent or a chat: the same facts as summary, as text."""
    e: Engineering = h.engineering
    s = e.summary
    lines = [f"Handover {h.digest[:19]}… of {h.model}: {e.status.upper()}",
             "Stages: " + ", ".join(f"{k} {v}" for k, v in s["stages"].items())]
    for a in e.approvals:
        lines.append(f"Approval of {a.component}: {a.id[:19]}…" + (
            "" if a.current is not False else f" (not current: {a.reason})"))
    if not e.approvals:
        lines.append("Approval: none recorded")
    for f in s["findings"]:
        measured = "" if f["deviation"] is None else (
            f", off by {f['deviation']:.6g} {f['unit'] or ''} (tolerance "
            f"{f['tolerance']:.3g})" if f["tolerance"] is not None else
            f", off by {f['deviation']:.6g} {f['unit'] or ''}")
        lines.append(f"- {f['code']} at {f['where']}: {f['entity']}"
                     + (f" at {f['sample']}" if f["sample"] else "") + measured
                     + f" [{f['evidence']}]")
    if s["more_findings"]:
        lines.append(f"- and {s['more_findings']} more in handover.json")
    for item in s["not_applicable"]:
        lines.append(f"- not applicable: {item}")
    lines.append(NOTICE)
    return "\n".join(lines) + "\n"


def write_evidence(h: Any, folder: Path, reports: Iterable[Any],
                   private: Iterable[str] = ()) -> list[Path]:
    """Copy each report into folder/evidence/<label>, scrubbed in redacted mode, and write
    agent.txt. The artifact itself is never written to."""
    from rdsa.handover import scrub

    private = tuple(private)
    texts: dict[str, str] = {}
    for n, item in enumerate(reports, 1):
        label, data = _label(item, n)
        if isinstance(data, VerificationReport):
            data = data.model_dump(mode="json", by_alias=True)
        if h.mode == "redacted":
            data = _scrubbed(data, lambda text: scrub(text, "redacted", private))
        texts[f"evidence/{Path(label).name}"] = json.dumps(data, indent=1, sort_keys=True,
                                                           ensure_ascii=False) + "\n"
    texts["agent.txt"] = agent_text(h)
    if h.mode == "redacted":
        for name, text in texts.items():
            if any(p and p in text for p in private):
                raise ValueError(f"{name} would contain a private value; nothing was written")
    written = []
    for name, text in texts.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


__all__ = ["Applies", "Approved", "Engineering", "Finding", "Made", "Stage", "Workflow",
           "agent_text", "bind", "summary", "write_evidence"]
