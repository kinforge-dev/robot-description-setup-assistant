"""The versioned manifest of one component release (#320).

A release of a component is a folder with ``component.json``::

    {"schema": "rdsa.component", "version": "1.0",
     "namespace": "acme", "name": "gripper", "release": "1.1.0",
     "revision": "sha256:...",               # of everything below; see ``revision_of``
     "type": "end_effector",                  # arm, end_effector, base, adapter or tool
     "interfaces": ["iso9409-50"],            # what it can be mounted on or carry
     "frames": {"mount": "base", "tcp": "tcp"},
     "units": {"length": "m", "angle": "rad", "mass": "kg"},
     "requires_schema": {"rdsa.robot-definition": "^1.0"},
     "assets": [{"path": "definition.json", "sha256": "...", "size": 1234, "role": "definition"}],
     "origins": [{"kind": "git", "url": "https://example.com/acme.git", "commit": "..."}],
     "dependencies": {"acme/adapter": "^1.0"},
     "redistribution": {"policy": "allowed", "license": "BSD-3-Clause"}}

The revision is the SHA-256 of the manifest without ``revision`` and of each asset's hash, so
the same release always has the same identity and any change of a file or a field changes it.
Reading checks every asset against its hash and refuses a link, an absolute path or ``..``.
Nothing in a manifest is ever run: keys such as ``scripts`` or ``hooks`` are reported and
ignored.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

from .version import UNVERSIONED, Constraint, Release

SCHEMA = "rdsa.component"
VERSION = "1.0"
MANIFEST = "component.json"
TYPES = ("arm", "end_effector", "base", "adapter", "tool")
ROLES = ("definition", "urdf", "xacro", "mesh", "texture", "license", "document", "other")
POLICIES = ("allowed", "blocked", "unknown")
UNITS = {"length": ("m", "mm"), "angle": ("rad", "deg"), "mass": ("kg", "g")}
SCRIPT_KEYS = ("scripts", "hooks", "install", "preinstall", "postinstall", "build", "setup")
KNOWN = {"schema", "version", "namespace", "name", "release", "revision", "type", "interfaces",
         "frames", "units", "requires_schema", "assets", "origins", "dependencies",
         "redistribution", "description"}
NAME = __import__("re").compile(r"^[a-z][a-z0-9_]*(?:-[a-z0-9_]+)*$")


def problem(code: str, message: str, category: str = "input", **fields: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, category=category, **fields)  # type: ignore


class ComponentError(DiagnosticError):
    """The diagnostics that stop an operation on components."""


@dataclass(frozen=True)
class Asset:
    path: str
    sha256: str
    size: int
    role: str

    def dump(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size, "role": self.role}


@dataclass(frozen=True)
class Component:
    namespace: str
    name: str
    release: str
    revision: str
    type: str
    provider: str  # the provider's name, such as catalog or acme-registry
    interfaces: tuple[str, ...] = ()
    frames: Mapping[str, str] = field(default_factory=dict)
    units: Mapping[str, str] = field(default_factory=dict)
    requires_schema: Mapping[str, str] = field(default_factory=dict)
    assets: tuple[Asset, ...] = ()
    origins: tuple[Mapping[str, Any], ...] = ()
    dependencies: Mapping[str, str] = field(default_factory=dict)
    redistribution: Mapping[str, Any] = field(default_factory=lambda: {"policy": "unknown"})
    description: str = ""
    folder: Path | None = None  # where its assets are on this computer; never in a lock
    notes: tuple[Diagnostic, ...] = ()

    @property
    def id(self) -> str:
        return f"{self.namespace}/{self.name}"

    @property
    def policy(self) -> str:
        return str(self.redistribution.get("policy", "unknown"))

    def identity(self) -> dict[str, Any]:
        """What a review must look at when it changes while the release stays the same."""
        return {"type": self.type, "interfaces": sorted(self.interfaces),
                "frames": dict(sorted(self.frames.items())),
                "units": dict(sorted(self.units.items()))}

    def body(self) -> dict[str, Any]:
        """The manifest without its revision, as the revision is computed from."""
        return {"schema": SCHEMA, "version": VERSION, "namespace": self.namespace,
                "name": self.name, "release": self.release, "type": self.type,
                "interfaces": sorted(self.interfaces), "frames": dict(sorted(self.frames.items())),
                "units": dict(sorted(self.units.items())),
                "requires_schema": dict(sorted(self.requires_schema.items())),
                "assets": [a.dump() for a in sorted(self.assets, key=lambda a: a.path)],
                "origins": [dict(o) for o in self.origins],
                "dependencies": dict(sorted(self.dependencies.items())),
                "redistribution": dict(sorted(self.redistribution.items())),
                "description": self.description}


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def revision_of(body: Mapping[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(canonical(body)).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def split_id(text: str) -> tuple[str, str]:
    """``acme/gripper`` -> (acme, gripper); a bare catalog id such as ``ur5e`` is catalog/ur5e,
    so that the catalog's ids keep working."""
    if "/" not in text:
        return "catalog", text
    namespace, _, name = text.partition("/")
    return namespace, name


