"""Compatibility records of components: submission review, evidence per profile, badges,
promotion and withdrawal (#324).

The route from a contribution to a badge:

1. **Submission.** A release folder with ``component.json`` and ``submission.json``: identity,
   origin and terms, required files, stable frames, neutral pose, source pins and the
   redistribution decision (``bundle``, or ``metadata-only`` when geometry may not be copied).
2. **Static review.** ``review`` reads the files and never runs or imports anything: allowed
   file types only, no links, no executables, size limits, no XML DOCTYPE or ENTITY, no xacro
   ``$(env)``/``$(eval)``, every hash checked. A maintainer then approves the reviewed revision.
3. **Evidence.** A ``Record`` is one result of one scenario on one profile (such as ROS 2
   Jazzy, MuJoCo, Isaac Sim) for an exact component revision, with the verifier version, the
   date and the evidence file's hash. Author claims are kept apart from independent results.
4. **Matrix and badges.** ``matrix`` gives each component and profile one cell: ``pass``,
   ``fail``, ``unknown`` and ``not_run`` only from independent results whose evidence is there
   with its hash; ``stale`` when the aspects the result read (geometry, interface, policy) have
   changed since; ``claimed`` for an author claim alone. Missing evidence never shows a pass.
   A badge is a test result, never vendor approval or a physical certification.
5. **Promotion and withdrawal.** Only approved, explicitly promoted releases go into the public
   index, with allow-listed fields and never the bytes of geometry that may not be copied.
   Parts from a local-only provider are never published. A withdrawn release keeps its history
   and evidence, warns new users and is not chosen for new locks, but a pinned project keeps it.
"""
from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, errors

from .manifest import MANIFEST, Component, ComponentError, canonical, parse, problem, sha256_file

SUBMISSION = "submission.json"
SUBMISSION_SCHEMA = "rdsa.component-submission"
RECORDS_SCHEMA = "rdsa.compatibility-records"
INDEX_SCHEMA = "rdsa.public-component-index"
WITHDRAWALS = "withdrawals.json"
VERSION = "1.0"
DISCLAIMER = ("Badges report the checks named, on the revision and target version named. They "
              "are not vendor approval and not a physical or safety certification.")

Cell = Literal["pass", "fail", "unknown", "not_run", "stale", "claimed"]
ALLOWED_SUFFIXES = {".json", ".urdf", ".xacro", ".xml", ".stl", ".dae", ".obj", ".glb", ".gltf",
                    ".png", ".jpg", ".jpeg", ".md", ".txt", ".yaml", ".yml", ""}
TEXT_SUFFIXES = {".urdf", ".xacro", ".xml", ".dae", ".gltf"}
MAX_FILE = 50 * 1024 * 1024
MAX_TOTAL = 200 * 1024 * 1024
COMMIT = re.compile(r"^[0-9a-f]{40}$")
GEOMETRY = ("mesh", "urdf", "xacro", "definition", "texture")


@dataclass(frozen=True)
class Profile:
    id: str  # such as ros2-jazzy
    label: str  # such as ROS 2 Jazzy
    version: str  # the target version results must name, such as jazzy or 3.3


DEFAULT_PROFILES = (Profile("ros2-jazzy", "ROS 2 Jazzy", "jazzy"),
                    Profile("ros2-humble", "ROS 2 Humble", "humble"),
                    Profile("mujoco", "MuJoCo", "3"),
                    Profile("isaac-sim", "Isaac Sim", "4.5"))


# Aspects ---------------------------------------------------------------------------------

def aspects(component: Component) -> dict[str, str]:
    """What a result may depend on, each with one digest: geometry (meshes, URDF, xacro,
    definitions, textures), interface (type, frames, interfaces, units) and policy (terms)."""
    def digest(value: Any) -> str:
        return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()

    return {
        "geometry": digest(sorted((a.path, a.sha256) for a in component.assets
                                  if a.role in GEOMETRY)),
        "interface": digest(component.identity()),
        "policy": digest(dict(component.redistribution)),
    }


# Submissions and review ------------------------------------------------------------------

@dataclass
class Review:
    component: str
    release: str
    revision: str
    status: Literal["accepted", "rejected"]
    findings: list[Diagnostic]
    decision: str  # bundle or metadata-only
    files: dict[str, str] = field(default_factory=dict)  # path -> sha256 that were reviewed

    def dump(self) -> dict[str, Any]:
        return {"component": self.component, "release": self.release,
                "revision": self.revision, "status": self.status, "decision": self.decision,
                "files": dict(sorted(self.files.items())),
                "findings": [d.model_dump(mode="json", exclude_none=True)
                             for d in self.findings]}


