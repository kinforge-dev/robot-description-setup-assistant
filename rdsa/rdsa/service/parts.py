"""Searching and describing catalog parts for agents (#241), without any transport.

Unknown data sheet values are ``None`` here, never the catalog's zero: an unknown payload is in
no range, and an empty search says which constraint emptied it instead of dropping one. Pages
are cut from one stable order and carry the catalog revision, so a page of another catalog is
refused rather than mixed in.
"""
from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.catalog import Filter, Part
from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.contracts.model import Joint, Quantity, Trace

Kind = Literal["arm", "end_effector", "base"]
PAGE = 20
MAX_PAGE = 100


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


def _error(code: str, message: str, **extra: Any) -> DiagnosticError:
    return DiagnosticError([Diagnostic(code=code, message=message, **extra)])


def catalog_revision(parts: list[Part]) -> str:
    """Changes when any part's id, files, macro or data sheet value changes."""
    rows = sorted(json.dumps({k: v for k, v in asdict(p).items() if k != "image"},
                             sort_keys=True, default=str) for p in parts)
    return "sha256:" + hashlib.sha256("\n".join(rows).encode()).hexdigest()[:16]


# search_parts ----------------------------------------------------------------------------------

class PartQuery(Model):
    type: Kind | None = Field(default=None, description="arm, end_effector or base")
    brand: str | None = Field(default=None, description="Brand id, such as ur or fanuc")
    min_rated_payload_kg: float | None = Field(
        default=None, ge=0, description="The rated payload of the part itself (an arm's at "
        "its flange, a gripper's grip). Not the mass of a workpiece: see check_payload.")
    max_rated_payload_kg: float | None = Field(default=None, ge=0)
    min_reach_mm: float | None = Field(default=None, ge=0)
    max_reach_mm: float | None = Field(default=None, ge=0)
    axes: int | None = Field(default=None, ge=0, le=12)
    collaborative: bool | None = Field(default=None, description="true: only collaborative")
    text: str = Field(default="", max_length=200,
                      description="Words in the name, id, brand or description")
    sort: Literal["catalog", "rated_payload", "reach"] = Field(
        default="catalog", description="catalog: by kind, brand and model. rated_payload and "
        "reach: largest first, then catalog order")
    page_size: int = Field(default=PAGE, ge=1, le=MAX_PAGE)
    cursor: str | None = Field(default=None, description="next_cursor of the previous page")
    catalog_revision: str | None = Field(
        default=None, description="The revision you saw; a changed catalog is refused")

    def filter(self) -> Filter:
        return Filter(type=self.type, category=self.brand, min_payload=self.min_rated_payload_kg,
                      max_payload=self.max_rated_payload_kg, min_reach=self.min_reach_mm,
                      max_reach=self.max_reach_mm, degrees_of_freedom=self.axes,
                      collaborative_only=self.collaborative or None, search_text=self.text,
                      sort_by="payload" if self.sort == "rated_payload" else
                      "reach" if self.sort == "reach" else None)

    def constraints(self) -> dict[str, Any]:
        """The fields that narrow the search, without paging."""
        return self.model_dump(exclude_none=True, exclude_defaults=True,
                               exclude={"page_size", "cursor", "catalog_revision", "sort"})


class PartSummary(Model):
    id: str
    name: str
    brand: str
    type: Kind
    package: str
    available: bool | None = Field(description="Its package is installed here; None: unknown")
    rated_payload_kg: float | None
    reach_mm: float | None
    mass_kg: float | None
    axes: int | None
    collaborative: bool
    matched: dict[str, float | int | bool | str] = Field(
        description="The value of each constraint it met")


class Rejections(Model):
    """How many parts of the wanted kind each constraint removed; a part counts once, for the
    first constraint it fails. ``unknown``: the part has no such value."""

    by_constraint: dict[str, int]
    unknown: dict[str, int]
    not_installed: int = Field(description="Parts that match, in packages not installed here")


class SearchResult(Model):
    catalog_revision: str
    total: int
    items: list[PartSummary]
    next_cursor: str | None
    rejected: Rejections


def _value(number: float) -> float | None:
    return number or None  # the catalog writes zero for "not known"


