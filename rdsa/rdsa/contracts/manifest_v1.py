"""Between AssemblySpec and ``assembly.json`` version 1 (#234).

Version 1 lists parts from the floor up. Each part sits on the flange of the part below it (the
first in ``world``), moved by ``offset`` (x, y, z in mm, roll and pitch in degrees) and turned by
``turn_degrees`` about z. Together they are one URDF origin: xyz = offset[:3] / 1000 and
rpy = (roll, pitch, turn) in radians. The turn is the yaw, used exactly once.

A manifest describes a result, so it may lack what is needed to make it again: the files of a
part of the user's own, a placement a program left out, the source of a package. The importer
keeps the manifest as it was read, gives the request it can recover, and names what is missing.
It never invents a pin, a zero offset or the frames of a part it has not seen.

The browser has the same in frontend/src/assemblySpec.ts; frontend/src/__tests__/
specCases.json keeps the two the same.
"""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Literal

from .diagnostics import Contract, Diagnostic
from .spec import (
    FLANGE,
    SCHEMA,
    VERSION,
    AssemblySpec,
    CatalogSource,
    Transform,
    validate,
)

ORDER = ("base", "arm", "end_effector")  # as rdsa.assembly.ORDER
REACH_MM = 10_000  # as rdsa.assembly.REACH_MM


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def _degrees(value: float) -> float:
    """From -180 up to 180, as assembly.json and the page have it, and never -0."""
    return ((value + 180) % 360 - 180) + 0.0


def transform_from_v1(turn_degrees: float, offset: list[float] | tuple[float, ...]
                      ) -> Transform:
    """The placement of one part of assembly.json v1, in metres and radians."""
    x, y, z, roll, pitch = offset
    return Transform(translation_m=(x / 1000, y / 1000, z / 1000),
                     rpy_rad=(math.radians(roll), math.radians(pitch),
                              math.radians(turn_degrees)))


def v1_from_transform(transform: Transform) -> tuple[float, list[float]]:
    """turn_degrees and offset, as assembly.json v1 and rdsa.assembly.Assembly.of keep them."""
    roll, pitch, yaw = transform.rpy()
    x, y, z = (v * 1000 + 0.0 for v in transform.translation_m)
    return _degrees(math.degrees(yaw)), [x, y, z, _degrees(math.degrees(roll)),
                                          _degrees(math.degrees(pitch))]


class ManifestImport(Contract):
    """What an assembly.json says about the request that made it."""

    status: Literal["complete", "partial", "rejected"]
    # complete: a valid AssemblySpec. partial: the same shape, with null where an input is
    # missing; not valid until the missing inputs are given. rejected: None.
    spec: dict[str, Any] | None
    model_revision: str | None  # the manifest's revision: of a model, not of a source
    missing: tuple[Diagnostic, ...] = ()  # inputs needed to make the assembly again
    notes: tuple[Diagnostic, ...] = ()  # facts that stay unknown, such as an unpinned source
    source_record: dict[str, Any]  # the manifest, as it was read


