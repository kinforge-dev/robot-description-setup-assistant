"""A URDF that tools without ROS can open: its meshes beside it, with relative paths (#247).

The layout is that of frontend/src/urdfFiles.ts urdfWithMeshes, so the browser and Python give
the same folder:

    <name>/<name>.urdf
    <name>/meshes/<package>/<path in the package>    every mesh, and the textures of a DAE
    <name>/licenses/<package>/<file>                  the license of each package used
    <name>/bundle.json                                where each file comes from, and its SHA-256

A file is copied only when its package's license is known and covers the whole package. A file
in a folder with a license of its own (the UR20 and UR30 of Universal Robots), or whose package
has no license, stays a package:// reference and is listed: such a bundle is not complete. So is
one with a missing mesh. Nothing is substituted.

This module writes into a folder it is given and checks a folder, wherever it was moved to. It
does not publish: the workspace (#239) stages and publishes.
"""
from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from rdsa.contracts.diagnostics import Check, Diagnostic
from rdsa.packages import in_package, package_folder

FORMAT = 1
# As frontend/src/urdfFiles.ts: the mesh addresses that the bundle rewrites, and DAE textures.
MESH = re.compile(r'(<mesh\b[^>]*\bfilename=")package://([^"]+)"')
TEXTURE = re.compile(rb"<init_from>\s*([^<\s]+)\s*</init_from>")
UNIT = re.compile(rb'<unit\b[^>]*\bmeter="([^"]+)"')
LICENSE_NAMES = ("LICENSE*", "LICENCE*", "COPYING*")
NOTICE_NAMES = ("THIRD_PARTY.md", "NOTICE*")
# Bounds of a bundle, so that a strange model cannot fill a disk.
MAX_FILES = 5000
MAX_BYTES = 2 << 30

Resolve = Callable[[str, str], "Path | None"]


@dataclass(frozen=True)
class License:
    """What may be done with the files of a package. files: path in the bundle -> text."""

    redistributable: bool
    reason: str
    files: tuple[tuple[str, Path], ...] = ()


@dataclass
class Asset:
    address: str  # package://<package>/<path>, as in the source URDF or DAE
    role: str  # visual, collision or texture
    owners: list[str]  # links, or the DAE files that name a texture
    status: str = "bundled"  # bundled, referenced (not copied) or missing
    path: str | None = None  # in the bundle, relative to <name>/
    sha256: str | None = None
    size: int | None = None
    reason: str = ""
    dae_unit_m: float | None = None
    scale: str | None = None

    def as_dict(self) -> dict:
        return {key: value for key, value in self.__dict__.items() if value not in (None, "")}


@dataclass
class Bundle:
    name: str
    files: dict[str, bytes] = field(default_factory=dict)  # relative to the parent of <name>/
    assets: list[Asset] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    losses: list[dict] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return all(asset.status == "bundled" for asset in self.assets)

    def write(self, folder: Path) -> Path:
        """Into folder, which must be empty or not there yet. Gives folder/<name>."""
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            raise FileExistsError(f"{folder} is not empty")
        for path, content in self.files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        return folder / self.name


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def package_root(package: str) -> Path | None:
    """The source folder of a package: where its package.xml is, following the symlinks of
    colcon build --symlink-install, or its share folder."""
    share = package_folder(package)
    if share is None:
        return None
    xml = share / "package.xml"
    return xml.resolve().parent if xml.exists() else share.resolve()


def _first(folder: Path, patterns: tuple[str, ...]) -> list[Path]:
    return sorted(path for pattern in patterns for path in folder.glob(pattern) if path.is_file())


def license_of(package: str, file: Path, root: Path | None = None) -> License:
    """Whether a file of a package may go into a bundle, and the license texts to put beside it.

    The first license file on the way up from the file decides. One below the package's own
    folder has terms for those files only, as for the UR20 and UR30 meshes: they are not copied.
    """
    root = (root or package_root(package))
    if root is None:
        return License(False, f"{package} is not installed")
    root = root.resolve()
    folder = file.resolve().parent
    below = True
    while True:
        if folder == root:
            below = False
        found = _first(folder, LICENSE_NAMES)
        if found:
            if below:
                return License(False, f"{found[0].relative_to(root)} has terms of its own for "
                                      "these files, which RDSA does not check")
            texts = [*found, *_first(folder, NOTICE_NAMES)]
            return License(True, f"{found[0].name} of {package}",
                           tuple((f"licenses/{package}/{text.name}", text) for text in texts))
        if (folder / ".git").exists() or folder.parent == folder:
            break
        folder = folder.parent
    return License(False, f"no license file was found for {package}")


def _split(address: str) -> tuple[str, str]:
    package, _, relative = address.removeprefix("package://").partition("/")
    return package, relative


