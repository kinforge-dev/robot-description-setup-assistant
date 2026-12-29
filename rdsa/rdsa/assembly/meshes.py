"""Check that the meshes of a URDF exist. xacro and the link tree say nothing about them."""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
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
        return "" if os.path.isfile(unquote(urlsplit(address).path)) else "does not exist"
    # RViz can load others, such as http://, but this program does not go and look.
    return "" if colon else "does not start with package://"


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
