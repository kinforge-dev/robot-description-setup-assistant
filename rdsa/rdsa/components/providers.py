"""Where component releases come from: the catalog and local directories (#320).

A directory registry is a folder of ``<namespace>/<name>/<release>/component.json``. It is read,
never run, and its manifests and files are checked when read. The catalog is the namespace
``catalog``: each part is a component ``catalog/<part id>`` with no release of its own
(``unversioned``), identified by the digest of its catalog record, so that catalog ids keep
working as they are.

Each namespace belongs to one provider. Two providers that offer the same namespace are a
collision, reported with both, instead of one silently hiding the other.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Protocol

from rdsa.contracts.diagnostics import Diagnostic

from .manifest import MANIFEST, Component, ComponentError, parse, problem, revision_of
from .version import UNVERSIONED, newest_first

CATALOG = "catalog"


class Provider(Protocol):
    name: str

    def namespaces(self) -> set[str]: ...

    def releases(self, component: str) -> list[str]: ...

    def get(self, component: str, release: str) -> Component | None: ...

    def components(self) -> list[str]: ...


class DirectoryProvider:
    """Releases in a folder on this computer. ``name`` is what a lock records; the folder's
    path never is, so another computer can keep its copy elsewhere."""

    def __init__(self, name: str, root: Path) -> None:
        self.name = name
        self.root = Path(root)
        self.problems: list[Diagnostic] = []
        self._index: dict[str, dict[str, Path]] | None = None
        self._read: dict[tuple[str, str], Component | None] = {}
        self._withdrawn: dict[tuple[str, str], dict[str, Any]] | None = None

    def withdrawn(self, component: str, release: str) -> dict[str, Any] | None:
        """Why this release was withdrawn (#324), or None."""
        if self._withdrawn is None:
            from .compat import read_withdrawals

            try:
                self._withdrawn = read_withdrawals(self.root)
            except (OSError, ValueError, KeyError):
                self._withdrawn = {}
                self.problems.append(problem("COMPONENT_WITHDRAWALS_INVALID", f"the "
                                             f"withdrawals of {self.name} cannot be read",
                                             "artifact", entity=self.name))
        return self._withdrawn.get((component, release))

    def _scan(self) -> dict[str, dict[str, Path]]:
        if self._index is None:
            index: dict[str, dict[str, Path]] = {}
            if not self.root.is_dir():
                self.problems.append(problem(
                    "COMPONENT_REGISTRY_MISSING", f"the registry {self.name} has no folder "
                    "here", "environment", entity=self.name,
                    next_action="Point --registry at its folder on this computer."))
            else:
                for manifest in sorted(self.root.glob(f"*/*/*/{MANIFEST}")):
                    folder = manifest.parent
                    if any(p.is_symlink() for p in (folder, folder.parent, folder.parent.parent,
                                                    manifest)):
                        self.problems.append(problem(
                            "COMPONENT_ASSET_LINK", f"{folder.relative_to(self.root)} is a "
                            "link; a registry holds only its own folders", "artifact",
                            entity=self.name))
                        continue
                    namespace, name, release = folder.relative_to(self.root).parts
                    index.setdefault(f"{namespace}/{name}", {})[release] = folder
            self._index = index
        return self._index

    def namespaces(self) -> set[str]:
        return {c.split("/")[0] for c in self._scan()}

    def components(self) -> list[str]:
        return sorted(self._scan())

    def releases(self, component: str) -> list[str]:
        return newest_first(list(self._scan().get(component, {})))

    def get(self, component: str, release: str) -> Component | None:
        key = (component, release)
        if key not in self._read:
            folder = self._scan().get(component, {}).get(release)
            found = None
            if folder is not None:
                try:
                    data = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
                    found = parse(data, self.name, folder)
                except (OSError, ValueError) as error:
                    found = None
                    if isinstance(error, ComponentError):
                        self.problems.extend(error.diagnostics)
                    else:
                        self.problems.append(problem(
                            "COMPONENT_MANIFEST_INVALID", f"{component} {release}: "
                            f"{type(error).__name__}: {str(error)[:160]}", entity=component))
                if found is not None and (found.id != component or found.release != release):
                    self.problems.append(problem(
                        "COMPONENT_MANIFEST_MISPLACED", f"{component}/{release} holds the "
                        f"manifest of {found.id} {found.release}", "artifact",
                        entity=component, expected=f"{component} {release}",
                        observed=f"{found.id} {found.release}"))
                    found = None
            self._read[key] = found
        return self._read[key]


class CatalogProvider:
    """The parts of a Catalog as components catalog/<id>, unversioned."""

    def __init__(self, catalog: Any, name: str = CATALOG) -> None:
        self.name = name
        self.catalog = catalog
        self.problems: list[Diagnostic] = []
        self._parts = {f"{CATALOG}/{p.id}": p for p in catalog.parts}

    def namespaces(self) -> set[str]:
        return {CATALOG}

    def components(self) -> list[str]:
        return sorted(self._parts)

    def releases(self, component: str) -> list[str]:
        return [UNVERSIONED] if component in self._parts else []

    def get(self, component: str, release: str) -> Component | None:
        part = self._parts.get(component)
        if part is None or release != UNVERSIONED:
            return None
        record = json.dumps({k: v for k, v in asdict(part).items() if k != "image"},
                            sort_keys=True, default=str)
        frames = {"flange": part.flange}
        if part.root:
            frames["mount"] = part.root
        if part.tcp:
            frames["tcp"] = f"{part.id}_tcp"
        item = Component(
            namespace=CATALOG, name=part.id, release=UNVERSIONED, revision="",
            type=part.type, provider=self.name, frames=frames,
            units={"length": "m", "angle": "rad", "mass": "kg"},
            origins=({"kind": "ros-package", "package": part.package, "xacro": part.xacro,
                      "macro": part.macro, "repository": part.repository,
                      "record": "sha256:" + hashlib.sha256(record.encode()).hexdigest()},),
            redistribution={"policy": "unknown", "note": f"geometry comes from the ROS package "
                            f"{part.package} under its own license"},
            description=part.name)
        return replace(item, revision=revision_of(item.body()))


class Registry:
    """Providers together, each namespace owned by one of them."""

    def __init__(self, providers: Iterable[Provider]) -> None:
        self.providers = list(providers)
        self.owners: dict[str, list[str]] = {}
        for provider in self.providers:
            for namespace in sorted(provider.namespaces()):
                self.owners.setdefault(namespace, []).append(provider.name)
        names = [p.name for p in self.providers]
        self.collisions = [problem(
            "COMPONENT_NAMESPACE_COLLISION", f"the namespace {ns} is offered by "
            f"{' and '.join(owners)}; each namespace belongs to one provider", "input",
            entity=ns, observed=owners,
            next_action="Remove one of the providers, or rename the namespace in one of them.")
            for ns, owners in sorted(self.owners.items()) if len(owners) > 1]
        for ns, owners in self.owners.items():
            if ns == CATALOG and owners != [CATALOG] and len(owners) == 1:
                self.collisions.append(problem(
                    "COMPONENT_NAMESPACE_RESERVED", f"{owners[0]} offers the namespace "
                    "catalog, which belongs to the RDSA catalog", entity=ns, observed=owners))
        if len(set(names)) != len(names):
            self.collisions.append(problem(
                "COMPONENT_PROVIDER_DUPLICATE", "two providers have the same name",
                observed=names))

    def provider(self, component: str) -> Provider | None:
        owners = self.owners.get(component.split("/")[0], [])
        if len(owners) != 1:
            return None
        return next(p for p in self.providers if p.name == owners[0])

    def releases(self, component: str) -> list[str]:
        provider = self.provider(component)
        return provider.releases(component) if provider else []

    def get(self, component: str, release: str) -> Component | None:
        provider = self.provider(component)
        return provider.get(component, release) if provider else None

    def problems(self) -> list[Diagnostic]:
        found: list[Diagnostic] = list(self.collisions)
        for provider in self.providers:
            found += getattr(provider, "problems", [])
        unique: dict[str, Diagnostic] = {}
        for d in found:
            unique.setdefault(json.dumps(d.model_dump(mode="json"), sort_keys=True), d)
        return list(unique.values())

    def search(self, text: str = "", kind: str | None = None) -> list[Component]:
        """The newest readable release of each component whose id or description has text."""
        text = text.lower().strip()
        found = []
        for provider in self.providers:
            for component in provider.components():
                if self.provider(component) is not provider:
                    continue
                for release in provider.releases(component):
                    item = provider.get(component, release)
                    if item is None:
                        continue
                    if kind and item.type != kind:
                        break
                    if text and text not in item.id.lower() \
                            and text not in item.description.lower():
                        break
                    found.append(item)
                    break
        return sorted(found, key=lambda c: c.id)


def describe(component: Component) -> Mapping[str, Any]:
    return {"id": component.id, "release": component.release, "revision": component.revision,
            "type": component.type, "provider": component.provider,
            "interfaces": list(component.interfaces), "frames": dict(component.frames),
            "dependencies": dict(component.dependencies), "policy": component.policy,
            "description": component.description}
