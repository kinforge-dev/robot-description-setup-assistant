"""An engineering handover bundle of one approved model revision (#317).

``handover(model, ...)`` collects what a receiving engineer needs from data that already exists:
the ResolvedModel (sources, terms, transforms, limits, masses, collision shapes, frames), the
VerificationReports it was checked with, a Robot Doctor report (#311) and a ModelDiff against a
baseline (#312). It computes nothing stronger than the evidence says: each check row is copied
from its report with its own status, and a target's declared support comes from the target's
preflight, which is labelled as such and is never a verification.

``write(bundle, folder)`` writes ``handover.json``, ``index.html`` (one self-contained page that
opens offline, with a kinematic diagram as inline SVG and print styles) and ``bom.csv``. The
bundle is written beside the artifact it describes, never into it.

``engineering.bind`` (#475) adds what ties the bundle to one approval, one workflow and the exact
exported artifacts: which report applies to which bytes, the stages from static inspection to
runtime observation, each measured failure with its sample and tolerance, and an agent summary.
A report about other bytes stays listed with ``applies: false`` and never counts.

In ``redacted`` mode, private paths, secrets, excluded assets and their link names in asset rows,
and the sources of values that name a path are left out, and the written files are checked so
that no given private string appears in them.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import Field

from rdsa.contracts.diagnostics import CheckStatus, Contract, Diagnostic
from rdsa.contracts.evidence import VerificationReport, digest_of, redact
from rdsa.contracts.model import Identity, ResolvedModel, Trace
from rdsa.handover.engineering import Engineering

SCHEMA = "rdsa.handover"
VERSION = "1.1"  # 1.1: engineering, and applies on each check row (#475)
Mode = Literal["local", "redacted"]
STATUS_ORDER: tuple[CheckStatus, ...] = ("fail", "unknown", "not_run", "pass")
PRIVATE = "[private]"


class Evidence(Contract):
    """A report, with when and where it was recorded, as the caller knows it."""

    report: VerificationReport
    recorded_at: str | None = Field(default=None, description="ISO 8601, as recorded")
    location: str | None = Field(default=None, description="Where the report is kept")


class Source(Contract):
    instance: str
    part: str | None
    kind: str | None
    package: str | None
    repository: str | None
    commit: str | None
    license: str | None


class Asset(Contract):
    address: str
    sha256: str | None = Field(description="None: not read")
    roles: tuple[str, ...]
    links: tuple[str, ...]
    license: str | None


class JointRow(Contract):
    name: str
    type: str
    parent: str
    child: str
    xyz_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float]
    axis: tuple[float, float, float] | None
    lower: float | None
    upper: float | None
    effort: float | None
    velocity: float | None
    unit: str = Field(description="Of lower and upper: rad or m")
    mimic: str | None
    provenance: str
    source: str | None


class MassRow(Contract):
    link: str
    mass_kg: float | None
    com_m: tuple[float, float, float] | None
    inertia_kg_m2: tuple[float, float, float, float, float, float] | None
    provenance: str
    confidence: str | None
    source: str | None
    user_value: bool = Field(description="A user's override is what an exporter uses")


class CollisionRow(Contract):
    link: str
    collision: tuple[str, ...] = Field(description="Shape of each collision element")
    visual: int


class FrameRow(Contract):
    name: str
    link: str
    xyz_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float]
    provenance: str


class CheckRow(Contract):
    status: CheckStatus
    check: str
    required: bool
    level: str
    target: str
    target_version: str
    summary: str
    artifact: str
    binding: str
    runtimes: tuple[str, ...]
    recorded_at: str | None
    location: str | None
    first_problem: str | None
    applies: bool = Field(default=True, description="False: the report is about other bytes, "
                          "options or runtimes than this handover's artifacts; never counted")


class TargetRow(Contract):
    target: str
    declared: Literal["accepted", "blocked"] = Field(
        description="What the target's preflight says of these features; not a verification")
    losses: tuple[str, ...]
    blocked: tuple[str, ...]
    verified: CheckStatus = Field(description="The status of its reports here; not_run if none")


class Handover(Contract):
    schema_: Literal["rdsa.handover"] = Field(default="rdsa.handover", alias="schema")
    version: str = VERSION
    mode: Mode
    title: str
    model: str
    identity: Identity
    counts: dict[str, int]
    sources: tuple[Source, ...]
    assets: tuple[Asset, ...]
    withheld_assets: int = Field(description="Assets left out of this bundle")
    assumptions: tuple[Diagnostic, ...]
    mounts: tuple[JointRow, ...] = Field(description="Fixed joints between instances, or from "
                                         "the root")
    joints: tuple[JointRow, ...]
    masses: tuple[MassRow, ...]
    collision: tuple[CollisionRow, ...]
    frames: tuple[FrameRow, ...]
    targets: tuple[TargetRow, ...]
    checks: tuple[CheckRow, ...]
    status: CheckStatus = Field(description="Of the required checks of every report; not_run if "
                                "there are none")
    doctor: dict[str, Any] | None = None
    changes: dict[str, Any] | None = None
    reproduce: tuple[str, ...]
    open_items: tuple[str, ...] = Field(description="What a reader must not miss")
    engineering: Engineering | None = Field(default=None, description="Approval, workflow, "
                                            "artifacts, stages and findings (#475)")
    generator: str = "rdsa.handover/1"
    generated_at: str | None = Field(default=None, description="Metadata: not in the digest")
    digest: str = Field(description="Of everything but generated_at")


# Building ---------------------------------------------------------------------------------


_PATH = re.compile(r"(file://[^\s\"'<>]*|(?<![\w.:])/(?:home|Users|tmp|var|mnt|root|opt|srv|"
                   r"private)/[^\s\"'<>]*|[A-Za-z]:\\[^\s\"'<>]*)")


def scrub(text: str | None, mode: Mode, private: Iterable[str] = ()) -> str | None:
    """Text for the bundle. Redacted: secrets, home, absolute paths and private strings go."""
    if text is None or mode == "local":
        return text
    text = redact(text)
    for value in sorted(private, key=len, reverse=True):
        if value:
            text = text.replace(value, PRIVATE)
    return _PATH.sub(PRIVATE, text)


def _rpy(m: tuple[float, ...]) -> tuple[float, float, float]:
    from rdsa.service.resolved import rpy

    return rpy(m)


def _trace(trace: Trace | None, mode: Mode, private: Iterable[str]) -> tuple[str, str | None]:
    if trace is None:
        return "unknown", None
    return trace.provenance, scrub(trace.source, mode, private)


def handover(model: ResolvedModel, *, title: str | None = None,
             evidence: Iterable[Evidence | VerificationReport] = (),
             doctor: Mapping[str, Any] | None = None, diff: Any = None,
             reproduce: Iterable[str] = (), mode: Mode = "local",
             exclude: Iterable[str] = (), private: Iterable[str] = (),
             generated_at: str | None = None, stale: Iterable[str] = ()) -> Handover:
    """The bundle's data. exclude: mesh addresses (or fnmatch patterns) that may not be shared;
    in redacted mode they are left out. private: strings, such as a customer's name or folder,
    that never appear in a redacted bundle. stale: bindings of reports that do not apply to
    the artifacts at hand; their rows are kept with applies false and never counted."""
    import fnmatch

    private = tuple(private)
    excluded = tuple(exclude)

    def hidden(address: str) -> bool:
        return mode == "redacted" and (
            any(fnmatch.fnmatchcase(address, p) for p in excluded) or
            scrub(address, mode, private) != address)

    def s(text: str | None) -> str | None:
        return scrub(text, mode, private)

    licenses = {r.id: r.license for r in model.instances}
    sources = tuple(Source(instance=r.id, part=s(r.part), kind=r.kind, package=s(r.package),
                           repository=s(r.repository), commit=r.commit, license=r.license)
                    for r in model.instances)
    used: dict[str, dict[str, Any]] = {}
    for link in model.links:
        for g in link.geometry:
            if g.shape == "mesh" and g.uri:
                row = used.setdefault(g.uri, {"sha": g.asset_sha256, "roles": set(),
                                              "links": set(), "license": None})
                row["roles"].add(g.role)
                row["links"].add(link.name)
                row["license"] = licenses.get(link.instance or "") or row["license"]
    assets = tuple(Asset(address=uri, sha256=row["sha"], roles=tuple(sorted(row["roles"])),
                         links=tuple(sorted(row["links"])), license=row["license"])
                   for uri, row in sorted(used.items()) if not hidden(uri))
    withheld = len(used) - len(assets)

    def joint_row(j: Any) -> JointRow:
        provenance, source = _trace(j.trace, mode, private)
        lim = j.limit
        return JointRow(name=s(j.name) or "", type=j.type, parent=s(j.parent) or "",
                        child=s(j.child) or "", xyz_m=j.origin.xyz, rpy_rad=j.origin.rpy,
                        axis=j.axis, lower=lim.lower if lim else None,
                        upper=lim.upper if lim else None, effort=lim.effort if lim else None,
                        velocity=lim.velocity if lim else None,
                        unit="m" if j.type == "prismatic" else "rad",
                        mimic=s(j.mimic.joint) if j.mimic else None,
                        provenance=provenance, source=source)

    owner = {link.name: link.instance for link in model.links}
    joints = tuple(joint_row(j) for j in model.joints)
    mounts = tuple(joint_row(j) for j in model.joints if j.type == "fixed" and (
        j.parent == model.root or owner.get(j.parent) != owner.get(j.child)))
    masses = []
    for link in model.links:
        inertial = link.inertial
        used_value = inertial.override if inertial and inertial.override else inertial
        if used_value is None:
            masses.append(MassRow(link=s(link.name) or "", mass_kg=None, com_m=None,
                                  inertia_kg_m2=None, provenance="unknown", confidence=None,
                                  source=None, user_value=False))
            continue
        provenance, source = _trace(used_value.trace, mode, private)
        masses.append(MassRow(link=s(link.name) or "", mass_kg=used_value.mass_kg,
                              com_m=used_value.origin.xyz, inertia_kg_m2=used_value.inertia,
                              provenance=provenance, confidence=used_value.trace.confidence,
                              source=source, user_value=used_value is not inertial))
    collision = tuple(CollisionRow(
        link=s(link.name) or "",
        collision=tuple(("mesh (withheld)" if g.uri and hidden(g.uri) else
                         f"mesh {s(g.uri)}") if g.shape == "mesh" else g.shape
                        for g in link.geometry if g.role == "collision"),
        visual=sum(g.role == "visual" for g in link.geometry)) for link in model.links)
    frames = tuple(FrameRow(name=s(f.name) or "", link=s(f.link) or "",
                            xyz_m=f.pose_at_zero[:3],  # type: ignore[arg-type]
                            rpy_rad=_rpy(f.pose_at_zero[3:]), provenance=f.trace.provenance)
                   for f in model.frames)
    assumptions = tuple(d.model_copy(update={k: s(getattr(d, k)) for k in
                                             ("message", "entity", "evidence", "next_action")
                                             if isinstance(getattr(d, k), str)})
                        for d in (*model.unknowns, *model.unsupported))
    rows, reports = [], []
    stale = set(stale)
    for item in evidence:
        e = item if isinstance(item, Evidence) else Evidence(report=item)
        r = e.report
        applies = r.binding not in stale
        if applies:
            reports.append(r)
        for c in r.checks:
            first = c.diagnostics[0] if c.diagnostics else None
            rows.append(CheckRow(
                status=c.status, check=c.id, required=c.required, level=r.level,
                target=r.producer.target, target_version=r.producer.target_version,
                summary=s(c.summary) or "", artifact=r.subject.artifact.digest,
                binding=r.binding,
                runtimes=tuple(f"{x.name} {x.version or 'not available'}" for x in r.runtimes),
                recorded_at=e.recorded_at, location=s(e.location),
                first_problem=s(f"{first.code}: {first.message}") if first else None,
                applies=applies))
    rows.sort(key=lambda c: (not c.applies, STATUS_ORDER.index(c.status), c.target, c.level,
                             c.check))
    status: CheckStatus = "not_run"
    if reports:
        for wanted in ("fail", "unknown", "not_run", "pass"):
            if any(r.status == wanted for r in reports):
                status = wanted  # type: ignore[assignment]
                break
    targets = _targets(model, reports)
    doctor_out = _doctor(doctor, mode, private) if doctor is not None else None
    changes = _changes(diff, mode, private) if diff is not None else None
    open_items = _open(rows, status, doctor_out, changes, model, withheld, reproduce)
    counted = [c for c in rows if c.applies]
    counts = {"links": len(model.links), "joints": len(model.joints),
              "movable_joints": sum(j.type != "fixed" for j in model.joints),
              "frames": len(model.frames), "meshes": len(used), "checks": len(counted),
              **{f"checks_{k}": sum(c.status == k for c in counted) for k in STATUS_ORDER}}
    if len(counted) != len(rows):
        counts["checks_not_applicable"] = len(rows) - len(counted)
    body = dict(mode=mode, title=s(title or model.name) or "", model=s(model.name) or "",
                identity=model.identity, counts=counts, sources=sources, assets=assets,
                withheld_assets=withheld, assumptions=assumptions, mounts=mounts, joints=joints,
                masses=tuple(masses), collision=collision, frames=frames, targets=targets,
                checks=tuple(rows), status=status, doctor=doctor_out, changes=changes,
                reproduce=tuple(s(x) or "" for x in reproduce), open_items=open_items)
    return seal(Handover(digest="", **body), generated_at)  # type: ignore[arg-type]


def seal(bundle: Handover, generated_at: str | None = None) -> Handover:
    """The bundle with its digest, of everything but generated_at."""
    return bundle.model_copy(update={"generated_at": generated_at, "digest": digest_of(
        bundle.model_dump(mode="json", by_alias=True, exclude={"digest", "generated_at"}))})


def _targets(model: ResolvedModel, reports: list[VerificationReport]) -> tuple[TargetRow, ...]:
    from rdsa.targets.builtin import default_registry

    registry = default_registry()
    rows = []
    for target in registry.ids():
        pre = registry.preflight(model, target, strict=True)
        mine = [r.status for r in reports if r.producer.target == target]
        verified: CheckStatus = "not_run"
        for wanted in ("fail", "unknown", "not_run", "pass"):
            if wanted in mine:
                verified = wanted  # type: ignore[assignment]
                break
        rows.append(TargetRow(
            target=target, declared="accepted" if pre.ok else "blocked",
            losses=tuple(f"{x.feature}: {x.kind}" for x in pre.losses
                         if x.kind != "preserved"),
            blocked=tuple(d.code + ": " + d.message for d in pre.blocked), verified=verified))
    return tuple(rows)


def _doctor(doctor: Mapping[str, Any], mode: Mode, private: Iterable[str]) -> dict[str, Any]:
    """The parts of a DoctorReport (rdsa.doctor/1) a reader needs, as it gave them."""
    def s(x: Any) -> Any:
        return scrub(x, mode, private) if isinstance(x, str) else x

    findings = [{k: s(f.get(k)) for k in ("id", "group", "code", "severity", "message",
                                           "entity", "next_action")}
                for f in doctor.get("findings", []) if isinstance(f, Mapping)]
    return {"schema": doctor.get("schema_version"), "status": doctor.get("status"),
            "outcome": doctor.get("outcome"), "summary": s(doctor.get("summary")),
            "input_digest": doctor.get("input_digest"),
            "groups": [{"id": g.get("id"), "status": g.get("status"),
                        "errors": g.get("errors", 0), "warnings": g.get("warnings", 0)}
                       for g in doctor.get("groups", []) if isinstance(g, Mapping)],
            "findings": findings, "not_tested": [s(x) for x in doctor.get("not_tested", [])]}


def _changes(diff: Any, mode: Mode, private: Iterable[str]) -> dict[str, Any]:
    def s(x: Any) -> Any:
        return scrub(x, mode, private) if isinstance(x, str) else x

    return {"status": diff.status, "complete": diff.complete, "counts": dict(diff.counts),
            "digest": diff.digest, "baseline": diff.before.model_dump(mode="json"),
            "changes": [{"code": c.code, "category": c.category, "entity": s(c.entity),
                         "field": c.field, "delta": c.delta, "unit": c.unit,
                         "message": s(c.message)} for c in diff.changes
                        if c.category != "formatting"],
            "poses": [{"configuration": p.configuration, "frame": s(p.frame),
                       "status": p.status, "distance_m": p.distance_m,
                       "angle_rad": p.angle_rad, "relative_to": s(p.relative_to),
                       "relative_delta_xyz_m": p.relative_delta_xyz_m,
                       "attributed_to": p.attributed_to.joint if p.attributed_to else None}
                      for p in diff.poses]}


def _open(rows: list[CheckRow], status: CheckStatus, doctor: dict[str, Any] | None,
          changes: dict[str, Any] | None, model: ResolvedModel, withheld: int,
          reproduce: Iterable[str]) -> tuple[str, ...]:
    found = []
    borrowed = sum(not c.applies for c in rows)
    rows = [c for c in rows if c.applies]
    for wanted, word in (("fail", "FAILED"), ("unknown", "UNKNOWN"), ("not_run", "NOT RUN")):
        n = sum(c.status == wanted for c in rows)
        if n:
            found.append(f"{word}: {n} check{'s' if n > 1 else ''}")
    if not rows:
        found.append("NOT RUN: no verification report is included")
    if borrowed:
        found.append(f"NOT APPLICABLE: {borrowed} check{'s' if borrowed > 1 else ''} of reports "
                     "about other bytes, options or runtimes, not counted")
    if doctor and doctor.get("status") not in ("pass", None):
        found.append(f"Robot Doctor: {doctor.get('status')}")
    if changes and changes["status"] != "equivalent":
        found.append(f"Changed from the baseline: {changes['status']}")
    missing = sum(link.inertial is None for link in model.links)
    if missing:
        found.append(f"{missing} link{'s' if missing > 1 else ''} without mass or inertia")
    if model.unknowns or model.unsupported:
        found.append(f"{len(model.unknowns) + len(model.unsupported)} unknown or unsupported "
                     "items")
    if withheld:
        found.append(f"{withheld} asset{'s' if withheld > 1 else ''} withheld from this bundle")
    if not list(reproduce):
        found.append("No reproduction steps were given")
    return tuple(found)


__all__ = ["Evidence", "Handover", "handover", "scrub", "seal"]
