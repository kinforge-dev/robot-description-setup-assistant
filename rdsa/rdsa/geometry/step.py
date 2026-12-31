"""Optional STEP assembly import (#308): reusable shape definitions, placed occurrences, sources.

STEP is read by OpenCascade through its Python bindings (OCP, from the PyPI package
``cadquery-ocp-novtk``: Apache-2.0 bindings of the LGPL-2.1 OpenCascade with its exception). It
is optional: RDSA starts, reads STL, OBJ and DAE, and serves MCP without it. ``support()`` says
which readers this computer has without importing any of them.

The kernel never runs in RDSA's process. ``import_step`` copies the file into a private folder,
starts ``step_worker.py`` with ``python -I`` in its own process group, with a time and memory
limit, a small environment and no network use, and kills the group on time-out or cancellation.
The private folder is removed whatever happens, and nothing is written to the workspace.

The result keeps the CAD structure: one Definition per reusable shape (a finger defined once
stays one definition however many times it is placed) and one Occurrence per placement, keyed by
the chain of XCAF component entries, which stays unique when two components share a name. All
lengths are metres; OpenCascade converted the file's unit once on reading, and ``file_units``
says which it was. Display meshes come from a recorded chordal (``linear_m``) and angular
deflection, so the same file and settings give the same triangles.

Nothing becomes a joint here. Each part occurrence is a rigid candidate; ``candidates`` can
merge fixed subassemblies into one candidate on request. An engineer defines the joints.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import Field

from rdsa.cancel import stop_requested
from rdsa.contracts.diagnostics import Contract, Diagnostic, DiagnosticError
from rdsa.geometry import formats
from rdsa.geometry.formats import PACKAGE, PINNED, Reader, readers
from rdsa.workspace.errors import WorkspaceError
from rdsa.workspace.roots import Workspace
from rdsa.workspace.staging import Published, publish_directory

SCHEMA = "rdsa.step-import"
VERSION = "1.1"  # 1.1 (#310, #309): format, and a part's topology and analytic faces
WORKER = formats.WORKER
Matrix4 = tuple[tuple[float, float, float, float], ...]
Vector = tuple[float, float, float]
# Entities that point at other files: an external reference that the reader would have to follow.
EXTERNAL = re.compile(rb"\b(DOCUMENT_FILE|EXTERNAL_SOURCE|EXTERNALLY_DEFINED_\w+|"
                      rb"DOCUMENT_REPRESENTATION_TYPE)\s*\(")
IDENTITY: Matrix4 = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0),
                     (0.0, 0.0, 0.0, 1.0))


def _refuse(code: str, message: str, category: str, **fields: object) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, category=category,  # type: ignore[arg-type]
                                       **fields)])  # type: ignore[arg-type]


# What this computer can read ---------------------------------------------------------------


def support() -> tuple[Reader, ...]:
    """Each geometry format and whether it can be read here. Imports no CAD kernel. The same
    as rdsa.geometry.formats.readers(), which also gives each format's operations."""
    return readers()


# The contract ------------------------------------------------------------------------------


class Tessellation(Contract):
    linear_m: float = Field(default=0.0005, gt=0, description="Chordal deflection, metres")
    angular_rad: float = Field(default=0.5, gt=0, le=math.pi, description="Angular deflection")


class Topology(Contract):
    """What the CAD kernel found in a part: an open shell has no inside."""

    solids: int
    shells: int
    open_shells: int
    faces: int


class CadFeature(Contract):
    """An analytic face of a part, in the part's own frame (#309)."""

    face: int = Field(description="Index of the face in the part's face order")
    kind: Literal["cylinder", "plane"]
    origin: Vector = Field(description="On the axis (cylinder) or the face's centre (plane)")
    direction: Vector = Field(description="Axis (cylinder) or outward normal (plane)")
    radius_m: float | None = None
    bore: bool | None = None
    extent_m: tuple[float, float] | None = Field(default=None,
                                                 description="Along the axis from origin")
    arc_rad: float | None = None
    area_m2: float = 0.0