def import_manifest_v1(manifest: Mapping[str, Any]) -> ManifestImport:
    record = dict(manifest) if isinstance(manifest, Mapping) else {}

    def rejected(code: str, message: str, path: str | None = None, **extra: Any
                 ) -> ManifestImport:
        return ManifestImport(status="rejected", spec=None, model_revision=None,
                              missing=(Diagnostic(code=code, message=message, path=path,
                                                  **extra),),
                              source_record=record)

    if not isinstance(manifest, Mapping):
        return rejected("MANIFEST_INVALID", "assembly.json is a JSON object")
    if manifest.get("version") != 1:
        return rejected("MANIFEST_UNSUPPORTED_VERSION", "this importer reads version 1",
                        "version", expected=1, observed=_plain(manifest.get("version")),
                        next_action="Use an RDSA that reads this version.")
    parts = manifest.get("parts")
    if not isinstance(parts, list) or not parts:
        return rejected("MANIFEST_INVALID", "parts is a list of at least one part", "parts")
    packages = manifest.get("packages") or {}
    if not isinstance(packages, Mapping):
        return rejected("MANIFEST_INVALID", "packages is an object", "packages")
    revision = manifest.get("revision")
    if revision is not None and not isinstance(revision, str):
        return rejected("MANIFEST_INVALID", "revision is text or null", "revision")

    missing: list[Diagnostic] = []
    notes: list[Diagnostic] = []
    instances: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, part in enumerate(parts):
        where = f"parts[{i}]"
        if not isinstance(part, Mapping):
            return rejected("MANIFEST_INVALID", "a part is an object", where)
        kind, part_id = part.get("type"), part.get("id")
        if kind not in ORDER or not isinstance(part_id, str) or not part_id:
            return rejected("MANIFEST_INVALID", "a part has a type (arm, end_effector or "
                            "base) and an id", where)
        if instances and ORDER.index(kind) <= ORDER.index(instances[-1]["_type"]):
            return rejected("MANIFEST_INVALID", "parts run from the floor up, one of each "
                            "kind", f"{where}.type", observed=kind)
        instance_id = part_id if _id(part_id) and part_id not in seen else kind
        seen.add(instance_id)
        instance: dict[str, Any] = {
            "_type": kind,
            "id": instance_id,
            "parent": ({"instance": instances[-1]["id"], "frame": FLANGE} if instances
                       else None),
        }
        # The placement. Every path writes both keys; one left out is not taken for zero.
        turn, offset = part.get("turn_degrees"), part.get("offset")
        if turn is None or offset is None:
            instance["transform"] = None
            missing.append(Diagnostic(
                code="MANIFEST_MISSING_TRANSFORM", path=where, entity=part_id,
                message=f"{part_id} has no {'turn_degrees' if turn is None else 'offset'}, "
                        "so where it sits is not known",
                next_action="Give the transform of this instance in its parent's frame."))
        elif not _number(turn) or not isinstance(offset, list) or len(offset) != 5 \
                or not all(map(_number, offset)):
            return rejected("MANIFEST_INVALID", "turn_degrees is a number and offset five "
                            "finite numbers", where)
        elif any(abs(v) > REACH_MM for v in offset[:3]):
            return rejected("MANIFEST_INVALID", f"an offset is at most {REACH_MM} mm",
                            f"{where}.offset", observed=offset[:3], unit="mm")
        else:
            instance["transform"] = transform_from_v1(turn, offset).model_dump(
                mode="json", exclude_none=True)
        if part.get("custom"):
            instance["source"] = {"kind": "local", "handle": None}
            missing.append(Diagnostic(
                code="MANIFEST_MISSING_CUSTOM_ASSET", path=where, entity=part_id,
                message=f"{part_id} is a part of the user's own; its files and frames are "
                        "not in assembly.json",
                next_action="Import the part's files (a URDF with meshes, or one mesh with "
                            "its unit, mount frame and mass) and give its handle (#249)."))
        else:
            package = part.get("package")
            source = packages.get(package) if isinstance(package, str) else None
            commit = source.get("commit") if isinstance(source, Mapping) else None
            instance["source"] = {"kind": "catalog", "part": part_id,
                                  **({"revision": commit} if isinstance(commit, str)
                                     and commit else {})}
            if not (isinstance(commit, str) and commit):
                notes.append(Diagnostic(
                    code="SOURCE_UNPINNED", severity="warning", path=where, entity=part_id,
                    message=f"assembly.json does not say which commit of "
                            f"{package or 'its package'} {part_id} came from",
                    next_action="Resolve against the installed catalog; the result names "
                                "the commit it used."))
        instances.append(instance)
    draft: dict[str, Any] = {"schema": SCHEMA, "version": VERSION,
             "instances": [{k: v for k, v in i.items() if not k.startswith("_")}
                           for i in instances]}
    if isinstance(manifest.get("id"), str) and _id(manifest["id"]):
        draft["id"] = manifest["id"]
    for instance in draft["instances"]:
        if instance["parent"] is None:
            del instance["parent"]
    if missing:
        return ManifestImport(status="partial", spec=draft, model_revision=revision,
                              missing=tuple(missing), notes=tuple(notes),
                              source_record=record)
    spec, problems = validate(draft)
    if spec is None:
        return ManifestImport(status="rejected", spec=None, model_revision=revision,
                              missing=tuple(problems), source_record=record)
    return ManifestImport(status="complete", spec=spec.dump(), model_revision=revision,
                          notes=tuple(notes), source_record=record)


def _id(text: str) -> bool:
    return text[:1].isascii() and text[:1].islower() and all(
        c.isascii() and (c.islower() or c.isdigit() or c == "_") for c in text)


def _plain(value: Any) -> Any:
    return value if isinstance(value, (str, int, float, bool)) or value is None else None


# To the current assembly ------------------------------------------------------------------


