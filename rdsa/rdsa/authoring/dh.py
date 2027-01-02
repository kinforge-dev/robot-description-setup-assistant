"""Kinematic chains from Denavit-Hartenberg tables (#295).

Two conventions, which must be declared; nothing guesses one from the numbers.

**standard** (distal, Denavit and Hartenberg 1955; Spong). Row i holds a_i, alpha_i, d_i,
theta_i, and the frame of link i in the frame of link i-1 is

    T_i = Rz(theta_i) Tz(d_i) Tx(a_i) Rx(alpha_i)

The joint moves about z_{i-1}, before the constant part Tx(a_i) Rx(alpha_i). So the link of
joint i starts at DH frame i-1, turned by the joint: its URDF origin is the constant part of row
i-1 (the base transform for the first row) times Rz(theta_i) Tz(d_i) at q = 0. DH frame i is a
fixed frame ``dh_<i>`` on that link at Tx(a_i) Rx(alpha_i), and the flange is DH frame n.

**modified** (proximal, Craig 1986). Row i holds a_{i-1}, alpha_{i-1}, d_i, theta_i, as Craig's
tables print them, and

    T_i = Rx(alpha_{i-1}) Tx(a_{i-1}) Rz(theta_i) Tz(d_i)

The joint moves about z_i, after the constant part, so the link frame of joint i is DH frame i
itself. The flange is DH frame n.

In both, the motion is split from the constants because Rz and Tz commute: Rz(theta_off + s q)
Tz(d) = Rz(theta_off) Tz(d) Rz(s q) for a revolute joint, and Rz(theta) Tz(d_off + s q) =
Rz(theta) Tz(d_off) Tz(s q) for a prismatic one, where theta (or d) in the row is the offset at
q = 0 and s, the row's ``sign``, is +1 when q turns or slides along +z of the convention.
Joint limits are of q, not of theta or d.

``base`` places DH frame 0 in the root link frame (the mount). ``tool`` places the tool point in
DH frame n. ``flange``, where given, places the flange in DH frame n, such as a flange turned by
90 degrees about z (#584 pilot); without it the flange is DH frame n. All are Transforms in SI,
written out: an identity too.
"""
from __future__ import annotations

import csv
import io
import math
from collections.abc import Mapping
from typing import Any, Literal

from pydantic import Field, ValidationError

from rdsa.contracts import definition as D
from rdsa.contracts.diagnostics import Diagnostic, errors
from rdsa.contracts.spec import ID_PATTERN, Spec, Transform, _from_pydantic

from .frames import IDENTITY, Pose, chain, from_transform, rot_x, rot_z, to_transform, translation

Convention = Literal["standard", "modified"]
LENGTH = {"m": (1, 1), "mm": (1, 1000), "cm": (1, 100), "in": (0.0254, 1)}
ANGLE = ("rad", "deg")
COLUMNS = ("joint", "type", "a", "alpha", "d", "theta")
OPTIONAL = ("lower", "upper", "effort", "velocity", "sign")


class Row(Spec):
    joint: str = Field(pattern=ID_PATTERN)
    type: Literal["revolute", "prismatic"]
    a: float
    alpha: float
    d: float
    theta: float
    lower: float | None = None
    upper: float | None = None
    effort: float | None = Field(default=None, ge=0)
    velocity: float | None = Field(default=None, ge=0)
    sign: Literal[1, -1] = 1


class Table(Spec):
    """A DH table as given: lengths in ``length_unit``, angles in ``angle_unit``. ``a`` and
    ``alpha`` of a modified row are a_{i-1} and alpha_{i-1}."""

    convention: Convention | None = None
    length_unit: str | None = None
    angle_unit: str | None = None
    rows: tuple[Row, ...] = Field(min_length=1)
    base: Transform | None = None
    tool: Transform | None = None
    flange: Transform | None = None  # DH frame n to the flange, where it is not DH frame n
    source: str = "DH table"


def _error(code: str, message: str, **extra: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, **extra)