class Definition(Contract):
    key: str = Field(description="XCAF label entry of the shape, such as 0:1:1:4")
    name: str
    kind: Literal["part", "assembly"]
    colour: Vector | None = None
    cad_box_m: tuple[Vector, Vector] | None = Field(default=None,
                                                    description="In its own frame, from CAD")
    triangles: int = 0
    mesh_sha256: str | None = Field(default=None, description="Of its display mesh, as STL")
    topology: Topology | None = None  # parts only; None in imports made before #310
    features: tuple[CadFeature, ...] = ()  # parts only; analytic faces (#309)


class Occurrence(Contract):
    path: str = Field(description="Component entries from the root, joined by /: unique")
    name: str
    definition: str
    parent: str | None = None
    local: Matrix4 = Field(description="In the parent occurrence's frame, metres")
    world: Matrix4 = Field(description="In the root's frame")


class Candidate(Contract):
    """A rigid body an engineer may make a link. Never a joint."""

    id: str
    occurrences: tuple[str, ...]
    definitions: tuple[str, ...]
    grouped: bool = False


class StepImport(Contract):
    schema_: Literal["rdsa.step-import"] = Field(default="rdsa.step-import", alias="schema")
    version: str = VERSION
    format: Literal["step", "iges", "exchange"] = "step"  # exchange: rdsa.geometry.connector
    source: str = Field(description="Path under the input root")
    source_sha256: str
    source_bytes: int
    file_units: tuple[str, ...]
    kernel: str
    tessellation: Tessellation
    definitions: tuple[Definition, ...]
    occurrences: tuple[Occurrence, ...]
    seconds: float = Field(description="Wall time of the worker")

    def definition(self, key: str) -> Definition | None:
        return next((d for d in self.definitions if d.key == key), None)

    def occurrence(self, path: str) -> Occurrence | None:
        return next((o for o in self.occurrences if o.path == path), None)


Mesh = tuple[list[Vector], list[tuple[int, int, int]]]


# Running the worker --------------------------------------------------------------------------


def _limit(memory_bytes: int) -> None:  # in the child, before exec
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))


def _kill(process: subprocess.Popen) -> None:  # type: ignore[type-arg]
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def import_step(workspace: Workspace, path: str, tessellation: Tessellation | None = None, *,
                timeout_s: float = 300.0, memory_mb: int = 3072
                ) -> tuple[StepImport, dict[str, Mesh]]:
    """Read one STEP file. Raises DiagnosticError: STEP_READER_UNAVAILABLE, STEP_TOO_LARGE,
    STEP_NOT_STEP, STEP_EXTERNAL_REFERENCE, STEP_UNREADABLE, STEP_WORKER_FAILED, JOB_TIMEOUT,
    JOB_CANCELLED. Writes nothing to the workspace."""
    return _import(workspace, path, "step", tessellation, timeout_s, memory_mb)


def import_iges(workspace: Workspace, path: str, tessellation: Tessellation | None = None, *,
                timeout_s: float = 300.0, memory_mb: int = 3072
                ) -> tuple[StepImport, dict[str, Mesh]]:
    """Read one IGES file through the same worker (#310). IGES has no assembly structure that
    RDSA maps: each top-level shape is one occurrence of its own definition, and each part says
    its topology, so an open surface (open_shells > 0, solids 0) is never analysed as a solid.
    Codes as import_step, with IGES_ in place of STEP_."""
    return _import(workspace, path, "iges", tessellation, timeout_s, memory_mb)


IGES_EXTERNAL = 416  # the External Reference entity: geometry kept in another file


def iges_units(data: bytes) -> tuple[str, ...]:
    """The unit name of an IGES file's global section (parameter 15), such as MM or INCH."""
    text = "".join(line[:72] for line in data.decode("latin-1").splitlines()
                   if len(line) >= 73 and line[72] == "G")
    delimiter = ","
    if text.startswith("1H"):
        delimiter = text[2]
    params: list[str] = []
    i = 0
    while i < len(text) and len(params) < 16:
        match = re.match(r"\s*(\d+)H", text[i:])
        if match:
            n = int(match[1])
            start = i + match.end()
            params.append(text[start:start + n])
            i = start + n
            i = text.find(delimiter, i)
            i = len(text) if i < 0 else i + 1
            continue
        end = min((j for j in (text.find(delimiter, i), text.find(";", i)) if j >= 0),
                  default=len(text))
        params.append(text[i:end].strip())
        i = end + 1
    return (params[14],) if len(params) > 14 and params[14] else ()


