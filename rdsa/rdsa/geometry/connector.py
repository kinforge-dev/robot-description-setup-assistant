"""A small contract for CAD exporters to hand RDSA an assembly (#310).

RDSA does not read native CAD files (SolidWorks, Inventor, CATIA, NX, Fusion, Creo): their
formats belong to their vendors. A plug-in running inside such a tool can instead write one
``rdsa.cad-exchange`` JSON file beside the meshes it exported:

- definitions: reusable parts, each with a mesh file (any format RDSA reads), its unit and
  optionally its sha256;
- occurrences: placements of a definition, each in its parent occurrence's frame, in metres, as
  a 4x4 matrix; ids are the CAD tool's own stable ids, so a re-export keeps them;
- mates: optional evidence of how two occurrences move (a hinge, a slider), with the axis the
  CAD tool reports. A mate is evidence for an engineer to confirm (#309), never a joint.

``check()`` returns every problem as a diagnostic and changes nothing: duplicate or unknown ids,
a cycle, a placement that scales, shears or mirrors, an axis of zero length. ``to_import()``
gives the same StepImport shape as a STEP file, so the rigid candidates of #308 apply.
"""
from __future__ import annotations

import hashlib
import math
from pathlib import PurePosixPath
from typing import Literal

from pydantic import Field

from rdsa.contracts.definition import MESH_UNITS
from rdsa.contracts.diagnostics import Contract, Diagnostic
from rdsa.geometry.step import Definition, Matrix4, Occurrence, StepImport, Tessellation, Vector

SCHEMA = "rdsa.cad-exchange"
VERSION = "1.0"


class Tool(Contract):
    name: str = Field(min_length=1)
    version: str = ""


class ExchangeDefinition(Contract):
    id: str = Field(min_length=1)
    name: str = ""
    mesh: str = Field(description="Path relative to the exchange file")
    unit: str = Field(description="Of the mesh file's numbers: m, mm, cm or in")
    sha256: str | None = None


class ExchangeOccurrence(Contract):
    id: str = Field(min_length=1, description="The CAD tool's stable id of this placement")
    name: str = ""
    definition: str | None = Field(default=None, description="None for a subassembly")
    parent: str | None = None
    matrix: Matrix4 = Field(description="In the parent's frame, metres, rows of a 4x4")


class Mate(Contract):
    id: str = Field(min_length=1)
    kind: Literal["revolute", "prismatic", "cylindrical", "fixed", "planar", "other"]
    a: str
    b: str
    origin_m: Vector | None = None
    axis: Vector | None = None
    source: str = Field(default="exporter", description="Where the CAD tool got it")


class CadExchange(Contract):
    schema_: Literal["rdsa.cad-exchange"] = Field(default="rdsa.cad-exchange", alias="schema")
    version: str = VERSION
    tool: Tool
    definitions: tuple[ExchangeDefinition, ...]
    occurrences: tuple[ExchangeOccurrence, ...]
    mates: tuple[Mate, ...] = ()


def _diag(code: str, message: str, entity: str, **fields: object) -> Diagnostic:
    return Diagnostic(code=code, message=message, entity=entity, category="input",
                      **fields)  # type: ignore[arg-type]


def rigid(m: Matrix4, tolerance: float = 1e-6) -> Literal["rigid", "mirrored", "not_rigid"]:
    """Whether a placement only turns and moves, mirrors, or also scales or shears."""
    if len(m) != 4 or any(len(r) != 4 for r in m) or tuple(m[3]) != (0.0, 0.0, 0.0, 1.0):
        return "not_rigid"
    r = [m[i][:3] for i in range(3)]
    for i in range(3):
        for j in range(3):
            dot = sum(r[k][i] * r[k][j] for k in range(3))
            if abs(dot - (1.0 if i == j else 0.0)) > tolerance:
                return "not_rigid"
    det = (r[0][0] * (r[1][1] * r[2][2] - r[1][2] * r[2][1])
           - r[0][1] * (r[1][0] * r[2][2] - r[1][2] * r[2][0])
           + r[0][2] * (r[1][0] * r[2][1] - r[1][1] * r[2][0]))
    return "mirrored" if det < 0 else "rigid"