def read_csv(text: str, **declared: Any) -> tuple[Table | None, list[Diagnostic]]:
    """A table from CSV. Lines starting with ``#`` may declare ``convention``, ``length_unit``
    and ``angle_unit`` as ``# key: value``; keyword arguments declare them too, and must agree.
    The header names the columns: joint, type, a, alpha, d, theta, and optionally lower, upper,
    effort (N m or N), velocity (angle or length unit per second) and sign. An empty required
    cell is an error, never zero."""
    meta: dict[str, str] = {}
    body = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            key, _, value = line.lstrip()[1:].partition(":")
            if key.strip() in ("convention", "length_unit", "angle_unit") and value.strip():
                meta[key.strip()] = value.strip()  # other comment lines are comments
        elif line.strip():
            body.append(line)
    found: list[Diagnostic] = []
    for key, value in declared.items():
        if key in ("convention", "length_unit", "angle_unit") and value is not None:
            if key in meta and meta[key] != value:
                found.append(_error("DH_CONFLICTING_DECLARATION",
                                    f"the file says {key} {meta[key]}, the call {value}",
                                    path=key, expected=meta[key], observed=value,
                                    next_action="Declare it once, or the same way."))
            meta[key] = value
    reader = csv.DictReader(io.StringIO("\n".join(body)), skipinitialspace=True)
    header = [name.strip() for name in reader.fieldnames or []]
    missing = [c for c in COLUMNS if c not in header]
    extra = [c for c in header if c not in COLUMNS + OPTIONAL]
    if missing or extra:
        return None, found + [_error(
            "DH_COLUMNS", f"the columns are {', '.join(header)}", path="header",
            expected=list(COLUMNS + OPTIONAL), observed=header,
            next_action=f"Missing: {', '.join(missing) or 'none'}; "
                        f"unknown: {', '.join(extra) or 'none'}.")]
    rows: list[dict[str, Any]] = []
    for i, raw in enumerate(reader):
        row: dict[str, Any] = {}
        for key, value in raw.items():
            key, value = key.strip(), (value or "").strip()
            if value == "":
                if key in COLUMNS:
                    found.append(_error("DH_MISSING_VALUE", f"row {i + 1} has no {key}",
                                        path=f"rows[{i}].{key}",
                                        next_action=f"Write {key} out, also when it is 0."))
                continue
            if key in ("joint", "type"):
                row[key] = value
            else:
                try:
                    number = float(value)
                except ValueError:
                    found.append(_error("DH_INVALID_VALUE", f"{value!r} is not a number",
                                        path=f"rows[{i}].{key}", observed=value))
                    continue
                row[key] = int(number) if key == "sign" and number in (1, -1) else number
        rows.append(row)
    if errors(found):
        return None, found
    return table({**meta, "rows": rows, **{k: v for k, v in declared.items()
                                           if k not in meta and v is not None}})


def table(data: Mapping[str, Any]) -> tuple[Table | None, list[Diagnostic]]:
    try:
        parsed = Table.model_validate(dict(data))
    except ValidationError as error:
        return None, [Diagnostic.model_validate(d.model_dump() | {
            "code": d.code.replace("SPEC_", "DH_", 1), "category": None})
            for d in _from_pydantic(error)]
    return parsed, []


def _declared(t: Table) -> list[Diagnostic]:
    found = []
    if t.convention is None:
        found.append(_error("DH_MISSING_CONVENTION", "the DH convention is not declared",
                            path="convention", expected=["standard", "modified"],
                            next_action="Say whether the table is standard (distal) or "
                                        "modified (Craig, proximal) DH."))
    if t.length_unit not in LENGTH:
        found.append(_error("DH_MISSING_UNIT" if t.length_unit is None else "DH_UNKNOWN_UNIT",
                            "the length unit of the table is not known", path="length_unit",
                            observed=t.length_unit, expected=sorted(LENGTH),
                            next_action="Declare the unit of a and d."))
    if t.angle_unit not in ANGLE:
        found.append(_error("DH_MISSING_UNIT" if t.angle_unit is None else "DH_UNKNOWN_UNIT",
                            "the angle unit of the table is not known", path="angle_unit",
                            observed=t.angle_unit, expected=list(ANGLE),
                            next_action="Declare the unit of alpha and theta."))
    if t.base is None:
        found.append(_error("DH_MISSING_BASE", "where DH frame 0 is on the mount is not given",
                            path="base", next_action="Give the base transform, also when it "
                                                     "is the identity."))
    ids = [row.joint for row in t.rows]
    for i, name in enumerate(ids):
        if name in ids[:i]:
            found.append(_error("DH_DUPLICATE_JOINT", f"two rows are joint {name}",
                                path=f"rows[{i}].joint", entity=name))
    return found


def _length(value: float, unit: str) -> float:
    multiply, divide = LENGTH[unit]
    return float(value) * multiply / divide


def _angle(value: float, unit: str) -> float:
    return math.radians(value) if unit == "deg" else float(value)


