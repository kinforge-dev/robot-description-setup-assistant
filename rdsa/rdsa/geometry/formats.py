"""Which geometry formats RDSA reads, and what each one allows, by operation (#310).

A file name does not say whether a file holds a surface, a solid, a unit or a hierarchy. Each
format is listed here with what RDSA does for each operation:

- preview: it can be shown (as triangles, or as points);
- surface_mesh: it gives triangles for a visual or collision mesh;
- volume: a volume, mass and inertia may be estimated from it (#307);
- units: the file states its length unit, so none is asked;
- up_axis: the file states which way is up;
- materials: colours or textures are kept;
- hierarchy: instances and placements of parts are kept apart.

``readers()`` gives the same table with whether each reader works on this computer, without
importing a CAD kernel here: ``reader_state()`` runs the CAD worker's own imports once in a
separate process, so an installed but incompatible binding is not advertised (#459);
get_capabilities shows it. ``probe()`` names a file's format from its
first bytes, so that a renamed file is caught before it is read as something else.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from rdsa.contracts.diagnostics import Contract

PACKAGE = "cadquery-ocp-novtk"
#: The supported install, as rdsa/requirements-step.txt pins it.
PINNED = "cadquery-ocp-novtk==8.0.1.2.0"
WORKER = Path(__file__).with_name("step_worker.py")
#: The interpreter the worker runs in: this one.
PYTHON = sys.executable
PROBE_TIMEOUT_S = 120.0
Operation = Literal["preview", "surface_mesh", "volume", "units", "up_axis", "materials",
                    "hierarchy"]
OPERATIONS: tuple[Operation, ...] = ("preview", "surface_mesh", "volume", "units", "up_axis",
                                     "materials", "hierarchy")
Level = Literal["supported", "partial", "unsupported"]


class Support(Contract):
    level: Level
    note: str


class Reader(Contract):
    format: str
    suffixes: tuple[str, ...]
    reader: str
    status: Literal["available", "unavailable", "not_supported"]
    detail: str
    operations: dict[str, Support]


def _ops(**given: tuple[str, str]) -> dict[str, Support]:
    return {op: Support(level=given[op][0], note=given[op][1])  # type: ignore[arg-type]
            for op in OPERATIONS}


_CLOSED = ("partial", "only when the mesh is closed and the user opts in (#307)")
_NO_UNIT = ("unsupported", "the format says no unit: the user is asked")
_NO_UP = ("unsupported", "the format says no up axis: read as authored")
_FLAT = ("unsupported", "one mesh, no parts")
_TRIS = ("supported", "triangles")

MATRIX: dict[str, tuple[tuple[str, ...], str, dict[str, Support]]] = {
    "stl": ((".stl",), "built in", _ops(
        preview=_TRIS, surface_mesh=_TRIS, volume=_CLOSED, units=_NO_UNIT, up_axis=_NO_UP,
        materials=("unsupported", "STL has none"), hierarchy=_FLAT)),
    "obj": ((".obj",), "built in", _ops(
        preview=_TRIS, surface_mesh=("supported", "triangles; polygons split into fans"),
        volume=_CLOSED, units=_NO_UNIT, up_axis=_NO_UP,
        materials=("partial", "material libraries and textures are recorded, not applied"),
        hierarchy=("unsupported", "objects and groups are merged into one mesh"))),
    "dae": ((".dae",), "built in", _ops(
        preview=_TRIS, surface_mesh=_TRIS, volume=_CLOSED,
        units=("supported", "<unit meter>, applied once"),
        up_axis=("supported", "<up_axis>; the user chooses as_authored or z_up"),
        materials=("partial", "images are recorded, not applied"),
        hierarchy=("partial", "node transforms and instances are applied, then flattened"))),
    "gltf": ((".gltf", ".glb"), "built in", _ops(
        preview=_TRIS, surface_mesh=_TRIS,
        volume=("partial", "only when closed; a mirrored instance is re-wound so its normals "
                           "point out"),
        units=("supported", "metres, by the glTF specification"),
        up_axis=("supported", "+Y up by the specification; the user chooses as_authored or "
                              "z_up"),
        materials=("partial", "images are recorded, not applied"),
        hierarchy=("partial", "node transforms and instances are applied, then flattened; "
                              "compressed geometry and GPU instancing are refused"))),
    "ply": ((".ply",), "built in", _ops(
        preview=("supported", "triangles, or points for a file without faces"),
        surface_mesh=("partial", "only when the file has faces; points are never meshed"),
        volume=("partial", "only closed faces; never a point cloud"), units=_NO_UNIT,
        up_axis=_NO_UP, materials=("unsupported", "colours and normals are dropped"),
        hierarchy=_FLAT)),
    "step": ((".step", ".stp"), "OpenCascade via OCP (optional)", _ops(
        preview=("supported", "tessellated with recorded tolerances"),
        surface_mesh=("supported", "one display mesh per part definition"),
        volume=("partial", "parts whose topology is a closed solid, from the tessellation"),
        units=("supported", "the file's unit, converted to metres once"),
        up_axis=("unsupported", "CAD has no up axis: read as authored"),
        materials=("partial", "surface colours"),
        hierarchy=("supported", "definitions and placed occurrences (#308)"))),
    "iges": ((".igs", ".iges"), "OpenCascade via OCP (optional)", _ops(
        preview=("supported", "tessellated with recorded tolerances"),
        surface_mesh=("supported", "one mesh per top-level shape"),
        volume=("partial", "only shapes with a closed solid; open surfaces are refused"),
        units=("supported", "the global section's unit, converted to metres once"),
        up_axis=("unsupported", "CAD has no up axis: read as authored"),
        materials=("partial", "surface colours when the file has them"),
        hierarchy=("unsupported", "each top-level shape is one part; no assembly is mapped"))),
}
NATIVE = ("native CAD", (".sldprt", ".sldasm", ".ipt", ".iam", ".catpart", ".catproduct",
                         ".prt", ".asm", ".f3d", ".x_t", ".sat"))


@dataclass(frozen=True)
class ReaderState:
    """Whether the optional CAD reader can run here (#459)."""
    state: Literal["absent", "incompatible", "ready"]
    #: For incompatible: the last line the worker's imports printed, such as a
    #: ModuleNotFoundError.
    error: str = ""

    @property
    def detail(self) -> str:
        if self.state == "ready":
            return "rdsa.geometry.step in an isolated worker"
        if self.state == "absent":
            return f"install the optional reader: pip install {PACKAGE}"
        return (f"an OCP is installed but the reader cannot run with it ({self.error}); "
                f"install the supported one in a clean environment: pip install {PINNED} "
                "(rdsa/requirements-step.txt)")


_STATES: dict[tuple[str, str, float], ReaderState] = {}


def reader_state() -> ReaderState:
    """absent when no OCP is found; otherwise the worker is started with ``--probe``, which
    makes exactly the imports a real read makes and exits. Kept per interpreter and OCP install,
    so a fixed install is seen without a restart. Never imports OCP into this process."""
    spec = _ocp_spec()
    if spec is None:
        return ReaderState("absent")
    where = getattr(spec, "origin", None) or next(
        iter(getattr(spec, "submodule_search_locations", None) or []), "")
    try:
        stamp = os.stat(where).st_mtime if where else 0.0
    except OSError:
        stamp = 0.0
    key = (PYTHON, where, stamp)
    if key not in _STATES:
        _STATES[key] = _probe()
    return _STATES[key]


def _ocp_spec():  # type: ignore[no-untyped-def]
    return importlib.util.find_spec("OCP")


def _probe() -> ReaderState:
    env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH")
           if k in os.environ}
    try:
        done = subprocess.run([PYTHON, "-I", str(WORKER), "--probe"], env=env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=PROBE_TIMEOUT_S, check=False)
    except subprocess.TimeoutExpired:
        return ReaderState("incompatible", f"importing it took over {PROBE_TIMEOUT_S:g} s")
    except OSError as error:
        return ReaderState("incompatible", str(error))
    if done.returncode == 0:
        return ReaderState("ready")
    lines = [line for line in done.stderr.decode(errors="replace").splitlines() if line.strip()]
    return ReaderState("incompatible", lines[-1].strip()[:200] if lines
                       else f"exit status {done.returncode}")