def _finding(code: str, message: str, **fields: Any) -> Diagnostic:
    return problem(code, message, "artifact", **fields)


def review(folder: Path) -> Review:
    """Static checks of a submitted release folder. Reads bytes only: nothing is parsed as
    code, imported, expanded or run, and no request is made."""
    folder = Path(folder)
    findings: list[Diagnostic] = []
    total = 0
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder).as_posix()
        if path.is_symlink():
            findings.append(_finding("SUBMISSION_LINK", f"{relative} is a link", path=relative))
            continue
        if path.is_dir():
            continue
        mode = path.stat().st_mode
        if mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
            findings.append(_finding("SUBMISSION_EXECUTABLE", f"{relative} is executable",
                                     path=relative))
        suffix = PurePosixPath(relative).suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            findings.append(_finding("SUBMISSION_FILE_TYPE", f"{relative}: {suffix} files are "
                                     "not accepted", path=relative, observed=suffix,
                                     expected=sorted(s for s in ALLOWED_SUFFIXES if s)))
        size = path.stat().st_size
        total += size
        if size > MAX_FILE:
            findings.append(_finding("SUBMISSION_TOO_LARGE", f"{relative} is larger than "
                                     f"{MAX_FILE // 2**20} MiB", path=relative, observed=size))
        if suffix in TEXT_SUFFIXES and size <= MAX_FILE:
            text = path.read_bytes()[:MAX_FILE].decode("utf-8", errors="replace")
            if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.I):
                findings.append(_finding("SUBMISSION_XML_ENTITY", f"{relative} declares a "
                                         "DOCTYPE or ENTITY", path=relative))
            if re.search(r"\$\(\s*(env|optenv|eval|arg\s+[^)]*\$)", text):
                findings.append(_finding("SUBMISSION_XACRO_EXPRESSION", f"{relative} reads the "
                                         "environment or evaluates code in xacro",
                                         path=relative))
    if total > MAX_TOTAL:
        findings.append(_finding("SUBMISSION_TOO_LARGE", "the submission is larger than "
                                 f"{MAX_TOTAL // 2**20} MiB", observed=total))

    def rejected(component: str = "", release: str = "", revision: str = "",
                 decision: str = "") -> Review:
        return Review(component, release, revision, "rejected", findings, decision)

    try:
        submission = json.loads((folder / SUBMISSION).read_text(encoding="utf-8"))
        data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        findings.append(_finding("SUBMISSION_INVALID", f"{SUBMISSION} and {MANIFEST} must be "
                                 f"JSON: {type(error).__name__}"))
        return rejected()
    if not isinstance(submission, dict) or submission.get("schema") != SUBMISSION_SCHEMA:
        findings.append(_finding("SUBMISSION_INVALID", f"{SUBMISSION} has schema "
                                 f"{SUBMISSION_SCHEMA}", path="schema"))
        return rejected()
    decision = str(submission.get("redistribution", ""))
    metadata_only = decision == "metadata-only"
    if decision not in ("bundle", "metadata-only"):
        findings.append(_finding("SUBMISSION_INVALID", "redistribution is bundle or "
                                 "metadata-only", path="redistribution", observed=decision))
    try:
        component = parse(data, "submission", folder, check_files=not metadata_only)
    except ComponentError as error:
        findings += error.diagnostics
        return rejected(decision=decision)
    if f"{component.id}" != submission.get("component") or \
            component.release != submission.get("release"):
        findings.append(_finding("SUBMISSION_INVALID", "component and release must match "
                                 "component.json", expected=f"{component.id} "
                                 f"{component.release}", observed=f"{submission.get('component')}"
                                 f" {submission.get('release')}"))
    origin = submission.get("origin") or {}
    if not isinstance(origin, dict) or not str(origin.get("url", "")).startswith("https://"):
        findings.append(_finding("SUBMISSION_INVALID", "origin.url is the https address of the "
                                 "source", path="origin.url"))
    terms = submission.get("terms") or {}
    if not isinstance(terms, dict) or not terms.get("license"):
        findings.append(_finding("SUBMISSION_TERMS_MISSING", "terms.license names the license "
                                 "of every file", path="terms.license"))
    for index, pin in enumerate(submission.get("source_pins", [])):
        if not isinstance(pin, dict) or not COMMIT.fullmatch(str(pin.get("commit", ""))) \
                or not str(pin.get("repository", "")).startswith("https://"):
            findings.append(_finding("SUBMISSION_PIN_INVALID", "a source pin is an https "
                                     "repository and a full 40-character commit",
                                     path=f"source_pins[{index}]"))
    if not submission.get("source_pins"):
        findings.append(_finding("SUBMISSION_PIN_INVALID", "at least one source pin is needed",
                                 path="source_pins"))
    frames = submission.get("frames") or {}
    for name in ("mount",) + (("flange",) if component.type in ("arm", "adapter", "base")
                              else ("tcp",) if component.type in ("end_effector", "tool")
                              else ()):
        if not frames.get(name) or component.frames.get(name) != frames.get(name):
            findings.append(_finding("SUBMISSION_FRAME_MISSING", f"the {name} frame must be "
                                     "named, the same in both files", path=f"frames.{name}",
                                     expected=component.frames.get(name),
                                     observed=frames.get(name)))
    pose = submission.get("neutral_pose", {})
    if not isinstance(pose, dict) or not all(isinstance(v, (int, float)) and not
                                             isinstance(v, bool) for v in pose.values()):
        findings.append(_finding("SUBMISSION_INVALID", "neutral_pose maps joints to numbers "
                                 "in rad or m", path="neutral_pose"))
    present = {a.path for a in component.assets if (folder / a.path).is_file()}
    for path in submission.get("required_files", []):
        if path not in {a.path for a in component.assets}:
            findings.append(_finding("SUBMISSION_FILE_MISSING", f"{path} is required but not an "
                                     "asset", path="required_files", observed=path))
        elif not metadata_only and path not in present:
            findings.append(_finding("SUBMISSION_FILE_MISSING", f"{path} is missing",
                                     path="required_files", observed=path))
    geometry = [a.path for a in component.assets if a.role in GEOMETRY and a.path in present]
    if metadata_only and geometry:
        findings.append(_finding("SUBMISSION_GEOMETRY_INCLUDED", "a metadata-only submission "
                                 "lists hashes, not files: remove the geometry",
                                 observed=geometry))
    if not metadata_only and component.policy != "allowed":
        findings.append(_finding("SUBMISSION_TERMS_CONFLICT", "geometry may be bundled only "
                                 "when the component's redistribution policy is allowed",
                                 expected="allowed", observed=component.policy))
    status: Literal["accepted", "rejected"] = "rejected" if errors(findings) else "accepted"
    return Review(component.id, component.release, component.revision, status, findings,
                  decision, {a.path: a.sha256 for a in component.assets})


