"""Approvals that outlive the process (#466).

Approving a draft component used to give only a handle, which a restart forgets: nothing on
disk said what had been approved. Now each approval is also an append-only evidence record
(``kind: approval``) that names an immutable engineering snapshot:

- the project id, the revision number and that revision's digest (``Revision.digest``, which
  covers every component identity, the assembly and every asset digest);
- the component, its identity (``rd.identity``: every fact, unit, frame and provenance) and the
  profile it was approved for;
- the digest of every asset of that revision, and of every mesh file read from the input
  folder when the part was made (so a changed STL is a different approval).

The snapshot's id is the digest of exactly that content. Absolute paths, handles, the session
and the clock stay outside it, so the same approved content has the same id on any computer.
The record's ``approved_at`` is kept beside the snapshot, not in it.

An approval is never removed. It is *current* while the newest revision still holds the same
component identity and the same asset bytes; an edit of that component, its removal or a
changed asset makes it not current, with the reason, and it stays readable for audit. An
approval makes no claim of simulation readiness: it records what was reviewed.

Projects written before this have no approval records and open as before: nothing is approved.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from rdsa.contracts.diagnostics import Diagnostic
from rdsa.contracts.evidence import digest_of

from .store import Opened, ProjectError, ProjectStore, Revision, problem

KIND = "approval"
VERSION = "1.0"
ID = re.compile(r"^sha256:[0-9a-f]{64}$")
Reason = Literal["component_changed", "component_removed", "asset_changed"]


class Snapshot(BaseModel):
    """The approved inputs. Its digest is the approval's id."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    project_id: str
    revision: int = Field(ge=1)
    revision_digest: str
    component: str
    component_identity: str
    profile: str
    assets: dict[str, str] = Field(description="Logical asset path -> SHA-256 of its bytes")
    inputs: dict[str, str] = Field(default_factory=dict, description="Input-relative path of "
                                   "each mesh file read -> SHA-256 of its bytes")

    @property
    def id(self) -> str:
        return digest_of(self.model_dump(mode="json"))


@dataclass(frozen=True)
class Approval:
    id: str
    snapshot: Snapshot
    approved_at: str
    sequence: int
    current: bool
    reason: Reason | None = None  # why it is not current


def snapshot_of(opened: Opened, revision: Revision, component: str, identity: str,
                profile: str, inputs: Mapping[str, str] | None = None) -> Snapshot:
    return Snapshot(project_id=opened.id, revision=revision.number,
                    revision_digest=revision.digest, component=component,
                    component_identity=identity, profile=profile,
                    assets={path: asset.sha256 for path, asset in sorted(revision.assets.items())},
                    inputs=dict(sorted((inputs or {}).items())))


def _read(store: ProjectStore, name: str) -> tuple[list[tuple[int, str, Snapshot]],
                                                     list[Diagnostic]]:
    records, found = store.evidence(name)
    kept = []
    for record in records:
        if record.get("kind") != KIND:
            continue
        sequence = int(record.get("sequence", 0))
        where = f"evidence/{sequence:08d}.json"
        try:
            if str(record.get("version", "")).split(".")[0] != VERSION.split(".")[0]:
                raise ValueError(f"version {record.get('version')}")
            snap = Snapshot.model_validate(record.get("snapshot"))
            if record.get("id") != snap.id:
                raise ValueError("the id is not the digest of the snapshot")
        except (ValidationError, ValueError, TypeError) as error:
            found.append(problem("APPROVAL_RECORD_UNREADABLE", f"an approval record cannot be "
                                 f"read ({type(error).__name__}); it counts as no approval",
                                 "artifact", severity="warning", entity=where,
                                 next_action="Approve the component again; the folder is "
                                             "append-only, so leave the record."))
            continue
        kept.append((sequence, str(record.get("approved_at", "")), snap))
    return kept, found


def state(snap: Snapshot, head: Revision) -> tuple[bool, Reason | None]:
    component = head.components.get(snap.component)
    if component is None:
        return False, "component_removed"
    from rdsa.contracts import definition as rd

    if rd.identity(component) != snap.component_identity:
        return False, "component_changed"
    if any(head.assets.get(path) is None or head.assets[path].sha256 != digest
           for path, digest in snap.assets.items()):
        return False, "asset_changed"
    return True, None


def approvals(store: ProjectStore, name: str, opened: Opened | None = None
              ) -> tuple[list[Approval], list[Diagnostic]]:
    """Every approval of the project, oldest first, each marked current or not against the
    revision opened (the newest, when none is given)."""
    opened = opened if opened is not None else store.open(name)
    kept, found = _read(store, name)
    out, seen = [], set()
    for sequence, when, snap in kept:
        if snap.id in seen:  # two writers approved the same snapshot at once
            continue
        seen.add(snap.id)
        current, reason = state(snap, opened.head)
        out.append(Approval(snap.id, snap, when, sequence, current, reason))
    return out, found


