"""The operations of RDSA, once, for every caller (#237).

The HTTP server, the MCP server, the CLI and the tests call these methods; none of them composes
parts or checks a request itself. A method returns typed results or raises DiagnosticError, and
each caller turns that into its own answer (an HTTP status, an MCP tool error, an exit code).

Dependencies are passed in, so a test needs no ROS, no web server and no files:

- ``catalog``: anything with ``parts``, ``get(id)`` and ``find(Filter)``, such as
  rdsa.catalog.Catalog;
- ``expand``: xacro text of an Assembly to its URDF (default: Assembly.urdf, which runs xacro);
- ``sources`` and ``licenses``: where a package comes from, and its terms;
- ``targets``: the exporters and verifiers (#238).

Importing this module imports neither FastAPI nor the MCP SDK nor any runtime.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from rdsa.assembly import REACH_MM, Assembly, AssemblyError, parse_offset, revision
from rdsa.catalog import Filter, Part
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import ResolvedModel
from rdsa.contracts.spec import AssemblySpec, validate

KINDS = ("arm", "end_effector", "base")


def _installed(package: str) -> bool | None:
    try:
        from rdsa.packages import package_folder

        return package_folder(package) is not None
    except ImportError:  # no ament_index_python: not a ROS environment
        return None


def _error(code: str, message: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, **extra)])


@dataclass(frozen=True)
class Model:
    """An assembly and its URDF after xacro, with the revision the page and assembly.json use."""

    assembly: Assembly
    urdf: str
    revision: str


@dataclass
class Service:
    catalog: Any
    expand: Callable[[Assembly], str] = field(default=lambda assembly: assembly.urdf())
    revision: Callable[[str], str] = field(default=revision)  # of a URDF and its meshes
    sources: Callable[[str], Any] | None = None
    licenses: Callable[[str], str | None] | None = None
    targets: Any = None  # rdsa.targets.Registry
    # xacro run again, past the cache of size and time stamps: what an export binds to
    expand_fresh: Callable[[Assembly], str] = field(
        default=lambda assembly: assembly.urdf(fresh=True))
    # Mesh address to sha256 of a URDF's meshes, read now (default rdsa.resolve.fresh_digests)
    digests: Callable[[str], dict[str, str | None]] | None = None
    # Whether a package is installed here; None where that cannot be told (no ROS).
    installed: Callable[[str], bool | None] = field(default=lambda package: _installed(package))
    # Parts of the user's own (#249): a local handle to its rdsa.local.LocalPart (raises
    # DiagnosticError), and a package://rdsa_custom/ address to its private file.
    local: Callable[[str], Any] | None = None
    local_file: Callable[[str], Any] | None = None

    # Parts ------------------------------------------------------------------------------

    def part(self, part_id: str, kind: str | None = None) -> Part:
        part = self.catalog.get(part_id)
        if part is None or kind not in (None, part.type):
            raise _error("PART_NOT_FOUND", f"unknown {kind or 'robot'}: {part_id}",
                         entity=part_id, path=kind,
                         next_action="Search the catalog for the id of a part.")
        return part

    def find(self, wanted: Filter) -> list[Part]:
        return self.catalog.find(wanted)

    @property
    def catalog_revision(self) -> str:
        from .parts import catalog_revision

        return catalog_revision(list(self.catalog.parts))

    def search_parts(self, query: Any) -> tuple[Any, list[Diagnostic]]:
        """rdsa.service.parts.search: a page of parts, why others were left out, and what to
        change when none fits."""
        from .parts import search

        return search(self.catalog, query, self.catalog_revision, self._installed_cached(),
                      getattr(self.catalog, "unavailable", []))

    def describe_part(self, query: Any) -> tuple[Any, list[Diagnostic]]:
        from .parts import describe

        return describe(self, query, self.catalog_revision, self._installed_cached(),
                        getattr(self.catalog, "unavailable", []))

    def _installed_cached(self) -> Callable[[str], bool | None]:
        known: dict[str, bool | None] = {}

        def installed(package: str) -> bool | None:
            if package not in known:
                known[package] = self.installed(package)
            return known[package]
        return installed

    # Assemblies as the page asks for them ------------------------------------------------

    def assembly(self, ids: Mapping[str, str | None],
                 turns: Mapping[str, float | None] | None = None,
                 offsets: Mapping[str, str | None] | None = None) -> Assembly:
        """ids, turns (degrees) and offsets ("x,y,z,roll,pitch" in mm and degrees) by kind."""
        parts = [self.part(part_id, kind) for kind, part_id in ids.items() if part_id]
        by_id = {part.id: (turns or {}).get(part.type) for part in parts}
        moved = {}
        for part in parts:
            text = (offsets or {}).get(part.type)
            if text:
                offset = parse_offset(text)
                if offset is None:
                    raise _error("SPEC_INVALID_OFFSET",
                                 f"the offset of {part.id} must be x,y,z,roll,pitch: mm up to "
                                 f"{REACH_MM} and degrees", entity=part.id,
                                 path=f"{part.type}_offset", observed=text)
                moved[part.id] = offset
        return self._of(parts, {k: v for k, v in by_id.items() if v}, moved)

    def _of(self, parts: list[Part], turns: dict[str, float],
            offsets: dict[str, tuple[float, ...]]) -> Assembly:
        try:
            return Assembly.of(*parts, turns=turns, offsets=offsets)
        except AssemblyError as error:
            raise _error("SPEC_UNSUPPORTED_COMBINATION", str(error),
                         next_action="Choose one part of each kind, with an arm.") from error

    def model(self, assembly: Assembly) -> Model:
        """The URDF after xacro. MODEL_BROKEN: xacro failed, the tree or a mesh is wrong."""
        urdf = self.urdf(assembly)
        return Model(assembly, urdf, self.revision(urdf))

    def urdf(self, assembly: Assembly) -> str:
        """Only xacro's output, without reading the meshes for a revision."""
        try:
            urdf = self.expand(assembly)
        except AssemblyError as error:
            raise _error("MODEL_BROKEN", str(error), entity=assembly.id,
                         next_action="Read the message: it names the file, link or mesh."
                         ) from error
        except FileNotFoundError as error:  # no xacro on the PATH
            raise _error("RUNTIME_XACRO_UNAVAILABLE", f"xacro could not run: {error}",
                         category="environment",
                         next_action="Source ROS 2 and the robot packages, or install xacro."
                         ) from error
        return urdf

    def package(self, assembly: Assembly, wanted: str | None = None
                ) -> tuple[str, bytes, Model]:
        """The ZIP of the ROS 2 package as it is now. With ``wanted``, only if the model is
        still that revision: REVISION_CONFLICT otherwise."""
        from rdsa.export import package_name, package_zip

        try:
            model = self.model(assembly)
        except DiagnosticError as error:
            first = error.diagnostics[0]
            raise _error("MODEL_BROKEN", f"no package of a broken model: {first.message}",
                         entity=first.entity, next_action=first.next_action) from error
        if wanted and wanted != model.revision:
            raise _error("REVISION_CONFLICT", "the model has changed since it was shown",
                         expected=wanted, observed=model.revision,
                         next_action="Show the model again, then ask for its package.")
        return f"{package_name(assembly)}.zip", package_zip(assembly, model.urdf), model

    # Specs -------------------------------------------------------------------------------

    def spec(self, data: Mapping[str, Any] | AssemblySpec) -> AssemblySpec:
        if isinstance(data, AssemblySpec):
            from rdsa.contracts.spec import structure

            found = structure(data, self.catalog)
            spec: AssemblySpec | None = None if found else data
        else:
            spec, found = validate(data, self.catalog)
        if spec is None:
            raise DiagnosticError(found)
        return spec

    def assembly_of_spec(self, spec: AssemblySpec) -> Assembly:
        from rdsa.contracts.manifest_v1 import catalog_chain

        parts, turns, offsets, found = catalog_chain(spec, self.catalog)
        if found:
            raise DiagnosticError(found)
        return self._of(parts, turns, offsets)

    def payload_terms(self, spec: AssemblySpec) -> Any:
        """The masses and ratings of a spec's parts, as rdsa.rules.payload reads them. A local
        part's values are unknown; an instance between arm and gripper is an adapter."""
        from rdsa.rules.payload import Adapter, Terms

        from .mixed import kind_part

        parts = {i.id: kind_part(self, i) for i in spec.instances}
        kind = {k: (p.type if p else None) for k, p in parts.items()}
        arm = next((k for k, v in kind.items() if v == "arm"), None)
        gripper = next((k for k, v in kind.items() if v == "end_effector"), None)
        parent = {i.id: i.parent.instance if i.parent else None for i in spec.instances}

        def above(instance: str | None) -> list[str]:
            chain = []
            while instance is not None and instance not in chain:
                chain.append(instance)
                instance = parent.get(instance)
            return chain

        between = [k for k in above(parent.get(gripper)) if k != arm and arm in above(k)] \
            if gripper and arm else []

        def value(instance: str | None, read: str) -> float | None:
            part = parts.get(instance or "")
            return (getattr(part.specifications, read) or None) if part else None

        def name(instance: str | None) -> str | None:
            part = parts.get(instance or "")
            return part.id if part else instance

        task = spec.task
        return Terms(
            arm=name(arm),
            arm_rated_payload_kg=value(arm, "payload_kg"),
            gripper=name(gripper),
            gripper_rated_payload_kg=value(gripper, "payload_kg"),
            tool_mass_kg=value(gripper, "weight_kg"),
            adapters=tuple(Adapter(id=k, mass_kg=value(k, "weight_kg"))
                           for k in reversed(between)),
            workpiece_mass_kg=task.workpiece_mass_kg if task else None,
            required_rated_payload_kg=task.min_rated_payload_kg if task else None)

    def check_task(self, data: Mapping[str, Any] | AssemblySpec) -> Any:
        """The payload rules and the evidence of each mounting, before anything is written."""
        from rdsa.rules.payload import TaskCheck, attachments, check

        from .mixed import kind_part

        spec = self.spec(data)
        terms = self.payload_terms(spec)
        kinds = {i.id: getattr(kind_part(self, i), "type", None) for i in spec.instances}
        return TaskCheck(terms=terms, payload=check(terms), mounting=attachments(spec, kinds))

    def screen_pick_place(self, data: Mapping[str, Any] | Any,
                          catalog_revision: str | None = None) -> Any:
        """Every arm of the catalog against a pick-and-place task (#326): advisory."""
        from pydantic import ValidationError

        from rdsa.applications.pick_place import PickPlaceTask, screen

        if catalog_revision and catalog_revision != self.catalog_revision:
            raise _error("PART_CATALOG_CHANGED", "the catalog is not the revision you saw",
                         path="catalog_revision", expected=catalog_revision,
                         observed=self.catalog_revision,
                         next_action="Screen again; ids and values may have changed.")
        try:
            task = data if isinstance(data, PickPlaceTask) else PickPlaceTask.model_validate(data)
        except ValidationError as error:
            raise DiagnosticError([Diagnostic(
                code="TASK_INVALID", path=".".join(str(p) for p in e["loc"]) or None,
                message=e["msg"], observed=None if isinstance(e.get("input"), dict)
                else e.get("input"), next_action="Correct the task; see "
                "schemas/pick-place-task-1.schema.json.") for e in error.errors()]) from error
        return screen(task, list(self.catalog.parts), self.catalog_revision)

    def compose_scene(self, data: Mapping[str, Any], include_urdf: bool = False,
                      available: set[str] | None = None) -> Any:
        """A workcell scene (#263): its frames in world, each robot's assembly resolved and
        prefixed into one cell URDF, and what each export target holds of it."""
        from rdsa.contracts.scene import SceneReport, validate
        from rdsa.scene import capabilities, cell_urdf, inventory, targets

        scene, found = validate(data, available)
        if scene is None:
            raise DiagnosticError(found)
        robots: dict[str, str] = {}
        revisions: dict[str, str] = {}
        for entity in scene.entities:
            if entity.kind != "robot":
                continue
            try:
                _, model = self.resolve(entity.assembly)  # type: ignore[union-attr]
            except DiagnosticError as error:
                found += [d.model_copy(update={"entity": entity.id, "path": None})
                          for d in error.diagnostics]
                continue
            robots[entity.id] = model.urdf
            revisions[entity.id] = model.revision
        cell = cell_urdf(scene, robots)
        return SceneReport(
            scene=scene.id, frames=[f.dump() for f in inventory(scene)],  # type: ignore[misc]
            names=cell.names, model_revisions=revisions,
            targets=capabilities(scene), task_poses=targets(scene),  # type: ignore[arg-type]
            omitted=cell.omitted, diagnostics=[*found, *cell.diagnostics],
            urdf=cell.urdf if include_urdf else None)

    def study_pick_place(self, data: Mapping[str, Any] | Any, arm: str,
                         settings: Mapping[str, Any] | None = None,
                         obstacles: list[Mapping[str, Any]] | None = None,
                         link_radius_m: float | None = None, previous: Any = None) -> Any:
        """A pose study of one catalog arm for a pick-and-place task (#327): advisory."""
        import xml.etree.ElementTree as ET

        from pydantic import ValidationError

        from rdsa.applications.pick_place import PickPlaceTask
        from rdsa.applications.pose_study import Box, SegmentBoxes, Settings, study

        try:
            task = data if isinstance(data, PickPlaceTask) else PickPlaceTask.model_validate(data)
            chosen = Settings.model_validate(settings or {})
            boxes = [Box.model_validate(b) for b in obstacles or []]
        except ValidationError as error:
            raise DiagnosticError([Diagnostic(
                code="TASK_INVALID", path=".".join(str(p) for p in e["loc"]) or None,
                message=e["msg"], next_action="Correct the request.")
                for e in error.errors()]) from error
        if boxes and link_radius_m is None:
            raise _error("TASK_INVALID", "obstacles need link_radius_m, the radius of the "
                         "capsules that stand in for the arm's links", path="link_radius_m",
                         next_action="Give a radius that covers the arm, such as 0.08 m.")
        part = self.part(arm, "arm")
        urdf = self.urdf(self.assembly({"arm": arm}))
        robot = ET.fromstring(urdf)
        children = {j.find("child").get("link") for j in robot.findall("joint")  # type: ignore[union-attr]
                    if j.find("child") is not None}
        roots = [link.get("name") for link in robot.findall("link")
                 if link.get("name") not in children]
        if len(roots) != 1:
            raise _error("KINEMATIC_TREE_INVALID", f"{arm} has {len(roots)} root links",
                         entity=arm)
        backend = SegmentBoxes(boxes, link_radius_m or 0.0) if boxes else None
        try:
            return study(task, arm, urdf, roots[0] or "", part.flange, settings=chosen,
                         collision=backend, previous=previous)
        except ValueError as error:
            raise _error("KINEMATIC_CHAIN_UNSUPPORTED", str(error), entity=arm,
                         next_action="Only revolute, continuous, prismatic and fixed joints "
                         "without mimics are studied.") from error

    def resolve(self, data: Mapping[str, Any] | AssemblySpec) -> tuple[ResolvedModel, Model]:
        """The full-precision model of a spec, and the URDF it was read from."""
        from rdsa.resolve import resolve

        from . import mixed

        spec = self.spec(data)
        if mixed.is_mixed(spec):
            resolved, urdf = mixed.resolve(self, spec)
            return resolved, Model(None, urdf, resolved.identity.model_revision or "")  # type: ignore[arg-type]
        model = self.model(self.assembly_of_spec(spec))
        resolved = resolve(spec, self.catalog, urdf=model.urdf, sources=self.sources,
                           licenses=self.licenses, digests=self.mesh_digests(model.urdf))
        return resolved, model

    def mesh_digests(self, urdf: str) -> dict[str, str | None]:
        from rdsa.local.parts import PREFIX

        found = self._mesh_digests(urdf, own=lambda address: address.startswith(PREFIX))
        if any(address.startswith(PREFIX) for address in found):
            from rdsa.resolve import sha256

            for address in found:
                if address.startswith(PREFIX):  # a part of the user's own: its private copy
                    file = self.local_file(address) if self.local_file else None
                    found[address] = sha256(file.read_bytes()) if file else None
        return found

    def _mesh_digests(self, urdf: str, own: Callable[[str], bool] | None = None
                      ) -> dict[str, str | None]:
        """Session-owned addresses (own) are not looked up in ament: mesh_digests reads them
        from the session's copies (#452)."""
        if self.digests is not None:
            return self.digests(urdf)
        from rdsa.resolve import fresh_digests

        try:
            return fresh_digests(urdf, own)  # (own: #452)
        except ImportError:  # no ROS to find package:// files: each one unread
            import xml.etree.ElementTree as ET

            return {m.get("filename") or "": None for m in ET.fromstring(urdf).iter("mesh")}

    def export_source(self, resolution: Any) -> Any:
        """What an exporter reads: the catalog assembly and its URDF, or for a model with
        parts of the user's own the joined URDF and where its files are."""
        from . import mixed

        if mixed.is_mixed(resolution.spec):
            return mixed.export_source(self, resolution)
        return Model(self.assembly_of_spec(resolution.spec), resolution.urdf,
                     resolution.model.identity.model_revision or "")

    def resolution(self, data: Mapping[str, Any] | AssemblySpec) -> Any:
        """The model of a spec and its task checks, as rdsa.service.resolved.Resolution.
        Refusals of the spec, its parts or its model raise DiagnosticError; a task that fails
        does not: the caller shows the candidate and makes no handle."""
        from .resolved import Resolution

        spec = self.spec(data)
        task = self.check_task(spec)
        model, shown = self.resolve(spec)
        return Resolution(spec=spec, model=model, urdf=shown.urdf, task=task)

    def recheck(self, resolution: Any) -> list[Diagnostic]:
        """HANDLE_STALE for each mesh or source commit that changed since it was resolved."""
        from .resolved import stale

        def commit_of(package: str) -> str | None:
            found = self.sources(package) if self.sources else None
            return getattr(found, "commit", None) or None

        return stale(resolution, self.mesh_digests(resolution.urdf), commit_of)

    def confirm(self, resolution: Any) -> list[Diagnostic]:
        """recheck(), and xacro run again on the bytes there are now: REVISION_CONFLICT if it
        gives another URDF than the one resolved, such as after an included macro changed
        with the same size and time."""
        from rdsa.resolve import sha256

        from . import mixed

        changed = self.recheck(resolution)
        try:
            if mixed.is_mixed(resolution.spec):
                urdf = mixed.joined_urdf(self, resolution.spec, fresh=True).urdf
            else:
                urdf = self.expand_fresh(self.assembly_of_spec(resolution.spec))
        except DiagnosticError as error:
            return [*changed, Diagnostic(code="REVISION_CONFLICT", message=f"the model can no "
                                         f"longer be made: {error}",
                                         next_action="Resolve the assembly again.")]
        except (AssemblyError, FileNotFoundError) as error:
            return [*changed, Diagnostic(code="REVISION_CONFLICT", message=f"the description "
                                         f"no longer expands: {error}",
                                         next_action="Resolve the assembly again.")]
        if sha256(urdf) != resolution.model.identity.urdf_sha256:
            changed.append(Diagnostic(
                code="REVISION_CONFLICT", entity=resolution.model.name,
                expected=resolution.model.identity.urdf_sha256, observed=sha256(urdf),
                message="xacro gives another URDF now than when the model was resolved",
                next_action="Resolve the assembly again and review the new model."))
        return changed

