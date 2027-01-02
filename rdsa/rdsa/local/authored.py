"""Authored components as parts of the user's own (#297).

An approved RobotDefinition (rdsa.contracts.definition.Component) enters an assembly the way an
imported part of #249 does: one provider, one handle kind ("local"), one store, one join
(rdsa.local.compose) and one resolver. ``add_component`` binds it to the workspace it was read
from, copies its meshes into the store's private folder, and writes its URDF with
rdsa.authoring.emit at full precision. Every link, joint and frame name of that URDF is the
authoring id behind the component id (``<component>_<id>``), so two components that both call a
link ``base_link`` do not collide, and ``Authored.ids`` maps each name back.

On every use, ``recheck`` reads the source meshes and the definition file again: if one
changed, went missing or the part belongs to another workspace, the part is stale and gives no
model to export. Nothing is uploaded and no vendor or revision is made up.
"""
from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.definition import Component
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Trace

from .parts import PREFIX, LocalPart, LocalStore, SourceFile

KINDS = {"arm": "arm", "end_effector": "end_effector", "tool": "end_effector", "base": "base"}


@dataclass(frozen=True)
class Authored:
    """What an authored part keeps beside its URDF."""

    component: Component
    workspace: Any  # rdsa.workspace.Workspace it was read from
    sources: tuple[tuple[str, str], ...]  # input-relative path, sha256 at registration
    ids: dict[str, tuple[str, str]] = field(default_factory=dict)  # name -> (kind, authoring id)
    traces: dict[str, Trace] = field(default_factory=dict)  # joint or link name -> trace
    # (link id, geometry id) -> <mesh scale>, read from the files (#422)
    scales: dict[tuple[str, str], float] = field(default_factory=dict)
    prefix: str = ""  # of every name of its URDF: <component>_ unless an instance chose one

    def scale(self, _definition: Any, link: str, geometry: Any) -> float:
        """emit.MeshScale: what the files said when the part was added."""
        return self.scales[(link, geometry.id)]

    def trace(self, name: str) -> Trace | None:
        return self.traces.get(name)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


DERIVED = "rdsa-derived/"  # meshes RDSA derived into a project (rdsa.authoring.proxies)


def _join(folder: str, path: str) -> str:
    return path if folder in ("", ".") else f"{folder.rstrip('/')}/{path}"


def add_component(workspace: Any, component: Component, folder: str, store: LocalStore,
                  handle: str, *, definition_file: str | None = None,
                  derived: Any = None) -> LocalPart:
    """Register ``component``, whose mesh paths are relative to ``folder`` (input-relative), in
    ``store`` under ``handle``. ``definition_file`` (input-relative) is rechecked on use.
    ``derived`` gives the file of a mesh RDSA derived into the project (``rdsa-derived/...``,
    #268), which is not in the input folder."""
    from rdsa.authoring import emit
    from rdsa.geometry.ingest import export_scale

    definition = component.definition
    kind = KINDS.get(definition.kind)
    if kind is None:
        raise DiagnosticError([Diagnostic(
            code="LOCAL_PART_KIND", entity=definition.id, observed=definition.kind,
            expected=sorted(KINDS), message=f"a {definition.kind} cannot be mounted yet",
            next_action="Give the component the kind arm, end_effector, tool or base.")])
    found = emit.check(component, f"{definition.id}_")
    if found:
        raise DiagnosticError(found)
    sources: list[tuple[str, str]] = []
    files: list[SourceFile] = []
    copied: list[tuple[str, str]] = []
    scales: dict[tuple[str, str], float] = {}
    target = store.folder()
    try:
        if definition_file is not None:
            real = workspace.input_path(definition_file)
            digest = _sha(real)
            sources.append((definition_file, digest))
            files.append(SourceFile(definition_file, digest, real.stat().st_size, "definition"))
        for link in definition.links:
            for geometry in link.geometry:
                if geometry.mesh is None or geometry.mesh.path is None:
                    continue
                relative = _join(folder, geometry.mesh.path)
                if geometry.mesh.path.startswith(DERIVED) and derived is not None:
                    found = derived(geometry.mesh.path)
                    if found is None:
                        raise DiagnosticError([Diagnostic(
                            code="MESH_MISSING", entity=geometry.mesh.path, role=geometry.role,
                            message=f"the project holds no {geometry.mesh.path}",
                            next_action="Apply the collision proxy again.")])
                    relative, real = geometry.mesh.path, found
                else:
                    real = workspace.input_path(relative)  # missing, outside or linked out
                data = real.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                scales[(link.id, geometry.id)] = export_scale(
                    data, geometry.mesh.path, geometry.mesh.unit or "m", relative)
                if geometry.mesh.sha256 is not None and geometry.mesh.sha256 != digest:
                    raise DiagnosticError([Diagnostic(
                        code="MESH_CHANGED", entity=relative, expected=geometry.mesh.sha256,
                        observed=digest, role=geometry.role,
                        message=f"{relative} is not the file the definition was approved with",
                        next_action="Approve the definition again with this file.")])
                if (relative, digest) not in sources:
                    sources.append((relative, digest))
                    files.append(SourceFile(relative, digest, real.stat().st_size, "mesh",
                                            unit_m=emit.SCALE[geometry.mesh.unit or "m"]))
                    copy = target / geometry.mesh.path
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(real, copy)
                    copied.append((geometry.mesh.path, digest))
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    urdf, roles, ids, traces, notes = _named(component, scales, *emit.prefixes(definition.id, None))
    masses = [link.inertial.mass_kg if link.inertial else None for link in definition.links]
    whole = hashlib.sha256((component.identity + "".join(
        f"\0{p}\0{d}" for p, d in sources)).encode()).hexdigest()
    part = LocalPart(
        id=definition.id, kind=kind, name=definition.name or definition.id, urdf=urdf,
        root=roles["mount"], flange=roles.get("flange"), tcp=roles.get("tcp"),
        mass_kg=sum(masses) if masses and None not in masses else None,  # type: ignore[arg-type]
        input=folder, entry="robot-definition", input_digest=f"sha256:{whole}",
        files=tuple(files), copied=tuple(copied), folder=target,
        notes=tuple(Diagnostic(code="LOCAL_PART_NOTE", severity="info", message=n)
                    for n in notes),
        frame_sources={role: "the definition" for role in roles},
        authored=Authored(component, workspace, tuple(sources), ids, traces, scales,
                          f"{definition.id}_"))
    try:
        store.add(handle, part)
    except DiagnosticError:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return part