def _summary(part: Part, query: PartQuery, available: bool | None) -> PartSummary:
    s = part.specifications
    matched: dict[str, float | int | bool | str] = {}
    for name, value in (("min_rated_payload_kg", s.payload_kg),
                        ("max_rated_payload_kg", s.payload_kg),
                        ("min_reach_mm", s.reach_mm), ("max_reach_mm", s.reach_mm),
                        ("axes", s.axes), ("collaborative", s.collaborative),
                        ("brand", part.brand), ("type", part.type)):
        if getattr(query, name) not in (None, False):
            matched[name] = value
    return PartSummary(
        id=part.id, name=part.name, brand=part.brand, type=part.type,  # type: ignore[arg-type]
        package=part.package, available=available, rated_payload_kg=_value(s.payload_kg),
        reach_mm=_value(s.reach_mm), mass_kg=_value(s.weight_kg), axes=s.axes or None,
        collaborative=s.collaborative, matched=matched)


CHECKS: list[tuple[str, str | None, Callable[[Part], float | int | bool | str]]] = [
    ("type", None, lambda p: p.type),
    ("brand", None, lambda p: p.brand),
    ("min_rated_payload_kg", "rated_payload_kg", lambda p: p.specifications.payload_kg),
    ("max_rated_payload_kg", "rated_payload_kg", lambda p: p.specifications.payload_kg),
    ("min_reach_mm", "reach_mm", lambda p: p.specifications.reach_mm),
    ("max_reach_mm", "reach_mm", lambda p: p.specifications.reach_mm),
    ("axes", "axes", lambda p: p.specifications.axes),
    ("collaborative", None, lambda p: p.specifications.collaborative),
    ("text", None, lambda p: p.name),
]


def _first_failure(part: Part, query: PartQuery) -> tuple[str, bool] | None:
    """The first constraint the part fails, and whether because its value is unknown."""
    for name, field, read in CHECKS:
        if name not in query.constraints():
            continue
        alone = PartQuery(**{name: getattr(query, name)})
        if not alone.filter().matches(part):
            return name, field is not None and not read(part)
    return None


