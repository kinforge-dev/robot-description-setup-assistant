"""Parts of the user's own, kept for one session of this process (#249).

An imported part is a single-part URDF from the link ``world`` up, like a part of the catalog,
with its meshes copied into a private folder of this process. Its mesh addresses are
``package://rdsa_custom/<part id>/<path>``, as the browser writes them (frontend/src/custom.ts),
so that the browser and the service join the same files into the same robot. Nothing is
uploaded, nothing is added to the catalog, and no vendor or revision is made up: a part's
source is the input path and the digest of the files that were read.

``dispose`` removes a part's folder; ``close`` removes every one, at the end of the session.
"""
from __future__ import annotations

import hashlib
import math
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

CUSTOM_PACKAGE = "rdsa_custom"
PREFIX = f"package://{CUSTOM_PACKAGE}/"
KINDS = ("arm", "end_effector", "base")


@dataclass(frozen=True)
class SourceFile:
    path: str  # relative to the input root, as the caller wrote it
    sha256: str
    size: int
    role: str  # urdf, mesh or texture
    unit_m: float | None = None  # of a COLLADA file: metres per unit it names


@dataclass(frozen=True)
class LocalPart:
    id: str  # names its links in an assembly, like a catalog id
    kind: str  # arm, end_effector or base
    name: str
    urdf: str  # from "world" up, meshes at package://rdsa_custom/<id>/<path>
    root: str  # the first link of the part itself
    flange: str | None  # the link the next part goes on
    tcp: str | None  # the link of the tool point, if the user gave one
    mass_kg: float | None  # of the whole part, if known
    input: str  # the path that was imported
    entry: str | None  # the URDF inside it, or None for a single mesh
    input_digest: str  # sha256: of the files read, as in workspace.staging
    files: tuple[SourceFile, ...]  # every file read
    copied: tuple[tuple[str, str], ...]  # path in the part's folder, sha256
    folder: Path  # the private copy
    notes: tuple[Diagnostic, ...] = ()  # warnings carried forward
    frame_sources: dict[str, str] = field(default_factory=dict)  # frame -> who chose it
    authored: Any = None  # rdsa.local.authored.Authored of a RobotDefinition (#297)

    @property
    def expanded_only(self) -> bool:
        """Always: a part of the user's own is the URDF that was imported, never its xacro."""
        return True

    def frames(self) -> dict[str, str]:
        """Named frames of the part, by link: mount, and flange and tcp where known."""
        found = {"mount": self.root}
        if self.flange:
            found["flange"] = self.flange
        if self.tcp:
            found["tcp"] = self.tcp
        return found

    def file(self, address: str) -> Path | None:
        """The private copy of a mesh address of this part, or None."""
        start = f"{PREFIX}{self.id}/"
        if not address.startswith(start):
            return None
        relative = address[len(start):]
        path = (self.folder / relative).resolve()
        folder = self.folder.resolve()
        if folder not in path.parents or not path.is_file():
            return None
        return path

    def digests(self) -> dict[str, str]:
        """sha256 of each copied file, read now, by its address."""
        found = {}
        for relative, _digest in self.copied:
            file = self.folder / relative
            found[f"{PREFIX}{self.id}/{relative}"] = (
                hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else "")
        return found


class LocalStore:
    """The parts of one session, by handle, each in a private folder."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._parts: dict[str, LocalPart] = {}
        self._lock = threading.Lock()

    @property
    def root(self) -> Path:
        if self._root is None:
            self._root = Path(tempfile.mkdtemp(prefix="rdsa-local-"))
        return self._root

    def folder(self) -> Path:
        """A new private folder for one part."""
        return Path(tempfile.mkdtemp(prefix="part-", dir=self.root))

    def ids(self) -> set[str]:
        with self._lock:
            return {part.id for part in self._parts.values()}

    def add(self, handle: str, part: LocalPart) -> None:
        with self._lock:
            if any(p.id == part.id for p in self._parts.values()):
                raise DiagnosticError([Diagnostic(
                    code="LOCAL_PART_NAME_CONFLICT", entity=part.id,
                    message=f"this session already has a part {part.id}",
                    next_action="Import it with another id, or dispose of the other first.")])
            self._parts[handle] = part

    def get(self, handle: str) -> LocalPart | None:
        with self._lock:
            return self._parts.get(handle)

    def items(self) -> list[tuple[str, LocalPart]]:
        with self._lock:
            return list(self._parts.items())

    def by_address(self, address: str) -> Path | None:
        """The private file of a package://rdsa_custom/ address of any part."""
        if not address.startswith(PREFIX):
            return None
        part_id = address[len(PREFIX):].split("/", 1)[0]
        with self._lock:
            part = next((p for p in self._parts.values() if p.id == part_id), None)
        return part.file(address) if part else None

    def dispose(self, handle: str) -> LocalPart | None:
        with self._lock:
            part = self._parts.pop(handle, None)
        if part is not None:
            shutil.rmtree(part.folder, ignore_errors=True)
        return part

    def close(self) -> None:
        with self._lock:
            parts = list(self._parts.values())
            self._parts.clear()
        for part in parts:
            shutil.rmtree(part.folder, ignore_errors=True)
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)


