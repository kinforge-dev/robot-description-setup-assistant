"""The checks of inspect_description(). Reads files only; see the package docstring."""
from __future__ import annotations

import hashlib
import math
import os
import re
import struct
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from rdsa.contracts.diagnostics import Check, CheckStatus, Diagnostic, overall
from rdsa.inspection.report import InputFile, InspectionReport, PackageInfo
from rdsa.workspace.archives import extract_zip
from rdsa.workspace.errors import WorkspaceError, diagnostic
from rdsa.workspace.roots import Workspace
from rdsa.workspace.safe_xml import parse_xml
from rdsa.workspace.staging import Entry, inventory_digest

XACRO_NS = "{http://www.ros.org/wiki/xacro}"
XACRO_ONLY = {f"{XACRO_NS}{tag}" for tag in ("macro", "property", "arg", "include")}
JOINT_TYPES = {"revolute", "continuous", "prismatic", "fixed", "floating", "planar"}
LIMITED = {"revolute", "prismatic"}
MESH_FORMATS = {".stl", ".dae", ".obj", ".glb", ".gltf", ".ply"}
# A target that simulates dynamics needs an inertia on every link that has geometry.
SIMULATORS = {"gazebo", "mujoco", "isaac_sim", "pybullet", "webots"}
SHOWN_ENTRIES = 20
HEURISTIC = "heuristic"
DEPEND_TAGS = ("depend", "exec_depend", "build_depend", "build_export_depend", "run_depend")
# Numbers in a URDF: element path below a link or joint -> attribute -> count of values.
NUMBERS = {"origin": {"xyz": 3, "rpy": 3}, "axis": {"xyz": 3},
           "limit": {"lower": 1, "upper": 1, "effort": 1, "velocity": 1},
           "mass": {"value": 1},
           "inertia": {name: 1 for name in ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")},
           "mesh": {"scale": 3}, "box": {"size": 3}, "cylinder": {"radius": 1, "length": 1},
           "sphere": {"radius": 1}, "dynamics": {"damping": 1, "friction": 1},
           "mimic": {"multiplier": 1, "offset": 1}}
CHECKS = ("discovery", "package.metadata", "xml", "tree", "values", "joints", "geometry.visual",
          "geometry.collision", "packages", "inertial", "scale")


class _Inspection:
    def __init__(self, workspace: Workspace, shown_prefix: str, target: str | None,
                 ros_lookup: bool) -> None:
        self.workspace = workspace
        self.prefix = shown_prefix  # how the root is shown, such as "pkg.zip!/"
        self.target = target
        self.ros_lookup = ros_lookup
        self.found: dict[str, list[Diagnostic]] = {check: [] for check in CHECKS}
        self.status: dict[str, CheckStatus] = {}
        self.inputs: dict[str, InputFile] = {}
        self.packages: dict[str, Path] = {}  # name -> folder
        self.package_info: dict[str, PackageInfo] = {}
        self.xacro_files = False

    # Bookkeeping

    def shown(self, path: Path) -> str:
        return self.prefix + self.workspace.relative(path)

    def add(self, check: str, code: str, message: str, severity: str = "error",
            **fields: Any) -> None:
        self.found[check].append(diagnostic(code, message, severity=severity, **fields))

    def mark(self, check: str, status: CheckStatus) -> None:
        """Set a check to unknown or not_run; fail and pass follow from the findings."""
        if self.status.get(check) != "not_run":
            self.status[check] = status

    def read(self, path: Path, role: str) -> bytes:
        size = path.stat().st_size
        if size > self.workspace.limits.max_file_bytes:
            raise WorkspaceError("INPUT_TOO_LARGE", "the file is larger than allowed",
                                 entity=self.shown(path), observed=size, unit="byte",
                                 next_action="Inspect a smaller file.")
        data = path.read_bytes()
        shown = self.shown(path)
        self.inputs[shown] = InputFile(path=shown, size=len(data),
                                       sha256=hashlib.sha256(data).hexdigest(), role=role)
        return data

    def xml(self, path: Path, role: str, check: str) -> ET.Element | None:
        try:
            return parse_xml(self.read(path, role), self.workspace.limits, self.shown(path))
        except WorkspaceError as error:
            for found in error.diagnostics:
                self.found[check].append(found.model_copy(update={"path": self.shown(path),
                                                                  "role": role}))
            return None

    # Discovery

    def discover(self, base: Path, entry: str | None) -> tuple[Path | None, list[str]]:
        """The description to inspect, and the shown names of all plausible ones."""
        if base.is_file():
            files, escaping = [base], list[str]()
        else:
            files, escaping = self.workspace.files(self.workspace.relative(base))
        for link in escaping:
            self.add("discovery", "LINK_OUTSIDE_ROOT", "a symlink leads out of the input root "
                     "and was not followed", "warning", path=self.prefix + link,
                     next_action="Copy what it points to into the workspace if it is needed.")
        for file in files:
            if file.name == "package.xml":
                self.package(file)
            self.xacro_files = self.xacro_files or file.name.endswith(".xacro")
        models: dict[tuple[Path, str], list[Path]] = {}
        for file in files:
            name = file.name
            if name.endswith(".urdf"):
                stem = name[:-5]
            elif name.endswith(".urdf.xacro"):
                stem = name[:-11]
            elif name.endswith(".xacro") and self.entry_xacro(file):
                stem = name[:-6]
            else:
                continue
            models.setdefault((file.parent, stem), []).append(file)
        # An expanded .urdf beside its .xacro is one model; the .urdf is what can be checked.
        candidates = sorted((next((f for f in group if f.name.endswith(".urdf")), group[0])
                             for group in models.values()), key=self.shown)
        names = [self.shown(file) for file in candidates]
        if entry is not None:
            chosen = self.workspace.input_path(
                entry if base.is_file() else f"{self.workspace.relative(base)}/{entry}")
            return chosen, names
        if not candidates:
            self.add("discovery", "NO_DESCRIPTION_FOUND", "no URDF or xacro robot description "
                     "was found", path=self.shown(base),
                     next_action="Point at the .urdf file or the package that holds it.")
            return None, names
        if len(candidates) > 1:
            self.add("discovery", "AMBIGUOUS_ENTRY_POINT",
                     f"{len(candidates)} robot descriptions were found; choose one",
                     "warning", path=self.shown(base), observed=names[:SHOWN_ENTRIES],
                     next_action="Call again with entry set to one of them.")
            self.mark("discovery", "unknown")
            return None, names
        return candidates[0], names

    def entry_xacro(self, file: Path) -> bool:
        """A .xacro whose robot does more than define macros and properties for others."""
        if file.stat().st_size > self.workspace.limits.max_xml_bytes:
            return False
        try:
            root = parse_xml(file.read_bytes(), self.workspace.limits)
        except WorkspaceError:
            return False
        return root.tag == "robot" and any(child.tag not in XACRO_ONLY for child in root)

    def package(self, file: Path) -> None:
        root = self.xml(file, "package.xml", "package.metadata")
        if root is None:
            return
        name = (root.findtext("name") or "").strip()
        if root.tag != "package" or not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            self.add("package.metadata", "PACKAGE_XML_INVALID", "package.xml has no valid "
                     "<package> with a <name>", path=self.shown(file), observed=name or None,
                     next_action="Give the package a lower-case name in package.xml.")
            return
        if name in self.packages:
            self.add("package.metadata", "PACKAGE_DUPLICATE", f"two folders hold package {name}",
                     "warning", entity=f"package:{name}", path=self.shown(file),
                     next_action="Keep one copy of the package in the workspace.")
            return
        self.packages[name] = file.parent
        self.package_info[name] = PackageInfo(
            name=name, path=self.shown(file.parent), version=root.findtext("version"),
            dependencies=tuple(sorted({(node.text or "").strip() for tag in DEPEND_TAGS
                                       for node in root.iter(tag)} - {""})))

    # The URDF

    def urdf(self, file: Path) -> None:
        root = self.xml(file, "urdf", "xml")
        if root is None:
            for check in CHECKS[3:]:
                self.mark(check, "not_run")
            return
        if root.tag != "robot":
            self.add("xml", "URDF_NO_ROBOT", "the root element is not <robot>",
                     path=self.shown(file), observed=root.tag,
                     next_action="Inspect a URDF file.")
            for check in CHECKS[3:]:
                self.mark(check, "not_run")
            return
        where = self.shown(file)
        links = self.tree(root, where)
        self.values(root, where)
        self.joints(root, where, links)
        self.geometry(root, file)
        self.inertials(root, where)

    def tree(self, robot: ET.Element, where: str) -> set[str]:
        names = {kind: [node.get("name") for node in robot.findall(kind)]
                 for kind in ("link", "joint")}
        for kind, found in names.items():
            if not all(found):
                self.add("tree", "NAME_MISSING", f"a {kind} has no name", path=where,
                         next_action=f"Name every {kind}.")
            for name, count in Counter(filter(None, found)).items():
                if count > 1:
                    self.add("tree", "NAME_DUPLICATE", f"{count} {kind}s are called {name}",
                             path=where, entity=f"{kind}:{name}",
                             next_action=f"Give each {kind} its own name.")
        links = set(filter(None, names["link"]))
        if not links:
            self.add("tree", "URDF_NO_LINKS", "the robot has no links", path=where,
                     next_action="Check that this is the expanded URDF.")
            return links
        parent_of: dict[str, list[str]] = {}
        edges: dict[str, str] = {}
        for joint in robot.findall("joint"):
            name = joint.get("name") or "?"
            ends = {}
            for end in ("parent", "child"):
                node = joint.find(end)
                ends[end] = link = node.get("link") if node is not None else None
                if not link or link not in links:
                    self.add("tree", "JOINT_LINK_MISSING",
                             f"joint {name}: its {end} link {link or '(none)'} does not exist",
                             path=where, entity=f"joint:{name}", observed=link,
                             next_action=f"Name an existing link as {end}.")
            child, parent = ends["child"], ends["parent"]
            if child in links:
                parent_of.setdefault(child, []).append(name)
                if parent in links:
                    edges.setdefault(child, parent)
        for link, joints in sorted(parent_of.items()):
            if len(joints) > 1:
                self.add("tree", "LINK_MULTIPLE_PARENTS",
                         f"link {link} is the child of {len(joints)} joints",
                         path=where, entity=f"link:{link}", observed=sorted(joints),
                         next_action="Each link may have one parent joint.")
        for link in sorted(links):
            seen, current = [], link
            while current in edges and current not in seen:
                seen.append(current)
                current = edges[current]
            if current == link and seen:
                self.add("tree", "KINEMATIC_LOOP", "the joints form a loop through link "
                         f"{link}", path=where, entity=f"link:{link}",
                         observed=[*seen, link], next_action="Break the loop; a URDF is a tree.")
                break
        roots = sorted(links - set(parent_of))
        if len(roots) > 1:
            self.add("tree", "MULTIPLE_ROOTS", f"{len(roots)} links have no parent",
                     path=where, observed=roots[:SHOWN_ENTRIES],
                     next_action="Connect every link to one root with a joint.")
        return links

    def values(self, robot: ET.Element, where: str) -> None:
        for owner in [*robot.findall("link"), *robot.findall("joint")]:
            entity = f"{owner.tag}:{owner.get('name')}"
            for node in owner.iter():
                for attribute, count in NUMBERS.get(node.tag, {}).items():
                    text = node.get(attribute)
                    if text is None:
                        continue
                    numbers = self.numbers(text)
                    if numbers is None or len(numbers) != count:
                        self.add("values", "VALUE_NOT_NUMBER",
                                 f"{node.tag} {attribute} of {entity} is not {count} number(s)",
                                 path=where, entity=entity, observed=text[:100],
                                 next_action="Write plain decimal numbers.")
                    elif not all(math.isfinite(number) for number in numbers):
                        self.add("values", "NON_FINITE_VALUE",
                                 f"{node.tag} {attribute} of {entity} is not finite",
                                 path=where, entity=entity, observed=text[:100],
                                 next_action="Replace nan or inf with a real value.")

    @staticmethod
    def numbers(text: str) -> list[float] | None:
        try:
            return [float(part) for part in text.split()]
        except ValueError:
            return None

    def number(self, node: ET.Element | None, attribute: str) -> float | None:
        if node is None or node.get(attribute) is None:
            return None
        found = self.numbers(node.get(attribute) or "")
        return found[0] if found and len(found) == 1 and math.isfinite(found[0]) else None

    def joints(self, robot: ET.Element, where: str, links: set[str]) -> None:
        names = {joint.get("name") for joint in robot.findall("joint")}
        for joint in robot.findall("joint"):
            name = joint.get("name")
            entity = f"joint:{name}"
            kind = joint.get("type")
            if kind not in JOINT_TYPES:
                self.add("joints", "JOINT_TYPE_INVALID", f"joint {name} has type {kind}",
                         path=where, entity=entity, observed=kind, expected=sorted(JOINT_TYPES),
                         next_action="Use a URDF joint type.")
                continue
            axis = joint.find("axis")
            xyz = self.numbers(axis.get("xyz", "")) if axis is not None else None
            if xyz and len(xyz) == 3 and all(math.isfinite(v) for v in xyz) and not any(xyz) \
                    and kind not in ("fixed", "floating"):
                self.add("joints", "JOINT_AXIS_ZERO", f"joint {name} has the axis 0 0 0",
                         path=where, entity=entity, next_action="Give the joint a unit axis.")
            limit = joint.find("limit")
            if kind in LIMITED:
                if limit is None:
                    self.add("joints", "JOINT_LIMIT_MISSING", f"{kind} joint {name} has no "
                             "<limit>", path=where, entity=entity,
                             next_action="Add lower, upper, effort and velocity limits.")
                else:
                    lower, upper = self.number(limit, "lower"), self.number(limit, "upper")
                    if lower is not None and upper is not None and lower > upper:
                        self.add("joints", "JOINT_LIMIT_INVERTED", f"joint {name} has a lower "
                                 "limit above its upper limit", path=where, entity=entity,
                                 expected="lower <= upper", observed=[lower, upper],
                                 unit="m" if kind == "prismatic" else "rad",
                                 next_action="Swap or correct the limits.")
                    for attribute in ("effort", "velocity"):
                        if limit.get(attribute) is None:
                            self.add("joints", "JOINT_LIMIT_MISSING", f"joint {name} has no "
                                     f"{attribute} limit", path=where, entity=entity,
                                     next_action=f"Add {attribute} to its <limit>.")
            mimic = joint.find("mimic")
            if mimic is not None and mimic.get("joint") not in names:
                self.add("joints", "MIMIC_JOINT_MISSING", f"joint {name} mimics a joint that "
                         "does not exist", path=where, entity=entity,
                         observed=mimic.get("joint"), next_action="Name an existing joint.")

    # Geometry

    def geometry(self, robot: ET.Element, file: Path) -> None:
        where = self.shown(file)
        owner = self.owner(file)
        used_packages: set[str] = set()
        for link in robot.findall("link"):
            name = link.get("name")
            entity = f"link:{name}"
            kinds = {"visual": link.findall("visual"), "collision": link.findall("collision")}
            if kinds["visual"] and not kinds["collision"]:
                self.add("geometry.collision", "LINK_WITHOUT_COLLISION",
                         f"link {name} has a visual but no collision geometry", "warning",
                         path=where, entity=entity, role="collision", evidence=HEURISTIC,
                         next_action="Add collision geometry if the link can touch anything.")
            for kind, elements in kinds.items():
                check = f"geometry.{kind}"
                for element in elements:
                    geometry = element.find("geometry")
                    shapes = list(geometry) if geometry is not None else []
                    if len(shapes) != 1:
                        self.add(check, "GEOMETRY_INVALID", f"a {kind} of link {name} has "
                                 f"{len(shapes)} shapes instead of one", path=where,
                                 entity=entity, role=kind,
                                 next_action="Give the <geometry> exactly one shape.")
                        continue
                    if shapes[0].tag == "mesh":
                        package = self.mesh(shapes[0], file, entity, f"{kind} mesh", check)
                        if package:
                            used_packages.add(package)
        for texture in robot.iter("texture"):  # never downloaded (#319)
            uri = texture.get("filename") or ""
            scheme, colon, _ = uri.partition("://")
            if colon and scheme not in ("package", "file"):
                self.add("geometry.visual", "NETWORK_FETCH_REFUSED", f"{scheme}:// textures "
                         "are never downloaded, so this one was not checked", "warning",
                         path=where, role="texture", observed=uri,
                         next_action="Put the texture in a package next to the description "
                                     "and use package://; nothing was fetched.")
                self.mark("geometry.visual", "unknown")
        undeclared = sorted(used_packages - {owner} - set(
            self.package_info[owner].dependencies if owner in self.package_info else ()))
        if owner and undeclared:
            self.add("packages", "PACKAGE_DEPENDENCY_UNDECLARED", f"package {owner} uses meshes "
                     "of packages it does not depend on", "warning", path=where,
                     entity=f"package:{owner}", observed=undeclared,
                     next_action="Add an <exec_depend> for each to package.xml.")

    def owner(self, file: Path) -> str | None:
        """The package whose folder holds file, the innermost one."""
        best = None
        for name, folder in self.packages.items():
            if folder in file.parents and (best is None or self.packages[best] in folder.parents):
                best = name
        return best

    def mesh(self, mesh: ET.Element, file: Path, entity: str, role: str,
             check: str) -> str | None:
        """Check one mesh reference. Returns the package it names, if any."""
        uri = mesh.get("filename") or ""
        where = self.shown(file)
        common: dict[str, Any] = {"path": where, "entity": entity, "role": role, "observed": uri}
        if not uri:
            self.add(check, "MESH_URI_EMPTY", f"a {role} of {entity} has no file name", **common,
                     next_action="Set filename on the <mesh>.")
            return None
        suffix = Path(urlsplit(uri).path).suffix.lower()
        if suffix not in MESH_FORMATS:
            self.add(check, "MESH_FORMAT_UNUSUAL", f"{suffix or 'no extension'} is not a common "
                     "mesh format", "warning", **common, evidence=HEURISTIC,
                     next_action="Use STL, COLLADA, OBJ or glTF.")
        scheme, colon, rest = uri.partition("://")
        package = None
        target: Path | None = None
        if scheme == "package" and colon:
            package, _, relative = rest.partition("/")
            if package in self.packages:
                target = self.contained(self.packages[package], relative)
            elif self.ros_lookup:
                return self.installed(package, relative, check, common)
            else:
                self.add(check, "PACKAGE_NOT_IN_WORKSPACE", f"package {package} is not in the "
                         "inspected folder, so this mesh was not looked for", "warning",
                         **common, next_action="Inspect a folder that holds the package too, "
                         "or allow the lookup of installed ROS packages.")
                self.mark(check, "unknown")
                return package
        elif scheme == "file" and colon:
            self.add(check, "MESH_URI_ABSOLUTE", "file:// names a folder of one computer; the "
                     "package works only there", "warning", **common,
                     next_action="Use package://<package>/<path> instead.")
            path = Path(unquote(urlsplit(uri).path))
            real = path.resolve()
            if not (real == self.workspace.input_root or self.workspace.input_root in real.parents):
                self.mark(check, "unknown")
                return None
            target = real if real.is_file() else None
        elif colon:
            self.add(check, "MESH_REMOTE_NOT_FETCHED", f"{scheme}:// meshes are never "
                     "downloaded, so this one was not checked", "warning", **common,
                     next_action="Put the mesh in a package and use package://.")
            self.mark(check, "unknown")
            return None
        else:
            target = self.contained(file.parent, uri)
        if target is None:
            self.add(check, "MESH_MISSING", f"the {role} of {entity} does not exist", **common,
                     next_action="Add the file at that path or correct the filename.")
            return package
        self.read(target, "mesh")
        self.scale(mesh, target, check, common)
        return package

    def contained(self, folder: Path, relative: str) -> Path | None:
        path = Path(os.path.normpath(folder / unquote(relative)))
        try:
            real = path.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        root = self.workspace.input_root
        return real if real.is_file() and root in real.parents else None

    def installed(self, package: str, relative: str, check: str,
                  common: dict[str, Any]) -> str:
        """Look for a mesh of an installed package: whether it exists, nothing more."""
        try:
            from rdsa.packages import in_package, package_folder
            folder = package_folder(package)
        except ImportError:
            self.add(check, "ROS_LOOKUP_UNAVAILABLE", "ROS is not installed here, so package "
                     f"{package} was not looked for", "warning", **common,
                     next_action="Source a ROS installation or add the package to the folder.")
            self.mark(check, "unknown")
            return package
        if folder is None:
            self.add(check, "PACKAGE_NOT_FOUND", f"package {package} is not installed", **common,
                     next_action=f"Install {package} or add it to the workspace.")
        elif in_package(package, relative) is None:
            self.add(check, "MESH_MISSING", f"package {package} has no such mesh", **common,
                     next_action="Correct the filename.")
        return package

    def scale(self, mesh: ET.Element, file: Path, check: str, common: dict[str, Any]) -> None:
        factors = self.numbers(mesh.get("scale") or "1 1 1") or []
        if len(factors) != 3 or not all(math.isfinite(f) for f in factors):
            return  # the values check reports it
        if any(not 1e-4 <= abs(f) <= 100 for f in factors) or len({abs(f) for f in factors}) > 1:
            self.add("scale", "SCALE_SUSPECT", f"the scale {mesh.get('scale')} is unusual",
                     "warning", **common, evidence=HEURISTIC,
                     next_action="Check the unit of the mesh file.")
        if file.suffix.lower() != ".stl":
            return
        extent = stl_extent(file.read_bytes())
        if extent is None:
            self.add(check, "MESH_UNREADABLE", "the STL file could not be read", **common,
                     next_action="Export the mesh again.")
            return
        size = max(abs(e * f) for e, f in zip(extent, factors, strict=True))
        if size > 5 or 0 < size < 1e-3:
            self.add("scale", "MESH_SIZE_SUSPECT", f"the mesh is {size:.4g} m across after "
                     "scaling; it may be in another unit", "warning", **common,
                     expected="0.001 to 5", unit="m", evidence=f"{HEURISTIC}: STL extent",
                     next_action="Set scale=\"0.001 0.001 0.001\" for millimetres, or check "
                                 "the unit of the file.")

    # Inertials

    def inertials(self, robot: ET.Element, where: str) -> None:
        simulated = self.target in SIMULATORS
        for link in robot.findall("link"):
            name = link.get("name")
            entity = f"link:{name}"
            inertial = link.find("inertial")
            has_geometry = link.find("visual") is not None or link.find("collision") is not None
            if inertial is None:
                if has_geometry:
                    self.add("inertial", "INERTIAL_MISSING", f"link {name} has geometry but no "
                             "<inertial>", "error" if simulated else "warning", path=where,
                             entity=entity, role="inertial",
                             evidence=None if simulated else HEURISTIC,
                             next_action="Add mass and inertia from the manufacturer or CAD. "
                                         "RViz does not need them, simulators do.")
                continue
            mass = self.number(inertial.find("mass"), "value")
            if mass is None or mass <= 0:
                self.add("inertial", "MASS_NOT_POSITIVE", f"link {name} has no positive mass",
                         path=where, entity=entity, role="inertial", observed=mass, unit="kg",
                         next_action="Set a positive mass.")
            elif mass > 10000:
                self.add("inertial", "MASS_SUSPECT", f"link {name} weighs {mass:g} kg",
                         "warning", path=where, entity=entity, role="inertial", observed=mass,
                         unit="kg", evidence=HEURISTIC, next_action="Check the unit.")
            node = inertial.find("inertia")
            values = [self.number(node, key) for key in
                      ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")]
            if any(value is None for value in values):
                self.add("inertial", "INERTIA_MISSING", f"link {name} has no complete inertia",
                         path=where, entity=entity, role="inertial",
                         next_action="Give ixx, ixy, ixz, iyy, iyz and izz.")
                continue
            ixx, ixy, ixz, iyy, iyz, izz = (float(value or 0) for value in values)
            moments = eigenvalues(ixx, ixy, ixz, iyy, iyz, izz)
            scale = max(abs(m) for m in moments) or 1.0
            if min(moments) <= 0:
                self.add("inertial", "INERTIA_NOT_POSITIVE_DEFINITE", f"the inertia of link "
                         f"{name} is not positive definite", path=where, entity=entity,
                         role="inertial", observed=[round(m, 12) for m in moments],
                         unit="kg m^2", next_action="Correct the inertia tensor.")
            else:
                a, b, c = sorted(moments)
                if a + b < c * (1 - 1e-6) and c - a - b > 1e-9 * scale:
                    self.add("inertial", "INERTIA_TRIANGLE_INEQUALITY", f"the principal moments "
                             f"of link {name} break the triangle inequality, which no real "
                             "body does", path=where, entity=entity, role="inertial",
                             observed=[a, b, c], unit="kg m^2",
                             next_action="Correct the inertia tensor.")

    # The report

    def report(self, asked: str, entry: Path | None, names: list[str],
               xacro_entry: bool) -> InspectionReport:
        checks = []
        for check in CHECKS:
            found = self.found[check]
            status: CheckStatus
            if any(d.severity == "error" for d in found):
                status = "fail"
            else:
                status = self.status.get(check, "pass")
            required = check != "scale"
            if check == "package.metadata" and not found and not self.package_info:
                required, status = False, "not_run"  # a plain URDF without a package
            checks.append(Check(id=check, status=status, diagnostics=tuple(found),
                                required=required))
        if xacro_entry or self.xacro_files:
            checks.append(Check(id="xacro.expansion", status="not_run", required=xacro_entry,
                                summary="xacro of this package is not run during inspection",
                                diagnostics=(diagnostic(
                                    "XACRO_NOT_EXPANDED", "xacro files were not expanded: that "
                                    "would run code of the package",
                                    severity="warning" if not xacro_entry else "error",
                                    entity=self.shown(entry) if entry else None,
                                    next_action="Expand it with a trusted xacro yourself and "
                                                "inspect the .urdf, or approve trusted "
                                                "expansion."),)))
        if self.target:
            checks.append(Check(id=f"runtime.{self.target}", status="not_run",
                                summary="static inspection starts no runtime",
                                diagnostics=(diagnostic(
                                    "RUNTIME_NOT_RUN", f"{self.target} was not started",
                                    severity="info", entity=self.target,
                                    next_action="Run verify_artifact with a runtime level."),)))
        everything = [d for check in checks for d in check.diagnostics]
        limit = self.workspace.limits.max_findings
        entries = [Entry(path=f.path, size=f.size, sha256=f.sha256) for f in self.inputs.values()]
        status = overall(checks)
        scope = ""
        if entry is not None and not xacro_entry:
            scope = (f"Static checks of {self.shown(entry)}: XML, link tree, joints, numbers, "
                     "visual and collision files, package references, inertials and scale "
                     f"({len(self.inputs)} files read). Nothing was run or changed.")
        return InspectionReport(
            input=asked, status=status, entry=self.shown(entry) if entry else None,
            entry_points=tuple(names[:SHOWN_ENTRIES]),
            needs_choice=entry is None and len(names) > 1,
            packages=tuple(self.package_info[name] for name in sorted(self.package_info)),
            checks=tuple(checks), diagnostics=tuple(everything[:limit]),
            diagnostics_dropped=max(0, len(everything) - limit),
            inputs=tuple(sorted(self.inputs.values(), key=lambda f: f.path)),
            input_digest=inventory_digest(entries) if entries else "",
            tested_scope=scope,
            not_tested=("xacro expansion", "launch files", "build and install", "RViz",
                        *([f"{self.target} runtime"] if self.target else []),
                        "physical correctness of masses and inertias"),
            next_checks=tuple(check.id for check in checks if check.status == "not_run"))


def inspect_description(workspace: Workspace, path: str, entry: str | None = None,
                        target: str | None = None, ros_lookup: bool = False) -> InspectionReport:
    """Inspect a URDF file, a package folder or a package ZIP under the input root.

    entry picks one description when the folder holds several, relative to path. target, such
    as "mujoco", adds its static requirements and a not_run runtime check. ros_lookup lets
    package:// meshes of installed ROS packages be looked for (existence only). Raises
    WorkspaceError for a path that is refused; everything else is in the report.
    """
    base = workspace.input_path(path)
    if base.is_file() and base.suffix.lower() == ".zip":
        with tempfile.TemporaryDirectory(prefix="rdsa-inspect-") as scratch:
            unpacked = Path(scratch, "in")
            extract_zip(base, unpacked, workspace.limits)
            Path(scratch, "out").mkdir()
            inner = Workspace(unpacked, Path(scratch, "out"), workspace.limits)
            return _run(inner, inner.input_root, path, f"{path}!/", entry, target, ros_lookup)
    return _run(workspace, base, path, "", entry, target, ros_lookup)


def _run(workspace: Workspace, base: Path, asked: str, prefix: str, entry: str | None,
         target: str | None, ros_lookup: bool) -> InspectionReport:
    inspection = _Inspection(workspace, prefix, target, ros_lookup)
    chosen, names = inspection.discover(base, entry)
    xacro_entry = chosen is not None and chosen.name.endswith(".xacro")
    if chosen is None or xacro_entry:
        if xacro_entry and chosen is not None:
            inspection.xml(chosen, "xacro", "xml")
        for check in CHECKS[3:]:
            inspection.mark(check, "not_run")
        if chosen is None and not inspection.found["discovery"]:
            inspection.mark("discovery", "unknown")
    else:
        inspection.urdf(chosen)
    return inspection.report(asked, chosen, names, xacro_entry)


def eigenvalues(ixx: float, ixy: float, ixz: float, iyy: float, iyz: float,
                izz: float) -> list[float]:
    """Of the symmetric 3x3 matrix, by the trigonometric method."""
    off = ixy * ixy + ixz * ixz + iyz * iyz
    if off == 0:
        return [ixx, iyy, izz]
    q = (ixx + iyy + izz) / 3
    p = math.sqrt(((ixx - q) ** 2 + (iyy - q) ** 2 + (izz - q) ** 2 + 2 * off) / 6)
    b = [[(ixx - q) / p, ixy / p, ixz / p], [ixy / p, (iyy - q) / p, iyz / p],
         [ixz / p, iyz / p, (izz - q) / p]]
    det = (b[0][0] * (b[1][1] * b[2][2] - b[1][2] * b[2][1])
           - b[0][1] * (b[1][0] * b[2][2] - b[1][2] * b[2][0])
           + b[0][2] * (b[1][0] * b[2][1] - b[1][1] * b[2][0]))
    phi = math.acos(max(-1.0, min(1.0, det / 2))) / 3
    first = q + 2 * p * math.cos(phi)
    third = q + 2 * p * math.cos(phi + 2 * math.pi / 3)
    return [first, 3 * q - first - third, third]


def stl_extent(data: bytes) -> tuple[float, float, float] | None:
    """Width, depth and height of the box around an STL mesh, binary or ASCII."""
    points: list[tuple[float, ...]] = []
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if 84 + 50 * count == len(data):
            for index in range(count):
                values = struct.unpack_from("<9f", data, 84 + 50 * index + 12)
                points += [values[0:3], values[3:6], values[6:9]]
    if not points and data.lstrip().startswith(b"solid"):
        for match in re.finditer(rb"vertex\s+(\S+)\s+(\S+)\s+(\S+)", data):
            try:
                points.append(tuple(float(value) for value in match.groups()))
            except ValueError:
                return None
    if not points or not all(math.isfinite(v) for point in points for v in point):
        return None
    return tuple(max(p[axis] for p in points) - min(p[axis] for p in points)  # type: ignore[return-value]
                 for axis in range(3))