def _check(data: bytes, path: str, fmt: str) -> None:
    prefix = fmt.upper()
    if fmt == "step":
        if not data.lstrip().startswith(b"ISO-10303-21"):
            raise _refuse("STEP_NOT_STEP", "not a STEP file: it does not start with "
                          "ISO-10303-21", "artifact", entity=path,
                          next_action="Export the model as STEP AP203, AP214 or AP242.")
        found = EXTERNAL.search(data)
        if found:
            line = data[:found.start()].count(b"\n") + 1
            raise _refuse("STEP_EXTERNAL_REFERENCE", "the STEP file refers to other files, "
                          "which RDSA does not fetch or follow", "policy", entity=path,
                          observed=found[1].decode(), evidence=f"line {line}",
                          next_action="Export the assembly as one STEP file with every part "
                                      "in it.")
        return
    lines = data.decode("latin-1").splitlines()
    if not lines or len(lines[0]) < 73 or lines[0][72] not in "SGF":
        raise _refuse(f"{prefix}_NOT_IGES", "not an IGES file: its first line has no S or G "
                      "in column 73", "artifact", entity=path,
                      next_action="Export the model as IGES 5.3, or better as STEP.")
    for n, row in enumerate(lines, 1):
        if len(row) >= 73 and row[72] == "D" and row[:8].strip() == str(IGES_EXTERNAL):
            raise _refuse(f"{prefix}_EXTERNAL_REFERENCE", "the IGES file refers to other "
                          "files, which RDSA does not fetch or follow", "policy", entity=path,
                          observed=f"entity type {row[:8].strip()}", evidence=f"line {n}",
                          next_action="Export one IGES file with every surface in it.")


def _import(workspace: Workspace, path: str, fmt: Literal["step", "iges"],
            tessellation: Tessellation | None, timeout_s: float, memory_mb: int
            ) -> tuple[StepImport, dict[str, Mesh]]:
    tessellation = tessellation or Tessellation()
    prefix, name = fmt.upper(), fmt.upper()
    cad = formats.reader_state()
    if cad.state == "absent":
        raise _refuse(f"{prefix}_READER_UNAVAILABLE", f"no {name} reader is installed here",
                      "environment", entity=path, expected=PACKAGE,
                      next_action=f"pip install {PACKAGE}, or export the parts as STL, OBJ, DAE, "
                                  "glTF or PLY, which RDSA reads without it.")
    if cad.state == "incompatible":  # before the file is read: it is not the file (#459)
        raise _refuse(f"{prefix}_READER_INCOMPATIBLE", f"the installed {name} reader cannot "
                      "run here", "environment", entity=path, expected=PINNED,
                      observed=cad.error,
                      next_action=f"Install the supported reader in a clean environment: pip "
                                  f"install {PINNED} (rdsa/requirements-step.txt), or export the "
                                  "parts as STL, OBJ, DAE, glTF or PLY, which RDSA reads "
                                  "without it.")
    source = workspace.input_path(path)
    size = source.stat().st_size
    if size > workspace.limits.max_file_bytes:
        raise _refuse(f"{prefix}_TOO_LARGE", f"the {name} file is larger than allowed",
                      "artifact", entity=path, observed=size,
                      expected=workspace.limits.max_file_bytes, unit="byte",
                      next_action="Export a smaller assembly.")
    data = source.read_bytes()
    _check(data, path, fmt)
    digest = hashlib.sha256(data).hexdigest()
    work = Path(tempfile.mkdtemp(prefix="rdsa-step-"))
    try:
        copy = work / ("input.step" if fmt == "step" else "input.igs")
        copy.write_bytes(data)
        request = work / "request.json"
        out = work / "result.json"
        request.write_text(json.dumps({"path": str(copy), "out": str(out), "format": fmt,
                                       "linear_m": tessellation.linear_m,
                                       "angular_rad": tessellation.angular_rad}))
        env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LD_LIBRARY_PATH")
               if k in os.environ}
        started = time.monotonic()
        log = (work / "stderr.txt").open("wb")  # a file, so a chatty kernel never blocks it
        process = subprocess.Popen(
            [formats.PYTHON, "-I", str(WORKER), str(request)], cwd=work, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log,
            start_new_session=True,
            preexec_fn=(lambda: _limit(memory_mb << 20)) if sys.platform == "linux" else None)
        stop = stop_requested()
        while process.poll() is None:
            if stop.wait(0.05):
                _kill(process)
                log.close()
                raise _refuse("JOB_CANCELLED", f"the {name} import was cancelled", "environment",
                              entity=path, next_action="Start it again when you are ready.")
            if time.monotonic() - started > timeout_s:
                _kill(process)
                log.close()
                raise _refuse("JOB_TIMEOUT", f"the {name} import took longer than allowed",
                              "environment", entity=path, expected=timeout_s, unit="s",
                              next_action="Import a smaller assembly, or coarser tessellation.")
        seconds = time.monotonic() - started
        log.close()
        errors = (work / "stderr.txt").read_bytes()[-2000:]
        if process.returncode != 0 or not out.is_file():
            raise _refuse(f"{prefix}_WORKER_FAILED", f"the {name} reader stopped without a "
                          "result",
                          "environment", entity=path, observed=process.returncode,
                          evidence=errors.decode(errors="replace").strip()[-500:] or None,
                          next_action="Check that the file opens in a CAD tool; a large file "
                                      "may need more memory (memory_mb).")
        raw = json.loads(out.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if raw.get("status") != "read" or not raw.get("occurrences"):
        raise _refuse(f"{prefix}_UNREADABLE", f"OpenCascade could not read shapes from this "
                      f"{name} file", "artifact", entity=path,
                      next_action="Export it again from the CAD tool"
                      + (", as AP214 or AP242." if fmt == "step" else ", or as STEP."))
    if fmt == "iges":
        raw["file_units"] = list(iges_units(data))
    return _build(raw, path, digest, size, tessellation, seconds, fmt)


def _matrix(rows: Sequence[Sequence[float]]) -> Matrix4:
    return tuple(tuple(float(v) for v in row) for row in rows)  # type: ignore[return-value,misc]


def _mul(a: Matrix4, b: Matrix4) -> Matrix4:
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4))  # type: ignore
                 for i in range(4))