def normal_id(text: str) -> str:
    namespace, name = split_id(text.strip())
    return f"{namespace}/{name}"


def _relative(path: str) -> str | None:
    pure = PurePosixPath(path)
    if not path or "\\" in path or pure.is_absolute() or ".." in pure.parts \
            or str(pure) != path or path.startswith("./"):
        return None
    return path


def _field(data: Mapping[str, Any], key: str, kind: type, default: Any) -> Any:
    value = data.get(key, default)
    if not isinstance(value, kind):
        raise ComponentError([problem("COMPONENT_MANIFEST_INVALID",
                                      f"{key} must be a {kind.__name__}", path=key)])
    return value


def parse(data: Any, provider: str, folder: Path | None = None,
          check_files: bool = True, verify: bool = True) -> Component:
    """A Component from a manifest, its files checked; ComponentError says what is wrong."""
    if not isinstance(data, Mapping) or data.get("schema") != SCHEMA:
        raise ComponentError([problem("COMPONENT_MANIFEST_INVALID",
                                      f"a component manifest has schema {SCHEMA}",
                                      path="schema", expected=SCHEMA,
                                      observed=data.get("schema") if isinstance(data, Mapping)
                                      else type(data).__name__)])
    version = str(data.get("version", ""))
    if version.split(".")[0] != VERSION.split(".")[0]:
        raise ComponentError([problem("COMPONENT_MANIFEST_UNSUPPORTED",
                                      f"this reader takes version {VERSION.split('.')[0]}.x",
                                      path="version", expected="1.x", observed=version)])
    notes = []
    scripts = sorted(k for k in data if k in SCRIPT_KEYS)
    if scripts:
        notes.append(problem("COMPONENT_SCRIPTS_IGNORED", "the manifest names lifecycle "
                             "scripts; RDSA never runs anything from a component",
                             severity="warning", observed=scripts))
    found: list[Diagnostic] = []
    namespace = _field(data, "namespace", str, "")
    name = _field(data, "name", str, "")
    for key, value in (("namespace", namespace), ("name", name)):
        if not NAME.fullmatch(value):
            found.append(problem("COMPONENT_MANIFEST_INVALID", f"{key} {value!r} must be lower "
                                 "case letters, digits, _ and -", path=key, observed=value))
    release = _field(data, "release", str, "")
    try:
        Release.parse(release)
    except ValueError as error:
        found.append(problem("COMPONENT_MANIFEST_INVALID", str(error), path="release"))
    kind = _field(data, "type", str, "")
    if kind not in TYPES:
        found.append(problem("COMPONENT_MANIFEST_INVALID", f"type must be one of {TYPES}",
                             path="type", observed=kind))
    units = _field(data, "units", dict, {})
    for key, value in units.items():
        if key not in UNITS or value not in UNITS[key]:
            found.append(problem("COMPONENT_MANIFEST_INVALID", f"units.{key} {value!r} is not "
                                 "one RDSA reads", path=f"units.{key}",
                                 expected=UNITS.get(key), observed=value))
    redistribution = _field(data, "redistribution", dict, {"policy": "unknown"})
    if redistribution.get("policy", "unknown") not in POLICIES:
        found.append(problem("COMPONENT_MANIFEST_INVALID", f"redistribution.policy must be one "
                             f"of {POLICIES}", path="redistribution.policy",
                             observed=redistribution.get("policy")))
    dependencies = {}
    for key, value in _field(data, "dependencies", dict, {}).items():
        try:
            Constraint.parse(str(value))
        except ValueError as error:
            found.append(problem("COMPONENT_CONSTRAINT_INVALID", str(error),
                                 path=f"dependencies.{key}"))
        dependencies[normal_id(key)] = str(value)
    assets = []
    for index, entry in enumerate(_field(data, "assets", list, [])):
        where = f"assets[{index}]"
        if not isinstance(entry, Mapping) or _relative(str(entry.get("path", ""))) is None:
            found.append(problem("COMPONENT_ASSET_PATH", "an asset path is relative, with / "
                                 "and no ..", path=where,
                                 observed=entry.get("path") if isinstance(entry, Mapping)
                                 else entry))
            continue
        role = str(entry.get("role", "other"))
        if role not in ROLES:
            found.append(problem("COMPONENT_MANIFEST_INVALID", f"role must be one of {ROLES}",
                                 path=f"{where}.role", observed=role))
        assets.append(Asset(str(entry["path"]), str(entry.get("sha256", "")),
                            int(entry.get("size", -1)), role))
    if found:
        raise ComponentError(found)
    component = Component(
        namespace=namespace, name=name, release=release,
        revision=str(data.get("revision", "")), type=kind, provider=provider,
        interfaces=tuple(str(i) for i in _field(data, "interfaces", list, [])),
        frames={str(k): str(v) for k, v in _field(data, "frames", dict, {}).items()},
        units={str(k): str(v) for k, v in units.items()},
        requires_schema={str(k): str(v)
                         for k, v in _field(data, "requires_schema", dict, {}).items()},
        assets=tuple(assets), origins=tuple(_field(data, "origins", list, [])),
        dependencies=dependencies, redistribution=dict(redistribution),
        description=str(data.get("description", "")), folder=folder, notes=tuple(notes))
    expected = revision_of(component.body())
    if verify and component.revision != expected:
        raise ComponentError([problem(
            "COMPONENT_REVISION_MISMATCH", f"{component.id} {release}: the revision does not "
            "match its manifest and assets", "artifact", entity=component.id,
            expected=expected, observed=component.revision,
            next_action="Publish a new release, or seal it again if you are its author.")])
    if check_files and folder is not None:
        check_assets(component)
    return component


