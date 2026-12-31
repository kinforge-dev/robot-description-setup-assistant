"""rdsa-ci check and accept (#315): Doctor and the mechanical diff against a reviewed baseline.

Trust. The models are read from the working tree, which in a pull request is the contribution.
The policy and the baseline are read from the base revision (git show, nothing checked out or
run) when one is given, so a contribution cannot accept its own failures or changes: an edited
baseline is reported as proposed and used only by a run that passes allow_baseline_update,
which a reviewed, trusted job does. In untrusted mode, the default, no execution profile runs:
a required one is listed as not run, and the job is incomplete, never green.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from rdsa.ci.policy import (
    BASELINE_FILE,
    Accepted,
    Baseline,
    ModelBaseline,
    ModelPolicy,
    Policy,
    parse_baseline,
    parse_policy,
)
from rdsa.ci.report import EXIT_CODES, CiReport, Item, ModelResult, Outcome
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.doctor import DoctorInput, DoctorReport, diagnose
from rdsa.workspace.roots import Workspace

REV = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/~^-]{0,199}$")


@dataclass(frozen=True)
class CheckOptions:
    policy: str = "rdsa-ci.yaml"  # relative to the repository
    base_rev: str | None = None  # read policy and baseline from this revision
    mode: Literal["untrusted", "trusted"] = "untrusted"
    allow_baseline_update: bool = False  # only in a trusted, reviewed run
    reuse_runtime: bool = True  # changed-only: reuse a profile pass on identical inputs
    run: dict[str, Any] = field(default_factory=dict)


@dataclass
class Source:
    """Where the trusted policy and baseline come from."""

    repo: Path
    rev: str | None

    @property
    def name(self) -> str:
        return f"git:{self.rev}" if self.rev else "working-tree"

    def read(self, path: str) -> str | None:
        if self.rev is None:
            file = self.repo / path
            return file.read_text() if file.is_file() else None
        done = subprocess.run(["git", "-C", str(self.repo), "show", f"{self.rev}:./{path}"],
                              capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL)
        return done.stdout if done.returncode == 0 else None


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode() if isinstance(text, str) else text).hexdigest()


def _error(kind: Literal["config", "infrastructure"], code: str, message: str,
           next_action: str | None = None, **extra: Any) -> Item:
    return Item(kind=kind, code=code, message=message, next_action=next_action, **extra)


def mesh_digests(workspace: Workspace, model: ModelPolicy, report: DoctorReport,
                 urdf_text: str) -> dict[str, str | None]:
    """sha256 of every mesh the URDF names, resolved as Doctor resolves it; None if absent."""
    from rdsa.doctor.profiles import _resolve

    packages = {p.name: p.path for p in report.packages}
    entry = report.entry or model.entry
    found: dict[str, str | None] = {}
    for mesh in ET.fromstring(urdf_text).iter("mesh"):
        uri = mesh.get("filename") or ""
        if uri in found:
            continue
        file = _resolve(workspace, "", entry, uri, packages)
        found[uri] = _sha(file.read_bytes()) if file is not None else None
    return found


def _doctor(workspace: Workspace, model: ModelPolicy, profiles: tuple[str, ...]
            ) -> DoctorReport:
    return diagnose(workspace, DoctorInput(path=model.path, entry=model.entry,
                                           target=model.target, profiles=profiles))


def _finding_item(model: str, finding: Any) -> Item:
    return Item(kind="finding", model=model, id=finding.id, code=finding.code,
                severity=finding.severity, message=finding.message,
                file=finding.path if finding.path and "!/" not in finding.path else None,
                entity=finding.entity, next_action=finding.next_action,
                detail={"group": finding.group, "observed": finding.observed,
                        "caused_by": list(finding.caused_by)})


def _model(repo: Path, scratch: Path, policy: Policy, model: ModelPolicy,
           baseline: ModelBaseline | None, baseline_urdf: str | None,
           options: CheckOptions) -> ModelResult:
    workspace = Workspace(repo, scratch)
    static = _doctor(workspace, model, ())
    if static.needs_choice:
        raise DiagnosticError([Diagnostic(
            code="CI_POLICY_INVALID", category="input", entity=model.name,
            message=f"entry {model.entry} is not one description under {model.path}",
            observed=list(static.entry_points),
            next_action="Set entry to one of the observed descriptions.")])
    new: list[Item] = []
    debt: list[Item] = []
    unrun: list[Item] = []
    notices: list[Item] = []
    profiles: dict[str, str] = {}
    report = static
    wanted = model.profiles
    if wanted and options.mode == "trusted":
        reusable = [p for p in wanted if options.reuse_runtime and baseline is not None
                    and baseline.input_digest == static.input_digest
                    and baseline.profiles.get(p) == "pass"]
        for name in reusable:
            profiles[name] = "reused"
        to_run = tuple(p for p in wanted if p not in reusable)
        if to_run:
            report = _doctor(workspace, model, to_run)
        for run in report.profiles:
            profiles[run.id] = run.status
    elif wanted:
        for name in wanted:
            profiles[name] = "not_run"
            unrun.append(Item(kind="unrun", model=model.name, code="CI_PROFILE_NOT_RUN",
                              id=f"runtime.{name}", message=f"the required profile {name} does "
                              "not run in untrusted mode", entity=name,
                              next_action="It runs in the trusted job after review, or locally "
                                          "with rdsa-ci check --mode trusted."))
    accepted = baseline.accepted if baseline else {}
    seen = set()
    for finding in report.findings:
        seen.add(finding.id)
        item = _finding_item(model.name, finding)
        if finding.id in accepted:
            reason = accepted[finding.id].reason
            debt.append(item.model_copy(update={"detail": {**item.detail, "reason": reason}}))
        elif finding.severity == "error" or (finding.severity == "warning"
                                              and policy.fail_on.warnings):
            if finding.check.startswith("runtime.") and finding.category == "environment":
                unrun.append(item.model_copy(update={"kind": "unrun"}))
            else:
                new.append(item)
        elif finding.severity == "warning":
            notices.append(item)
    for check in report.checks:
        if not check.required or check.status != "not_run":
            continue
        name = check.id.removeprefix("runtime.")
        if profiles.get(name) == "reused" or any(
                u.id == check.id or (check.id.startswith("runtime.") and u.entity == name)
                for u in unrun):
            continue
        unrun.append(Item(kind="unrun", model=model.name, code="CI_CHECK_NOT_RUN",
                          id=check.id, message=f"the required check {check.id} did not run"
                          + (f": {check.summary}" if check.summary else ""),
                          next_action="Install its runtime on the trusted runner."))
    resolved = [Item(kind="finding", model=model.name, id=i, code=a.code, severity=a.severity,
                     entity=a.entity, message="accepted debt that this revision no longer has",
                     next_action="Remove it from the baseline with rdsa-ci accept.")
                for i, a in sorted(accepted.items()) if i not in seen]
    changes: list[Item] = []
    diff_status = None
    entry_file = repo / model.path / model.entry
    if baseline is None or baseline_urdf is None:
        unrun.append(Item(kind="unrun", model=model.name, code="CI_BASELINE_MISSING",
                          message="the model has no trusted baseline, so changes were not "
                          "compared", next_action="Run rdsa-ci accept, review and merge it."))
    elif not entry_file.is_file():
        new.append(Item(kind="finding", model=model.name, code="CI_ENTRY_MISSING",
                        message=f"{model.entry} does not exist", file=model.entry))
    else:
        from rdsa.changes.mechanical import Tolerances, compare_urdf

        head_text = entry_file.read_text()
        diff = compare_urdf(
            baseline_urdf, head_text, before_digests=dict(baseline.meshes),
            after_digests=mesh_digests(workspace, model, static, head_text),
            configurations={"zero": {}, **model.poses}, frames=list(model.frames)
            if model.frames else None, relative_to=model.relative_to,
            tolerances=Tolerances(position_m=policy.tolerances.position_m,
                                  angle_rad=policy.tolerances.angle_rad))
        diff_status = diff.status
        file = str(entry_file.relative_to(repo))
        for change in diff.mechanical():
            changes.append(Item(
                kind="change", model=model.name, id=change.entity, code=change.code,
                message=change.message, file=file, entity=change.entity,
                next_action="If the change is intended, update the baseline with rdsa-ci "
                            "accept in this change; a reviewer approves it.",
                detail={"category": change.category, "field": change.field,
                        "before": change.before, "after": change.after,
                        "delta": change.delta, "unit": change.unit, "role": change.role}))
        for pose in diff.poses:
            if pose.distance_m is not None and (
                    pose.distance_m > policy.tolerances.position_m
                    or (pose.angle_rad or 0) > policy.tolerances.angle_rad):
                cause = pose.attributed_to
                changes.append(Item(
                    kind="change", model=model.name, id=f"{pose.frame}@{pose.configuration}",
                    code="CI_POSE_MOVED", file=file, entity=pose.frame,
                    message=f"{pose.frame} moved {pose.distance_m * 1000:.3f} mm and turned "
                            f"{pose.angle_rad or 0:.6f} rad at {pose.configuration}"
                            + (f", first at {cause.joint} {cause.code}" if cause else ""),
                    detail={"delta_xyz_m": pose.delta_xyz_m,
                            "relative_delta_xyz_m": pose.relative_delta_xyz_m,
                            "attributed_to": cause.model_dump(mode="json") if cause else None}))
        if diff.status == "unknown" or not diff.complete:
            for d in diff.diagnostics:
                unrun.append(Item(kind="unrun", model=model.name, code=d.code,
                                  message=d.message, entity=d.entity, file=file,
                                  severity=d.severity, next_action=d.next_action))
            for change in diff.changes:
                if change.category == "unknown":
                    unrun.append(Item(kind="unrun", model=model.name, code=change.code,
                                      message=change.message, entity=change.entity, file=file,
                                      next_action="Make the input readable so it can be "
                                                  "compared with the baseline."))
        if policy.fail_on.changes:
            new += changes
    return ModelResult(
        name=model.name, entry=model.entry, doctor_status=report.status,
        input_digest=static.input_digest, diff_status=diff_status, new_failures=tuple(new),
        accepted_debt=tuple(debt), resolved_debt=tuple(resolved), unrun_required=tuple(unrun),
        changes=tuple(changes), notices=tuple(notices), profiles=profiles)


def _trusted(repo: Path, options: CheckOptions) -> tuple[Policy, Baseline | None, Source,
                                                          str, list[Item], str]:
    """The policy and baseline to use, where they are from, and baseline_update."""
    notices: list[Item] = []
    head = Source(repo, None)
    base = Source(repo, options.base_rev) if options.base_rev else head
    if options.base_rev and not REV.fullmatch(options.base_rev):
        raise DiagnosticError([Diagnostic(code="CI_BASE_INVALID", category="input",
                                          message="the base revision is not a plain git name",
                                          observed=options.base_rev[:100])])
    head_text = head.read(options.policy)
    base_text = base.read(options.policy)
    update = "none"
    if head_text is None and base_text is None:
        raise DiagnosticError([Diagnostic(code="CI_POLICY_MISSING", category="input",
                                          message=f"there is no {options.policy}",
                                          next_action="Add the policy; see docs/ci.md.")])
    head_policy = parse_policy(head_text, options.policy) if head_text is not None else None
    use_head = options.allow_baseline_update or base_text is None
    policy = head_policy if use_head and head_policy else parse_policy(base_text or "",
                                                                         options.policy)
    source = head if use_head else base

    def baseline_of(where: Source, chosen: Policy) -> tuple[Baseline | None, dict[str, str]]:
        text = where.read(f"{chosen.baseline}/{BASELINE_FILE}")
        if text is None:
            return None, {}
        found = parse_baseline(text, f"{where.name}:{chosen.baseline}/{BASELINE_FILE}")
        copies = {}
        for name, entry in found.models.items():
            copy = where.read(f"{chosen.baseline}/{entry.urdf}")
            if copy is not None and _sha(copy) == entry.urdf_sha256:
                copies[name] = copy
        return found, copies

    baseline, copies = baseline_of(source, policy)
    if options.base_rev:
        head_baseline = head.read(f"{(head_policy or policy).baseline}/{BASELINE_FILE}")
        base_baseline = base.read(f"{policy.baseline}/{BASELINE_FILE}")
        edited = head_text != base_text or head_baseline != base_baseline
        if edited:
            update = "applied" if use_head and base_text is not None else "proposed"
            if base_text is None and not options.allow_baseline_update:
                update = "proposed"
                baseline, copies = None, {}  # nothing trusted yet
            notices.append(Item(
                kind="config", code="CI_BASELINE_EDITED", severity="info",
                message="this change edits the policy or the baseline"
                + ("; a trusted run used the edit" if update == "applied" else
                   "; the edit is not used until it is reviewed and merged"),
                next_action=None if update == "applied" else
                "A maintainer reviews the baseline change; after the merge it is trusted."))
    return policy, baseline, source, update, notices, json.dumps(copies)


def check(repo: Path, options: CheckOptions | None = None) -> CiReport:
    """Run the policy's checks on the working tree of repo."""
    options = options or CheckOptions()
    repo = repo.resolve()
    errors: list[Item] = []
    results: list[ModelResult] = []
    policy_source = "working-tree"
    update = "none"
    policy_sha = ""
    try:
        policy, baseline, source, update, notices, copies_json = _trusted(repo, options)
        copies: dict[str, str] = json.loads(copies_json)
        policy_source = source.name
        policy_sha = _sha(source.read(options.policy) or "")
        with tempfile.TemporaryDirectory(prefix="rdsa-ci-") as scratch:
            for model in policy.models:
                entry = baseline.models.get(model.name) if baseline else None
                results.append(_model(repo, Path(scratch), policy, model, entry,
                                      copies.get(model.name), options))
        if notices and results:
            first = results[0]
            results[0] = first.model_copy(update={"notices": (*notices, *first.notices)})
    except DiagnosticError as error:
        for d in error.diagnostics:
            kind: Literal["config", "infrastructure"] = "config" if d.category in (
                "input", "policy", "artifact", None) else "infrastructure"
            errors.append(_error(kind, d.code, d.message, d.next_action, entity=d.entity,
                                 file=d.path, detail=d.observed))
    except (OSError, subprocess.SubprocessError) as error:
        errors.append(_error("infrastructure", "CI_INFRASTRUCTURE", str(error),
                             "Check the runner: disk, git and permissions."))
    outcome: Outcome
    if any(e.kind == "config" for e in errors):
        outcome = "invalid_config"
    elif errors:
        outcome = "infrastructure_error"
    elif any(m.new_failures for m in results):
        outcome = "new_failures"
    elif any(m.unrun_required for m in results):
        outcome = "incomplete"
    else:
        outcome = "pass"
    new = sum(len(m.new_failures) for m in results)
    unrun = sum(len(m.unrun_required) for m in results)
    debt = sum(len(m.accepted_debt) for m in results)
    summary = {"pass": f"{len(results)} models pass" + (f", {debt} accepted debt" if debt
                                                        else ""),
               "new_failures": f"{new} new failures in "
                               f"{sum(bool(m.new_failures) for m in results)} models",
               "incomplete": f"no new failure, but {unrun} required checks did not run",
               "invalid_config": "the configuration is invalid: " +
                                 (errors[0].message if errors else ""),
               "infrastructure_error": "the runner failed: " +
                                       (errors[0].message if errors else "")}[outcome]
    return CiReport(outcome=outcome, exit_code=EXIT_CODES[outcome], summary=summary,
                    mode=options.mode, policy_source=policy_source, policy_sha256=policy_sha,
                    baseline_update=update,  # type: ignore[arg-type]
                    models=tuple(results), errors=tuple(errors), run=dict(options.run))