def record(store: ProjectStore, name: str, opened: Opened, component: str, identity: str,
           profile: str, inputs: Mapping[str, str] | None = None,
           clock: Any = None) -> tuple[Approval, bool]:
    """Store the approval of ``component`` at the revision opened, with the digests of the
    input files it was made from. Returns it and whether an identical one was already stored,
    in which case nothing is written."""
    snap = snapshot_of(opened, opened.head, component, identity, profile, inputs)
    kept, _ = _read(store, name)
    for sequence, when, old in kept:
        if old.id == snap.id:
            return Approval(old.id, old, when, sequence, True), True
    when = (clock or (lambda: datetime.now(timezone.utc)))().isoformat()
    sequence = store.append_evidence(name, {"kind": KIND, "version": VERSION, "id": snap.id,
                                            "snapshot": snap.model_dump(mode="json"),
                                            "approved_at": when})
    return Approval(snap.id, snap, when, sequence, True), False


def changed_inputs(snap: Snapshot, inputs: Mapping[str, str]) -> list[Diagnostic]:
    """MESH_CHANGED for each input file whose bytes now differ from the approved ones."""
    return [Diagnostic(code="MESH_CHANGED", category="input", entity=path,
                       expected=digest, observed=inputs.get(path),
                       message=f"{path} is not the file that was approved",
                       next_action="Review the definition with this file and approve it again; "
                                   "the old approval does not cover it.")
            for path, digest in sorted(snap.inputs.items()) if inputs.get(path) != digest]


def find(store: ProjectStore, name: str, approval_id: str) -> Snapshot:
    """The snapshot of a stored approval, or APPROVAL_NOT_FOUND."""
    if not isinstance(approval_id, str) or not ID.fullmatch(approval_id):
        raise ProjectError("APPROVAL_ID_INVALID", "an approval id is sha256: and 64 hex digits",
                           entity=str(approval_id)[:80], path="approval",
                           next_action="Take the id from finalize_draft or list_approvals.")
    kept, _ = _read(store, name)
    for _sequence, _when, snap in kept:
        if snap.id == approval_id:
            return snap
    raise ProjectError("APPROVAL_NOT_FOUND", "the project has no approval with this id",
                       entity=approval_id, path="approval",
                       next_action="List the approvals of the project, or approve the "
                                   "component again.")


def reopen(store: ProjectStore, name: str, snap: Snapshot, opened: Opened) -> Opened:
    """The project as it was approved: ``opened`` with the snapshot's revision as head, after
    checking that the revision and its linked files are still the approved bytes. Raises
    APPROVAL_REVISION_GONE, APPROVAL_SNAPSHOT_MISMATCH or PROJECT_ASSET_MISSING / _CHANGED."""
    from dataclasses import replace

    from rdsa.contracts import definition as rd

    if opened.id != snap.project_id:
        raise ProjectError("APPROVAL_SNAPSHOT_MISMATCH", "the approval belongs to another "
                           "project", entity=name, expected=snap.project_id, observed=opened.id,
                           next_action="Open the project the approval was made in.")
    if snap.revision not in opened.history:
        raise ProjectError("APPROVAL_REVISION_GONE", f"revision {snap.revision} that was "
                           "approved is no longer kept", "artifact", entity=name,
                           observed=snap.revision,
                           next_action="Approve the component again at a kept revision.")
    revision = store.revision(name, snap.revision)
    component = revision.components.get(snap.component)
    if revision.digest != snap.revision_digest or component is None \
            or rd.identity(component) != snap.component_identity:
        raise ProjectError("APPROVAL_SNAPSHOT_MISMATCH", "the revision on disk is not the one "
                           "that was approved", "artifact", entity=f"r{snap.revision:06d}",
                           expected=snap.revision_digest, observed=revision.digest,
                           next_action="Restore the project from a backup, or approve again.")
    for path in sorted(snap.assets):
        status = store._asset_status(revision.assets[path])
        if status.state == "missing":
            raise ProjectError("PROJECT_ASSET_MISSING", "a linked file of the approved revision "
                               "is not where the project expects it", "artifact", entity=path,
                               observed=status.ref, next_action="Relink it to the file at its "
                               "new place, then approve again.")
        if status.state == "changed":
            raise ProjectError("PROJECT_ASSET_CHANGED", "a linked file of the approved revision "
                               "has other bytes than were approved", "artifact", entity=path,
                               expected=status.sha256, observed=status.observed_sha256,
                               next_action="Refresh the asset and review the new revision; the "
                                           "old approval does not cover it.")
    return replace(opened, head=revision)