def check_assets(component: Component) -> None:
    """Every asset is a regular file in the folder with its size and hash."""
    assert component.folder is not None
    root = component.folder.resolve()
    found = []
    for asset in component.assets:
        path = component.folder / asset.path
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != root
                                    and root in p.resolve().parents):
            found.append(problem("COMPONENT_ASSET_LINK", f"{asset.path} is a link; a component "
                                 "holds only its own files", "artifact", entity=component.id))
            continue
        if not path.is_file() or root not in path.resolve().parents:
            found.append(problem("COMPONENT_ASSET_MISSING", f"{asset.path} of {component.id} "
                                 f"{component.release} is missing", "artifact",
                                 entity=component.id, path=asset.path))
            continue
        digest = sha256_file(path)
        if digest != asset.sha256 or path.stat().st_size != asset.size:
            found.append(problem("COMPONENT_ASSET_CHANGED", f"{asset.path} of {component.id} "
                                 f"{component.release} differs from its manifest", "artifact",
                                 entity=component.id, path=asset.path, expected=asset.sha256,
                                 observed=digest))
    if found:
        raise ComponentError(found)


def schema_problem(component: Component, schemas: Mapping[str, str]) -> Diagnostic | None:
    """Why this release cannot be read here, or None."""
    for schema, wanted in component.requires_schema.items():
        have = schemas.get(schema)
        if have is None or not Constraint.parse(wanted).allows(_full(have)):
            return problem("COMPONENT_SCHEMA_INCOMPATIBLE", f"{component.id} "
                           f"{component.release} needs {schema} {wanted}", "environment",
                           entity=component.id, expected=wanted, observed=have)
    return None


def _full(version: str) -> str:
    parts = (version.split(".") + ["0", "0"])[:3]
    return ".".join(parts)


def seal(folder: Path, roles: Mapping[str, str] | None = None) -> dict[str, Any]:
    """For an author: list the folder's files as assets and write the revision. Returns the
    manifest written. Links are refused; component.json itself is not an asset."""
    path = folder / MANIFEST
    data = json.loads(path.read_text(encoding="utf-8"))
    known = {a["path"]: a.get("role", "other") for a in data.get("assets", [])
             if isinstance(a, Mapping) and "path" in a}
    assets = []
    for file in sorted(p for p in folder.rglob("*") if p != path):
        if file.is_symlink():
            raise ComponentError([problem("COMPONENT_ASSET_LINK", f"{file} is a link",
                                          "artifact")])
        if not file.is_file():
            continue
        relative = file.relative_to(folder).as_posix()
        role = (roles or {}).get(relative) or known.get(relative) or _role(relative)
        assets.append({"path": relative, "sha256": sha256_file(file),
                       "size": file.stat().st_size, "role": role})
    data["assets"] = assets
    data.pop("revision", None)
    staged = parse(data, "seal", None, check_files=False, verify=False)
    data["revision"] = revision_of(staged.body())
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return data


def _role(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower()
    name = PurePosixPath(path).name.upper()
    if name.startswith(("LICENSE", "COPYING", "THIRD_PARTY")):
        return "license"
    return {".json": "definition", ".urdf": "urdf", ".xacro": "xacro", ".stl": "mesh",
            ".dae": "mesh", ".obj": "mesh", ".glb": "mesh", ".png": "texture",
            ".jpg": "texture", ".md": "document"}.get(suffix, "other")


__all__ = ["Asset", "Component", "ComponentError", "MANIFEST", "SCHEMA", "UNVERSIONED",
           "VERSION", "check_assets", "normal_id", "parse", "problem", "revision_of", "seal",
           "split_id"]
