"""What resolve_assembly gives an agent (#243), without any transport.

A resolution that succeeds is kept, as ``Resolution``, behind a handle the caller can export
later. Its answer is a bounded summary: parts in order, transforms, named frames, checks and
unknowns, but never the URDF or mesh bytes. A blocked task still gets the summary, to inspect
the candidate, but no handle. On later use the handle is checked again: a mesh or a source
commit that changed since makes it stale, so a different model is never exported silently.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.contracts.model import ResolvedModel
from rdsa.contracts.spec import AssemblySpec
from rdsa.contracts.spec import input_schema as spec_schema
from rdsa.rules.payload import Meaning, TaskCheck

MAX_ITEMS = 50  # of each list in a summary; the rest is counted, not sent


class Out(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ResolveInput(Out):
    # Validated by rdsa.contracts.spec.validate, which answers with diagnostics; the schema an
    # agent reads is the spec's own, written out (#497).
    spec: Annotated[dict[str, Any], WithJsonSchema(spec_schema())] = Field(
        description="An AssemblySpec 1.x: instances, each with id, source, transform and, "
                    "for all but the first, parent")
    payload_kg: float | None = Field(
        default=None, ge=0, description="A load the user named, such as '10 kg', when it is not "
        "yet in spec.task; say what it means in payload_meaning")
    payload_meaning: Meaning = Field(
        default="unspecified", description="rated_payload: the arm's rating; workpiece_mass: "
        "what the gripper holds. unspecified: ask the user first")


class PartOut(Out):
    instance: str
    part: str | None
    kind: str | None
    package: str | None
    commit: str | None
    parent: str | None = Field(description="<instance>.<frame> it is mounted on; None: world")
    translation_m: tuple[float, float, float]
    rpy_rad: tuple[float, float, float] = Field(description="Fixed-axis X, Y, Z, as URDF")


class FrameOut(Out):
    name: str = Field(description="world, or <instance>.mount, .flange or .tcp")
    link: str
    xyz_m: tuple[float, float, float] = Field(description="In world, every joint at zero")
    rpy_rad: tuple[float, float, float]
    provenance: str
    confidence: str | None


class Counts(Out):
    links: int
    joints: int
    movable_joints: int
    meshes: int
    meshes_unread: int


class Summary(Out):
    handle: str | None = Field(description="For export_model and verify_artifact. None: the "
                               "task is blocked or the model incomplete; nothing can be exported")
    expires_in_s: float | None
    name: str
    model_revision: str | None
    recipe_sha256: str | None
    urdf_sha256: str
    assets_sha256: str | None
    parts: list[PartOut]
    frames: list[FrameOut]
    counts: Counts
    checks: list[Check]
    unknowns: list[Diagnostic] = Field(description="Facts the model does not have")
    unchecked: list[str]
    omitted: int = Field(description="Items left out of the lists above to keep this short")


@dataclass(frozen=True)
class Resolution:
    """What a handle stands for."""

    spec: AssemblySpec
    model: ResolvedModel
    urdf: str
    task: TaskCheck


def rpy(m: tuple[float, ...]) -> tuple[float, float, float]:
    """Fixed-axis X, Y, Z angles of a rotation matrix given by rows."""
    r00, r01, r02, r10, r11, r12, r20, r21, r22 = m
    pitch = math.atan2(-r20, math.hypot(r00, r10))
    if math.hypot(r00, r10) < 1e-12:  # gimbal lock: put it all in roll
        return (math.atan2(-r12, r11), pitch, 0.0)
    return (math.atan2(r21, r22), pitch, math.atan2(r10, r00))


def summary(resolution: Resolution, handle: str | None, expires_in_s: float | None,
            meaning_checks: list[Check] | None = None) -> Summary:
    model, spec = resolution.model, resolution.spec
    records = {r.id: r for r in model.instances}
    parts = []
    for instance in spec.instances:
        r = records.get(instance.id)
        t = instance.transform
        parts.append(PartOut(
            instance=instance.id, part=r.part if r else None, kind=r.kind if r else None,
            package=r.package if r else None, commit=r.commit if r else None,
            parent=f"{instance.parent.instance}.{instance.parent.frame}"
            if instance.parent else None,
            translation_m=t.translation_m, rpy_rad=t.rpy()))
    frames = [FrameOut(name=f.name, link=f.link, xyz_m=f.pose_at_zero[:3],  # type: ignore[arg-type]
                       rpy_rad=rpy(f.pose_at_zero[3:]), provenance=f.trace.provenance,
                       confidence=f.trace.confidence) for f in model.frames]
    meshes = [g for link in model.links for g in link.geometry if g.shape == "mesh"]
    unknowns = [*model.unknowns, *model.unsupported]
    omitted = max(0, len(unknowns) - MAX_ITEMS) + max(0, len(frames) - MAX_ITEMS)
    return Summary(
        handle=handle, expires_in_s=expires_in_s, name=model.name,
        model_revision=model.identity.model_revision,
        recipe_sha256=model.identity.recipe_sha256, urdf_sha256=model.identity.urdf_sha256,
        assets_sha256=model.identity.assets_sha256, parts=parts, frames=frames[:MAX_ITEMS],
        counts=Counts(links=len(model.links), joints=len(model.joints),
                      movable_joints=sum(j.type != "fixed" for j in model.joints),
                      meshes=len({g.uri for g in meshes}),
                      meshes_unread=len({g.uri for g in meshes if g.asset_sha256 is None})),
        checks=[*resolution.task.checks, *(meaning_checks or [])],
        unknowns=unknowns[:MAX_ITEMS], unchecked=list(resolution.task.payload.unchecked),
        omitted=omitted)


def unreadable_meshes(model: ResolvedModel) -> list[Diagnostic]:
    """A mesh that cannot be read here: the model is incomplete and gets no handle."""
    seen: dict[str, str] = {}
    for link in model.links:
        for g in link.geometry:
            if g.shape == "mesh" and g.asset_sha256 is None and g.uri not in seen:
                seen[g.uri or ""] = f"{g.role} mesh of {link.name}"
    return [Diagnostic(code="MESH_MISSING", entity=uri, role=role,
                       message=f"the {role} {uri} cannot be read here",
                       next_action="Install and source the package that holds it, or fix the "
                                   "address in the description.")
            for uri, role in seen.items()]


def stale(resolution: Resolution, digests: dict[str, str | None],
          commit_of: Any = None) -> list[Diagnostic]:
    """What changed since the handle was made: a mesh's bytes, or a part's source commit."""
    found = []
    for uri, before in sorted(resolution.model.snapshot.items()):
        now = digests.get(uri)
        if now != before:
            found.append(Diagnostic(
                code="HANDLE_STALE", entity=uri, role="mesh",
                message=f"{uri} has changed since the model was resolved" if now else
                        f"{uri} can no longer be read",
                expected=before, observed=now,
                next_action="Resolve the assembly again and use the new handle."))
    for record in resolution.model.instances:
        if commit_of is None or record.package is None:
            continue
        now = commit_of(record.package)
        if record.commit and now and now != record.commit:
            found.append(Diagnostic(
                code="HANDLE_STALE", entity=record.package, role="source",
                message=f"{record.package} is at another commit than when it was resolved",
                expected=record.commit, observed=now,
                next_action="Resolve the assembly again and use the new handle."))
    return found


Status = Literal["ok", "needs_input", "blocked", "error"]