def _meshes(urdf: str) -> dict[str, Asset]:
    """The package:// meshes of the URDF by address, with their roles and links."""
    found: dict[str, Asset] = {}
    for link in ET.fromstring(urdf).iter("link"):
        for role in ("visual", "collision"):
            for mesh in link.iterfind(f"{role}/geometry/mesh"):
                address = mesh.get("filename") or ""
                if not address.startswith("package://"):
                    continue
                key = f"{role}\0{address}"
                asset = found.setdefault(key, Asset(address, role, [], scale=mesh.get("scale")))
                asset.owners.append(link.get("name") or "")
    return found


def portable_bundle(urdf: str, name: str, *, resolve: Resolve = in_package,
                    licenses: Callable[[str, Path], License] = license_of,
                    revision: str | None = None) -> Bundle:
    """The files of the bundle of this URDF, without writing them anywhere.

    urdf has package:// meshes, as assembly.urdf() gives it. Meshes at other addresses, such as
    file:// or http://, are left as they are and listed as unchecked losses.
    """
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
        raise ValueError(f"not a folder name: {name!r}")
    bundle = Bundle(name)
    copied: dict[str, bytes] = {}
    total = 0
    meshes = _meshes(urdf)
    textures: dict[str, Asset] = {}
    queue = list(meshes.values())
    while queue:
        asset = queue.pop(0)
        package, relative = _split(asset.address)
        file = resolve(package, relative)
        if file is None:
            asset.status = "missing"
            asset.reason = "the file is not there, or its package is not installed"
            continue
        terms = licenses(package, file)
        data = file.read_bytes()
        asset.sha256, asset.size = _sha256(data), len(data)
        if data[:2] == b"\x1f\x8b":
            asset.status, asset.reason = "missing", (
                "the file is still compressed by git (filter daegz): unpack the package first")
            continue
        if not terms.redistributable:
            asset.status, asset.reason = "referenced", terms.reason
            continue
        asset.path = posixpath.join("meshes", package, relative)
        copied[asset.path] = data
        total += len(data)
        for license_path, license_file in terms.files:
            copied.setdefault(license_path, license_file.read_bytes())
        if not relative.lower().endswith(".dae"):
            continue
        unit = UNIT.search(data)
        asset.dae_unit_m = float(unit[1]) if unit else 1.0
        folder = posixpath.dirname(relative)
        for match in TEXTURE.finditer(data):
            picture = unquote(match[1].decode("utf-8", "replace"))
            if re.match(r"^[a-z][a-z0-9+.-]*:|^/", picture, re.I):
                bundle.losses.append({
                    "kind": "unchecked", "feature": "texture", "source_entity": asset.address,
                    "target_entity": None, "detail": f"{picture} is not beside the mesh"})
                continue
            inner = posixpath.normpath(posixpath.join(folder, picture))
            if inner.startswith("../"):
                bundle.losses.append({
                    "kind": "unchecked", "feature": "texture", "source_entity": asset.address,
                    "target_entity": None, "detail": f"{picture} is outside of {package}"})
                continue
            texture_address = f"package://{package}/{inner}"
            if texture_address in textures:
                textures[texture_address].owners.append(asset.address)
            else:
                textures[texture_address] = Asset(texture_address, "texture", [asset.address])
                queue.append(textures[texture_address])
    if len(copied) > MAX_FILES or total > MAX_BYTES:
        raise ValueError(f"a bundle has at most {MAX_FILES} files and {MAX_BYTES} bytes")
    bundle.assets = [*meshes.values(), *textures.values()]

    def local(match: re.Match) -> str:
        address = f"package://{match[2]}"
        path = next((a.path for a in bundle.assets if a.address == address and a.path), None)
        return f'{match[1]}{path}"' if path else match[0]

    text = MESH.sub(local, urdf)
    for asset in bundle.assets:
        if asset.status == "bundled":
            kind = "preserved"
        elif asset.status == "referenced":
            kind = "unsupported"
        else:
            kind = "unchecked"
        if kind != "preserved":
            bundle.losses.append({
                "kind": kind, "feature": f"{asset.role} asset", "source_entity": asset.address,
                "target_entity": None, "detail": asset.reason})
    bundle.diagnostics = _diagnostics(bundle.assets)
    for address in sorted({m.get("filename") or "" for m in ET.fromstring(urdf).iter("mesh")}):
        if not address.startswith("package://"):
            bundle.losses.append({
                "kind": "unchecked", "feature": "mesh", "source_entity": address,
                "target_entity": None, "detail": "not a package:// address, so left as it is"})
    manifest = {
        "format": FORMAT,
        "name": name,
        "urdf": f"{name}.urdf",
        "revision": revision,
        "complete": bundle.complete,
        "assets": [asset.as_dict() for asset in bundle.assets],
        "files": {path: _sha256(data) for path, data in sorted(
            {**copied, f"{name}.urdf": text.encode()}.items())},
        "losses": bundle.losses,
    }
    bundle.files = {f"{name}/{path}": data for path, data in sorted(copied.items())}
    bundle.files[f"{name}/{name}.urdf"] = text.encode()
    bundle.files[f"{name}/bundle.json"] = (json.dumps(manifest, indent=2) + "\n").encode()
    return bundle


