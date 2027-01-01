"""Reports, read as evidence for the readiness matrix (#331).

Each kind of report RDSA writes becomes a list of Evidence: one check, its status, the report it
comes from and what that report was about (the bytes, options and runtime versions). Reports are
read as JSON, as they are stored, so a report of an older RDSA or of another process can be used;
nothing is recomputed and nothing is run.

| Report | schema | Evidence keys |
|---|---|---|
| VerificationReport (#236) | rdsa.verification-report | verify.<target>.<check> |
| DoctorReport (#311) | rdsa.doctor/1 | doctor.<check> |
| Physical audit (#251) | rdsa.physical-audit | physical.<profile>.<check> |
| Paired-runtime gate (#316) | rdsa.runtime-gate | gate.<check>, such as gate.mujoco.frames |
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import Field

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import digest_of

PHYSICAL_SCHEMA = "rdsa.physical-audit"
STATUSES = ("pass", "fail", "unknown", "not_run")


class Evidence(Contract):
    key: str = Field(description="Such as verify.mjcf.mjcf_compile or doctor.geometry.collision")
    status: CheckStatus
    required_by_report: bool = True
    summary: str = ""
    schema_: str = Field(alias="schema")
    report: str = Field(description="Label of the report, such as its file name")
    reference: str = Field(description="The report's own digest: binding, verdict or input")
    target: str | None = None
    options_sha256: str | None = None
    subjects: tuple[str, ...] = Field(default=(), description="Digests of what was checked")
    runtimes: dict[str, str | None] = Field(default_factory=dict)
    scope: str = ""

    @property
    def link(self) -> str:
        return f"{self.report}#{self.reference[:19]}:{self.key}"


def _invalid(label: str, message: str) -> DiagnosticError:
    return DiagnosticError([Diagnostic(
        code="READINESS_REPORT_INVALID", category="input", entity=label, message=message,
        next_action="Give a report RDSA wrote: a VerificationReport, a DoctorReport, a "
                    "physical audit or a runtime gate report.")])


def _status(value: Any, label: str) -> CheckStatus:
    if value not in STATUSES:
        raise _invalid(label, f"a check has the status {value!r}")
    return value  # type: ignore[no-any-return]


def _checks(raw: Any, label: str) -> list[Mapping[str, Any]]:
    if not isinstance(raw, list) or not all(isinstance(c, Mapping) and isinstance(
            c.get("id"), str) for c in raw):
        raise _invalid(label, "the report has no list of checks with ids")
    return raw


def _verification(data: Mapping[str, Any], label: str) -> list[Evidence]:
    producer = data.get("producer") or {}
    subject = (data.get("subject") or {}).get("artifact") or {}
    target = producer.get("target")
    if not isinstance(target, str):
        raise _invalid(label, "the report names no target")
    runtimes = {r["name"]: r.get("version") for r in data.get("runtimes") or ()
                if isinstance(r, Mapping) and "name" in r}
    required = set(data.get("required") or ())
    return [Evidence(
        key=f"verify.{target}.{c['id']}", status=_status(c.get("status"), label),
        required_by_report=c["id"] in required, summary=str(c.get("summary") or ""),
        schema=str(data.get("schema")), report=label,
        reference=str(data.get("binding") or digest_of(dict(data))), target=target,
        options_sha256=producer.get("options_sha256"),
        subjects=tuple(d for d in (subject.get("digest"),) if d), runtimes=runtimes,
        scope=f"level {data.get('level')} of {target}") for c in _checks(data.get("checks"),
                                                                           label)]


def _doctor(data: Mapping[str, Any], label: str) -> list[Evidence]:
    runtimes = {}
    for run in data.get("profiles") or ():
        if isinstance(run, Mapping):
            runtimes.update({k: v for k, v in (run.get("runtime") or {}).items()})
    digest = str(data.get("input_digest") or "")
    return [Evidence(
        key=f"doctor.{c['id']}", status=_status(c.get("status"), label),
        required_by_report=bool(c.get("required", True)), summary=str(c.get("summary") or ""),
        schema=str(data.get("schema_version")), report=label,
        reference=digest or digest_of(dict(data)), subjects=(digest,) if digest else (),
        runtimes=runtimes, scope=str(data.get("tested_scope") or ""))
        for c in _checks(data.get("checks"), label)]


def _physical(data: Mapping[str, Any], label: str) -> list[Evidence]:
    profile = data.get("profile")
    if not isinstance(profile, str):
        raise _invalid(label, "the audit names no profile")
    required = set(data.get("required") or ())
    subject = (data.get("subject") or {}).get("model_revision")
    return [Evidence(
        key=f"physical.{profile}.{c['id']}", status=_status(c.get("status"), label),
        required_by_report=c["id"] in required, summary=str(c.get("summary") or ""),
        schema=PHYSICAL_SCHEMA, report=label, reference=digest_of(dict(data)),
        subjects=(subject,) if subject else (), scope=f"physical audit for {profile}")
        for c in _checks(data.get("checks"), label)]


GATE_TARGETS = {"tf": "ros2_description", "mujoco": "mjcf"}  # runtime -> export it loads


def _gate(data: Mapping[str, Any], label: str) -> list[Evidence]:
    if str(data.get("version", "")).split(".")[0] != "1":
        raise _invalid(label, f"runtime gate report version {data.get('version')} is not 1.x")
    # subject.artifacts is optional: {target: digest} of what was exported. Each runtime's own
    # artifact (an ArtifactIdentity, null when it did not run) is what it loaded.
    artifacts = (data.get("subject") or {}).get("artifacts") or {}
    subjects = tuple(sorted(str(d) for d in artifacts.values() if isinstance(d, str)))
    reference = str(data.get("verdict_sha256") or digest_of(dict(data)))
    found: list[Evidence] = []
    loaded: list[str] = []
    for section in data.get("runtimes") or ():
        if not isinstance(section, Mapping):
            raise _invalid(label, "a runtime section is not an object")
        versions = {v["name"]: v.get("version") for v in section.get("versions") or ()
                    if isinstance(v, Mapping) and "name" in v}
        identity = section.get("artifact") or {}
        # The runtime's own identity is of the folder it loaded, subject.artifacts of the
        # export it came from (before #475 MuJoCo's was of the model folder one level down):
        # both name the same bytes.
        exported = artifacts.get(GATE_TARGETS.get(str(section.get("runtime")), ""))
        own = tuple(sorted({d for d in (identity.get("digest") if isinstance(
            identity, Mapping) else None, exported) if isinstance(d, str) and d})) or subjects
        loaded += own
        for c in _checks(section.get("checks"), label):
            found.append(Evidence(
                key=f"gate.{c['id']}", status=_status(c.get("status"), label),
                required_by_report=bool(c.get("required", True)),
                summary=str(c.get("summary") or ""), schema=str(data.get("schema")),
                report=label, reference=reference, subjects=own, runtimes=versions,
                scope=str(data.get("scope") or "")))
    paired = data.get("paired")
    if isinstance(paired, Mapping):
        found.append(Evidence(
            key="gate.paired_runtime", status=_status(paired.get("status"), label),
            summary=str(paired.get("summary") or ""), schema=str(data.get("schema")),
            report=label, reference=reference,
            subjects=tuple(sorted(set(loaded) | set(subjects))),
            scope=str(data.get("scope") or "")))
    return found


READERS = {"rdsa.verification-report": _verification, "rdsa.doctor/1": _doctor,
           PHYSICAL_SCHEMA: _physical, "rdsa.runtime-gate": _gate}


def read(data: Any, label: str) -> list[Evidence]:
    """The evidence of one report, by its schema."""
    if not isinstance(data, Mapping):
        raise _invalid(label, "a report is a JSON object")
    schema = data.get("schema") or data.get("schema_version")
    reader = READERS.get(str(schema))
    if reader is None:
        raise _invalid(label, f"no reader for the schema {schema!r}; readable: "
                              f"{', '.join(sorted(READERS))}")
    return reader(data, label)


def read_all(reports: Iterable[tuple[str, Any]]) -> list[Evidence]:
    found: list[Evidence] = []
    for label, data in reports:
        found += read(data, label)
    return found


def physical_report(audit: Any, model_revision: str | None) -> dict[str, Any]:
    """A physical audit (rdsa.rules.physical.Audit) as a stored report."""
    return {"schema": PHYSICAL_SCHEMA, "version": "1", "profile": audit.profile,
            "subject": {"model_revision": model_revision},
            "required": list(audit.required),
            "checks": [c.model_dump(mode="json") for c in audit.checks]}