def accept(repo: Path, policy_path: str = "rdsa-ci.yaml", reason: str = "",
           mode: Literal["untrusted", "trusted"] = "untrusted") -> Baseline:
    """Write the baseline of the working tree: run on a maintainer's computer, then review the
    diff of the baseline folder like code. Every current finding becomes accepted debt with the
    reason given; profiles are recorded only if they ran and passed (trusted mode)."""
    if not reason.strip():
        raise DiagnosticError([Diagnostic(code="CI_REASON_MISSING", category="input",
                                          message="accepting a baseline needs a reason",
                                          next_action="Pass --reason, such as the ticket.")])
    repo = repo.resolve()
    text = (repo / policy_path).read_text()
    policy = parse_policy(text, policy_path)
    folder = repo / policy.baseline
    folder.mkdir(parents=True, exist_ok=True)
    models: dict[str, ModelBaseline] = {}
    with tempfile.TemporaryDirectory(prefix="rdsa-ci-") as scratch:
        workspace = Workspace(repo, scratch)
        for model in policy.models:
            report = _doctor(workspace, model, model.profiles if mode == "trusted" else ())
            entry_file = repo / model.path / model.entry
            urdf = entry_file.read_text()
            copy = f"{model.name}.urdf"
            (folder / copy).write_text(urdf)
            models[model.name] = ModelBaseline(
                urdf=copy, urdf_sha256=_sha(urdf),
                meshes=mesh_digests(workspace, model, report, urdf),
                input_digest=report.input_digest,
                accepted={f.id: Accepted(code=f.code, severity=f.severity, entity=f.entity,
                                         reason=reason) for f in report.findings},
                profiles={r.id: r.status for r in report.profiles if r.status == "pass"})
    baseline = Baseline(policy_sha256=_sha(text), models=models)
    (folder / BASELINE_FILE).write_text(json.dumps(baseline.model_dump(mode="json"), indent=2,
                                                   sort_keys=True) + "\n")
    return baseline