def build(t: Table, *, id: str, kind: D.Kind = "arm", name: str = ""
          ) -> tuple[D.RobotDefinition | None, list[Diagnostic]]:
    """A RobotDefinition with links base_link, link_1 ... link_n, one joint per row, frames
    mount, dh_1 ... dh_n, flange and (with a tool) tcp. Each joint keeps its row in
    ``extensions["rdsa.dh"]`` and the whole table is kept in the definition's extensions."""
    found = _declared(t)
    if errors(found):
        return None, found
    assert t.convention and t.length_unit and t.angle_unit and t.base is not None
    length, angle = t.length_unit, t.angle_unit
    n = len(t.rows)
    links = ["base_link", *(f"link_{k}" for k in range(1, n + 1))]
    constant: list[Pose] = []  # standard: Tx(a_i) Rx(alpha_i) of each row
    joints, frames, provenance = [], [], {}
    for i, row in enumerate(t.rows):
        a, d = _length(row.a, length), _length(row.d, length)
        alpha, theta = _angle(row.alpha, angle), _angle(row.theta, angle)
        variable = row.type
        before = from_transform(t.base) if i == 0 else IDENTITY
        if t.convention == "standard":
            if i > 0:
                before = constant[i - 1]
            origin = chain(before, rot_z(theta), translation(0, 0, d))
            constant.append(chain(translation(a, 0, 0), rot_x(alpha)))
            formula = (f"standard DH row {i + 1}: Rz(theta={theta:.12g}) Tz(d={d:.12g}) after "
                       + ("the base" if i == 0 else f"Tx(a) Rx(alpha) of row {i}"))
        else:
            origin = chain(before, rot_x(alpha), translation(a, 0, 0), rot_z(theta),
                           translation(0, 0, d))
            formula = (f"modified DH row {i + 1}: Rx(alpha={alpha:.12g}) Tx(a={a:.12g}) "
                       f"Rz(theta={theta:.12g}) Tz(d={d:.12g})"
                       + (" after the base" if i == 0 else ""))
        scale = (lambda v: _angle(v, angle)) if variable == "revolute" \
            else (lambda v: _length(v, length))
        limit = {key: scale(value) for key in ("lower", "upper", "velocity")
                 if (value := getattr(row, key)) is not None}
        if row.effort is not None:
            limit["effort"] = row.effort
        joints.append({
            "id": row.joint, "type": variable, "parent": links[i], "child": links[i + 1],
            "origin": to_transform(origin).model_dump(exclude_none=True),
            "axis": [0.0, 0.0, float(row.sign)], **({"limit": limit} if limit else {}),
            "extensions": {"rdsa.dh": {"row": i + 1, **row.model_dump(exclude_none=True)}}})
        provenance[f"joints.{row.joint}.origin"] = {
            "provenance": "derived", "source": "source:dh_table", "formula": formula}
        provenance[f"joints.{row.joint}.axis"] = {
            "provenance": "derived", "source": "source:dh_table",
            "formula": f"{'+' if row.sign > 0 else '-'}z of {t.convention} DH row {i + 1}"}
    for k in range(1, n + 1):
        dh = constant[k - 1] if t.convention == "standard" else IDENTITY
        frames.append({"id": f"dh_{k}", "role": "reference", "link": links[k],
                       "name": f"DH frame {k}",
                       "transform": to_transform(dh).model_dump(exclude_none=True)})
    last = frames[-1]["transform"]
    flange = last if t.flange is None else to_transform(chain(
        from_transform(Transform.model_validate(last)), from_transform(t.flange))).model_dump(
        exclude_none=True)
    frames = [{"id": "mount", "role": "mount", "link": "base_link",
               "transform": to_transform(IDENTITY).model_dump(exclude_none=True)},
              *frames, {"id": "flange", "role": "flange", "link": links[-1],
                        "transform": flange}]
    if t.tool is not None:
        tcp = chain(from_transform(Transform.model_validate(last)), from_transform(t.tool))
        frames.append({"id": "tcp", "role": "tcp", "link": links[-1],
                       "transform": to_transform(tcp).model_dump(exclude_none=True)})
    document = {
        "schema": D.SCHEMA, "version": D.VERSION, "id": id, "name": name, "kind": kind,
        "root": "base_link", "links": [{"id": link} for link in links], "joints": joints,
        "frames": frames, "provenance": provenance,
        "sources": [{"id": "dh_table", "kind": "drawing", "ref": t.source}],
        "extensions": {"rdsa.dh_table": t.model_dump(mode="json", exclude_none=True)}}
    return D.validate(document)