# The URDF of a part of one mesh, as frontend/src/custom.ts meshPartUrdf writes it ---------------

def num(value: float) -> str:
    """As the browser's num(): six decimals, written short."""
    rounded = float(f"{value:.6f}") + 0.0
    text = repr(rounded)
    return text[:-2] if text.endswith(".0") else text


def physical(value: float) -> str:
    """As the browser's physical(): six significant digits, so a small inertia keeps its size."""
    rounded = float(f"{value:.6g}") + 0.0
    text = repr(rounded)
    return text[:-2] if text.endswith(".0") else text


def vec(values: tuple[float, ...]) -> str:
    return " ".join(num(v) for v in values)


def escape(text: str) -> str:
    return "".join(f"&#{ord(c)};" if c in "<>&\"'" else c for c in text)


def box_inertia(mass: float, size: tuple[float, float, float]) -> tuple[float, float, float]:
    """ixx, iyy, izz of a solid box of this mass about its middle."""
    x, y, z = size
    k = mass / 12
    return (k * (y * y + z * z), k * (x * x + z * z), k * (x * x + y * y))


def mesh_part_urdf(part_id: str, mesh: str, scale: float, mesh_xyz: tuple[float, float, float],
                   mesh_rpy: tuple[float, float, float], frame_xyz: tuple[float, float, float],
                   frame_rpy: tuple[float, float, float], mass: float,
                   size: tuple[float, float, float], center: tuple[float, float, float]) -> str:
    """The part alone, from the link "world" up. mass 0: none known, so no <inertial>."""
    link = f"{part_id}_link"
    address = f"{PREFIX}{part_id}/{mesh}"
    scaled = vec((scale, scale, scale))
    geometry = (f'<origin xyz="{vec(mesh_xyz)}" rpy="{vec(mesh_rpy)}"/>\n'
                f'      <geometry><mesh filename="{escape(address)}" scale="{scaled}"/>'
                "</geometry>")
    inertial = ""
    if mass > 0:
        ixx, iyy, izz = box_inertia(mass, size)
        inertial = (f'\n    <inertial>\n      <origin xyz="{vec(center)}" rpy="0 0 0"/>\n'
                    f'      <mass value="{physical(mass)}"/>\n'
                    f'      <inertia ixx="{physical(ixx)}" ixy="0" ixz="0" iyy="{physical(iyy)}"'
                    f' iyz="0" izz="{physical(izz)}"/>\n    </inertial>')
    return f"""<?xml version="1.0"?>
<robot name="{part_id}">
  <link name="world"/>
  <joint name="{part_id}_mount" type="fixed">
    <parent link="world"/>
    <child link="{link}"/>
    <origin xyz="0 0 0" rpy="0 0 0"/>
  </joint>
  <link name="{link}">
    <visual>
      {geometry}
      <material name="{part_id}_grey"><color rgba="0.7 0.7 0.72 1"/></material>
    </visual>
    <collision>
      {geometry}
    </collision>{inertial}
  </link>
  <joint name="{part_id}_flange_joint" type="fixed">
    <parent link="{link}"/>
    <child link="{part_id}_flange"/>
    <origin xyz="{vec(frame_xyz)}" rpy="{vec(frame_rpy)}"/>
  </joint>
  <link name="{part_id}_flange"/>
</robot>
"""


def finite(values: tuple[float, ...] | None) -> bool:
    return values is not None and all(math.isfinite(v) for v in values)
