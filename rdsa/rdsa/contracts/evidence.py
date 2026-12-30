"""VerificationReport: what was checked, on exactly which bytes (#236).

A report names its subject by content: the sha256 of a file, or of the canonical inventory of a
directory. It is kept outside the bytes it names. It also records what made the artifact (target,
exporter and options) and which runtimes checked it, so it cannot be reused for other bytes,
options or runtime versions: ``applies_to`` says why not.

Each check is pass, fail, unknown or not_run. A level, such as ``build``, names the checks it
requires. The report passes only if every required check passed: a failure blocks it, and an
unknown or a check that did not run never counts as success. The first blocking diagnostic is
named, and every other finding is kept.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import traceback
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from .diagnostics import Check, CheckStatus, Contract, Diagnostic, overall

SCHEMA = "rdsa.verification-report"
VERSION = "1.0"


# Identity of the bytes ------------------------------------------------------------------------


class InventoryEntry(Contract):
    path: str  # relative, with /
    size: int
    sha256: str


class ArtifactIdentity(Contract):
    kind: Literal["file", "directory"]
    # file: "sha256:<hex>" of its bytes. directory: of its inventory, the lines
    # "<sha256> <size> <path>\n" sorted by path (rdsa.workspace.staging writes the same).
    digest: str
    files: int
    bytes: int


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(top: Path) -> list[InventoryEntry]:
    """Every regular file under a directory, sorted by path. A link or a device is refused: it
    would make the identity depend on something outside."""
    entries = []
    for folder, folders, names in os.walk(top):
        folders.sort()
        for name in [*folders, *names]:
            path = Path(folder, name)
            mode = path.lstat().st_mode
            shown = path.relative_to(top).as_posix()
            if stat.S_ISLNK(mode) or not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValueError(f"{shown} is not a regular file or folder")
            if stat.S_ISREG(mode):
                entries.append(InventoryEntry(path=shown, size=path.stat().st_size,
                                              sha256=sha256_file(path)))
    return sorted(entries, key=lambda e: e.path)


def inventory_digest(entries: Iterable[InventoryEntry]) -> str:
    lines = "".join(f"{e.sha256} {e.size} {e.path}\n"
                    for e in sorted(entries, key=lambda e: e.path))
    return "sha256:" + hashlib.sha256(lines.encode()).hexdigest()


def identify(path: Path) -> ArtifactIdentity:
    """The identity of a file or a directory, read now."""
    if path.is_symlink():
        raise ValueError(f"{path.name} is a link")
    if path.is_file():
        return ArtifactIdentity(kind="file", digest="sha256:" + sha256_file(path), files=1,
                                bytes=path.stat().st_size)
    entries = inventory(path)
    return ArtifactIdentity(kind="directory", digest=inventory_digest(entries),
                            files=len(entries), bytes=sum(e.size for e in entries))


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_of(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(value).encode()).hexdigest()


# The report ----------------------------------------------------------------------------------


class Subject(Contract):
    artifact: ArtifactIdentity
    model_revision: str | None = None  # assembly.json revision; None where no xacro ran
    recipe_sha256: str | None = None
    assets_sha256: str | None = None


class Producer(Contract):
    target: str  # exporter id, such as ros2_description
    target_version: str  # such as jazzy, or the version of a file format
    exporter: str  # id and version of the code that wrote it
    options: dict[str, Any] = Field(default_factory=dict)
    options_sha256: str = ""


class Runtime(Contract):
    name: str  # such as ros2, colcon, mujoco
    version: str | None  # None: not available
    detail: str | None = None


class VerificationReport(Contract):
    schema_: Literal["rdsa.verification-report"] = Field(default="rdsa.verification-report",
                                                         alias="schema")
    version: str = VERSION
    level: str  # such as generated, static, build, runtime
    subject: Subject
    producer: Producer
    runtimes: tuple[Runtime, ...] = ()
    required: tuple[str, ...]  # ids of the checks this level needs
    checks: tuple[Check, ...]
    status: CheckStatus
    blocking: Diagnostic | None = None  # the first reason it did not pass
    binding: str  # digest of subject, producer, runtimes and level: what the report is about


def producer(target: str, target_version: str, exporter: str,
             options: Mapping[str, Any] | None = None) -> Producer:
    options = dict(options or {})
    return Producer(target=target, target_version=target_version, exporter=exporter,
                    options=options, options_sha256=digest_of(options))


def _binding(level: str, subject: Subject, made_by: Producer,
             runtimes: Iterable[Runtime]) -> str:
    return digest_of({"level": level, "subject": subject.model_dump(mode="json"),
                      "producer": made_by.model_dump(mode="json"),
                      "runtimes": [r.model_dump(mode="json") for r in runtimes]})


def report(level: str, subject: Subject, made_by: Producer, checks: Iterable[Check],
           required: Iterable[str], runtimes: Iterable[Runtime] = ()) -> VerificationReport:
    """The report of these checks. A required check that is not among them is not_run."""
    checks = list(checks)
    required = tuple(required)
    ran = {c.id for c in checks}
    for check_id in required:
        if check_id not in ran:
            checks.append(Check(id=check_id, status="not_run", summary="not run", diagnostics=(
                Diagnostic(code="CHECK_NOT_RUN", severity="info", entity=check_id,
                           message=f"the check {check_id} did not run",
                           next_action="Run it at this level, or ask for a lower level."),)))
    checks = [c.model_copy(update={"required": c.id in required}) for c in checks]
    status = overall(checks)
    blocking = None
    if status != "pass":
        for wanted in ("fail", "unknown", "not_run"):
            first = next((c for c in checks if c.required and c.status == wanted), None)
            if first is not None:
                blocking = first.diagnostics[0] if first.diagnostics else Diagnostic(
                    code="CHECK_" + wanted.upper(), entity=first.id,
                    message=f"the required check {first.id} is {wanted}")
                break
    runtimes = tuple(runtimes)
    return VerificationReport(level=level, subject=subject, producer=made_by,
                              runtimes=runtimes, required=required, checks=tuple(checks),
                              status=status, blocking=blocking,
                              binding=_binding(level, subject, made_by, runtimes))


def applies_to(old: VerificationReport, artifact: ArtifactIdentity, made_by: Producer,
               runtimes: Iterable[Runtime] | None = None) -> list[Diagnostic]:
    """Why an earlier report does not hold for these bytes, options and runtimes: [] if it
    does. A digest says which bytes; it never permits running them."""
    found = []
    if old.binding != _binding(old.level, old.subject, old.producer, old.runtimes):
        found.append(Diagnostic(code="REPORT_TAMPERED", message="the report does not match its "
                                "own binding", next_action="Verify the artifact again."))
    if old.subject.artifact.digest != artifact.digest:
        found.append(Diagnostic(code="REPORT_STALE_BYTES", entity="artifact",
                                expected=old.subject.artifact.digest, observed=artifact.digest,
                                message="the bytes changed since the report",
                                next_action="Verify the artifact again."))
    for key in ("target", "target_version", "exporter", "options_sha256"):
        if getattr(old.producer, key) != getattr(made_by, key):
            found.append(Diagnostic(
                code="REPORT_PRODUCER_CHANGED", entity=key, expected=getattr(old.producer, key),
                observed=getattr(made_by, key),
                message=f"the {key.replace('_', ' ')} differs from the report's",
                next_action="Export and verify again with these settings."))
    if runtimes is not None:
        now = {r.name: r.version for r in runtimes}
        for runtime in old.runtimes:
            if runtime.name in now and now[runtime.name] != runtime.version:
                found.append(Diagnostic(
                    code="REPORT_RUNTIME_CHANGED", entity=runtime.name,
                    expected=runtime.version, observed=now[runtime.name],
                    message=f"{runtime.name} is another version than the report's",
                    next_action="Verify again with this runtime."))
    return found


# Running checks so that each one's evidence survives ------------------------------------------


_SECRET = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL)", re.IGNORECASE)


def redact(text: str, environ: Mapping[str, str] | None = None) -> str:
    """Text for a report: the home folder as ~, and the values of secret variables hidden."""
    environ = os.environ if environ is None else environ
    for name, value in environ.items():
        if _SECRET.search(name) and len(value) >= 8:
            text = text.replace(value, "[redacted]")
    home = environ.get("HOME")
    if home and len(home) > 1:
        text = text.replace(home.rstrip("/") + "/", "~/")
    return text


def _redacted(d: Diagnostic) -> Diagnostic:
    return d.model_copy(update={k: redact(v) for k in ("message", "evidence", "entity")
                                if isinstance(v := getattr(d, k), str)})


class Recorder:
    """Runs checks one by one. A check that raises becomes a failed check with an INTERNAL_
    diagnostic, and the checks after it still run: what was found before stays."""

    def __init__(self) -> None:
        self.checks: list[Check] = []

    def add(self, check: Check) -> Check:
        check = check.model_copy(update={"diagnostics": tuple(map(_redacted, check.diagnostics))})
        self.checks.append(check)
        return check

    def run(self, check_id: str, function: Callable[[], Check | tuple[CheckStatus,
                                                                     list[Diagnostic]]]) -> Check:
        try:
            result = function()
        except Exception as error:  # recorded, not lost
            detail = "".join(traceback.format_exception_only(type(error), error)).strip()
            return self.add(Check(id=check_id, status="fail", summary="the check broke",
                                  diagnostics=(Diagnostic(
                                      code="INTERNAL_CHECK_ERROR", entity=check_id,
                                      message=f"the check {check_id} raised an error",
                                      evidence=detail,
                                      next_action="Report this; the other checks still ran."),)))
        if isinstance(result, Check):
            return self.add(result)
        status, diagnostics = result
        return self.add(Check(id=check_id, status=status, diagnostics=tuple(diagnostics)))


# assembly.json v1 checks ---------------------------------------------------------------------


def checks_from_manifest_v1(checks: Mapping[str, Any] | None) -> list[Check]:
    """The "checks" of assembly.json v1, as checks: true is pass, false fail, null unknown (with
    the meshes that were not looked at), and a key that is not there not_run."""
    checks = checks or {}
    found = []
    for key, check_id in (("one_tree_from_world", "one_tree"),
                          ("all_meshes_exist", "meshes_present")):
        value = checks.get(key, "absent")
        if value is True:
            found.append(Check(id=check_id, status="pass"))
        elif value is False:
            found.append(Check(id=check_id, status="fail", diagnostics=(Diagnostic(
                code="MESH_MISSING" if check_id == "meshes_present" else "URDF_NOT_ONE_TREE",
                message=f"assembly.json says {key} is false"),)))
        elif value is None:
            unchecked = checks.get("unchecked_meshes") or []
            found.append(Check(id=check_id, status="unknown", diagnostics=tuple(
                Diagnostic(code="MESH_UNCHECKED", severity="warning",
                           entity=m.get("address") if isinstance(m, Mapping) else str(m),
                           role=f"{m.get('kind')} mesh" if isinstance(m, Mapping) else None,
                           message="this mesh was not looked at",
                           next_action="Fetch it and verify again, or accept it as unchecked.")
                for m in unchecked) or (Diagnostic(code="MESH_UNCHECKED", severity="warning",
                                                   message=f"{key} is null"),)))
        else:
            found.append(Check(id=check_id, status="not_run"))
    return found
