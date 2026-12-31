"""Read the meshes of a URDF bundle for simulator exports (#253, #255).

STL, OBJ and DAE are read with trimesh (and pycollada for DAE), both optional: they are in
rdsa/requirements-sim.txt and imported only here. A DAE is scaled by its own <unit meter>,
as RViz does; trimesh records that unit but does not apply it. Each part of a DAE keeps its
own base colour. Textures are not carried: a loss says so. A DAE whose up axis is not Z is
refused rather than turned by a guess.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

UNIT = re.compile(rb'<unit\b[^>]*\bmeter="([^"]+)"')
UP_AXIS = re.compile(rb"<up_axis>\s*([A-Z_]+)\s*</up_axis>")
TEXTURE = re.compile(rb"<init_from>", re.I)


@dataclass
class Part:
    name: str
    points: list[tuple[float, float, float]]  # metres, in the frame of the mesh file
    faces: list[tuple[int, int, int]]
    rgba: tuple[float, float, float, float] | None = None


@dataclass
class Mesh:
    path: str  # as the URDF names it, relative to the bundle
    unit_m: float  # applied to the points
    parts: list[Part] = field(default_factory=list)
    textured: bool = False

    def bounds(self) -> tuple[tuple[float, ...], tuple[float, ...]]:
        points = [p for part in self.parts for p in part.points]
        return (tuple(min(p[i] for p in points) for i in range(3)),
                tuple(max(p[i] for p in points) for i in range(3)))


def _rgba(geometry) -> tuple[float, float, float, float] | None:
    visual = getattr(geometry, "visual", None)
    material = getattr(visual, "material", None)
    for attribute in ("baseColorFactor", "diffuse", "main_color"):
        value = getattr(material, attribute, None)
        if value is not None:
            values = [float(v) for v in list(value)[:4]]
            if max(values) > 1.0:
                values = [v / 255.0 for v in values]
            while len(values) < 4:
                values.append(1.0)
            return tuple(values)  # type: ignore[return-value]
    return None


def load(root: Path, relative: str) -> Mesh:
    """The mesh at root/relative, in metres."""
    import trimesh  # optional: rdsa/requirements-sim.txt

    file = (root / relative)
    if not file.is_file():
        raise DiagnosticError([Diagnostic(
            code="MESH_MISSING", entity=relative, category="artifact",
            message=f"the mesh {relative} is not in the bundle",
            next_action="Export the bundle again, or supply the file.")])
    data = file.read_bytes()
    unit, textured = 1.0, False
    if file.suffix.lower() == ".dae":
        found = UNIT.search(data)
        unit = float(found.group(1)) if found else 1.0
        up = UP_AXIS.search(data)
        if up and up.group(1) != b"Z_UP":
            raise DiagnosticError([Diagnostic(
                code="MESH_UP_AXIS_UNSUPPORTED", entity=relative, category="artifact",
                observed=up.group(1).decode(), expected="Z_UP",
                message=f"{relative} is {up.group(1).decode()}; viewers differ in how they "
                        "turn it, so it is not converted",
                next_action="Re-export the mesh with Z up.")])
        textured = bool(TEXTURE.search(data))
    try:
        scene = trimesh.load(file, force="scene")
    except Exception as error:  # a file trimesh cannot read is a broken asset
        raise DiagnosticError([Diagnostic(
            code="MESH_UNREADABLE", entity=relative, category="artifact",
            message=f"{relative} cannot be read: {type(error).__name__}: {error}",
            next_action="Check the file, or convert it to STL.")]) from error
    mesh = Mesh(path=relative, unit_m=unit, textured=textured)
    graph, geometries = scene.graph, scene.geometry  # type: ignore[attr-defined]
    for index, node in enumerate(graph.nodes_geometry):
        transform, geometry_name = graph[node]
        geometry = geometries[geometry_name]
        if not hasattr(geometry, "faces") or len(geometry.faces) == 0:
            continue
        moved = geometry.copy()
        moved.apply_transform(transform)
        points = [(float(x) * unit, float(y) * unit, float(z) * unit)
                  for x, y, z in moved.vertices]
        faces = [(int(a), int(b), int(c)) for a, b, c in moved.faces]
        mesh.parts.append(Part(name=f"part{index}", points=points, faces=faces,
                               rgba=_rgba(geometry)))
    if not mesh.parts:
        raise DiagnosticError([Diagnostic(
            code="MESH_EMPTY", entity=relative, category="artifact",
            message=f"{relative} has no triangles", next_action="Check the file.")])
    return mesh
