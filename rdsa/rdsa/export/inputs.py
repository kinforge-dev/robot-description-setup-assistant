"""What an exporter reads (#472): the resolved model, the manifest of its staged assets, its
material colours and, only where a target needs it, the URDF it was resolved from.

Simulator writers (MJCF, USD, SDF, Webots) take ``ExportInputs`` and never parse a source
document for what the model already says. ``staged()`` makes them: it serializes the portable
bundle of the source into a private scratch folder, so only files whose terms allow it are
copied, maps every original address to its owner, digest, terms, scale and staged path, and
checks each staged copy against that map before a writer sees it.

Source-only fields, and why they stay:

- ``materials``: the colours of named URDF materials. The resolved model keeps the material
  name of each visual, not its rgba, so they are read from the source once, here.
- ``reference_urdf``: written beside a simulator model as ``reference/<name>.urdf``, so the
  pose check can compare the export against an independent reading of the source. A synthetic
  model has none, and its export says so (``reference`` is null in its manifest).

The ROS package, URDF, Xacro and URDF bundle targets still emit the source document itself:
that is their format.
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import ResolvedModel


@dataclass(frozen=True)
class AssetRef:
    """One original asset and its staged copy."""

    address: str  # as the source names it, such as package://ur_description/meshes/base.dae
    role: str  # visual, collision or texture
    owners: tuple[str, ...]  # the links, or the DAE files that name a texture
    source: str  # the package that owns it, or "local" for a part of the user's own
    sha256: str | None  # of the original bytes, as the bundle read them
    staged: str | None  # its path in the staged folder, relative to <name>/
    terms: tuple[str, ...] = ()  # the license files of its owner that go with the copy
    scale: str | None = None
    dae_unit_m: float | None = None


@dataclass(frozen=True)
class ExportInputs:
    """Everything a simulator writer needs, typed."""

    name: str
    model: ResolvedModel  # mesh addresses replaced by their staged paths
    folder: Path  # the staged assets, read-only for writers; gone after staged() returns
    assets: tuple[AssetRef, ...] = ()
    materials: Mapping[str, tuple[float, ...]] = field(default_factory=dict)
    reference_urdf: str | None = None
    licenses: Path | None = None  # the license texts that go with the copies


def colors_of(urdf: str) -> dict[str, tuple[float, ...]]:
    """The rgba of each named material of a URDF."""
    found: dict[str, tuple[float, ...]] = {}
    for material in ET.fromstring(urdf).iter("material"):
        color = material.find("color")
        name, rgba = material.get("name"), color.get("rgba") if color is not None else None
        if name and rgba:
            found[name] = tuple(float(v) for v in rgba.split())
    return found


def relocated(model: ResolvedModel, paths: Mapping[str, str]) -> ResolvedModel:
    """The model with each mesh address replaced by its staged path."""
    links = []
    for link in model.links:
        geometry = tuple(g.model_copy(update={"uri": paths.get(g.uri, g.uri)}) if g.uri else g
                         for g in link.geometry)
        links.append(link.model_copy(update={"geometry": geometry}))
    return model.model_copy(update={"links": tuple(links)})


def _owner(address: str) -> str:
    from rdsa.local.parts import PREFIX

    if address.startswith(PREFIX):
        return "local"
    if address.startswith("package://"):
        return address[len("package://"):].split("/", 1)[0]
    return address.split(":", 1)[0] if ":" in address else "file"


def check_staged(folder: Path, assets: tuple[AssetRef, ...]) -> list[Diagnostic]:
    """ASSET_STAGED_CHANGED for each staged copy that is not the bytes its manifest names:
    the diagnostic names the original address and its owner, so a changed copy of one of two
    meshes called meshes/base.stl points at the right package."""
    found = []
    for asset in assets:
        if asset.staged is None or asset.sha256 is None:
            continue
        path = folder / asset.staged
        observed = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        if observed != asset.sha256:
            found.append(Diagnostic(
                code="ASSET_STAGED_CHANGED", category="internal", entity=asset.address,
                role=asset.role, path=asset.staged, expected=asset.sha256, observed=observed,
                message=f"the staged copy of {asset.address} ({asset.source}) is not the file "
                        "that was read; nothing was published",
                next_action="Export again; if it repeats, report it."))
    return found


def synthetic(model: ResolvedModel, folder: Path, name: str | None = None) -> ExportInputs:
    """The inputs of a model that has no source document, such as one built in code: it can
    be exported when it names no mesh, since there is nothing to stage. A mesh it names gives
    TARGET_ASSETS_UNAVAILABLE, with each address."""
    meshes = sorted({g.uri for link in model.links for g in link.geometry if g.uri})
    if meshes:
        raise DiagnosticError([Diagnostic(
            code="TARGET_ASSETS_UNAVAILABLE", category="input", entity=address,
            message="the model names this mesh but has no source that supplies its bytes",
            next_action="Resolve the model from an AssemblySpec, so that its meshes are "
                        "staged, or use primitive geometry.") for address in meshes])
    return ExportInputs(name=name or model.name, model=model, folder=folder)


@contextmanager
def staged(source: Any, model: ResolvedModel, name: str, what: str
           ) -> Iterator[ExportInputs]:
    """The inputs of an export from its source (rdsa.service.Model or a mixed source), staged
    in a scratch folder that is removed afterwards. Without a source, a synthetic model's."""
    from rdsa.export.portable import portable_bundle

    with tempfile.TemporaryDirectory(prefix="rdsa-bundle-") as scratch:
        if source is None or not hasattr(source, "urdf"):
            empty = Path(scratch) / "b" / name
            empty.mkdir(parents=True)
            yield synthetic(model, empty, name)
            return
        where = {key: getattr(source, key) for key in ("resolve", "licenses")
                 if callable(getattr(source, key, None))}  # a model with parts of your own
        bundle = portable_bundle(source.urdf, name, revision=getattr(source, "revision", None),
                                 **where)
        if not bundle.complete:
            raise DiagnosticError(list(bundle.diagnostics) or [Diagnostic(
                code="ASSET_NOT_REDISTRIBUTABLE", category="policy",
                message=f"the bundle is not complete, so neither is {what}",
                next_action="Export urdf_bundle with allow_incomplete to see which files.")])
        folder = bundle.write(Path(scratch) / "b")
        assets = tuple(AssetRef(
            address=a.address, role=a.role, owners=tuple(a.owners), source=_owner(a.address),
            sha256=a.sha256, staged=a.path, terms=_terms(bundle, a), scale=a.scale,
            dae_unit_m=a.dae_unit_m) for a in bundle.assets)
        changed = check_staged(folder, assets)
        if changed:
            raise DiagnosticError(changed)
        paths = {a.address: a.staged for a in assets if a.staged}
        licenses = folder / "licenses"
        urdf = (folder / f"{name}.urdf").read_text(encoding="utf-8")  # with staged paths
        yield ExportInputs(
            name=name, model=relocated(model, paths), folder=folder, assets=assets,
            materials=colors_of(urdf), reference_urdf=urdf,
            licenses=licenses if licenses.is_dir() else None)


def _terms(bundle: Any, asset: Any) -> tuple[str, ...]:
    if asset.path is None:
        return ()
    prefix = f"{bundle.name}/licenses/{_owner(asset.address)}/"
    return tuple(sorted(p[len(bundle.name) + 1:] for p in bundle.files if p.startswith(prefix)))


def copy_licenses(inputs: ExportInputs, out: Path) -> None:
    if inputs.licenses is not None:
        shutil.copytree(inputs.licenses, out / "licenses")