def apply(m: Matrix4, p: Vector) -> Vector:
    return tuple(m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3]  # type: ignore
                 for i in range(3))


def stl_bytes(mesh: Mesh) -> bytes:
    """Binary STL of a mesh in metres, with zero normals: the same mesh gives the same bytes."""
    points, triangles = mesh
    out = bytearray(b"rdsa step import".ljust(80, b"\0")) + struct.pack("<I", len(triangles))
    for a, b, c in triangles:
        out += struct.pack("<12fH", 0.0, 0.0, 0.0, *points[a], *points[b], *points[c], 0)
    return bytes(out)


def _build(raw: dict, path: str, digest: str, size: int, tessellation: Tessellation,
           seconds: float, fmt: Literal["step", "iges"] = "step"
           ) -> tuple[StepImport, dict[str, Mesh]]:
    meshes: dict[str, Mesh] = {}
    definitions = []
    for key, item in sorted(raw["definitions"].items()):
        mesh = item.get("mesh")
        sha = None
        if mesh is not None:
            meshes[key] = ([tuple(p) for p in mesh["points"]],  # type: ignore[misc]
                           [tuple(t) for t in mesh["triangles"]])  # type: ignore[misc]
            sha = hashlib.sha256(stl_bytes(meshes[key])).hexdigest()
        box = item.get("box_m")
        definitions.append(Definition(
            key=key, name=item.get("name") or "", kind=item["kind"],
            colour=tuple(item["colour"]) if item.get("colour") else None,
            cad_box_m=(tuple(box[0]), tuple(box[1])) if box else None,
            triangles=len(meshes[key][1]) if key in meshes else 0, mesh_sha256=sha,
            topology=Topology(**item["topology"]) if item.get("topology") else None,
            features=tuple(CadFeature(
                face=f["face"], kind=f["kind"], origin=tuple(f["origin"]),
                direction=tuple(f["direction"]), radius_m=f.get("radius"), bore=f.get("bore"),
                extent_m=tuple(f["extent"]) if f.get("extent") else None,
                arc_rad=f.get("arc"), area_m2=f.get("area", 0.0))
                for f in item.get("features", []))))
    occurrences: list[Occurrence] = []

    def walk(entry: dict, parent: Occurrence | None, depth: int) -> None:
        if depth > 64:
            raise _refuse("STEP_UNREADABLE", "the STEP assembly nests too deep", "artifact",
                          entity=path)
        local = _matrix(entry["matrix"])
        node = Occurrence(
            path=(parent.path + "/" if parent else "") + entry["entry"],
            name=entry.get("name") or "", definition=entry["definition"],
            parent=parent.path if parent else None, local=local,
            world=_mul(parent.world, local) if parent else local)
        occurrences.append(node)
        for child in raw["definitions"][entry["definition"]].get("children", []):
            walk(child, node, depth + 1)

    for root in raw["occurrences"]:
        walk(root, None, 0)
    result = StepImport(format=fmt, source=path, source_sha256=digest, source_bytes=size,
                        file_units=tuple(raw.get("file_units") or ()),
                        kernel=raw.get("kernel", "OpenCASCADE"), tessellation=tessellation,
                        definitions=tuple(definitions), occurrences=tuple(occurrences),
                        seconds=round(seconds, 3))
    return result, meshes


