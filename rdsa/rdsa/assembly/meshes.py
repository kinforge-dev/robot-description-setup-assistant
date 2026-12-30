"""Check that the meshes of a URDF exist. xacro and the link tree say nothing about them."""
from __future__ import annotations

import hashlib
import os
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

from rdsa.packages import in_package, package_folder

SHOWN = 5  # meshes in a message


def _problem(address: str) -> str:
    """Why RViz could not load this mesh, or "" if it could."""
    scheme, colon, path = address.partition("://")
    if scheme == "package" and colon:
        package, _, relative = path.partition("/")
        if in_package(package, relative):
            return ""
        return "does not exist" if package_folder(package) else f"{package} is not installed"
    if scheme == "file" and colon:
        # package_paths() has made those of a package package:// already.
        if not os.path.isfile(unquote(urlsplit(address).path)):
            return "does not exist"
        return "is a file of this computer, not of a ROS package, so the package works only here"
    # RViz can load others, such as http://, but this program does not go and look.
    return "" if colon else "does not start with package://"


def _local_file(address: str) -> Path | None:
    """The file of this computer that a package:// or file:// mesh names, if there is one."""
    scheme, colon, path = address.partition("://")
    if scheme == "package" and colon:
        package, _, relative = path.partition("/")
        found = in_package(package, relative)
    elif scheme == "file" and colon:
        found = Path(unquote(urlsplit(address).path))
    else:
        return None
    return found if found and found.is_file() else None


_digests: dict[tuple[str, int, int], str] = {}


def _digest(file: Path) -> str:
    """The SHA-256 of a file, kept while its size and time stay: meshes are shared and big.

    A file changed in the last seconds is read each time: the clock of the file system is
    coarse, so a second change in the same tick would keep the time.
    """
    status = file.stat()
    key = (str(file.resolve()), status.st_size, status.st_mtime_ns)
    if key in _digests:
        return _digests[key]
    digest = hashlib.sha256()
    with file.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    if time.time_ns() - status.st_mtime_ns > 2_000_000_000:
        _digests[key] = digest.hexdigest()
    return digest.hexdigest()


def mesh_contents(urdf: str) -> list[tuple[str, str]]:
    """(address, digest) of each mesh file the URDF names, once each and sorted.

    A mesh that cannot be found has no digest: mesh_problems() says so. Files that a mesh
    names in turn, such as the textures of a COLLADA file, are not counted.
    """
    addresses = sorted({mesh.get("filename") or "" for mesh in ET.fromstring(urdf).iter("mesh")})
    found = []
    for address in addresses:
        file = _local_file(address)
        if file:
            found.append((address, _digest(file)))
    return found


def _package_address(address: str) -> str:
    """package://<package>/<path> for file://<share folder of that package>/<path>."""
    if not address.startswith("file://"):
        return address
    path = Path(os.path.normpath(unquote(urlsplit(address).path)))
    for prefix in os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep):
        if not prefix:
            continue
        try:
            package, *rest = path.relative_to(Path(prefix, "share")).parts
        except ValueError:
            continue
        share = package_folder(package)
        if rest and share and Path(os.path.normpath(share)) == Path(prefix, "share", package):
            return f"package://{package}/{'/'.join(rest)}"
    return address


def package_paths(urdf: str) -> str:
    """The URDF with each file:// mesh of an installed package as package://.

    xacro writes $(find pkg) as the folder of this computer. RViz elsewhere, the downloaded
    URDF and the 3D view need the name of the package instead.
    """
    root = ET.fromstring(urdf)
    changed = False
    for mesh in root.iter("mesh"):
        address = mesh.get("filename") or ""
        better = _package_address(address)
        if better != address:
            mesh.set("filename", better)
            changed = True
    if not changed:
        return urdf
    return '<?xml version="1.0"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def unchecked_meshes(urdf: str) -> list[dict[str, str]]:
    """The meshes that were not looked for, such as http:// ones: this program works offline."""
    found = []
    for link in ET.fromstring(urdf).iter("link"):
        for kind in ("visual", "collision"):
            for mesh in link.iterfind(f"{kind}/geometry/mesh"):
                address = mesh.get("filename") or ""
                scheme, colon, _ = address.partition("://")
                if colon and scheme not in ("package", "file"):
                    found.append({"link": link.get("name") or "", "kind": kind, "address": address})
    return found


def mesh_problems(urdf: str) -> list[str]:
    """What is wrong with the visual and collision meshes. The URDF must be good XML."""
    problems = []
    for link in ET.fromstring(urdf).iter("link"):
        for kind in ("visual", "collision"):
            for mesh in link.iterfind(f"{kind}/geometry/mesh"):
                address = mesh.get("filename") or ""
                problem = _problem(address)
                if problem:
                    problems.append(f"{kind} mesh of link {link.get('name')}: "
                                    f"{address or 'no file name'}: {problem}")
    problems = list(dict.fromkeys(problems))
    if len(problems) > SHOWN:
        problems[SHOWN:] = [f"{len(problems) - SHOWN} more"]
    return problems