@dataclass(frozen=True)
class Approval:
    component: str
    release: str
    revision: str
    reviewer: str
    decision: str
    promote: bool = False


def approve(found: Review, reviewer: str, promote: bool = False) -> Approval:
    if found.status != "accepted":
        raise ComponentError([problem("SUBMISSION_REJECTED", "only an accepted review can be "
                                      "approved", "policy", entity=found.component)])
    if not reviewer.strip():
        raise ComponentError([problem("SUBMISSION_REVIEWER_MISSING", "name the reviewer",
                                      "policy")])
    return Approval(found.component, found.release, found.revision, reviewer.strip(),
                    found.decision, promote)


# Evidence --------------------------------------------------------------------------------

@dataclass(frozen=True)
class Record:
    component: str
    release: str
    revision: str
    profile: str
    target_version: str
    scenario: str
    date: str  # YYYY-MM-DD
    verifier: str  # name and version, such as rdsa-verify 1.4.0
    status: Literal["pass", "fail", "unknown", "not_run"]
    source: Literal["independent", "author_claim"]
    evidence: str | None = None  # path relative to the evidence folder
    evidence_sha256: str | None = None
    reads: Mapping[str, str] = field(default_factory=dict)  # aspect -> digest when it ran

    @classmethod
    def load(cls, data: Mapping[str, Any]) -> Record:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})

    def dump(self) -> dict[str, Any]:
        return {k: (dict(v) if isinstance(v, Mapping) else v)
                for k, v in self.__dict__.items()}


def record_for(component: Component, profile: str, target_version: str, scenario: str,
               date: str, verifier: str, status: str, source: str = "independent",
               evidence: Path | None = None, base: Path | None = None,
               reads: Iterable[str] = ("geometry", "interface")) -> Record:
    """A record of a result on this component as it is now, reading these aspects."""
    now = aspects(component)
    relative = None
    digest = None
    if evidence is not None:
        relative = Path(evidence).relative_to(base).as_posix() if base else Path(evidence).name
        digest = sha256_file(Path(evidence))
    return Record(component.id, component.release, component.revision, profile,
                  target_version, scenario, date, verifier, status, source,  # type: ignore
                  relative, digest, {a: now[a] for a in reads})