def readers() -> tuple[Reader, ...]:
    """Each format, its operations and whether it can be read here. Imports no CAD kernel into
    this process; the first call with an OCP installed runs the worker's import check."""
    cad = reader_state() if any(r != "built in" for _s, r, _o in MATRIX.values()) else None
    found = []
    for name, (suffixes, reader, ops) in MATRIX.items():
        optional = reader != "built in"
        ready = not optional or (cad is not None and cad.state == "ready")
        found.append(Reader(
            format=name, suffixes=suffixes, reader=reader,
            status="available" if ready else "unavailable",
            detail="rdsa.geometry.decode, no dependency" if not optional else cad.detail,
            operations=ops))
    found.append(Reader(
        format=NATIVE[0], suffixes=NATIVE[1], reader="none", status="not_supported",
        detail="proprietary formats need their vendor's software: export STEP, or send "
               "occurrences through the connector contract (rdsa.geometry.connector)",
        operations=_ops(**{op: ("unsupported", "not read") for op in OPERATIONS})))
    return tuple(found)


def format_of(path: str | Path) -> str | None:
    """The format a file name claims, such as gltf for .glb, or None."""
    suffix = Path(path).suffix.lower()
    return next((name for name, (suffixes, _r, _o) in MATRIX.items() if suffix in suffixes),
                "native CAD" if suffix in NATIVE[1] else None)


def probe(data: bytes, size: int | None = None) -> str | None:
    """The format the first bytes show (at least 1 KB of them), or None if they show none."""
    head = data[:1024]
    text = head.lstrip()
    if head[:4] == b"glTF":
        return "gltf"
    if text[:1] == b"{" and b'"asset"' in data[:65536]:
        return "gltf"
    if head[:4] in (b"ply\n", b"ply\r"):
        return "ply"
    if text.startswith(b"ISO-10303-21"):
        return "step"
    first = head.split(b"\n", 1)[0].rstrip(b"\r")
    if len(first) == 80 and first[72:73] in (b"S", b"G"):
        return "iges"
    if b"<COLLADA" in head:
        return "dae"
    size = len(data) if size is None else size
    if len(head) >= 84:
        import struct
        (count,) = struct.unpack_from("<I", head, 80)
        if 84 + 50 * count == size:
            return "stl"
    if text.startswith(b"solid") and b"facet" in head:
        return "stl"
    lines = [line.strip() for line in head.splitlines()]
    if any(line.startswith((b"v ", b"f ", b"mtllib ")) for line in lines):
        return "obj"
    return None