def _named(component: Component, scales: dict[tuple[str, str], float], prefix: str,
           helper: str) -> tuple[str, dict[Any, str], dict, dict[str, Trace], list[str]]:
    """The URDF of a component for one prefix, with the link of each frame role, every name's
    authoring id and each joint's and link's trace."""
    from rdsa.authoring import emit

    definition = component.definition
    names = emit.names(definition, prefix, helper)
    notes: list[str] = []
    urdf = emit.expanded_urdf(
        component, prefix=prefix, helper=helper, notes=notes, robot=definition.id,
        mesh_scale=lambda _d, link, g: scales[(link, g.id)],
        mesh_uri=lambda d, _link, g: f"{PREFIX}{d.id}/{g.mesh.path}")  # type: ignore[union-attr]
    roles = {frame.role: names.frames[frame.id] for frame in reversed(definition.frames)}
    ids = {**{v: ("link", k) for k, v in names.links.items()},
           **{v: ("frame", k) for k, v in names.frames.items()},
           **{v: ("joint", k.removeprefix("frame:")) for k, v in names.joints.items()},
           names.mount_joint: ("frame", "mount")}
    where = f"RobotDefinition {definition.id} {component.identity}"
    traces: dict[str, Trace] = {}
    for joint in definition.joints:
        given = definition.provenance.get(f"joints.{joint.id}.origin")
        traces[names.joints[joint.id]] = given.model_copy(update={
            "source": given.source or where}) if given else Trace(
            provenance="user", source=f"{where} joints.{joint.id}")
    for link in definition.links:
        given = definition.provenance.get(f"links.{link.id}.inertial.mass_kg")
        traces[names.links[link.id]] = given.model_copy(update={
            "source": given.source or where}) if given else Trace(
            provenance="user", source=f"{where} links.{link.id}.inertial")
    return urdf, roles, ids, traces, notes


def named(part: LocalPart, prefix: str | None) -> LocalPart:
    """``part`` with the names of another prefix (an instance's, #581); itself for the default.
    An imported part keeps the names of its file and refuses one."""
    import dataclasses

    authored: Authored | None = getattr(part, "authored", None)
    if prefix is None:
        return part
    if authored is None:
        raise DiagnosticError([Diagnostic(
            code="SPEC_PREFIX_UNSUPPORTED", entity=part.id, observed=prefix,
            message=f"{part.id} keeps the link and joint names of its file",
            next_action="Leave prefix out, or rename the links and joints in the file.")])
    definition = authored.component.definition
    from rdsa.authoring import emit

    own, helper = emit.prefixes(definition.id, prefix)
    if own == authored.prefix:
        return part
    found = emit.check(authored.component, own, helper)
    if found:
        raise DiagnosticError(found)
    urdf, roles, ids, traces, _notes = _named(authored.component, authored.scales, own, helper)
    return dataclasses.replace(
        part, urdf=urdf, root=roles["mount"], flange=roles.get("flange"), tcp=roles.get("tcp"),
        authored=dataclasses.replace(authored, ids=ids, traces=traces, prefix=own))


def recheck(part: LocalPart, workspace: Any | None = None) -> list[Diagnostic]:
    """HANDLE_STALE for each source that changed or went away; HANDLE_FOREIGN for a part of
    another workspace. Empty for an imported part, whose copy is its source."""
    authored: Authored | None = getattr(part, "authored", None)
    if authored is None:
        return []
    if workspace is not None and getattr(workspace, "id", None) != authored.workspace.id:
        return [Diagnostic(code="HANDLE_FOREIGN", entity=part.id,
                           message=f"{part.id} was added in another workspace",
                           next_action="Add the component in this workspace.")]
    found = []
    for relative, digest in authored.sources:
        if relative.startswith(DERIVED):
            continue  # a project blob, kept by its digest: it cannot change
        try:
            now = _sha(authored.workspace.input_path(relative))
        except DiagnosticError:
            now = None
        if now != digest:
            found.append(Diagnostic(
                code="HANDLE_STALE", entity=relative, role="source", expected=digest,
                observed=now, message=f"{relative} changed since {part.id} was added"
                if now else f"{relative} is gone since {part.id} was added",
                next_action="Approve and add the component again."))
    return found