# Using the result ----------------------------------------------------------------------------


def placed_points(result: StepImport, meshes: dict[str, Mesh], occurrence: str) -> list[Vector]:
    """The display points of a part occurrence in the root's frame, metres."""
    found = result.occurrence(occurrence)
    if found is None or found.definition not in meshes:
        raise _refuse("STEP_OCCURRENCE_NOT_FOUND", f"no part occurrence {occurrence}", "input",
                      entity=occurrence)
    return [apply(found.world, p) for p in meshes[found.definition][0]]


def candidates(result: StepImport, group: Iterable[str] = ()) -> tuple[Candidate, ...]:
    """Rigid candidates: each part occurrence, except those under an assembly occurrence the
    engineer named in group, which become one candidate together. No joint is made."""
    groups = list(group)
    for g in groups:
        o = result.occurrence(g)
        if o is None or (result.definition(o.definition) or Definition(
                key="", name="", kind="part")).kind != "assembly":
            raise _refuse("STEP_GROUP_INVALID", f"{g} is not an assembly occurrence", "input",
                          entity=g, next_action="Group a subassembly by its occurrence path.")
    found: list[Candidate] = []
    taken: set[str] = set()
    for g in groups:
        parts = [o for o in result.occurrences if o.path.startswith(g + "/")
                 and o.definition in {d.key for d in result.definitions if d.kind == "part"}]
        taken.update(o.path for o in parts)
        found.append(Candidate(id=g, occurrences=tuple(o.path for o in parts),
                               definitions=tuple(sorted({o.definition for o in parts})),
                               grouped=True))
    kinds = {d.key: d.kind for d in result.definitions}
    for o in result.occurrences:
        if kinds.get(o.definition) == "part" and o.path not in taken:
            found.append(Candidate(id=o.path, occurrences=(o.path,), definitions=(o.definition,)))
    return tuple(found)


def export_meshes(workspace: Workspace, name: str, result: StepImport,
                  meshes: dict[str, Mesh]) -> Published:
    """Publish one binary STL per part definition (metres, in its own frame) and the import as
    import.json, under the output root. The STEP file itself is not copied."""
    def build(folder: Path) -> None:
        folder.mkdir()
        (folder / "meshes").mkdir()
        for d in result.definitions:
            if d.key in meshes:
                (folder / "meshes" / f"{d.key.replace(':', '_')}.stl").write_bytes(
                    stl_bytes(meshes[d.key]))
        (folder / "import.json").write_text(save(result), encoding="utf-8")
    return publish_directory(workspace, name, build)


def save(result: StepImport) -> str:
    return json.dumps(result.model_dump(mode="json", by_alias=True), indent=2,
                      sort_keys=True) + "\n"


def load(text: str) -> StepImport:
    return StepImport.model_validate_json(text)


def stale(result: StepImport, workspace: Workspace) -> Diagnostic | None:
    """STEP_SOURCE_CHANGED if the STEP file is no longer the one imported."""
    try:
        data = workspace.input_path(result.source).read_bytes()
    except WorkspaceError:
        data = b""
    digest = hashlib.sha256(data).hexdigest()
    if digest == result.source_sha256:
        return None
    return Diagnostic(code="STEP_SOURCE_CHANGED", category="artifact", entity=result.source,
                      expected=result.source_sha256, observed=digest,
                      message="the STEP file changed since it was imported",
                      next_action="Import it again; its occurrences may have moved.")