def catalog_chain(spec: AssemblySpec, catalog: Any) -> tuple[list[Any], dict[str, float],
                                                             dict[str, tuple[float, ...]],
                                                             list[Diagnostic]]:
    """The catalog parts floor up, with turns and offsets by part id, as
    rdsa.assembly.Assembly.of takes them. The rules of the current catalog hold until the
    workcell extension (#263): one chain from world, one part of each kind, base, arm and
    end-effector in that order, each on the flange of the one below."""
    found: list[Diagnostic] = []
    by_parent: dict[str | None, list[int]] = {}
    for i, instance in enumerate(spec.instances):
        by_parent.setdefault(instance.parent.instance if instance.parent else None,
                             []).append(i)
        if not isinstance(instance.source, CatalogSource):
            found.append(Diagnostic(
                code="LOCAL_PART_NEEDS_BROWSER", path=f"instances[{i}].source", entity=instance.id,
                message="a part of your own is joined in the browser, not by this service yet",
                next_action="Use catalog parts here, or import the part locally (#249)."))
    for parent, children in by_parent.items():
        if len(children) > 1:
            found.append(Diagnostic(
                code="SPEC_UNSUPPORTED_COMBINATION", path=f"instances[{children[1]}].parent",
                entity=parent or "world",
                message=f"{parent or 'world'} carries more than one instance; that needs a "
                        "workcell (#263)",
                next_action="Keep one chain: base, arm, end-effector."))
    if found:
        return [], {}, {}, found
    chain: list[int] = []
    here = by_parent.get(None, [])
    while here:
        chain.append(here[0])
        here = by_parent.get(spec.instances[here[0]].id, [])
    parts: list[Any] = []
    turns: dict[str, float] = {}
    offsets: dict[str, tuple[float, ...]] = {}
    for position, i in enumerate(chain):
        instance = spec.instances[i]
        part = catalog.get(instance.source.part)  # type: ignore[union-attr]
        if part is None:
            found.append(Diagnostic(
                code="PART_NOT_FOUND", path=f"instances[{i}].source.part",
                entity=instance.source.part,  # type: ignore[union-attr]
                message=f"the catalog has no part {instance.source.part}",  # type: ignore
                next_action="Search the catalog for a part, or import your own (#249)."))
            continue
        if instance.parent is not None and instance.parent.frame != FLANGE:
            found.append(Diagnostic(
                code="SPEC_UNSUPPORTED_COMBINATION", path=f"instances[{i}].parent.frame",
                entity=instance.id, expected=FLANGE, observed=instance.parent.frame,
                message="the catalog assembly puts each part on the flange of the one below",
                next_action="Attach to flange and express the rest in the transform."))
        if parts and part.type in [p.type for p in parts] or parts and \
                ORDER.index(part.type) < ORDER.index(parts[-1].type):
            found.append(Diagnostic(
                code="SPEC_UNSUPPORTED_COMBINATION", path=f"instances[{i}]",
                entity=instance.id, observed=[p.type for p in parts] + [part.type],
                message="the parts run base, arm, end-effector, one of each, from world up",
                next_action="Reorder the chain."))
        turn, offset = v1_from_transform(instance.transform)
        if any(abs(v) > REACH_MM for v in offset[:3]):
            found.append(Diagnostic(
                code="SPEC_OUT_OF_RANGE", path=f"instances[{i}].transform.translation_m",
                entity=instance.id, expected=REACH_MM / 1000,
                observed=list(instance.transform.translation_m), unit="m",
                message=f"a part is at most {REACH_MM / 1000:g} m from its frame"))
        parts.append(part)
        if turn:
            turns[part.id] = turn
        if any(offset):
            offsets[part.id] = tuple(offset)
        del position
    if len(parts) > 1 and "arm" not in [p.type for p in parts]:
        found.append(Diagnostic(code="SPEC_UNSUPPORTED_COMBINATION", path="instances",
                                message="an assembly of several parts needs an arm",
                                next_action="Add an arm."))
    return parts, turns, offsets, found


def manifest_parts_v1(spec: AssemblySpec, catalog: Any) -> tuple[list[dict[str, Any]],
                                                                 list[Diagnostic]]:
    """The "parts" that assembly.json v1 of this spec has, without package details."""
    parts, turns, offsets, found = catalog_chain(spec, catalog)
    if found:
        return [], found
    return [{"type": part.type, "id": part.id, "name": part.name, "custom": False,
             "turn_degrees": turns.get(part.id, 0),
             "offset": list(offsets.get(part.id, (0, 0, 0, 0, 0)))} for part in parts], []
