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
        try:
            urdf = self.expand(assembly)
        except AssemblyError as error:
            raise _error("MODEL_BROKEN", str(error), entity=assembly.id,
                         next_action="Read the message: it names the file, link or mesh."
                         ) from error
        return Model(assembly, urdf, self.revision(urdf))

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

    def resolve(self, data: Mapping[str, Any] | AssemblySpec) -> tuple[ResolvedModel, Model]:
        """The full-precision model of a spec, and the URDF it was read from."""
        from rdsa.resolve import resolve

        spec = self.spec(data)
        model = self.model(self.assembly_of_spec(spec))
        resolved = resolve(spec, self.catalog, urdf=model.urdf, sources=self.sources,
                           licenses=self.licenses)
        return resolved, model