def _cursor(revision: str, query: PartQuery, offset: int) -> str:
    key = hashlib.sha256(json.dumps([query.constraints(), query.sort], sort_keys=True)
                         .encode()).hexdigest()[:12]
    raw = json.dumps({"r": revision, "q": key, "o": offset}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _offset(revision: str, query: PartQuery) -> int:
    if not query.cursor:
        return 0
    try:
        text = base64.urlsafe_b64decode(query.cursor + "=" * (-len(query.cursor) % 4))
        data = json.loads(text)
        offset = int(data["o"])
        same = _cursor(data["r"], query, offset) == query.cursor
    except (ValueError, KeyError, TypeError) as error:
        raise _error("ARGUMENT_INVALID", "the cursor is not one this server gave", path="cursor",
                     next_action="Leave cursor out to start at the first page.") from error
    if data["r"] != revision:
        raise _error("PART_CATALOG_CHANGED", "the catalog changed since the first page",
                     path="cursor", expected=data["r"], observed=revision,
                     next_action="Search again from the first page.")
    if not same:
        raise _error("ARGUMENT_INVALID", "the cursor belongs to another search", path="cursor",
                     next_action="Repeat the constraints of the first page, or leave cursor "
                                 "out.")
    return offset


def search(catalog: Any, query: PartQuery, revision: str,
           installed: Callable[[str], bool | None], unavailable: list[Part] | None = None
           ) -> tuple[SearchResult, list[Diagnostic]]:
    if query.catalog_revision and query.catalog_revision != revision:
        raise _error("PART_CATALOG_CHANGED", "the catalog is not the revision you saw",
                     path="catalog_revision", expected=query.catalog_revision,
                     observed=revision,
                     next_action="Search again; ids and values may have changed.")
    for low, high in (("min_rated_payload_kg", "max_rated_payload_kg"),
                      ("min_reach_mm", "max_reach_mm")):
        lo, hi = getattr(query, low), getattr(query, high)
        if lo is not None and hi is not None and lo > hi:
            raise _error("ARGUMENT_INVALID", f"{low} is above {high}", path=low,
                         observed=lo, expected=f"<= {hi}")
    offset = _offset(revision, query)
    wanted = query.filter()
    found = catalog.find(wanted)
    rejected: dict[str, int] = {}
    unknown: dict[str, int] = {}
    for part in catalog.parts:
        if query.type not in (None, part.type) or part in found:
            continue
        failure = _first_failure(part, query)
        if failure:
            rejected[failure[0]] = rejected.get(failure[0], 0) + 1
            if failure[1]:
                unknown[failure[0]] = unknown.get(failure[0], 0) + 1
    elsewhere = [p for p in unavailable or [] if wanted.matches(p)]
    page = found[offset:offset + query.page_size]
    end = offset + len(page)
    result = SearchResult(
        catalog_revision=revision, total=len(found),
        items=[_summary(p, query, installed(p.package)) for p in page],
        next_cursor=_cursor(revision, query, end) if end < len(found) else None,
        rejected=Rejections(by_constraint=rejected, unknown=unknown,
                            not_installed=len(elsewhere)))
    notes: list[Diagnostic] = []
    if not found:
        notes.append(_no_match(catalog, query, elsewhere))
    return result, notes


def _no_match(catalog: Any, query: PartQuery, elsewhere: list[Part]) -> Diagnostic:
    """What to change, worked out and offered, never done: the search is not broadened."""
    options = []
    for name in query.constraints():
        if name == "type":
            continue
        looser = query.model_copy(update={name: PartQuery.model_fields[name].default})
        count = len(catalog.find(looser.filter()))
        if count:
            options.append((count, name))
    options.sort(key=lambda item: (-item[0], item[1]))
    hints = [f"without {name}: {count} parts" for count, name in options[:3]]
    brands = {p.brand for p in catalog.parts}
    if query.brand and query.brand not in brands:
        hints.insert(0, f"brand {query.brand} is not a brand id here; ids: "
                     f"{', '.join(sorted(brands))}")
    if elsewhere:
        packages = sorted({p.package for p in elsewhere})
        hints.append(f"{len(elsewhere)} parts in packages not installed here match: "
                     f"{', '.join(packages)}")
    return Diagnostic(
        code="PART_NO_MATCH", severity="info",
        message="no part meets every constraint; none was dropped",
        observed=query.constraints() and json.dumps(query.constraints(), sort_keys=True),
        next_action=("Ask the user which constraint may change: " + "; ".join(hints) + "."
                     if hints else "No constraint alone explains it; a part can also be "
                     "imported from a local URDF."))


# describe_part ----------------------------------------------------------------------------------

class DescribeQuery(Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$", max_length=100)
    catalog_revision: str | None = Field(
        default=None, description="The revision you saw; a changed catalog is refused")
    expand: bool = Field(default=True, description="Read joints, frames and meshes from the "
                         "part's own description (needs ROS and its package)")


class NamedFrame(Model):
    name: Literal["mount", "flange", "tcp"]
    link: str | None = Field(description="Link of the part's description; None: not one")
    xyz_m: tuple[float, float, float] | None = None
    rpy_rad: tuple[float, float, float] | None = None
    relative_to: str | None = None
    convention: str
    trace: Trace


class Source(Model):
    package: str
    repository: str | None
    commit: str | None
    license: str | None
    modified: bool | None = Field(default=None, description="Has edits in no commit")


class MeshDependency(Model):
    uri: str
    sha256: str | None = Field(description="None: the file could not be read here")


class Description(Model):
    id: str
    name: str
    brand: str
    type: Kind
    description: str
    catalog_revision: str
    available: bool | None
    specifications: dict[str, Quantity]
    frames: list[NamedFrame]
    source: Source
    joints: list[Joint] | None = Field(description="None: the description was not expanded")
    links: int | None
    meshes: list[MeshDependency] | None
    model_revision: str | None
    unavailable: list[str] = Field(description="Fields that could not be filled, and why")


def _specifications(part: Part) -> dict[str, Quantity]:
    s = part.specifications
    sheet = Trace(provenance="sourced", confidence="datasheet",
                  source=f"catalog.yaml of {part.package}")
    unknown = Trace(provenance="unknown", note="not in the catalog")
    rows: list[tuple[str, float, str, str | None]] = [
        ("rated_payload_kg", s.payload_kg, "kg",
         "what the part may carry or hold, not including itself"),
        ("mass_kg", s.weight_kg, "kg", "of the part itself"),
    ]
    if part.type == "arm":
        rows += [("reach_mm", s.reach_mm, "mm", None), ("axes", s.axes, "1", None),
                 ("repeatability_mm", s.repeatability_mm, "mm", None)]
    out = {}
    for key, value, unit, note in rows:
        trace = sheet.model_copy(update={"note": note}) if value else unknown
        out[key] = Quantity(value=value or None, unit=unit, trace=trace)
    return out


# What each named frame of a part means. describe_part and the guidance index (#325) both read it.
FRAME_CONVENTIONS: dict[str, str] = {
    "mount": "The part's origin, where it sits on its parent's flange.",
    "flange": "Where the next part goes; z out of the flange after rpy_rad.",
    "tcp": "Nominal tool point from the catalog, such as between closed fingertips; not "
           "calibrated. Measure it before precise work.",
}


def _frames(part: Part) -> list[NamedFrame]:
    catalog = Trace(provenance="sourced", confidence="nominal",
                    source=f"catalog.yaml of {part.package}")
    frames = [NamedFrame(name="mount", link=part.root or None, xyz_m=(0.0, 0.0, 0.0),
                         rpy_rad=(0.0, 0.0, 0.0), relative_to="mount",
                         convention=FRAME_CONVENTIONS["mount"],
                         trace=catalog)]
    if part.flange:
        rpy = tuple(float(v) for v in part.flange_rpy.split())
        frames.append(NamedFrame(
            name="flange", link=part.flange, rpy_rad=rpy, relative_to=part.flange,  # type: ignore[arg-type]
            convention=FRAME_CONVENTIONS["flange"],
            trace=catalog))
    if part.tcp:
        xyz = tuple(float(v) for v in part.tcp.split())
        frames.append(NamedFrame(
            name="tcp", link=f"{part.id}_tcp", xyz_m=xyz, rpy_rad=(0.0, 0.0, 0.0),  # type: ignore[arg-type]
            relative_to="mount",
            convention=FRAME_CONVENTIONS["tcp"],
            trace=catalog))
    return frames


def describe(service: Any, query: DescribeQuery, revision: str,
             installed: Callable[[str], bool | None],
             unavailable: list[Part] | None = None) -> tuple[Description, list[Diagnostic]]:
    if query.catalog_revision and query.catalog_revision != revision:
        raise _error("PART_CATALOG_CHANGED", "the catalog is not the revision you saw",
                     path="catalog_revision", expected=query.catalog_revision,
                     observed=revision, next_action="Search again; ids may have changed.")
    part = service.catalog.get(query.id)
    if part is None:
        missing = next((p for p in unavailable or [] if p.id == query.id), None)
        if missing is not None:
            raise _error("RUNTIME_PACKAGE_UNAVAILABLE",
                         f"{query.id} is in the catalog of {missing.package}, which is not "
                         "installed here", entity=query.id, observed=missing.package,
                         next_action=f"Install and source {missing.package}, then ask again.")
        raise _error("PART_NOT_FOUND", f"there is no part {query.id}", entity=query.id,
                     path="id", next_action="Search the catalog with search_parts for its id.")
    notes: list[Diagnostic] = []
    gaps = [f"specifications.{k}: not in the catalog"
            for k, q in _specifications(part).items() if q.value is None]
    found = service.sources(part.package) if service.sources else None
    license = service.licenses(part.package) if service.licenses else None
    source = Source(package=part.package,
                    repository=getattr(found, "repository", None) or part.repository or None,
                    commit=getattr(found, "commit", None) or None, license=license,
                    modified=getattr(found, "changed", None))
    if source.commit is None:
        gaps.append("source.commit: the package's source is not known here")
    if source.modified:
        notes.append(Diagnostic(
            code="PART_SOURCE_MODIFIED", severity="warning", entity=part.package,
            message=f"{part.package} has edits that are in no commit",
            next_action="Its files may not match the commit; commit or note them."))
    joints = meshes = links = model_revision = None
    if not query.expand:
        gaps.append("joints, links, meshes: not expanded (expand was false)")
    else:
        try:
            joints, links, meshes, model_revision = _expanded(service, part)
        except DiagnosticError as error:
            first = error.diagnostics[0]
            gaps.append(f"joints, links, meshes: {first.code}: {first.message}")
            notes.append(first.model_copy(update={"severity": "warning"}))
    return Description(
        id=part.id, name=part.name, brand=part.brand, type=part.type,  # type: ignore[arg-type]
        description=part.description, catalog_revision=revision,
        available=installed(part.package), specifications=_specifications(part),
        frames=_frames(part), source=source, joints=joints, links=links, meshes=meshes,
        model_revision=model_revision, unavailable=gaps), notes


def _expanded(service: Any, part: Part
              ) -> tuple[list[Joint], int, list[MeshDependency], str | None]:
    from rdsa.resolve import fresh_digests, model_revision, read_urdf

    urdf = service.urdf(service.assembly({part.type: part.id}))
    try:
        digests = fresh_digests(urdf)
    except ImportError:  # no ROS to find package:// files: each mesh is unread, and says so
        import xml.etree.ElementTree as ET

        digests = {m.get("filename") or "": None for m in ET.fromstring(urdf).iter("mesh")}
    source = f"{part.package} (xacro of {part.xacro})"
    trace = Trace(provenance="sourced", confidence="unqualified", source=source)
    read = read_urdf(urdf, name=part.id, digests=digests, joint_trace=lambda _n: trace)
    meshes = sorted({g.uri for link in read.links for g in link.geometry
                     if g.shape == "mesh" and g.uri})
    return (list(read.joints), len(read.links),
            [MeshDependency(uri=uri, sha256=digests.get(uri)) for uri in meshes],
            model_revision(urdf, digests))
