"""MCP tools for collision proxies of draft meshes (#268): see rdsa.authoring.proxies.

propose_collision_proxy only writes a proposal under the project's outputs; nothing changes in
the draft until apply_collision_proxy names that proposal and the expected revision. Results
carry ids, digests, numbers in metres and output-relative paths, never mesh bytes.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from rdsa.operations import Envelope, Model, register, short
from rdsa.operations import Operation as Tool
from rdsa.operations.authoring import _store
from rdsa.operations.session import Context


class ProposeInput(Model):
    project: str
    component: str
    link: str = Field(description="Link id")
    geometry: str = Field(description="Geometry id of a mesh of that link")
    method: Literal["convex_hull", "vertex_clustering"]
    tolerance_m: float = Field(gt=0, le=1, description="Largest accepted deviation, m")
    cell_m: float | None = Field(default=None, gt=0, le=1,
                                 description="vertex_clustering: grid size, m")
    samples: int = Field(default=2000, ge=100, le=50_000)
    contact_radius_m: float = Field(default=0.01, gt=0, le=1)
    folder: str | None = Field(default=None, description="Input-relative folder of the draft's "
                               "meshes, as for finalize_draft")


class ProposalOut(Model):
    proposal: str
    base_revision: int
    flagged: bool
    metrics: dict[str, Any] = Field(description="Bounds, deviation, contacts and cost, metres")
    mapping: dict[str, Any] = Field(description="What apply would change")
    files: list[str] = Field(description="Output-relative: proxy.stl, overlay.glb, "
                             "proposal.json")
    sha256: str = Field(description="Of proxy.stl")


def propose_collision_proxy(context: Context, args: ProposeInput) -> Envelope:
    from rdsa.authoring import proxies
    from rdsa.geometry.proxy import Request

    store = _store(context, write=True)
    request = Request(method=args.method, tolerance_m=args.tolerance_m, cell_m=args.cell_m,
                      samples=args.samples, contact_radius_m=args.contact_radius_m)
    found = proxies.propose(store, args.project, args.component, args.link, args.geometry,
                            request, folder=args.folder)
    candidate = found.candidate
    where = f"{args.project}/{proxies.FOLDER}/{found.id}"
    deviation = candidate.metrics.deviation
    return Envelope[ProposalOut](
        status="ok", summary=short(
            f"proposal {found.id}: {candidate.metrics.source_triangles} -> "
            f"{candidate.metrics.proxy_triangles} triangles, sampled Hausdorff "
            f"{deviation.hausdorff_m * 1000:.3g} mm against {args.tolerance_m * 1000:.3g} mm"
            + (" (FLAGGED)" if candidate.flagged else "") + "; nothing applied"),
        diagnostics=[*candidate.reasons, *candidate.warnings],
        result=ProposalOut(proposal=found.id, base_revision=found.record["base_revision"],
                           flagged=candidate.flagged,
                           metrics=candidate.metrics.model_dump(mode="json"),
                           mapping=found.record["mapping"],
                           files=[f"{where}/{name}" for name in
                                  ("proxy.stl", "overlay.glb", "proposal.json")],
                           sha256=candidate.proxy_sha256))


class ApplyInput(Model):
    project: str
    proposal: str
    expected_revision: int = Field(ge=1)
    accept_exceeding: bool = Field(default=False, description="Apply a flagged proposal, "
                                   "taking its measured deviation knowingly")


class AppliedOut(Model):
    revision: int
    component: str
    geometry: str
    path: str = Field(description="The new asset in the project")
    sha256: str


def apply_collision_proxy(context: Context, args: ApplyInput) -> Envelope:
    from rdsa.authoring import proxies

    store = _store(context, write=True)
    record = proxies.read(store, args.project, args.proposal).record
    saved = proxies.apply(store, args.project, args.expected_revision, args.proposal,
                          accept_exceeding=args.accept_exceeding)
    mapping = record["mapping"]
    return Envelope[AppliedOut](
        status="ok", summary=short(
            f"revision {saved.revision.number}: {record['component']}/{record['link']} collides "
            f"with {mapping['geometry']} (derived, {record['candidate']['request']['method']})"),
        diagnostics=list(saved.diagnostics),
        result=AppliedOut(revision=saved.revision.number, component=record["component"],
                          geometry=mapping["geometry"], path=mapping["asset"],
                          sha256=record["candidate"]["proxy_sha256"]))


class DiscardInput(Model):
    project: str
    proposal: str


class DiscardedOut(Model):
    proposal: str


def discard_collision_proxy(context: Context, args: DiscardInput) -> Envelope:
    from rdsa.authoring import proxies

    proxies.discard(_store(context, write=True), args.project, args.proposal)
    return Envelope[DiscardedOut](status="ok", summary=f"proposal {args.proposal} removed; "
                                  "the draft is unchanged",
                                  result=DiscardedOut(proposal=args.proposal))


register(Tool(
    name="propose_collision_proxy", title="Propose a collision proxy for a mesh",
    description="WRITES only a proposal under the project's outputs: derives a convex hull or a "
    "vertex-clustered mesh from a staged copy of one mesh geometry of a draft and measures it "
    "in metres in the link frame (bounds, sampled two-sided Hausdorff distance, deviation near "
    "contact frames, triangle counts, cost). Beyond tolerance_m it is flagged. Returns the "
    "proposal id, the change apply would make, and an overlay GLB to review. The draft is not "
    "changed; no mass property is derived.",
    input=ProposeInput, output=ProposalOut, run=propose_collision_proxy, read_only=False,
    slow=True))
register(Tool(
    name="apply_collision_proxy", title="Apply a reviewed collision proxy",
    description="WRITES one new revision from expected_revision: adds the proposal's proxy as "
    "an embedded asset under rdsa-derived/ and makes it the link's collision geometry, with "
    "derived provenance (source and proxy digests, method, measured deviation). A flagged "
    "proposal needs accept_exceeding. The source mesh is not changed.",
    input=ApplyInput, output=AppliedOut, run=apply_collision_proxy, read_only=False))
register(Tool(
    name="discard_collision_proxy", title="Discard a collision proxy proposal",
    description="WRITES: removes the proposal's folder under the project's outputs. The draft "
    "is not changed.", input=DiscardInput, output=DiscardedOut, run=discard_collision_proxy,
    read_only=False))