def _diagnostics(assets: list[Asset]) -> list[Diagnostic]:
    found = []
    for asset in assets:
        if asset.status == "bundled":
            continue
        if asset.status == "missing":
            code = "COLLISION_ASSET_MISSING" if asset.role == "collision" else "ASSET_MISSING"
            action = "Install or unpack the package that holds it, then export again"
        else:
            code = "ASSET_NOT_REDISTRIBUTABLE"
            action = ("Get the file from its owner and put it at the path in bundle.json, or "
                      "use the URDF with package:// references in a ROS workspace")
        found.append(Diagnostic(
            code=code, severity="error", message=f"{asset.role} {asset.address}: {asset.reason}",
            entity=asset.address, evidence=", ".join(asset.owners), next_action=action))
    return found


def _inside(root: Path, relative: str) -> Path | None:
    """The file at relative in root, or None if it is not there or would be outside."""
    if relative.startswith("/") or "\\" in relative:
        return None
    path = os.path.normpath(os.path.join(root, relative))
    real = os.path.realpath(path)
    if not real.startswith(f"{os.path.realpath(root)}{os.sep}"):
        return None
    return Path(path) if os.path.isfile(real) else None


def check_bundle(folder: Path) -> Check:
    """Open a bundle where it is now, without ROS, the source tree or the network.

    Every mesh of the URDF and every texture of its DAE files must be a relative file in the
    folder with the bytes that bundle.json names. A bundle that says it is incomplete fails.
    """
    diagnostics: list[Diagnostic] = []

    def problem(code: str, message: str, entity: str | None = None, **more) -> None:
        diagnostics.append(Diagnostic(code=code, message=message, entity=entity, **more))

    try:
        manifest = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
        urdf = (folder / manifest["urdf"]).read_text(encoding="utf-8")
        robot = ET.fromstring(urdf)
    except (OSError, ValueError, KeyError, ET.ParseError) as error:
        problem("BUNDLE_UNREADABLE", f"{folder}: {error}", str(folder),
                next_action="Export the bundle again")
        return Check(id="portable_bundle", status="fail", diagnostics=tuple(diagnostics))
    listed: dict[str, str] = manifest.get("files", {})
    for path, digest in listed.items():
        file = _inside(folder, path)
        if file is None:
            problem("BUNDLE_FILE_MISSING", f"{path} is not in the bundle", path,
                    next_action="Copy the whole folder, or export again")
        elif _sha256(file.read_bytes()) != digest:
            problem("BUNDLE_FILE_CHANGED", f"{path} has other bytes than when it was exported",
                    path, expected=digest, observed=_sha256(file.read_bytes()),
                    next_action="Export again, or restore the file")
    meshes = 0
    for mesh in robot.iter("mesh"):
        address = mesh.get("filename") or ""
        meshes += 1
        if re.match(r"^[a-z][a-z0-9+.-]*:", address, re.I) or address.startswith("/"):
            problem("BUNDLE_REFERENCE_NOT_LOCAL", f"{address} is not a file of the bundle",
                    address, next_action="Supply the file and point the URDF at it")
            continue
        file = _inside(folder, address)
        if file is None:
            problem("BUNDLE_FILE_MISSING", f"{address} is not in the bundle", address)
            continue
        if address not in listed:
            problem("BUNDLE_FILE_UNLISTED", f"{address} is not in bundle.json", address)
        if address.lower().endswith(".dae"):
            base = posixpath.dirname(address)
            for match in TEXTURE.finditer(file.read_bytes()):
                picture = unquote(match[1].decode("utf-8", "replace"))
                if re.match(r"^[a-z][a-z0-9+.-]*:|^/", picture, re.I):
                    continue  # listed as a loss when it was exported
                if _inside(folder, posixpath.join(base, picture)) is None:
                    problem("BUNDLE_TEXTURE_MISSING", f"{picture} of {address} is not there",
                            address)
    if not manifest.get("complete", False):
        problem("BUNDLE_INCOMPLETE", "the bundle says that files were left out",
                next_action="See the assets of bundle.json whose status is not bundled")
    return Check(id="portable_bundle", status="fail" if diagnostics else "pass",
                 summary=f"{meshes} mesh references, {len(listed)} files checked in {folder.name}",
                 diagnostics=tuple(diagnostics))


def editable_xacro(assembly) -> tuple[dict[str, str], list[Diagnostic]]:
    """The xacro of a catalog assembly, which calls the macros of its packages, and where those
    packages come from. An imported URDF has no such source: it is never made up from one."""
    from rdsa.export import package_files  # the ROS package has the same two files

    if assembly is None:
        return {}, [Diagnostic(
            code="EDITABLE_XACRO_UNAVAILABLE", severity="warning",
            message="this model came as a URDF, so there are no macros to edit",
            next_action="Use the expanded URDF, or start from catalog parts")]
    files = package_files(assembly, assembly.urdf())
    return {name: files[name] for name in (f"urdf/{assembly.id}.urdf.xacro",
                                           "dependencies.repos")}, []