def check(exchange: CadExchange) -> list[Diagnostic]:
    found: list[Diagnostic] = []
    definitions = {d.id for d in exchange.definitions}
    occurrences = {o.id: o for o in exchange.occurrences}
    for kind, ids in (("definition", [d.id for d in exchange.definitions]),
                      ("occurrence", [o.id for o in exchange.occurrences]),
                      ("mate", [m.id for m in exchange.mates])):
        for dup in sorted({i for i in ids if ids.count(i) > 1}):
            found.append(_diag("CAD_DUPLICATE_ID", f"two of the {kind}s have the id {dup}", dup,
                               next_action="Give each one the CAD tool's own unique id."))
    for d in exchange.definitions:
        if d.unit not in MESH_UNITS:
            found.append(_diag("CAD_UNIT_UNKNOWN", f"{d.unit!r} is not a length unit", d.id,
                               observed=d.unit, expected=sorted(MESH_UNITS)))
        path = PurePosixPath(d.mesh)
        if path.is_absolute() or ".." in path.parts or "://" in d.mesh:
            found.append(_diag("CAD_MESH_OUTSIDE", "the mesh must be a relative path beside the "
                               "exchange file", d.id, observed=d.mesh))
    for o in exchange.occurrences:
        if o.definition is not None and o.definition not in definitions:
            found.append(_diag("CAD_UNKNOWN_DEFINITION", f"{o.id} places a definition that is "
                               "not listed", o.id, observed=o.definition))
        if o.parent is not None and o.parent not in occurrences:
            found.append(_diag("CAD_UNKNOWN_PARENT", f"{o.id} names a parent that is not "
                               "listed", o.id, observed=o.parent))
        state = rigid(o.matrix)
        if state != "rigid":
            found.append(_diag(
                "CAD_PLACEMENT_MIRRORED" if state == "mirrored" else "CAD_PLACEMENT_NOT_RIGID",
                f"the placement of {o.id} "
                + ("mirrors the part" if state == "mirrored" else "scales or shears the part"),
                o.id, next_action="Export the placement as a rotation and a translation only; "
                "export a mirrored part as its own definition."))
        seen, at = {o.id}, o.parent
        while at is not None and at in occurrences:
            if at in seen:
                found.append(_diag("CAD_CYCLE", f"{o.id} is its own ancestor", o.id))
                break
            seen.add(at)
            at = occurrences[at].parent
    for m in exchange.mates:
        for end in (m.a, m.b):
            if end not in occurrences:
                found.append(_diag("CAD_UNKNOWN_OCCURRENCE", f"mate {m.id} names an occurrence "
                                   "that is not listed", m.id, observed=end))
        if m.axis is not None and not math.isfinite(sum(m.axis)) or (
                m.axis is not None and math.sqrt(sum(v * v for v in m.axis)) < 1e-9):
            found.append(_diag("CAD_AXIS_INVALID", f"mate {m.id} has an axis of zero length",
                               m.id, observed=list(m.axis or ())))
    return found


def to_import(exchange: CadExchange, source: str, source_bytes: bytes) -> StepImport:
    """The exchange as a StepImport, with world matrices; check() it first."""
    by_id = {o.id: o for o in exchange.occurrences}

    def chain(o: ExchangeOccurrence) -> list[ExchangeOccurrence]:
        found = [o]
        while found[-1].parent is not None:
            found.append(by_id[found[-1].parent])  # type: ignore[index]
        return found[::-1]

    def mul(a: Matrix4, b: Matrix4) -> Matrix4:
        return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4))  # type: ignore[misc]
                           for j in range(4)) for i in range(4))

    occurrences = []
    for o in exchange.occurrences:
        path = chain(o)
        world = path[0].matrix
        for step in path[1:]:
            world = mul(world, step.matrix)
        occurrences.append(Occurrence(
            path="/".join(p.id for p in path), name=o.name, definition=o.definition or o.id,
            parent="/".join(p.id for p in path[:-1]) or None, local=o.matrix, world=world))
    definitions = [Definition(key=d.id, name=d.name, kind="part") for d in exchange.definitions]
    definitions += [Definition(key=o.id, name=o.name, kind="assembly")
                    for o in exchange.occurrences if o.definition is None]
    return StepImport(format="exchange", source=source,
                      source_sha256=hashlib.sha256(source_bytes).hexdigest(),
                      source_bytes=len(source_bytes), file_units=("m",),
                      kernel=f"{exchange.tool.name} {exchange.tool.version}".strip(),
                      tessellation=Tessellation(), definitions=tuple(definitions),
                      occurrences=tuple(occurrences), seconds=0.0)