def read_records(path: Path) -> list[Record]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != RECORDS_SCHEMA:
        raise ComponentError([problem("COMPATIBILITY_RECORDS_INVALID", f"the records file has "
                                      f"schema {RECORDS_SCHEMA}", "input", path="schema")])
    return [Record.load(r) for r in data.get("records", [])]


def write_records(path: Path, records: Iterable[Record]) -> None:
    rows = sorted((r.dump() for r in records), key=lambda r: json.dumps(r, sort_keys=True))
    Path(path).write_text(json.dumps({"schema": RECORDS_SCHEMA, "version": VERSION,
                                      "records": rows}, indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")


@dataclass(frozen=True)
class Badge:
    profile: str
    label: str
    status: Cell
    version: str
    date: str | None = None
    scenario: str | None = None
    verifier: str | None = None
    evidence: str | None = None
    revision: str | None = None  # the revision the result is for
    reason: str | None = None  # why it is stale, unknown, claimed or not run

    def dump(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def _evidence_ok(record: Record, evidence: Path | None) -> str | None:
    """None if the evidence file is there with its hash; else why not."""
    if not record.evidence or not record.evidence_sha256:
        return "no evidence file is named"
    if evidence is None:
        return "the evidence folder is not available"
    path = evidence / record.evidence
    if ".." in PurePosixPath(record.evidence).parts or not path.is_file():
        return "the evidence file is missing"
    if sha256_file(path) != record.evidence_sha256:
        return "the evidence file differs from the one recorded"
    return None


def cell(component: Component, profile: Profile, records: Iterable[Record],
         evidence: Path | None) -> Badge:
    """One cell of the matrix. Only an independent result with its evidence can pass."""
    mine = [r for r in records if r.component == component.id and r.profile == profile.id]
    now = aspects(component)
    fresh, stale = [], []
    for r in mine:
        if r.target_version != profile.version:
            continue
        changed = [a for a, d in r.reads.items() if now.get(a) != d]
        if r.revision != component.revision and (changed or not r.reads):
            stale.append((r, changed or ["revision"]))
        else:
            fresh.append(r)
    independent = sorted((r for r in fresh if r.source == "independent"),
                         key=lambda r: (r.date, r.scenario), reverse=True)
    base = {"profile": profile.id, "label": profile.label, "version": profile.version}
    if independent:
        r = independent[0]
        problem_with = _evidence_ok(r, evidence)
        details = {"date": r.date, "scenario": r.scenario, "verifier": r.verifier,
                   "evidence": r.evidence, "revision": r.revision}
        if problem_with is not None:
            return Badge(**base, status="unknown", reason=f"recorded {r.status}, but "
                         f"{problem_with}", **details)  # type: ignore[arg-type]
        return Badge(**base, status=r.status, **details)  # type: ignore[arg-type]
    if stale:
        r, changed = max(stale, key=lambda s: s[0].date)
        return Badge(**base, status="stale", date=r.date, scenario=r.scenario,  # type: ignore
                     verifier=r.verifier, revision=r.revision,
                     reason=f"{', '.join(changed)} changed since this result")
    claims = sorted((r for r in fresh if r.source == "author_claim"), key=lambda r: r.date)
    if claims:
        r = claims[-1]
        return Badge(**base, status="claimed", date=r.date, scenario=r.scenario,  # type: ignore
                     revision=r.revision, reason=f"the author reports {r.status}; not "
                     "tested independently")
    return Badge(**base, status="not_run", reason="no result for this revision")  # type: ignore


def matrix(components: Iterable[Component], records: Iterable[Record],
           profiles: Iterable[Profile] = DEFAULT_PROFILES,
           evidence: Path | None = None) -> dict[str, list[Badge]]:
    """component id -> one badge per profile."""
    records = list(records)
    profiles = list(profiles)
    return {c.id: [cell(c, p, records, evidence) for p in profiles]
            for c in sorted(components, key=lambda c: c.id)}


# Withdrawal ------------------------------------------------------------------------------

def read_withdrawals(root: Path) -> dict[tuple[str, str], dict[str, Any]]:
    path = Path(root) / WITHDRAWALS
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {(w["id"], w["release"]): {"reason": w.get("reason", ""), "date": w.get("date")}
            for w in data.get("withdrawn", [])}


def withdraw(root: Path, component: str, release: str, reason: str, date: str) -> None:
    """Record a withdrawal. The release and its evidence stay; nothing is deleted."""
    if not reason.strip():
        raise ComponentError([problem("COMPONENT_WITHDRAWAL_REASON", "say why it is withdrawn",
                                      "input")])
    path = Path(root) / WITHDRAWALS
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {
        "schema": "rdsa.component-withdrawals", "version": VERSION, "withdrawn": []}
    if not any(w["id"] == component and w["release"] == release for w in data["withdrawn"]):
        data["withdrawn"].append({"id": component, "release": release, "reason": reason,
                                  "date": date})
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# Public index ----------------------------------------------------------------------------

def _public_origin(origin: Mapping[str, Any]) -> dict[str, Any] | None:
    url = str(origin.get("url") or origin.get("repository") or "")
    if not url.startswith("https://"):
        return None  # a folder, a file:// or an internal address stays private
    kept = {"url": url}
    if COMMIT.fullmatch(str(origin.get("commit", ""))):
        kept["commit"] = str(origin["commit"])
    return kept


def public_index(components: Iterable[Component], approvals: Iterable[Approval],
                 records: Iterable[Record], profiles: Iterable[Profile] = DEFAULT_PROFILES,
                 evidence: Path | None = None, local_only: Iterable[str] = (),
                 withdrawn: Mapping[tuple[str, str], Mapping[str, Any]] | None = None
                 ) -> dict[str, Any]:
    """The index a public catalog serves: promoted, approved releases only, with allow-listed
    fields. It lists asset hashes, never bytes; private origins and paths are left out."""
    approved = {(a.component, a.release, a.revision): a for a in approvals if a.promote}
    local = set(local_only)
    withdrawn = withdrawn or {}
    records = list(records)
    entries = []
    for component in sorted(components, key=lambda c: (c.id, c.release)):
        approval = approved.get((component.id, component.release, component.revision))
        if approval is None or component.provider in local:
            continue
        metadata_only = approval.decision == "metadata-only" or component.policy != "allowed"
        badges = [b.dump() for b in matrix([component], records, profiles, evidence)
                  [component.id]]
        entry: dict[str, Any] = {"id": component.id, "release": component.release,
                 "revision": component.revision, "type": component.type,
                 "interfaces": sorted(component.interfaces),
                 "frames": dict(sorted(component.frames.items())),
                 "license": component.redistribution.get("license"),
                 "redistribution": "metadata-only" if metadata_only else "bundle",
                 "origins": [o for o in (_public_origin(o) for o in component.origins) if o],
                 "assets": [{"path": a.path, "sha256": a.sha256, "size": a.size}
                            for a in component.assets],
                 "compatibility": badges, "reviewed_by": approval.reviewer}
        mark = withdrawn.get((component.id, component.release))
        if mark is not None:
            entry["withdrawn"] = {"reason": mark.get("reason"), "date": mark.get("date")}
        entries.append(entry)
    return {"schema": INDEX_SCHEMA, "version": VERSION, "disclaimer": DISCLAIMER,
            "profiles": [p.__dict__ for p in profiles], "components": entries}


def badges_by_part(index_or_matrix: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """For the web page: catalog part id -> badges, from a public index."""
    found = {}
    for entry in index_or_matrix.get("components", []):
        namespace, _, name = str(entry["id"]).partition("/")
        if namespace == "catalog":
            found[name] = list(entry.get("compatibility", []))
    return found


def catalog_badges(provider: Any, records: Iterable[Record],
                   profiles: Iterable[Profile] = DEFAULT_PROFILES,
                   evidence: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Catalog part id -> badges, only for parts that have at least one record: a part
    nobody tested shows no badge rather than a row of not_run."""
    records = list(records)
    tested = {r.component for r in records}
    components = [provider.get(c, "unversioned") for c in provider.components() if c in tested]
    found = matrix([c for c in components if c is not None], records, profiles, evidence)
    return {cid.partition("/")[2]: [b.dump() for b in badges] for cid, badges in found.items()}


def catalog_compatibility(catalog: Any, records: Path | None,
                          evidence: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    """Badges of catalog parts from a records file, for the server and the website."""
    if records is None:
        return {}
    from .providers import CatalogProvider

    return catalog_badges(CatalogProvider(catalog), read_records(records), evidence=evidence)
