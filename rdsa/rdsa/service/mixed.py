"""Specs with parts of the user's own (#249): resolve, recheck and export them.

A catalog-only spec keeps its path (rdsa.resolve.resolve, one xacro file). A spec with a local
part joins single-part URDFs with rdsa.local.compose, as the browser does: each catalog part from
its own xacro, each local part from its import. The model is read at full precision like any
other, and its local meshes are bound by their sha256 like catalog meshes, so a handle goes stale
when a copy changes and an export refuses a model that changed.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import InstanceRecord, Quantity, ResolvedModel, Trace
from rdsa.contracts.spec import AssemblySpec
from rdsa.local.parts import CUSTOM_PACKAGE, PREFIX, LocalPart

# Which targets can be written from a model with local parts is declared by each target
# (rdsa.targets.Target.sources, #470): a URDF with package://rdsa_custom/ addresses would point
# at files that exist only in this session, so only targets that copy every mesh take them.


def is_mixed(spec: AssemblySpec) -> bool:
    return any(i.source.kind == "local" for i in spec.instances)


def local_parts(service: Any, spec: AssemblySpec) -> dict[str, LocalPart]:
    """The local part of each local instance, or why there is none."""
    found: dict[str, LocalPart] = {}
    problems = []
    from rdsa.local.authored import named

    for index, instance in enumerate(spec.instances):
        if instance.source.kind != "local":
            if instance.prefix is not None:
                problems.append(Diagnostic(
                    code="SPEC_PREFIX_UNSUPPORTED", path=f"instances[{index}].prefix",
                    entity=instance.id, observed=instance.prefix,
                    message=f"{instance.id} is a catalog part: it keeps its own names",
                    next_action="Leave prefix out for catalog parts."))
            continue
        if service.local is None:
            problems.append(Diagnostic(
                code="LOCAL_PART_UNAVAILABLE", path=f"instances[{index}].source",
                message="this caller keeps no parts of the user's own",
                next_action="Import the part with import_part in this session first."))
            continue
        try:
            part = service.local(instance.source.handle)
        except DiagnosticError as error:
            problems += [d.model_copy(update={"path": f"instances[{index}].source.handle"})
                         for d in error.diagnostics]
            continue
        from rdsa.local.authored import recheck

        stale = recheck(part)  # an authored component reads its sources again (#297)
        if stale:
            problems += [d.model_copy(update={"path": f"instances[{index}].source.handle"})
                         for d in stale]
            continue
        try:
            part = named(part, instance.prefix)
        except DiagnosticError as error:
            problems += [d.model_copy(update={"path": f"instances[{index}].prefix"})
                         for d in error.diagnostics]
            continue
        found[instance.id] = part
    if problems:
        raise DiagnosticError(problems)
    return found


def kind_part(service: Any, instance: Any) -> Any:
    """A catalog Part, or a stand-in with what payload rules read of a local part: its kind,
    its id, a mass if the user gave one and no rating, which is never known."""
    if instance.source.kind == "catalog":
        return service.catalog.get(instance.source.part)
    try:
        part = service.local(instance.source.handle) if service.local else None
    except DiagnosticError:
        part = None
    if part is None:
        return None
    return SimpleNamespace(id=part.id, type=part.kind, specifications=SimpleNamespace(
        payload_kg=None, weight_kg=part.mass_kg, reach_mm=None))


def pieces(service: Any, spec: AssemblySpec, fresh: bool = False) -> tuple[dict, dict, dict]:
    """The single-part URDF of each instance, its catalog Part and its local part."""
    from rdsa.assembly import Assembly, AssemblyError
    from rdsa.local.compose import Piece

    locals_ = local_parts(service, spec)
    catalog_parts: dict[str, Any] = {}
    found: dict[str, Piece] = {}
    for instance in spec.instances:
        if instance.id in locals_:
            part = locals_[instance.id]
            found[instance.id] = Piece(
                instance=instance.id, part=part.id, urdf=part.urdf,
                frames={k: v for k, v in part.frames().items() if k != "mount"},
                source=f"{part.input} (imported, {part.input_digest[:19]}…)"
                if part.authored is None else
                f"RobotDefinition {part.id} {part.authored.component.identity}")
            continue
        catalog = service.catalog.get(instance.source.part)  # type: ignore[union-attr]
        catalog_parts[instance.id] = catalog
        single = Assembly.of(catalog)
        try:
            urdf = service.expand_fresh(single) if fresh else service.urdf(single)
        except (AssemblyError, FileNotFoundError) as error:
            raise DiagnosticError([Diagnostic(
                code="MODEL_BROKEN", entity=catalog.id, message=str(error),
                next_action="Source ROS 2 and the robot packages.")]) from error
        frames = {"flange": catalog.flange} if catalog.flange else {}
        if catalog.tcp:
            frames["tcp"] = f"{catalog.id}_tcp"
        found[instance.id] = Piece(instance=instance.id, part=catalog.id, urdf=urdf,
                                   frames=frames, flange_rpy=catalog.flange_rpy,
                                   source=f"catalog.yaml of {catalog.package}")
    return found, catalog_parts, locals_


def name_of(spec: AssemblySpec, found: dict) -> str:
    return spec.id or "_".join(p.part for p in found.values())


def joined_urdf(service: Any, spec: AssemblySpec, fresh: bool = False) -> Any:
    from rdsa.local.compose import join

    found, _catalog, _locals = pieces(service, spec, fresh)
    return join(spec, found, name_of(spec, found))


def resolve(service: Any, spec: AssemblySpec) -> tuple[ResolvedModel, str]:
    """The model of a spec with local parts, and the URDF it was read from."""
    from rdsa.local.compose import join
    from rdsa.resolve import NOMINAL, model_revision, place_frames, read_urdf, spec_digest

    found, catalog, locals_ = pieces(service, spec)
    joined = join(spec, found, name_of(spec, found))
    urdf = joined.urdf
    digests = service.mesh_digests(urdf)
    records = []
    for instance in spec.instances:
        if instance.id in locals_:
            part = locals_[instance.id]
            mass = Quantity(value=part.mass_kg, unit="kg", trace=Trace(
                provenance="user" if part.entry is None else "sourced",
                confidence="unqualified", source=part.input) if part.mass_kg else Trace(
                provenance="unknown", note="no mass of every link was given"))
            authored = part.authored
            records.append(InstanceRecord(
                id=instance.id, part=part.id, kind=part.kind, package=None, repository=None,
                commit=None, license=None, pinned=instance.source.revision,
                specifications={"mass": mass},
                component=authored.component.identity if authored else None,
                entities={name: f"{kind}:{id_}" for name, (kind, id_) in authored.ids.items()}
                if authored else {}))
            continue
        part = catalog[instance.id]
        source = service.sources(part.package) if service.sources else None
        specs = part.specifications
        sheet = Trace(provenance="sourced", confidence="datasheet",
                      source=f"catalog.yaml of {part.package}")
        records.append(InstanceRecord(
            id=instance.id, part=part.id, kind=part.type, package=part.package,
            repository=getattr(source, "repository", None) or None,
            commit=getattr(source, "commit", None) or None,
            license=(service.licenses or (lambda _p: None))(part.package),
            pinned=instance.source.revision,
            specifications={key: Quantity(value=value or None, unit=unit, trace=sheet if value
                                          else Trace(provenance="unknown",
                                                     note="not in the catalog"))
                            for key, value, unit in (
                                ("rated_payload", specs.payload_kg, "kg"),
                                ("reach", specs.reach_mm / 1000, "m"),
                                ("mass", specs.weight_kg, "kg"))}))
    record = {r.id: r for r in records}

    def where(owner: str | None) -> str:
        if owner in locals_:
            part = locals_[owner]
            return f"{part.input} (imported, {part.input_digest[:19]}…)"
        r = record.get(owner or "")
        if r is None:
            return "the assembly"
        return f"{r.package}@{r.commit[:12] if r.commit else 'unknown commit'}"

    def authored_trace(name: str) -> Trace | None:
        owner = joined.owners.get(name)
        part = locals_.get(owner or "")
        return part.authored.trace(name) if part is not None and part.authored else None

    def joint_trace(name: str) -> Trace:
        if (trace := authored_trace(name)) is not None:
            return trace
        if name in joined.placements:
            return Trace(provenance="user",
                         source=f"instances[{joined.placements[name]}].transform")
        return Trace(provenance="sourced", confidence="unqualified",
                     source=where(joined.owners.get(name)))

    def inertial_trace(link: str) -> Trace:
        if (trace := authored_trace(link)) is not None:
            return trace
        owner = joined.owners.get(link)
        r = record.get(owner or "")
        if owner in locals_ and locals_[owner].entry is None:
            return Trace(provenance="estimated", formula="solid box around the mesh",
                         source=where(owner), note="mass given by the user")
        if r is not None and r.package and (r.package, link) in NOMINAL:
            return Trace(provenance="sourced", confidence="nominal", source=where(owner),
                         note=NOMINAL[(r.package, link)])
        return Trace(provenance="sourced", confidence="unqualified", source=where(owner))

    model = read_urdf(urdf, name=name_of(spec, found), digests=digests,
                      joint_trace=joint_trace, inertial_trace=inertial_trace,
                      recipe=spec_digest(spec), model_revision=model_revision(urdf, digests))
    if model.unsupported and any(d.severity == "error" for d in model.unsupported):
        raise DiagnosticError([d for d in model.unsupported if d.severity == "error"])
    links = tuple(link.model_copy(update={"instance": joined.owners.get(link.name)})
                  for link in model.links)
    joints = tuple(joint.model_copy(update={"instance": joined.owners.get(joint.name)})
                   for joint in model.joints)
    notes = tuple(d for part in locals_.values() for d in part.notes
                  if d.severity != "info")
    model = model.model_copy(update={
        "links": links, "joints": joints, "instances": tuple(records),
        "unknowns": (*model.unknowns, *notes, *([Diagnostic(
            code="LOCAL_PART_EXPANDED_ONLY", severity="info",
            message="parts of your own are expanded URDF: no xacro macro or argument of them "
                    "is kept", next_action="Edit their source and import them again.")]
            if any(p.authored is None for p in locals_.values()) else []))})
    return model.model_copy(update={"frames": place_frames(model, joined.named)}), urdf


@dataclass(frozen=True)
class Source:
    """What an exporter reads of a model with local parts: its URDF, and where its files are."""

    urdf: str
    revision: str | None
    local_file: Any  # address -> Path | None
    spec: Any = None  # the AssemblySpec, for a source package of authored components (#299)
    parts: Any = None  # instance id -> LocalPart, when every instance is authored

    def resolve(self, package: str, relative: str) -> Path | None:
        if package == CUSTOM_PACKAGE:
            return self.local_file(f"{PREFIX}{relative}")
        try:
            from rdsa.packages import in_package

            return in_package(package, relative)
        except ImportError:  # no ROS: the catalog's files cannot be found here
            return None

    def licenses(self, package: str, file: Path) -> Any:
        from rdsa.export.portable import License, license_of

        if package == CUSTOM_PACKAGE:
            return License(True, "a file of the user's own, imported in this session: its "
                                 "terms are the user's")
        return license_of(package, file)


def authored_parts(service: Any, spec: AssemblySpec) -> dict[str, LocalPart] | None:
    """Each instance's authored component, or None if one instance is not authored."""
    if any(i.source.kind != "local" for i in spec.instances):
        return None
    found = local_parts(service, spec)
    return found if all(p.authored is not None for p in found.values()) else None


def export_source(service: Any, resolution: Any) -> Source:
    return Source(urdf=resolution.urdf, revision=resolution.model.identity.model_revision,
                  local_file=service.local_file or (lambda _address: None),
                  spec=resolution.spec, parts=authored_parts(service, resolution.spec))


def source_kind(service: Any, spec: AssemblySpec, authored: frozenset[str] = frozenset()) -> str:
    """What a spec is made of, as rdsa.targets.SourceKind (#470): catalog parts only, parts of
    the user's own only with at least one imported, authored components only, or both catalog
    and local parts. Only a spec of local parts only looks its parts up (local_parts).

    authored: handles that stand for authored components not finalized yet, such as the draft
    components of a recipe's dry run; they are not looked up."""
    kinds = {i.source.kind for i in spec.instances}
    if "local" not in kinds:
        return "catalog"
    if kinds != {"local"}:
        return "mixed"
    rest = [i for i in spec.instances if getattr(i.source, "handle", None) not in authored]
    if not rest:
        return "authored"
    found = local_parts(service, spec.model_copy(update={"instances": rest}))
    return "authored" if all(p.authored is not None for p in found.values()) else "imported"
