"""Propose, review and apply a collision proxy for one geometry of a draft (#268).

Three separate steps, so that a proxy only enters a model by a deliberate choice:

1. ``propose`` reads a staged copy of the geometry's mesh (from the input folder of the draft,
   or from the project when the mesh is itself derived), derives a candidate with
   rdsa.geometry.proxy and writes, under the project's ``outputs/proxies/<id>/``:
   ``proxy.stl`` (the candidate, in the source file's units), ``overlay.glb`` (source in grey,
   candidate vertices coloured by their distance to the source: green within half the
   tolerance, yellow within it, red beyond; up to 400 sampled points beyond the tolerance as
   red cubes; contact frames as blue cubes) and ``proposal.json``. Nothing in the
   project changes. The same request on the same revision gives the same id and bytes.
2. ``apply`` adds the candidate as an embedded asset under ``rdsa-derived/`` and changes the
   component in ONE new revision from ``expected_revision``: a ``visual`` or ``both`` source
   keeps its mesh for drawing and gains a ``collision`` geometry ``<id>_proxy``; a
   ``collision`` source points at the candidate instead. The provenance of the new collision
   geometry is ``derived``, with the source digest, the derived digest, the method and the
   measured deviation. A flagged candidate is refused unless ``accept_exceeding`` names it.
   The source file and its digest are never changed.
3. ``discard`` removes the proposal's folder; the project is untouched.

No mass, centre of mass or inertia is derived from a proxy, and none is called certified.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Trace
from rdsa.geometry import proxy as P

FORMAT = "rdsa.proxy-proposal/1"
DERIVED = "rdsa-derived"
FOLDER = "outputs/proxies"
MARKERS = 400  # sampled points beyond the tolerance drawn in an overlay


def _problem(code: str, message: str, next_action: str, **more: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, next_action=next_action, **more)


@dataclass(frozen=True)
class Proposal:
    id: str
    folder: Path  # outputs/proxies/<id> of the project
    record: dict[str, Any]

    @property
    def candidate(self) -> P.Candidate:
        return P.Candidate.model_validate(self.record["candidate"])


def _find(definition: D.RobotDefinition, link_id: str, geometry_id: str):
    link = next((link for link in definition.links if link.id == link_id), None)
    if link is None:
        raise DiagnosticError([_problem("PROXY_LINK_UNKNOWN", f"{definition.id} has no link "
                                        f"{link_id}", "Name a link by its id.",
                                        entity=link_id, expected=[k.id for k in
                                                                  definition.links][:20])])
    geometry = next((g for g in link.geometry if g.id == geometry_id), None)
    if geometry is None or geometry.shape != "mesh" or geometry.mesh is None \
            or geometry.mesh.path is None:
        raise DiagnosticError([_problem(
            "PROXY_SOURCE_NOT_MESH", f"{link_id}/{geometry_id} is not a mesh with a file",
            "Derive a proxy from a mesh geometry.", entity=f"{link_id}.{geometry_id}")])
    if geometry.mesh.unit not in D.MESH_UNITS:
        raise DiagnosticError([_problem(
            "MESH_UNIT_MISSING", f"the unit of {geometry.mesh.path} is not known, so no "
            "deviation can be measured in metres", "Set the mesh unit first.",
            entity=geometry.mesh.path, path=f"links.{link_id}.geometry.{geometry_id}.mesh.unit",
            expected=sorted(D.MESH_UNITS))])
    return link, geometry


def _source_file(store: Any, project: str, folder: str | None, path: str) -> Path:
    if path.startswith(f"{DERIVED}/"):
        found = store.blob(project, path)
        if found is None:
            raise DiagnosticError([_problem("MESH_MISSING", f"the project holds no {path}",
                                            "Apply the proxy again.", entity=path)])
        return found
    if folder is None:
        raise DiagnosticError([_problem(
            "PROXY_FOLDER_MISSING", "the mesh is read from the input folder of the draft",
            "Give folder, the input folder that holds the draft's meshes.", path="folder")])
    relative = f"{folder.rstrip('/')}/{path}" if folder not in ("", ".") else path
    return store.workspace.input_path(relative)


def _request_id(record: dict[str, Any]) -> str:
    text = json.dumps(record, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def overlay(result: P.Result, source_points, source_triangles, *, unit_m: float, placement,
            tolerance_m: float, contacts: dict[str, tuple[float, float, float]],
            name: str) -> bytes:
    """A GLB of the source (grey, translucent) and the candidate coloured by deviation."""
    import numpy as np

    from rdsa.export import gltf as G

    builder = G.Builder()
    root = builder.node(name, (G.UP_MATRIX, (0.0, 0.0, 0.0)),  # type: ignore[arg-type]
                        extras={"rdsa": {"role": "axes", "from": "z_up", "to": "y_up",
                                         "scope": "review overlay"}})
    m = np.asarray(placement, dtype=float)
    transform = (tuple(tuple(float(v) for v in row[:3]) for row in m[:3]),
                 tuple(float(v) for v in m[:3, 3]))
    scale = (unit_m, unit_m, unit_m)
    grey = builder.material("source", (0.6, 0.6, 0.65, 0.35))
    source = builder.mesh(G._Mesh("source", [(float(x), float(y), float(z))
                                             for x, y, z in source_points],
                                  [(int(a), int(b), int(c)) for a, b, c in source_triangles]),
                          grey)
    builder.node("source", transform, mesh=source, scale=scale, parent=root,  # type: ignore
                 extras={"rdsa": {"role": "source"}})
    colours = []
    for distance in result.proxy_distances:
        if distance <= tolerance_m / 2:
            colours.append((0.1, 0.75, 0.2, 1.0))
        elif distance <= tolerance_m:
            colours.append((0.95, 0.8, 0.1, 1.0))
        else:
            colours.append((0.9, 0.1, 0.1, 1.0))
    white = builder.material("deviation", (1.0, 1.0, 1.0, 0.85))
    candidate = builder.mesh(G._Mesh("proxy", [(float(x), float(y), float(z))
                                              for x, y, z in result.points],
                                     [(int(a), int(b), int(c)) for a, b, c in result.triangles],
                                     colors=colours), white)
    builder.node("proxy", transform, mesh=candidate, scale=scale, parent=root,  # type: ignore
                 extras={"rdsa": {"role": "proxy"}})
    # The sampled points of the proxy farthest beyond the tolerance, as red cubes: a hull's
    # corners lie on the source, so the vertex colours alone can hide a filled gap.
    beyond = [i for i in np.argsort(-np.asarray(result.sample_distances), kind="stable")
              if result.sample_distances[i] > tolerance_m][:MARKERS]
    if beyond:
        red = builder.material("beyond_tolerance", (0.9, 0.1, 0.1, 1.0))
        points, triangles = G.box((0.0015, 0.0015, 0.0015))
        dot = builder.mesh(G._Mesh("beyond", points, triangles), red)
        group = builder.node("beyond_tolerance", None, parent=root,
                             extras={"rdsa": {"role": "deviation", "count": len(beyond)}})
        for i in beyond:
            x, y, z = (float(v) for v in result.proxy_samples[i])
            where = (x, y, z)
            builder.node(f"beyond:{int(i)}", (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0),
                                                (0.0, 0.0, 1.0)), where), mesh=dot,
                         parent=group)
    marker = builder.material("contact", (0.1, 0.3, 1.0, 1.0))
    points, triangles = G.box((0.004, 0.004, 0.004))
    cube = builder.mesh(G._Mesh("contact", points, triangles), marker)
    for frame, where in sorted(contacts.items()):
        builder.node(f"contact:{frame}", (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
                                          where), mesh=cube, parent=root)  # type: ignore
    asset = {"version": "2.0", "generator": f"Robot Description Setup Assistant {P.ALGORITHM}",
             "extras": {"rdsa": {"scope": "review overlay", "tolerance_m": tolerance_m}}}
    return G.glb(builder.document(name, [root], asset, None), bytes(builder.data))


def propose(store: Any, project: str, component: str, link_id: str, geometry_id: str,
            request: P.Request, *, folder: str | None = None) -> Proposal:
    """Derive and measure a candidate; write it for review. The project is not changed."""
    from rdsa.geometry.decode import decode
    from rdsa.geometry.transform import from_transform
    from rdsa.workspace.errors import WorkspaceError

    opened = store.open(project)
    definition = opened.head.components.get(component)
    if definition is None:
        raise DiagnosticError([_problem("DRAFT_COMPONENT_UNKNOWN", f"{project} has no "
                                        f"component {component}", "Name a component of the "
                                        "draft.", entity=component,
                                        expected=sorted(opened.head.components))])
    link, geometry = _find(definition, link_id, geometry_id)
    path = geometry.mesh.path
    file = _source_file(store, project, folder, path)
    data = file.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if geometry.mesh.sha256 is not None and geometry.mesh.sha256 != digest:
        raise DiagnosticError([_problem("MESH_CHANGED", f"{path} is not the file the definition "
                                        "records", "Set the mesh again, or restore the file.",
                                        entity=path, expected=geometry.mesh.sha256,
                                        observed=digest)])
    unit = D.MESH_UNITS[geometry.mesh.unit]
    with tempfile.TemporaryDirectory(prefix="rdsa-proxy-") as scratch:
        staged = Path(scratch) / f"source{Path(path).suffix.lower()}"
        staged.write_bytes(data)  # a staged copy: the source file is only read once
        try:
            decoded = decode(staged, path)
        except WorkspaceError as error:
            raise DiagnosticError(list(error.diagnostics)) from error
    if decoded.up_axis not in (None, "Z_UP"):
        raise DiagnosticError([_problem(
            "PROXY_UP_AXIS_UNSUPPORTED", f"{path} is {decoded.up_axis}; a proxy is derived only "
            "from meshes whose numbers are the link's axes", "Convert the mesh to Z up first.",
            entity=path, observed=decoded.up_axis, expected="Z_UP")])
    origin = geometry.origin or D.Transform(translation_m=(0.0, 0.0, 0.0),
                                            rpy_rad=(0.0, 0.0, 0.0))
    placement = from_transform(origin)
    contacts = {frame.id: tuple(frame.transform.translation_m) for frame in definition.frames
                if frame.role == "contact" and frame.link == link.id
                and frame.transform is not None}
    key = {"format": FORMAT, "revision": opened.head.digest, "component": component,
           "link": link_id, "geometry": geometry_id, "source_sha256": digest,
           "request": request.model_dump(mode="json")}
    proposal_id = _request_id(key)
    result = P.derive(decoded.points, decoded.triangles, unit_m=unit, placement=placement,
                      request=request, source_sha256=digest, contacts=contacts,  # type: ignore
                      label=f"{component}/{link_id}/{geometry_id}")
    picture = overlay(result, decoded.points, decoded.triangles, unit_m=unit,
                      placement=placement, tolerance_m=request.tolerance_m,
                      contacts=contacts, name=f"{link_id}_{geometry_id}")  # type: ignore
    candidate = result.candidate
    mapping = {
        "asset": f"{DERIVED}/{component}/{link_id}/{geometry_id}-{request.method}-"
                 f"{candidate.proxy_sha256[:8]}{'.stl'}",
        "geometry": geometry_id if geometry.role == "collision" else f"{geometry_id}_proxy",
        "role": "collision",
        "source_role": geometry.role,
        "source_becomes": "visual" if geometry.role == "both" else geometry.role,
        "action": "replace" if geometry.role == "collision" else "add"}
    others = [g.id for g in link.geometry if g.role in ("collision", "both")
              and g.id != geometry_id]
    if mapping["action"] == "add" and others:
        mapping["warning"] = (f"{link_id} already has collision geometry {', '.join(others)}; "
                              "both would collide")
    record = {**key, "id": proposal_id, "base_revision": opened.revision,
              "source": {"path": path, "role": geometry.role, "unit": geometry.mesh.unit,
                         "sha256": digest},
              "candidate": candidate.model_dump(mode="json"), "mapping": mapping,
              "files": {"proxy.stl": candidate.proxy_sha256,
                        "overlay.glb": hashlib.sha256(picture).hexdigest()},
              "applies": "only by apply_collision_proxy, to a new revision",
              "not": ["a certified collision model", "a source of mass properties"]}
    target = store.folder(project) / FOLDER / proposal_id
    target.mkdir(parents=True, exist_ok=True)
    (target / "proxy.stl").write_bytes(result.stl)
    (target / "overlay.glb").write_bytes(picture)
    (target / "proposal.json").write_text(json.dumps(record, indent=2, sort_keys=True),
                                          encoding="utf-8")
    return Proposal(proposal_id, target, record)


def read(store: Any, project: str, proposal_id: str) -> Proposal:
    if not proposal_id.isalnum() or len(proposal_id) != 16:
        raise DiagnosticError([_problem("PROXY_PROPOSAL_UNKNOWN", "a proposal id is 16 "
                                        "hexadecimal characters", "Use the id propose gave.",
                                        entity=proposal_id[:40])])
    folder = store.folder(project) / FOLDER / proposal_id
    file = folder / "proposal.json"
    if not file.is_file():
        raise DiagnosticError([_problem("PROXY_PROPOSAL_UNKNOWN", f"there is no proposal "
                                        f"{proposal_id}", "Propose the proxy again.",
                                        entity=proposal_id)])
    return Proposal(proposal_id, folder, json.loads(file.read_text(encoding="utf-8")))


def discard(store: Any, project: str, proposal_id: str) -> None:
    proposal = read(store, project, proposal_id)
    shutil.rmtree(proposal.folder)


def apply(store: Any, project: str, expected_revision: int, proposal_id: str, *,
          accept_exceeding: bool = False) -> Any:
    """The new revision with the proxy: rdsa.project.store.Saved."""
    proposal = read(store, project, proposal_id)
    record = proposal.record
    candidate = proposal.candidate
    if candidate.flagged and not accept_exceeding:
        raise DiagnosticError([_problem(
            "PROXY_TOLERANCE_EXCEEDED", "the proxy is outside its tolerance: "
            + "; ".join(r.message for r in candidate.reasons),
            "Discard it, propose another, or apply with accept_exceeding to take the "
            "measured deviation knowingly.", entity=proposal_id,
            observed=[r.code for r in candidate.reasons])])
    stl = proposal.folder / "proxy.stl"
    if not stl.is_file() or hashlib.sha256(stl.read_bytes()).hexdigest() \
            != record["files"]["proxy.stl"]:
        raise DiagnosticError([_problem("PROXY_FILE_CHANGED", "proxy.stl is not the file that "
                                        "was measured", "Propose the proxy again.",
                                        entity=proposal_id)])
    head = store.open(project).head
    if head.number != expected_revision:
        store.add_derived(project, expected_revision, record["mapping"]["asset"], stl,
                          components=(), message="")  # gives PROJECT_REVISION_CONFLICT
    definition = head.components.get(record["component"])
    if definition is None:
        raise DiagnosticError([_problem("PROXY_STALE", "the component is gone",
                                        "Propose the proxy again.", entity=proposal_id)])
    link, geometry = _find(definition, record["link"], record["geometry"])
    if geometry.mesh.path != record["source"]["path"] or geometry.role != record["source"][
            "role"] or (geometry.mesh.sha256 not in (None, record["source"]["sha256"])):
        raise DiagnosticError([_problem("PROXY_STALE", "the geometry changed since the proxy "
                                        "was proposed", "Propose the proxy again.",
                                        entity=proposal_id)])
    mapping = record["mapping"]
    if mapping["action"] == "add" and any(g.id == mapping["geometry"] for g in link.geometry):
        raise DiagnosticError([_problem("PROXY_STALE", f"{link.id} already has "
                                        f"{mapping['geometry']}: the proxy is applied",
                                        "Remove that geometry first, or keep it.",
                                        entity=proposal_id)])
    derived = D.Mesh(path=mapping["asset"], unit=geometry.mesh.unit,
                     sha256=candidate.proxy_sha256)
    geometries = []
    for item in link.geometry:
        if item.id != geometry.id:
            geometries.append(item)
        elif mapping["action"] == "replace":
            geometries.append(item.model_copy(update={"mesh": derived}))
        else:
            geometries.append(item.model_copy(update={"role": mapping["source_becomes"]}))
            geometries.append(item.model_copy(update={
                "id": mapping["geometry"], "role": "collision", "mesh": derived,
                "material": None}))
    deviation = candidate.metrics.deviation
    request = candidate.request
    trace = Trace(
        provenance="derived", source=f"{geometry.mesh.path}@sha256:{record['source']['sha256']}",
        formula=f"{candidate.algorithm} {request.method}"
                + (f" cell_m={request.cell_m}" if request.cell_m else "")
                + f" samples={request.samples} seed={P.SEED}",
        note=f"proxy sha256:{candidate.proxy_sha256}; sampled Hausdorff "
             f"{deviation.hausdorff_m * 1000:.4g} mm (tolerance "
             f"{request.tolerance_m * 1000:.4g} mm"
             + (", exceeded and accepted" if candidate.flagged else "") + f"); "
             f"{candidate.metrics.source_triangles} -> {candidate.metrics.proxy_triangles} "
             "triangles; not a certified collision model; no mass property derived from it")
    provenance = dict(definition.provenance)
    provenance[f"links.{link.id}.geometry.{mapping['geometry']}"] = trace
    links = tuple(item.model_copy(update={"geometry": tuple(geometries)}) if item.id == link.id
                  else item for item in definition.links)
    changed = definition.model_copy(update={"links": links, "provenance": provenance})
    checked, found = D.validate(json.loads(D.to_json(changed)))
    if checked is None:
        raise DiagnosticError(found)
    return store.add_derived(
        project, expected_revision, mapping["asset"], stl, components=(checked,),
        message=f"collision proxy {request.method} for {record['component']}/{link.id}/"
                f"{geometry.id}", extra={"proxy": proposal_id})
