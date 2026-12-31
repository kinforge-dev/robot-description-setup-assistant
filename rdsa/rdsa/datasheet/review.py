"""Engineering values from tables and datasheets, reviewed before they enter a model (#306).

A spreadsheet may give a motor torque, a datasheet a payload at a stated reach, and the engineer a
value they measured. Flattening all three into bare numbers loses what is needed to read them, so
each value enters as a *proposal* that keeps its component, property, original text and unit, the
SI value, where it was read (document digest, page or sheet and cell, a short quote), the
conditions it holds under, who or what extracted it and how it was qualified (typical, rated,
measured, ...). Nothing reaches a RobotDefinition until a person approves it, and nothing is
decided by the order of arrival: proposals that disagree are shown side by side, and an approval
must name every proposal it supersedes.

The review is a list of events (a document version, a proposal, a decision). Its state is a
replay of those events, so superseded and rejected values stay on record, and a project keeps the
events as append-only evidence (project.py). docs/datasheet-review.md explains the format.

Document interpretation is optional and never part of this module: a table import (importers.py)
or an agent reads the document on the engineer's machine and submits a proposal that carries the
document's digest, a locator and a quote, never the document itself.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field, ValidationError

from ..contracts import definition as rd
from ..contracts.diagnostics import Category, Contract, Diagnostic, DiagnosticError, Severity
from ..contracts.model import Confidence, Trace
from ..contracts.model import Provenance as TraceProvenance
from ..contracts.spec import ID_PATTERN, Spec

SCHEMA = "rdsa.datasheet-review"
PROPOSAL_SCHEMA = "rdsa.datasheet-proposal"
VERSION = "1.0"
MAJOR = 1
QUOTE_LIMIT = 500  # characters: enough to find the value again, too few to carry a document
NOTE_PREFIX = "datasheet-review:"  # how an applied Trace names its proposal
SHA256 = r"^[0-9a-f]{64}$"
# Two values of one slot agree if they are this close. Datasheets round, but deciding that two
# rounded values mean the same is the engineer's call, so this only absorbs float noise.
RELATIVE_TOLERANCE = 1e-9
ABSOLUTE_TOLERANCE = 1e-12

Qualifier = Literal["typical", "nominal", "rated", "maximum", "minimum", "measured",
                    "calculated", "unqualified"]
DocumentKind = Literal["table", "spreadsheet", "datasheet", "drawing", "measurement", "other"]
ExtractorKind = Literal["table", "structured", "agent", "person"]
Status = Literal["pending", "approved", "rejected", "superseded", "needs_reconfirmation"]
Action = Literal["approve", "reject", "reconfirm"]


def problem(code: str, message: str, *, severity: Severity = "error",
            category: Category = "input", **fields: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, severity=severity, category=category, **fields)


class DatasheetError(DiagnosticError):
    """A refused review operation. Nothing was recorded."""

    def __init__(self, code: str, message: str, **fields: Any) -> None:
        super().__init__([problem(code, message, **fields)])

    @property
    def code(self) -> str:
        return self.diagnostics[0].code


# Units ---------------------------------------------------------------------------------------

# The units of RobotDefinition (the same conversions), plus motor speeds in rpm and ratios.
UNITS: dict[str, dict[str, tuple[float, float]]] = {
    dimension: dict(table) for dimension, table in rd.UNITS.items()}
UNITS["angular_velocity"]["rpm"] = (2 * math.pi, 60)
UNITS["ratio"] = {"1": (1, 1)}
SI: dict[str, str] = dict(rd.SI) | {"ratio": "1"}
# A joint value whose kind depends on the joint type: read from its unit, checked against the
# joint when it is applied.
EITHER = {"position": ("angle", "length"), "joint_effort": ("torque", "force"),
          "joint_velocity": ("angular_velocity", "linear_velocity")}


def dimension_of(unit: str) -> str | None:
    return next((d for d, table in UNITS.items() if unit in table), None)


def to_si(value: float, unit: str) -> float:
    dimension = dimension_of(unit)
    if dimension is None:
        raise KeyError(unit)
    if unit in ("deg", "deg/s"):
        return math.radians(value)  # as RobotDefinition and spec.py convert degrees
    multiply, divide = UNITS[dimension][unit]
    return float(value) * multiply / divide


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def _text(value: float) -> str:
    return repr(int(value)) if float(value).is_integer() and abs(value) < 1e15 else repr(value)


# Properties ----------------------------------------------------------------------------------

ENTITY = r"[a-z][a-z0-9_]*"


@dataclass(frozen=True)
class Property:
    """A property a proposal can name. ``target`` is where an approved value goes: a field of the
    RobotDefinition, or the component's approved specifications, which RobotDefinition 1.0 has no
    field for. Motor data, transmission ratios, load curves and datasheet axis conventions are
    their own properties: nothing converts one into another or into a joint limit."""

    pattern: str
    kind: Literal["scalar", "ratio", "text", "curve"]
    dimension: str | tuple[str, str] | None
    target: Literal["definition", "specification"]
    description: str
    conditions: bool = False  # the value means little without the conditions it holds under

    def match(self, path: str) -> re.Match[str] | None:
        return re.fullmatch(self.pattern, path)


PROPERTIES: tuple[Property, ...] = (
    Property(rf"joints\.(?P<joint>{ENTITY})\.limit\.(?P<field>lower|upper)", "scalar",
             "position", "definition", "Joint position limit (rad or m by joint type)"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.limit\.(?P<field>effort)", "scalar",
             "joint_effort", "definition", "Joint effort limit (N m or N), joint side"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.limit\.(?P<field>velocity)", "scalar",
             "joint_velocity", "definition", "Joint velocity limit (rad/s or m/s), joint side"),
    Property(rf"links\.(?P<link>{ENTITY})\.inertial\.mass_kg", "scalar", "mass", "definition",
             "Mass of a link"),
    Property(r"specs\.payload", "scalar", "mass", "specification",
             "Payload, under stated conditions such as TCP offset or reach", conditions=True),
    Property(r"specs\.payload_curve", "curve", ("length", "mass"), "specification",
             "Load diagram: payload against offset, as points", conditions=True),
    Property(r"specs\.reach", "scalar", "length", "specification", "Reach"),
    Property(r"specs\.repeatability", "scalar", "length", "specification",
             "Pose repeatability", conditions=True),
    Property(r"specs\.mass", "scalar", "mass", "specification", "Mass of the whole component"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.motor\.(rated_torque|peak_torque)", "scalar",
             "torque", "specification", "Motor torque, motor side"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.motor\.(rated_speed|max_speed)", "scalar",
             "angular_velocity", "specification", "Motor speed, motor side"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.transmission\.ratio", "ratio", "ratio",
             "specification", "Transmission ratio, motor turns per joint turn"),
    Property(rf"joints\.(?P<joint>{ENTITY})\.datasheet_axis", "text", None, "specification",
             "How the datasheet names, signs and zeroes this axis"),
)


def find_property(path: str) -> tuple[Property, re.Match[str]] | None:
    for prop in PROPERTIES:
        found = prop.match(path)
        if found is not None:
            return prop, found
    return None


# The contract ------------------------------------------------------------------------------


class Document(Spec):
    """One version of a source document. A new digest under the same id is a new version."""

    id: str = Field(pattern=ID_PATTERN)
    kind: DocumentKind
    name: str = Field(min_length=1, max_length=200, description="A label, such as its title")
    sha256: str = Field(pattern=SHA256, description="Of the document's bytes, computed locally")
    pages: int | None = Field(default=None, ge=1)
    media_type: str | None = None
    license: str | None = None


class Locator(Spec):
    """Where in the document the value was read. Numbers count from 1."""

    document: str = Field(pattern=ID_PATTERN)
    sha256: str = Field(pattern=SHA256, description="The version that was read")
    page: int | None = Field(default=None, ge=1)
    sheet: str | None = None
    cell: str | None = Field(default=None, pattern=r"^[A-Z]{1,3}[1-9][0-9]*$")
    row: int | None = Field(default=None, ge=1)
    column: str | None = None
    quote: str | None = Field(default=None, max_length=QUOTE_LIMIT)

    def text(self) -> str:
        parts = [f"page {self.page}" if self.page else None,
                 f"sheet {self.sheet}" if self.sheet else None,
                 f"cell {self.cell}" if self.cell else None,
                 f"row {self.row}" if self.row and not self.cell else None]
        return ", ".join(p for p in parts if p) or "document"


class Extractor(Spec):
    kind: ExtractorKind
    name: str = Field(min_length=1, max_length=200)
    version: str | None = None


class Original(Spec):
    """The value as the document gives it."""

    value: Any
    unit: str | None = None
    text: str | None = Field(default=None, max_length=QUOTE_LIMIT)


class Condition(Spec):
    value: float | str
    unit: str | None = None  # SI, for a number
    original: str = ""


class Curve(Spec):
    x: tuple[float, ...]
    x_unit: str
    y: tuple[float, ...]
    y_unit: str


class Proposal(Spec):
    """A value someone read and wants to enter. Normalized: ``value`` is SI."""

    id: str
    component: str = Field(pattern=ID_PATTERN)
    property: str
    value: float | str | Curve
    unit: str | None = None
    original: Original
    qualifier: Qualifier = "unqualified"
    conditions: dict[str, Condition] = Field(default_factory=dict)
    locator: Locator
    extractor: Extractor
    checks: dict[str, Literal["pass", "fail", "unknown", "not_run"]] = Field(
        default_factory=dict, description="Such as locator: was the quote found on the page")
    note: str = Field(default="", max_length=QUOTE_LIMIT)


class Decision(Spec):
    proposal: str
    action: Action
    by: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=2000)
    supersedes: tuple[str, ...] = ()
    document_sha256: str = Field(pattern=SHA256, description="The version it was decided on")
    locator: Locator | None = Field(default=None, description="Of a reconfirmation")
    at: str | None = None


class Event(Contract):
    schema_: Literal["rdsa.datasheet-review"] = Field(default="rdsa.datasheet-review",
                                                     alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    type: Literal["document", "proposal", "decision"]
    document: Document | None = None
    proposal: Proposal | None = None
    decision: Decision | None = None

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass(frozen=True)
class Entry:
    """A proposal and where it stands."""

    proposal: Proposal
    status: Status
    decision: Decision | None
    conflicts: tuple[str, ...]


@dataclass(frozen=True)
class Review:
    """Every event so far, in order. Immutable: each operation returns a new Review."""

    events: tuple[Event, ...] = ()

    @property
    def sequence(self) -> int:
        """How many events; a decision can name it to refuse a review that moved on."""
        return len(self.events)

    def documents(self) -> dict[str, Document]:
        """The current version of each document."""
        return {e.document.id: e.document for e in self.events if e.document is not None}

    def versions(self, document_id: str) -> list[str]:
        return [e.document.sha256 for e in self.events
                if e.document is not None and e.document.id == document_id]

    def proposals(self) -> dict[str, Proposal]:
        return {e.proposal.id: e.proposal for e in self.events if e.proposal is not None}

    def decisions(self) -> list[Decision]:
        return [e.decision for e in self.events if e.decision is not None]

    def add(self, event: Event) -> Review:
        return Review(self.events + (event,))

    def dump(self) -> dict[str, Any]:
        return {"schema": SCHEMA, "version": VERSION,
                "events": [event.dump() for event in self.events]}


def load(data: Any) -> Review:
    """A review from its dump (or from a list of event dicts)."""
    events = data.get("events") if isinstance(data, Mapping) else data
    if isinstance(data, Mapping):
        _check_version(data.get("version"), "version")
    if not isinstance(events, list):
        raise DatasheetError("DATASHEET_INVALID", "a review is a list of events",
                             path="events")
    out = []
    for i, event in enumerate(events):
        if isinstance(event, Mapping):
            _check_version(event.get("version"), f"events[{i}].version")
        try:
            out.append(Event.model_validate(event))
        except ValidationError as error:
            raise DatasheetError("DATASHEET_INVALID", "an event of the review is not valid",
                                 path=f"events[{i}]",
                                 observed=error.errors(include_url=False)[0]["msg"]) from None
    return Review(tuple(out))


def _check_version(version: Any, path: str) -> None:
    if isinstance(version, str) and version.split(".")[0].isdigit() \
            and int(version.split(".")[0]) != MAJOR:
        raise DatasheetError("DATASHEET_UNSUPPORTED_VERSION", f"this reader takes {MAJOR}.x",
                             path=path, observed=version, expected=f"{MAJOR}.x")


# Normalizing what an extractor read ----------------------------------------------------------


def _quantity(value: Any, unit: Any, dimensions: tuple[str, ...], where: str
              ) -> tuple[float | None, str | None, Diagnostic | None]:
    """The SI value and SI unit of value in unit, which must be of one of dimensions."""
    if not _finite(value):
        code = "DATASHEET_VALUE_NOT_FINITE" if isinstance(value, float) \
            else "DATASHEET_VALUE_NOT_NUMBER"
        return None, None, problem(code, "the value is not a finite number", path=where,
                                   observed=repr(value)[:80],
                                   next_action="Give the number as the document prints it.")
    if unit is None or unit == "":
        return None, None, problem(
            "DATASHEET_UNIT_MISSING", "the value has no unit", path=where,
            expected=sorted(u for d in dimensions for u in UNITS[d]),
            next_action="Give the unit the document uses. RDSA does not guess it.")
    if not isinstance(unit, str) or dimension_of(unit) is None:
        return None, None, problem("DATASHEET_UNKNOWN_UNIT", f"{unit!r} is not a known unit",
                                   path=where, observed=str(unit)[:40],
                                   expected=sorted(u for d in dimensions for u in UNITS[d]))
    dimension = dimension_of(unit)
    if dimension not in dimensions:
        return None, None, problem(
            "DATASHEET_UNIT_MISMATCH",
            f"{unit} is a unit of {str(dimension).replace('_', ' ')}, not of "
            f"{' or '.join(d.replace('_', ' ') for d in dimensions)}", path=where,
            observed=unit, expected=sorted(u for d in dimensions for u in UNITS[d]),
            next_action="Check the property and the unit: they do not fit together.")
    return to_si(value, unit), SI[str(dimension)], None


def _condition(name: str, raw: Any, where: str) -> tuple[Condition | None, Diagnostic | None]:
    if not re.fullmatch(ID_PATTERN, name):
        return None, problem("DATASHEET_INVALID", "a condition name is lower_snake_case",
                             path=where, observed=name[:40])
    if isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > 200:
            return None, problem("DATASHEET_INVALID", "a text condition has 1 to 200 "
                                 "characters", path=where)
        return Condition(value=text, original=text), None
    if not isinstance(raw, Mapping) or set(raw) != {"value", "unit"}:
        return None, problem("DATASHEET_INVALID", "a condition is a text or {value, unit}",
                             path=where)
    value, unit, found = _quantity(raw["value"], raw["unit"], tuple(UNITS), where)
    if found is not None:
        return None, found
    return Condition(value=value, unit=unit,  # type: ignore[arg-type]
                     original=f"{_text(raw['value'])} {raw['unit']}"), None


def _proposal_id(content: Mapping[str, Any]) -> str:
    text = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "p_" + hashlib.sha256(text.encode()).hexdigest()[:20]


def normalize(raw: Any, document: Document, extractor: Extractor, where: str = "proposal"
              ) -> tuple[Proposal | None, list[Diagnostic]]:
    """One proposal in the input form (see docs) as a normalized Proposal, or why not."""
    if not isinstance(raw, Mapping):
        return None, [problem("DATASHEET_INVALID", "a proposal is an object", path=where)]
    known = {"component", "property", "value", "unit", "qualifier", "conditions", "locator",
             "original_text", "note", "x_unit", "y_unit"}
    extra = sorted(set(raw) - known)
    if extra:
        return None, [problem("DATASHEET_INVALID", f"unknown field {extra[0]!r}",
                              path=f"{where}.{extra[0]}", expected=sorted(known))]
    path = raw.get("property")
    found = find_property(path) if isinstance(path, str) else None
    if found is None:
        return None, [problem(
            "DATASHEET_PROPERTY_UNKNOWN", "RDSA does not know this property",
            path=f"{where}.property", observed=str(path)[:120],
            expected=[p.pattern.replace(f"(?P<joint>{ENTITY})", "<joint>")
                      .replace(f"(?P<link>{ENTITY})", "<link>").replace("\\", "")
                      for p in PROPERTIES],
            next_action="Name one of the listed properties. Values RDSA has no property for "
                        "stay in the document.")]
    prop, _ = found
    value, unit = raw.get("value"), raw.get("unit")
    original_value: Any = value
    problems: list[Diagnostic] = []
    normalized: float | str | Curve | None = None
    si_unit: str | None = None
    if prop.kind == "scalar":
        dims = EITHER.get(str(prop.dimension), (str(prop.dimension),))
        normalized, si_unit, bad = _quantity(value, unit, dims, f"{where}.value")
        if bad is not None:
            problems.append(bad)
    elif prop.kind == "ratio":
        if unit not in (None, "", "1"):
            problems.append(problem("DATASHEET_UNIT_MISMATCH", "a ratio has no unit",
                                    path=f"{where}.unit", observed=str(unit)[:40]))
        elif not _finite(value) or float(value) <= 0:  # type: ignore[arg-type]
            problems.append(problem("DATASHEET_VALUE_NOT_FINITE", "a ratio is a finite number "
                                    "above zero", path=f"{where}.value",
                                    observed=repr(value)[:80]))
        else:
            normalized, si_unit, unit = float(value), "1", "1"  # type: ignore[arg-type]
    elif prop.kind == "text":
        if unit not in (None, ""):
            problems.append(problem("DATASHEET_UNIT_MISMATCH", "this property is a text",
                                    path=f"{where}.unit", observed=str(unit)[:40]))
        elif not isinstance(value, str) or not value.strip() or len(value) > QUOTE_LIMIT:
            problems.append(problem("DATASHEET_INVALID", f"a text of 1 to {QUOTE_LIMIT} "
                                    "characters", path=f"{where}.value"))
        else:
            normalized, unit = value.strip(), None
    else:  # curve
        normalized, problems = _curve(raw, prop, where)
        unit = None
        if normalized is not None:
            original_value = {"x": list(raw["value"]["x"]), "x_unit": raw["x_unit"],
                              "y": list(raw["value"]["y"]), "y_unit": raw["y_unit"]}
    conditions: dict[str, Condition] = {}
    given = raw.get("conditions")
    given = {} if given is None else given
    if not isinstance(given, Mapping):
        problems.append(problem("DATASHEET_INVALID", "conditions is an object",
                                path=f"{where}.conditions"))
        given = {}
    for name, condition in given.items():
        made, bad = _condition(str(name), condition, f"{where}.conditions.{name}")
        if bad is not None:
            problems.append(bad)
        elif made is not None:
            conditions[str(name)] = made
    locator, wrong = _locator(raw.get("locator"), document, f"{where}.locator")
    problems += wrong
    component = raw.get("component")
    if not isinstance(component, str) or not re.fullmatch(ID_PATTERN, component):
        problems.append(problem("DATASHEET_INVALID", "the component is an id",
                                path=f"{where}.component", observed=str(component)[:80]))
    if problems:
        return None, problems
    content = {"component": component, "property": path, "value": _plain(normalized),
               "unit": si_unit if prop.kind != "text" else None,
               "original": {"value": original_value, "unit": unit if prop.kind != "curve"
                            else None, "text": raw.get("original_text")},
               "qualifier": raw.get("qualifier") or "unqualified",
               "conditions": {k: c.model_dump() for k, c in conditions.items()},
               "locator": locator.model_dump(exclude_none=True) if locator else None,
               "extractor": extractor.model_dump(exclude_none=True),
               "note": raw.get("note") or ""}
    try:
        proposal = Proposal.model_validate(content | {"id": _proposal_id(content)})
    except ValidationError as error:
        first = error.errors(include_url=False)[0]
        return None, [problem("DATASHEET_INVALID", first["msg"],
                              path=f"{where}." + ".".join(str(p) for p in first["loc"]))]
    found_warnings = []
    if prop.conditions and not conditions:
        found_warnings.append(problem(
            "DATASHEET_CONDITIONS_MISSING", "this value means little without its conditions",
            severity="warning", path=f"{where}.conditions", entity=proposal.id,
            next_action="Give the conditions the document states, such as tcp_offset or "
                        "reach, or say in the decision that it gives none."))
    return proposal, found_warnings


def _plain(value: Any) -> Any:
    return value.model_dump() if isinstance(value, Curve) else value


def _curve(raw: Mapping[str, Any], prop: Property, where: str
           ) -> tuple[Curve | None, list[Diagnostic]]:
    points = raw.get("value")
    if not isinstance(points, Mapping) or set(points) != {"x", "y"} \
            or not isinstance(points["x"], list) or not isinstance(points["y"], list):
        return None, [problem("DATASHEET_INVALID", "a curve is {x: [...], y: [...]} with "
                              "x_unit and y_unit", path=f"{where}.value")]
    xs, ys = points["x"], points["y"]
    if len(xs) != len(ys) or len(xs) < 2:
        return None, [problem("DATASHEET_INVALID", "a curve has two or more points, as many "
                              "x as y", path=f"{where}.value")]
    assert isinstance(prop.dimension, tuple)
    x_dim, y_dim = prop.dimension
    out_x: list[float] = []
    out_y: list[float] = []
    found: list[Diagnostic] = []
    for axis, values, unit, dim, into in (("x", xs, raw.get("x_unit"), x_dim, out_x),
                                          ("y", ys, raw.get("y_unit"), y_dim, out_y)):
        for i, value in enumerate(values):
            converted, _, bad = _quantity(value, unit, (dim,), f"{where}.value.{axis}[{i}]")
            if bad is not None or converted is None:
                found.append(bad)  # type: ignore[arg-type]
                break
            into.append(converted)
    if found:
        return None, found
    if any(b <= a for a, b in zip(out_x, out_x[1:], strict=False)):
        return None, [problem("DATASHEET_INVALID", "the x values of a curve increase",
                              path=f"{where}.value.x")]
    return Curve(x=tuple(out_x), x_unit=SI[x_dim], y=tuple(out_y), y_unit=SI[y_dim]), []


def _locator(raw: Any, document: Document, where: str
             ) -> tuple[Locator | None, list[Diagnostic]]:
    if not isinstance(raw, Mapping):
        return None, [problem("DATASHEET_LOCATOR_MISSING", "a proposal says where it was read",
                              path=where, next_action="Give the page, or the sheet and cell.")]
    data = dict(raw)
    data.setdefault("document", document.id)
    data.setdefault("sha256", document.sha256)
    if data["document"] != document.id:
        return None, [problem("DATASHEET_LOCATOR_DOCUMENT", "the locator names another "
                              "document", path=f"{where}.document", observed=data["document"],
                              expected=document.id)]
    if data["sha256"] != document.sha256:
        return None, [problem(
            "DATASHEET_DOCUMENT_DIGEST_MISMATCH", "the value was read from another version of "
            "the document", path=f"{where}.sha256", observed=data["sha256"],
            expected=document.sha256, next_action="Read the value again from this version.")]
    try:
        locator = Locator.model_validate(data)
    except ValidationError as error:
        first = error.errors(include_url=False)[0]
        return None, [problem("DATASHEET_INVALID", first["msg"],
                              path=f"{where}." + ".".join(str(p) for p in first["loc"]))]
    if locator.page is None and locator.cell is None and locator.row is None:
        return None, [problem("DATASHEET_LOCATOR_MISSING", "the locator has no page, cell or "
                              "row", path=where)]
    if locator.page is not None and document.pages is not None \
            and locator.page > document.pages:
        return None, [problem("DATASHEET_LOCATOR_PAGE_OUT_OF_RANGE",
                              f"the document has {document.pages} pages", path=f"{where}.page",
                              observed=locator.page, expected=f"1 to {document.pages}")]
    return locator, []


# Review state --------------------------------------------------------------------------------


def _slot(p: Proposal) -> tuple[Any, ...]:
    """Proposals of one slot compete for one approved value. A definition field has one value
    whatever the conditions; a specification is kept per qualifier and conditions, so a typical
    and a measured payload, or the payload at two offsets, are approved side by side."""
    prop, _ = find_property(p.property)  # type: ignore[misc]
    if prop.target == "definition":
        return (p.component, p.property)
    return (p.component, p.property, p.qualifier,
            json.dumps({k: c.model_dump() for k, c in p.conditions.items()}, sort_keys=True))


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=RELATIVE_TOLERANCE, abs_tol=ABSOLUTE_TOLERANCE)
    if isinstance(a, Curve) and isinstance(b, Curve):
        return len(a.x) == len(b.x) and all(
            _same(x, y) for x, y in zip(a.x + a.y, b.x + b.y, strict=True))
    return a == b


def disagreement(a: Proposal, b: Proposal) -> str | None:
    """Why a and b cannot both stand, or None. values: one slot, other values. conditions: the
    same value of one property under other conditions, which the documents contradict on."""
    if a.id == b.id or a.component != b.component or a.property != b.property:
        return None
    if _slot(a) == _slot(b):
        if not _same(a.value, b.value):
            return "values"
        return "conditions" if a.conditions != b.conditions else None
    if a.qualifier == b.qualifier and _same(a.value, b.value) and a.conditions != b.conditions:
        return "conditions"
    return None


def _states(review: Review) -> dict[str, tuple[Status, Decision | None]]:
    proposals = review.proposals()
    state: dict[str, tuple[Status, Decision | None]] = {
        pid: ("pending", None) for pid in proposals}
    for made in review.decisions():
        if made.action == "reject":
            state[made.proposal] = ("rejected", made)
        else:
            state[made.proposal] = ("approved", made)
            for other in made.supersedes:
                state[other] = ("superseded", made)
    current = review.documents()
    out: dict[str, tuple[Status, Decision | None]] = {}
    for pid, (status, decision) in state.items():
        if status == "approved" and decision is not None:
            doc = current.get(proposals[pid].locator.document)
            if doc is None or decision.document_sha256 != doc.sha256:
                status = "needs_reconfirmation"
        out[pid] = (status, decision)
    return out


LIVE = ("pending", "approved", "needs_reconfirmation")


def entries(review: Review) -> list[Entry]:
    """Every proposal, its status and the live proposals it disagrees with, side by side."""
    states = _states(review)
    proposals = review.proposals()
    out = []
    for pid, proposal in proposals.items():
        status, decision = states[pid]
        conflicts = tuple(other for other, p in proposals.items()
                          if states[other][0] in LIVE and status in LIVE
                          and disagreement(proposal, p))
        out.append(Entry(proposal, status, decision, conflicts))
    return out


def conflicts(review: Review) -> list[Diagnostic]:
    """One diagnostic per group of live proposals that disagree, with each value side by side."""
    found, seen = [], set()
    by_id = {e.proposal.id: e for e in entries(review)}
    for entry in by_id.values():
        if not entry.conflicts or entry.proposal.id in seen:
            continue
        group = [entry.proposal.id, *entry.conflicts]
        seen.update(group)
        kinds = {disagreement(entry.proposal, by_id[o].proposal) for o in entry.conflicts}
        found.append(problem(
            "DATASHEET_VALUES_DISAGREE" if "values" in kinds else
            "DATASHEET_CONDITIONS_DISAGREE",
            f"{len(group)} sources disagree about {entry.proposal.property} of "
            f"{entry.proposal.component}", severity="warning", path=entry.proposal.property,
            entity=entry.proposal.component,
            observed=[side_by_side(by_id[g]) for g in group],
            next_action="Approve one and name the others in supersedes, or reject them."))
    return found


def side_by_side(entry: Entry) -> dict[str, Any]:
    p = entry.proposal
    return {"proposal": p.id, "status": entry.status, "value": _plain(p.value), "unit": p.unit,
            "original": p.original.model_dump(exclude_none=True), "qualifier": p.qualifier,
            "conditions": {k: c.original or c.value for k, c in p.conditions.items()},
            "document": p.locator.document, "where": p.locator.text(),
            "quote": p.locator.quote, "extractor": p.extractor.name}


# Operations ----------------------------------------------------------------------------------


def register(review: Review, document: Document) -> tuple[Review, list[Diagnostic]]:
    """Add a document, or a new version of one. A new version makes every approval that was
    decided on an older one need reconfirmation; this lists them."""
    current = review.documents().get(document.id)
    if current == document:
        return review, []
    changed = current is not None and current.sha256 != document.sha256
    review = review.add(Event(type="document", document=document))
    if not changed:
        return review, []
    stale = [e.proposal.id for e in entries(review) if e.status == "needs_reconfirmation"
             and e.proposal.locator.document == document.id]
    return review, [problem(
        "DATASHEET_DOCUMENT_CHANGED", "the document has new contents; approvals read from the "
        "old version need reconfirmation", severity="warning", entity=document.id,
        expected=current.sha256 if current else None, observed=document.sha256,
        evidence=", ".join(stale) or None,
        next_action="Reconfirm each listed proposal on the new version, or submit new ones.")]


def submit(review: Review, document_id: str, extractor: Extractor, items: Iterable[Any],
           checks: Mapping[int, Mapping[str, str]] | None = None
           ) -> tuple[Review, list[Proposal], list[Diagnostic]]:
    """Normalize and add proposals read from a registered document. An item that fails is
    reported and left out; the others are added. The same proposal twice is added once, so a
    retried submission changes nothing."""
    document = review.documents().get(document_id)
    if document is None:
        raise DatasheetError("DATASHEET_DOCUMENT_UNKNOWN", "register the document first",
                             entity=document_id)
    existing = review.proposals()
    added: list[Proposal] = []
    found: list[Diagnostic] = []
    for i, item in enumerate(items):
        proposal, problems = normalize(item, document, extractor, f"proposals[{i}]")
        found += problems
        if proposal is None:
            continue
        if checks and i in checks:
            proposal = proposal.model_copy(update={"checks": dict(checks[i])})
        if proposal.id in existing:
            found.append(problem("DATASHEET_PROPOSAL_EXISTS", "this proposal is already in the "
                                 "review", severity="info", entity=proposal.id,
                                 path=f"proposals[{i}]"))
            added.append(existing[proposal.id])
            continue
        existing[proposal.id] = proposal
        review = review.add(Event(type="proposal", proposal=proposal))
        added.append(proposal)
    return review, added, found + conflicts(review)


def decide(review: Review, proposal_id: str, action: Action, by: str, *, note: str = "",
           supersedes: Iterable[str] = (), page: int | None = None, quote: str | None = None,
           base: int | None = None, at: str | None = None) -> Review:
    """Record a person's decision. Approval is refused while a live proposal disagrees with it
    or holds its slot, unless supersedes names it. ``base`` is the review sequence the person
    saw: if the review has moved on, the decision is refused rather than made on stale facts."""
    if base is not None and base != review.sequence:
        raise DatasheetError("DATASHEET_REVIEW_STALE", "the review changed since you read it",
                             expected=base, observed=review.sequence,
                             next_action="Read the review again and decide on what it shows.")
    proposals = review.proposals()
    proposal = proposals.get(proposal_id)
    if proposal is None:
        raise DatasheetError("DATASHEET_PROPOSAL_UNKNOWN", "no proposal has this id",
                             entity=proposal_id)
    document = review.documents()[proposal.locator.document]
    states = _states(review)
    status, last = states[proposal_id]
    supersedes = tuple(dict.fromkeys(supersedes))
    for other in supersedes:
        if other not in proposals or other == proposal_id:
            raise DatasheetError("DATASHEET_PROPOSAL_UNKNOWN", "supersedes names no other "
                                 "proposal", entity=other)
    locator = None
    if action == "reject":
        if supersedes:
            raise DatasheetError("DATASHEET_INVALID", "a rejection supersedes nothing")
    elif action == "reconfirm":
        if status != "needs_reconfirmation":
            raise DatasheetError("DATASHEET_NOTHING_TO_RECONFIRM", f"the proposal is {status}",
                                 entity=proposal_id)
        if proposal.locator.page is not None and page is None:
            raise DatasheetError("DATASHEET_LOCATOR_MISSING", "give the page of the new "
                                 "version where you read the value again", entity=proposal_id)
        data = proposal.locator.model_dump(exclude_none=True) | {"sha256": document.sha256}
        if page is not None:
            data["page"] = page
        if quote is not None:
            data["quote"] = quote
        locator, bad = _locator(data, document, "locator")
        if bad:
            raise DiagnosticError(bad)
        supersedes = tuple(dict.fromkeys(
            supersedes + (last.supersedes if last is not None else ())))
    else:  # approve
        if proposal.locator.sha256 != document.sha256:
            raise DatasheetError(
                "DATASHEET_APPROVAL_STALE", "the value was read from an older version of the "
                "document", entity=proposal_id, expected=document.sha256,
                observed=proposal.locator.sha256,
                next_action="Read the value from the current version and submit it again.")
        if proposal.checks.get("locator") == "fail":
            raise DatasheetError(
                "DATASHEET_LOCATOR_FAILED", "the quote was not found where the proposal says",
                entity=proposal_id, next_action="Submit a proposal with the right page.")
    if action != "reject":
        blocking = [pid for pid, p in proposals.items()
                    if pid != proposal_id and states[pid][0] in LIVE
                    and (disagreement(proposal, p) or (
                        _slot(p) == _slot(proposal) and states[pid][0] != "pending"))
                    and pid not in supersedes]
        if blocking:
            view = {e.proposal.id: e for e in entries(review)}
            raise DatasheetError(
                "DATASHEET_REVIEW_CONFLICT", "other sources disagree or hold this value",
                entity=proposal_id, observed=[side_by_side(view[b]) for b in
                                              [proposal_id, *blocking]],
                expected={"supersedes": blocking},
                next_action="Compare them, then approve with supersedes naming the ones you "
                            "set aside, or reject them first.")
    return review.add(Event(type="decision", decision=Decision(
        proposal=proposal_id, action=action, by=by, note=note, supersedes=supersedes,
        document_sha256=document.sha256, locator=locator, at=at)))


ClaimReason = Literal["undecided", "in_conflict", "locator_failed", "document_changed",
                      "conditions_missing", "not_measured"]


def open_claims(review: Review, component: str | None = None) -> list[dict[str, str]]:
    """What still needs a person: undecided, conflicting or stale proposals, and approved values
    that are claims of a document rather than measurements."""
    out = []
    current = review.documents()
    for entry in entries(review):
        p = entry.proposal
        if component is not None and p.component != component:
            continue
        reason: ClaimReason | None = None
        read_before = current[p.locator.document].sha256 != p.locator.sha256
        if entry.status == "needs_reconfirmation" or (entry.status == "pending" and read_before):
            reason = "document_changed"
        elif entry.status == "pending":
            prop, _ = find_property(p.property)  # type: ignore[misc]
            reason = "locator_failed" if p.checks.get("locator") == "fail" else \
                "in_conflict" if entry.conflicts else \
                "conditions_missing" if prop.conditions and not p.conditions else "undecided"
        elif entry.status == "approved" and p.qualifier != "measured":
            reason = "not_measured"
        if reason is not None:
            out.append({"proposal": p.id, "component": p.component, "property": p.property,
                        "reason": reason})
    return out


def approved(review: Review, component: str | None = None) -> list[Entry]:
    return [e for e in entries(review) if e.status == "approved"
            and (component is None or e.proposal.component == component)]


def specifications(review: Review, component: str) -> list[dict[str, Any]]:
    """The approved values RobotDefinition 1.0 has no field for, each with its trace."""
    out = []
    for entry in approved(review, component):
        prop, _ = find_property(entry.proposal.property)  # type: ignore[misc]
        if prop.target == "specification":
            out.append({"property": entry.proposal.property,
                        "value": _plain(entry.proposal.value), "unit": entry.proposal.unit,
                        "qualifier": entry.proposal.qualifier,
                        "conditions": {k: c.model_dump() for k, c in
                                       entry.proposal.conditions.items()},
                        "trace": trace(review, entry.proposal.id)})
    return out


def trace(review: Review, proposal_id: str) -> dict[str, Any]:
    """The whole record of one value: the document versions, the proposal and every decision
    that touched it."""
    proposal = review.proposals()[proposal_id]
    status, _ = _states(review)[proposal_id]
    doc = proposal.locator.document
    return {"proposal": proposal.model_dump(mode="json", exclude_none=True),
            "status": status,
            "document": review.documents()[doc].model_dump(exclude_none=True),
            "document_versions": review.versions(doc),
            "decisions": [d.model_dump(mode="json", exclude_none=True)
                          for d in review.decisions()
                          if d.proposal == proposal_id or proposal_id in d.supersedes]}


# Applying approved values to a RobotDefinition ------------------------------------------------


@dataclass(frozen=True)
class Applied:
    definition: rd.RobotDefinition
    changed: tuple[str, ...]  # provenance paths that took an approved value
    cleared: tuple[str, ...]  # paths whose value came from an approval that no longer stands
    diagnostics: tuple[Diagnostic, ...]


SOURCE_KINDS = {"table": "file", "spreadsheet": "file", "datasheet": "datasheet",
                "drawing": "drawing", "measurement": "measurement", "other": "other"}


def _trace(proposal: Proposal, document: Document, locator: Locator) -> Trace:
    measured = proposal.qualifier == "measured"
    provenance: TraceProvenance = "user" if measured or proposal.extractor.kind == "person" \
        else "sourced"
    confidence: Confidence = "measured" if measured else \
        "datasheet" if document.kind in ("datasheet", "drawing") else "unqualified"
    conditions = "; ".join(f"{k} {c.original or c.value}" for k, c in
                           proposal.conditions.items())
    original = proposal.original
    formula = None
    if original.unit and original.unit != proposal.unit and isinstance(original.value,
                                                                        (int, float)):
        formula = f"{_text(original.value)} {original.unit} as {proposal.unit}"
    return Trace(provenance=provenance, confidence=confidence, source=f"source:{document.id}",
                 formula=formula,
                 note=f"{NOTE_PREFIX}{proposal.id} {proposal.qualifier}, {locator.text()}"
                      + (f", {conditions}" if conditions else ""))


def _from_review(trace_: Trace | None) -> str | None:
    if trace_ is None or not trace_.note or not trace_.note.startswith(NOTE_PREFIX):
        return None
    return trace_.note.removeprefix(NOTE_PREFIX).split(" ", 1)[0]


def apply(definition: rd.RobotDefinition, review: Review) -> Applied:
    """The definition with every approved value of the review set, each with a Trace that names
    its document, locator and proposal. A field whose value came from an approval that was since
    rejected, superseded without a replacement, or made on an older document version is reset
    to unknown: the readiness checks then ask for it again. Values from other sources are
    replaced only by an approval for the same field."""
    data = definition.dump()
    provenance: dict[str, Any] = dict(data.get("provenance") or {})
    sources = {s["id"]: s for s in data.get("sources") or []}
    joints = {j["id"]: j for j in data.get("joints") or []}
    links = {link["id"]: link for link in data.get("links") or []}
    documents = review.documents()
    states = _states(review)
    changed, cleared, found = [], [], []

    def put(path: str, value: Any) -> bool:
        parts = path.split(".")
        if parts[0] == "joints":
            joint = joints.get(parts[1])
            if joint is None:
                return False
            owner, key, field = joint, "limit", parts[3]
        else:
            link = links.get(parts[1])
            if link is None:
                return False
            owner, key, field = link, "inertial", "mass_kg"
        values = owner.setdefault(key, {})
        if value is None:
            values.pop(field, None)
            if not values:
                owner.pop(key)
        else:
            values[field] = value
        return True

    for entry in approved(review, definition.id):
        proposal = entry.proposal
        prop, match = find_property(proposal.property)  # type: ignore[misc]
        if prop.target != "definition":
            continue
        where = proposal.property
        if "joint" in match.groupdict():
            joint = joints.get(match["joint"])
            if joint is None:
                found.append(problem("DATASHEET_UNKNOWN_ENTITY", "the definition has no such "
                                     "joint", path=where, entity=match["joint"]))
                continue
            wanted = _joint_dimension(str(prop.dimension), joint.get("type"))
            if wanted is None or dimension_of(str(proposal.unit)) != wanted:
                found.append(problem(
                    "DATASHEET_DIMENSION_MISMATCH",
                    f"a {joint.get('type')} joint does not take a value in {proposal.unit}",
                    path=where, entity=proposal.id, observed=proposal.unit,
                    expected=SI.get(wanted or "", None),
                    next_action="Check the joint type and the property the value was read "
                                "for."))
                continue
        elif match["link"] not in links:
            found.append(problem("DATASHEET_UNKNOWN_ENTITY", "the definition has no such link",
                                 path=where, entity=match["link"]))
            continue
        document = documents[proposal.locator.document]
        locator = entry.decision.locator if entry.decision and entry.decision.locator \
            else proposal.locator
        put(where, proposal.value)
        provenance[where] = _trace(proposal, document, locator).model_dump(exclude_none=True)
        sources[document.id] = {"id": document.id, "kind": SOURCE_KINDS[document.kind],
                                "ref": document.name, "sha256": document.sha256,
                                **({"license": document.license} if document.license else {})}
        changed.append(where)
    for path, value in list(provenance.items()):
        pid = _from_review(Trace.model_validate(value))
        if pid is None or path in changed:
            continue
        status = states.get(pid, ("pending", None))[0]
        if status != "approved":
            put(path, None)
            provenance.pop(path)
            cleared.append(path)
            found.append(problem(
                "DATASHEET_APPROVAL_WITHDRAWN", f"the value came from a proposal that is now "
                f"{status.replace('_', ' ')}; it is unknown again", severity="warning",
                path=path, entity=pid,
                next_action="Reconfirm or approve a value for this field."))
    used = {Trace.model_validate(v).source for v in provenance.values()}
    data["sources"] = [s for sid, s in sources.items()  # drop a review document no value uses
                       if f"source:{sid}" in used or sid not in documents]
    data["provenance"] = provenance
    result, problems = rd.validate(data)
    if result is None:  # a value the definition refuses, such as lower above upper
        raise DiagnosticError(problems)
    return Applied(result, tuple(changed), tuple(cleared),
                   tuple(found) + tuple(problems))


def _joint_dimension(dimension: str, joint_type: Any) -> str | None:
    angular, linear = EITHER[dimension]
    if joint_type in ("revolute", "continuous"):
        return angular
    if joint_type == "prismatic":
        return linear
    return None
