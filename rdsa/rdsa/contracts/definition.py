"""RobotDefinition: the editable source of one arm, gripper, base, tool or fixture (#292).

An AssemblySpec (spec.py) connects instances of components; a ResolvedModel (model.py) is the
result. Neither can hold an arm that still lacks an axis. A RobotDefinition can: it owns one
component's links, joints and named frames, its geometry bindings, its engineering values with
where each comes from, and every fact that is still missing. docs/robot-definition.md explains
the format; schemas/robot-definition-1.schema.json is its published schema.

Conventions of version 1.x (the same as spec.py wherever both have the value):

- Stored numbers are SI: metres, radians, kg, kg m^2, N or N m, m/s or rad/s. A file may give a
  scalar or vector as ``{"value": ..., "unit": ...}``: ``load``/``validate`` convert it here, at
  the input boundary, and record the conversion in ``provenance``. Nothing converts later.
- A ``Transform`` is spec.Transform: the pose of the child in the parent frame, translation in
  metres, ``rpy_rad`` fixed-axis X, Y, Z (R = Rz Ry Rx, as URDF), ``quaternion_xyzw`` x, y, z, w.
  A joint's ``origin`` is the child link frame in the parent link frame at joint value zero. A
  frame's ``transform`` is that frame in its link. A geometry ``origin`` places the geometry in
  its link. ``center_of_mass`` places the inertia frame in the link.
- ``axis`` is a unit vector in the child link frame, as URDF.
- Links, joints and frames are referenced by ``id``, never by ``name``: a name is a label and
  can change without breaking anything. The three share one id namespace.
- An omitted or null value is unknown. Zero is a value. Nothing is assumed: an unknown blocks the
  profiles that need it (``readiness``), but never saving the draft (``validate``).
- ``provenance`` maps an id path, such as ``joints.j1.limit.lower``, to a contracts.model.Trace.

Version policy: a reader takes every 1.x and refuses another major version without writing
anything. A minor version only adds optional keys. ``migrate_file`` writes an upgraded copy and
never touches its source.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import ConfigDict, Field, ValidationError

from .diagnostics import Contract, Diagnostic, DiagnosticError, errors
from .model import Trace
from .spec import ID_PATTERN, Spec, Transform, _from_pydantic

SCHEMA = "rdsa.robot-definition"
VERSION = "1.0"
MAJOR = 1
AXIS_TOLERANCE = 1e-6

Vector3 = tuple[float, float, float]
Kind = Literal["arm", "end_effector", "base", "tool", "fixture", "other"]
JointType = Literal["fixed", "revolute", "continuous", "prismatic"]
MOVING = ("revolute", "continuous", "prismatic")
LIMITED = ("revolute", "prismatic")
MESH_UNITS = {"m": 1.0, "mm": 0.001, "cm": 0.01, "in": 0.0254}


# The contract ------------------------------------------------------------------------------


class Mesh(Spec):
    path: str | None = Field(default=None, description="Relative to the definition file")
    # The length unit of the file's numbers. STL and OBJ do not say; DAE does, but give it.
    unit: str | None = Field(default=None, description="m, mm, cm or in; None: unknown")
    sha256: str | None = None


class Geometry(Spec):
    id: str = Field(pattern=ID_PATTERN)
    role: Literal["visual", "collision", "both"]
    shape: Literal["mesh", "box", "cylinder", "sphere"]
    mesh: Mesh | None = None
    size_m: Vector3 | None = Field(default=None, description="Of a box")
    radius_m: float | None = Field(default=None, gt=0)
    length_m: float | None = Field(default=None, gt=0, description="Of a cylinder")
    origin: Transform | None = None
    material: str | None = None


class Inertia(Spec):
    """About the centre of mass, in the axes of ``center_of_mass``, kg m^2."""

    ixx: float
    ixy: float
    ixz: float
    iyy: float
    iyz: float
    izz: float


class Inertial(Spec):
    mass_kg: float | None = Field(default=None, ge=0)
    center_of_mass: Transform | None = None
    inertia: Inertia | None = None


class Link(Spec):
    id: str = Field(pattern=ID_PATTERN)
    name: str = ""
    geometry: tuple[Geometry, ...] = ()
    inertial: Inertial | None = None
    extensions: dict[str, Any] = Field(default_factory=dict)


class Limit(Spec):
    lower: float | None = None  # rad or m
    upper: float | None = None
    effort: float | None = Field(default=None, ge=0)  # N m or N
    velocity: float | None = Field(default=None, ge=0)  # rad/s or m/s


class Coupling(Spec):
    """This joint follows another: value = multiplier * other + offset, as URDF <mimic>."""

    joint: str
    multiplier: float
    offset: float = 0.0


class Joint(Spec):
    id: str = Field(pattern=ID_PATTERN)
    name: str = ""
    type: JointType
    parent: str = Field(description="Link id")
    child: str = Field(description="Link id")
    origin: Transform | None = None
    axis: Vector3 | None = None
    limit: Limit | None = None
    coupling: Coupling | None = None
    extensions: dict[str, Any] = Field(default_factory=dict)


class Frame(Spec):
    id: str = Field(pattern=ID_PATTERN)
    name: str = ""
    role: Literal["mount", "flange", "tcp", "attachment", "reference", "contact"]
    link: str = Field(description="Link id")
    transform: Transform | None = None


class Source(Spec):
    id: str = Field(pattern=ID_PATTERN)
    kind: Literal["file", "datasheet", "drawing", "measurement", "person", "other"]
    ref: str = Field(description="File path, document and page, or who said it")
    sha256: str | None = None
    license: str | None = None
    note: str | None = None


class Command(Spec):
    """How a gripper is commanded (#296). ``aperture``: the gap between the contact pads, m.
    ``angle``: the opening angle of one finger, rad. The leader joint takes
    ``per_finger * (command - closed)``: 0.5 for two jaws that share an aperture."""

    kind: Literal["aperture", "angle"]
    joint: str = Field(description="The leader joint the command drives")
    closed: float | None = Field(default=None, description="Command when closed")
    open: float | None = Field(default=None, description="Command when fully open")
    per_finger: float | None = Field(default=None, description="Leader value per command unit")


class Specifications(Spec):
    """What a tool can do. Each is unknown until a source gives it: a coupling of joints says
    nothing about force or whether a grasp holds."""

    payload_kg: float | None = Field(default=None, ge=0, description="Workpiece capacity")
    grasp_force_n: float | None = Field(default=None, ge=0)
    stroke_m: float | None = Field(default=None, ge=0, description="Per jaw, as rated")
    actuator: str | None = Field(default=None, description="Such as pneumatic or servo")


class EndEffector(Spec):
    type: Literal["rigid", "parallel", "angular", "custom"]
    command: Command | None = None
    contacts: tuple[str, ...] = Field(default=(), description="Frame ids of contact pads")
    states: dict[str, dict[str, float]] = Field(
        default_factory=dict, description="Named poses: joint id to value, such as open")
    reference_state: str | None = Field(default=None, description="The state meshes are in")
    specifications: Specifications = Field(default_factory=Specifications)


class RobotDefinition(Spec):
    schema_: Literal["rdsa.robot-definition"] = Field(default="rdsa.robot-definition",
                                                      alias="schema")
    version: str = Field(default=VERSION, pattern=r"^1\.\d+$")
    id: str = Field(pattern=ID_PATTERN)
    name: str = ""
    kind: Kind
    root: str | None = Field(default=None, description="Link id of the root link")
    links: tuple[Link, ...] = ()
    joints: tuple[Joint, ...] = ()
    frames: tuple[Frame, ...] = ()
    sources: tuple[Source, ...] = ()
    provenance: dict[str, Trace] = Field(default_factory=dict)
    end_effector: EndEffector | None = None
    extensions: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False,
                              populate_by_name=True)

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)

    def link(self, id_: str) -> Link | None:
        return next((link for link in self.links if link.id == id_), None)

    def joint(self, id_: str) -> Joint | None:
        return next((joint for joint in self.joints if joint.id == id_), None)


class Readiness(Contract):
    profile: str
    status: Literal["ready", "needs_input"]
    questions: tuple[Diagnostic, ...] = ()


class Component(Contract):
    """A definition that a profile accepts: the only form that can be exported."""

    identity: str
    profile: str
    definition: RobotDefinition


# Identity and text forms -------------------------------------------------------------------


def canonical_json(definition: RobotDefinition) -> str:
    return json.dumps(definition.dump(), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False)


def identity(definition: RobotDefinition) -> str:
    """The same for the same content, whether read from JSON or YAML, in any key order."""
    return "sha256:" + hashlib.sha256(canonical_json(definition).encode()).hexdigest()


def to_json(definition: RobotDefinition) -> str:
    return json.dumps(definition.dump(), indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def to_yaml(definition: RobotDefinition) -> str:
    return yaml.safe_dump(definition.dump(), sort_keys=False, allow_unicode=True)


# Reading -----------------------------------------------------------------------------------


def _error(code: str, message: str, **extra: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, **extra)


class _UniqueKeyLoader(yaml.SafeLoader):
    """yaml.safe_load, except that a key given twice is an error, not the last one wins."""


def _mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"the key {key!r} is given twice", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse(text: str, fmt: Literal["json", "yaml"]) -> tuple[Any, list[Diagnostic]]:
    """The data of a JSON or YAML text. YAML is read safely: tags that build objects are refused."""
    if fmt == "json":
        def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
            keys = [k for k, _ in items]
            twice = next((k for k in keys if keys.count(k) > 1), None)
            if twice is not None:
                raise ValueError(f"the key {twice!r} is given twice")
            return dict(items)

        def constant(name: str) -> float:
            raise ValueError(f"{name} is not a finite number")
        try:
            return json.loads(text, object_pairs_hook=pairs, parse_constant=constant), []
        except ValueError as error:
            return None, [_error("DEFINITION_PARSE_ERROR", str(error),
                                 next_action="Correct the JSON text.")]
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader), []  # a SafeLoader, see above
    except yaml.YAMLError as error:
        return None, [_error("DEFINITION_PARSE_ERROR", " ".join(str(error).split()),
                             next_action="Correct the YAML text.")]


def load_file(path: Path | str) -> tuple[RobotDefinition | None, list[Diagnostic]]:
    """Read a definition file (.json, .yaml or .yml). Never writes."""
    path = Path(path)
    fmt: Literal["json", "yaml"] = "json" if path.suffix.lower() == ".json" else "yaml"
    data, found = parse(path.read_text(encoding="utf-8"), fmt)
    if found:
        return None, found
    return validate(data)


def validate(data: Any) -> tuple[RobotDefinition | None, list[Diagnostic]]:
    """The definition, or None and why not. A definition here is a saveable draft: it may still
    lack facts (see ``readiness``), but its references, numbers and units are sound. Warnings
    come with a definition too."""
    if not isinstance(data, Mapping):
        return None, [_error("DEFINITION_INVALID_FIELD", "a definition is a JSON object")]
    version = data.get("version")
    if isinstance(version, str) and version.split(".")[0].isdigit() \
            and int(version.split(".")[0]) != MAJOR:
        return None, [_error(
            "DEFINITION_UNSUPPORTED_VERSION", f"this reader takes version {MAJOR}.x",
            path="version", expected=f"{MAJOR}.x", observed=version,
            next_action="Open it with an RDSA that reads this version. The file is unchanged.")]
    data = upgrade(dict(data))
    data, found = normalize(data)
    if errors(found):
        return None, found
    try:
        definition = RobotDefinition.model_validate(data)
    except ValidationError as error:
        return None, [Diagnostic.model_validate(
            d.model_dump() | {"code": d.code.replace("SPEC_", "DEFINITION_", 1),
                              "category": None}) for d in _from_pydantic(error)]
    found += structure(definition)
    return (None if errors(found) else definition), found


def upgrade(data: dict[str, Any]) -> dict[str, Any]:
    """An older 1.x document in the current 1.x form. 1.0 is the first: nothing to do yet. Each
    later minor version adds a step here that only adds keys."""
    return data


def migrate_file(source: Path | str, destination: Path | str
                 ) -> tuple[RobotDefinition | None, list[Diagnostic]]:
    """Write ``source`` in the current version to a new file. The source stays as it was."""
    source, destination = Path(source), Path(destination)
    if destination.exists() or destination.resolve() == source.resolve():
        return None, [_error(
            "DEFINITION_DESTINATION_EXISTS", "a migration writes a new file, never over one",
            path=str(destination), next_action="Name a file that does not exist.")]
    definition, found = load_file(source)
    if definition is None:
        return None, found
    definition = definition.model_copy(update={"version": VERSION})
    text = to_json(definition) if destination.suffix.lower() == ".json" else to_yaml(definition)
    destination.write_text(text, encoding="utf-8")
    return definition, found


# Units, at the input boundary --------------------------------------------------------------

# SI value = value * multiply / divide. Dividing by a power of ten keeps 100 mm exactly 0.1 m.
UNITS: dict[str, dict[str, tuple[float, float]]] = {
    "length": {"m": (1, 1), "mm": (1, 1000), "cm": (1, 100), "in": (0.0254, 1)},
    "angle": {"rad": (1, 1), "deg": (math.pi, 180)},
    "mass": {"kg": (1, 1), "g": (1, 1000), "lb": (0.45359237, 1)},
    "inertia": {"kg m^2": (1, 1), "kg mm^2": (1, 10**6), "g mm^2": (1, 10**9)},
    "force": {"N": (1, 1)},
    "torque": {"N m": (1, 1)},
    "linear_velocity": {"m/s": (1, 1), "mm/s": (1, 1000)},
    "angular_velocity": {"rad/s": (1, 1), "deg/s": (math.pi, 180)},
}
SI = {"length": "m", "angle": "rad", "mass": "kg", "inertia": "kg m^2", "force": "N",
      "torque": "N m", "linear_velocity": "m/s", "angular_velocity": "rad/s"}


def _is_quantity(value: Any) -> bool:
    return isinstance(value, Mapping) and set(value) == {"value", "unit"}


def _convert(value: Any, unit: Any, dimension: str | None, path: str
             ) -> tuple[Any, Diagnostic | None]:
    if dimension is None:
        return None, _error("DEFINITION_UNIT_NOT_ALLOWED", "this field takes no unit",
                            path=path, observed=unit, next_action="Give a plain value.")
    table = UNITS[dimension]
    if not isinstance(unit, str) or unit not in table:
        known = next((d for d, t in UNITS.items() if unit in t), None)
        code = "DEFINITION_UNIT_MISMATCH" if known else "DEFINITION_UNKNOWN_UNIT"
        return None, _error(code, f"{unit!r} is not a unit of {dimension.replace('_', ' ')}",
                            path=path, observed=unit, expected=sorted(table),
                            next_action=f"Give the value in one of {', '.join(sorted(table))}.")
    numbers = value if isinstance(value, list) else [value]
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
               for n in numbers):
        return None, _error("DEFINITION_NOT_FINITE", "a quantity holds finite numbers",
                            path=path, next_action="Give finite numbers.")
    multiply, divide = table[unit]
    if unit in ("deg", "deg/s"):
        converted = [math.radians(n) for n in numbers]  # as the browser and spec.py do
    else:
        converted = [float(n) * multiply / divide for n in numbers]
    return (converted if isinstance(value, list) else converted[0]), None


def _limit_dimensions(joint_type: Any) -> dict[str, str | None]:
    if joint_type in ("revolute", "continuous"):
        return {"lower": "angle", "upper": "angle", "effort": "torque",
                "velocity": "angular_velocity", "offset": "angle"}
    if joint_type == "prismatic":
        return {"lower": "length", "upper": "length", "effort": "force",
                "velocity": "linear_velocity", "offset": "length"}
    return {}  # unknown type: a unit there is ambiguous


def normalize(data: dict[str, Any]) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Convert every {value, unit} to SI and record it under provenance."""
    found: list[Diagnostic] = []
    traces: dict[str, dict[str, Any]] = {}

    def walk(node: Any, where: str, key_path: str, context: dict[str, str | None]) -> Any:
        if _is_quantity(node):
            dimension = context.get(where.rsplit(".", 1)[-1].split("[")[0])
            value, problem = _convert(node["value"], node["unit"], dimension, where)
            if problem is not None:
                found.append(problem)
                return node
            traces[key_path] = {"provenance": "user",
                                "formula": f"{_text(node['value'])} {node['unit']} "
                                           f"as {SI[dimension or 'length']}"}
            return value
        if isinstance(node, Mapping):
            out = {}
            for key, value in node.items():
                child_where = f"{where}.{key}" if where else str(key)
                child_path = f"{key_path}.{key}" if key_path else str(key)
                out[key] = walk(value, child_where, child_path, context)
            return out
        if isinstance(node, list):
            return [walk(value, f"{where}[{i}]", key_path, context)
                    for i, value in enumerate(node)]
        return node

    base = {"translation_m": "length", "rpy_rad": "angle", "size_m": "length",
            "radius_m": "length", "length_m": "length", "mass_kg": "mass",
            "ixx": "inertia", "ixy": "inertia", "ixz": "inertia", "iyy": "inertia",
            "iyz": "inertia", "izz": "inertia"}
    out = dict(data)
    joint_types = {j.get("id"): j.get("type") for j in data.get("joints") or []
                   if isinstance(j, Mapping)}
    for collection in ("links", "joints", "frames"):
        items = data.get(collection)
        if not isinstance(items, list):
            continue
        converted = []
        for i, item in enumerate(items):
            if not isinstance(item, Mapping):
                converted.append(item)
                continue
            context: dict[str, str | None] = dict(base)
            if collection == "joints":
                context |= _limit_dimensions(item.get("type"))
                coupling = item.get("coupling")
                if isinstance(coupling, Mapping):  # the offset is in the leading joint's unit
                    lead = _limit_dimensions(joint_types.get(coupling.get("joint")))
                    own = _limit_dimensions(item.get("type"))
                    context["offset"] = own.get("offset") if lead.get("offset") == \
                        own.get("offset") else None
                for name in ("lower", "upper", "effort", "velocity", "offset"):
                    context.setdefault(name, None)
            item_id = item.get("id", i)
            node = {}
            for key, value in item.items():
                if key == "extensions":
                    node[key] = value  # kept as given: RDSA does not interpret them
                elif collection == "links" and key == "geometry" and isinstance(value, list):
                    node[key] = [
                        walk(g, f"{collection}[{i}].geometry[{j}]",
                             f"links.{item_id}.geometry.{g.get('id', j)}"
                             if isinstance(g, Mapping) else "", context)
                        for j, g in enumerate(value)]
                else:
                    node[key] = walk(value, f"{collection}[{i}].{key}",
                                     f"{collection}.{item_id}.{key}", context)
            converted.append(node)
        out[collection] = converted
    for key in data:
        if key not in ("links", "joints", "frames", "provenance", "extensions") \
                and _is_quantity(data[key]):
            found.append(_error("DEFINITION_UNIT_NOT_ALLOWED", "this field takes no unit",
                                path=key, next_action="Give a plain value."))
    if traces:
        given = dict(out.get("provenance") or {})
        for key, trace in traces.items():
            mine = dict(given.get(key) or {})
            if mine:
                mine.setdefault("formula", trace["formula"])
                given[key] = mine
            else:
                given[key] = trace
        out["provenance"] = given
    return out, found


def _text(value: Any) -> str:
    return json.dumps(value) if isinstance(value, list) else repr(value)


# Structure: what makes a draft unsaveable --------------------------------------------------


def structure(definition: RobotDefinition) -> list[Diagnostic]:
    """Unique ids, references that exist, one parent per link, no loops, unit axes, sound
    units and limits. Unknown values are not problems here."""
    found: list[Diagnostic] = []
    ids: dict[str, str] = {}
    for collection in ("links", "joints", "frames"):
        for i, item in enumerate(getattr(definition, collection)):
            where = f"{collection}[{i}].id"
            if item.id in ids:
                found.append(_error(
                    "DEFINITION_DUPLICATE_ID", f"{ids[item.id]} already has the id {item.id}",
                    path=where, entity=item.id,
                    next_action="Give each link, joint and frame its own id."))
            else:
                ids[item.id] = where.removesuffix(".id")
    source_ids: set[str] = set()
    for i, source in enumerate(definition.sources):
        if source.id in source_ids:
            found.append(_error("DEFINITION_DUPLICATE_ID", f"two sources have the id {source.id}",
                                path=f"sources[{i}].id", entity=source.id,
                                next_action="Give each source its own id."))
        source_ids.add(source.id)
    links = {link.id for link in definition.links}
    joints = {joint.id: joint for joint in definition.joints}
    for i, link in enumerate(definition.links):
        seen: set[str] = set()
        for j, geometry in enumerate(link.geometry):
            where = f"links[{i}].geometry[{j}]"
            if geometry.id in seen:
                found.append(_error("DEFINITION_DUPLICATE_ID",
                                    f"{link.id} has two geometries {geometry.id}",
                                    path=f"{where}.id", entity=geometry.id,
                                    next_action="Give each geometry of a link its own id."))
            seen.add(geometry.id)
            found += _geometry(geometry, where)
    if definition.root is not None and definition.root not in links:
        found.append(_unknown("DEFINITION_UNKNOWN_LINK", "root", definition.root, "link"))
    parents: dict[str, int] = {}
    for i, joint in enumerate(definition.joints):
        where = f"joints[{i}]"
        for end in ("parent", "child"):
            if getattr(joint, end) not in links:
                found.append(_unknown("DEFINITION_UNKNOWN_LINK", f"{where}.{end}",
                                      getattr(joint, end), "link"))
        if joint.parent == joint.child:
            found.append(_error("DEFINITION_CYCLE", f"{joint.id} joins {joint.child} to itself",
                                path=f"{where}.child", entity=joint.id,
                                next_action="Name another child link."))
        elif joint.child in parents:
            found.append(_error(
                "DEFINITION_MULTIPLE_PARENTS",
                f"{joint.child} is already the child of joints[{parents[joint.child]}]",
                path=f"{where}.child", entity=joint.child,
                next_action="A link has one parent joint: name another child link."))
        else:
            parents[joint.child] = i
        if joint.child == definition.root:
            found.append(_error("DEFINITION_ROOT_HAS_PARENT",
                                f"the root link {joint.child} is the child of {joint.id}",
                                path=f"{where}.child", entity=joint.child,
                                next_action="Make another link the root, or remove the joint."))
        found += _joint(joint, where, joints)
    found += _cycles(definition, parents)
    for i, frame in enumerate(definition.frames):
        if frame.link not in links:
            found.append(_unknown("DEFINITION_UNKNOWN_LINK", f"frames[{i}].link", frame.link,
                                  "link"))
    found += _provenance(definition, ids)
    found += _end_effector(definition, joints)
    return found


def _end_effector(definition: RobotDefinition, joints: Mapping[str, Joint]) -> list[Diagnostic]:
    tool = definition.end_effector
    if tool is None:
        return []
    found = []
    frames = {frame.id for frame in definition.frames}
    if tool.command is not None:
        lead = joints.get(tool.command.joint)
        if lead is None:
            found.append(_unknown("DEFINITION_UNKNOWN_JOINT", "end_effector.command.joint",
                                  tool.command.joint, "joint"))
        elif lead.coupling is not None or lead.type == "fixed":
            found.append(_error("DEFINITION_COMMAND_JOINT",
                                f"{lead.id} cannot take the command: it is "
                                + ("coupled" if lead.coupling else "fixed"),
                                path="end_effector.command.joint", entity=lead.id,
                                next_action="Command a moving joint that follows no other."))
    for i, contact in enumerate(tool.contacts):
        if contact not in frames:
            found.append(_unknown("DEFINITION_UNKNOWN_FRAME", f"end_effector.contacts[{i}]",
                                  contact, "frame"))
    for name, values in tool.states.items():
        for joint_id in values:
            joint = joints.get(joint_id)
            if joint is None:
                found.append(_unknown("DEFINITION_UNKNOWN_JOINT",
                                      f"end_effector.states.{name}.{joint_id}", joint_id, "joint"))
            elif joint.coupling is not None:
                found.append(_error("DEFINITION_STATE_COUPLED",
                                    f"{joint_id} follows {joint.coupling.joint}: a state gives "
                                    "the leader only", path=f"end_effector.states.{name}."
                                    f"{joint_id}", entity=joint_id))
    if tool.reference_state is not None and tool.reference_state not in tool.states:
        found.append(_error("DEFINITION_UNKNOWN_STATE", f"no state {tool.reference_state}",
                            path="end_effector.reference_state", entity=tool.reference_state,
                            expected=sorted(tool.states)))
    return found


def _unknown(code: str, path: str, entity: str, what: str) -> Diagnostic:
    return _error(code, f"no {what} has the id {entity}", path=path, entity=entity,
                  next_action=f"Name the id of a {what} of this definition.")


def _geometry(geometry: Geometry, where: str) -> list[Diagnostic]:
    found = []
    fields = {"mesh": geometry.mesh, "size_m": geometry.size_m, "radius_m": geometry.radius_m,
              "length_m": geometry.length_m}
    allowed = {"mesh": {"mesh"}, "box": {"size_m"}, "sphere": {"radius_m"},
               "cylinder": {"radius_m", "length_m"}}[geometry.shape]
    for name, value in fields.items():
        if value is not None and name not in allowed:
            found.append(_error("DEFINITION_GEOMETRY_SHAPE",
                                f"a {geometry.shape} has no {name}", path=f"{where}.{name}",
                                entity=geometry.id, next_action="Remove it or change the shape."))
    if geometry.size_m is not None and min(geometry.size_m) <= 0:
        found.append(_error("DEFINITION_INVALID_FIELD", "a box has positive sides",
                            path=f"{where}.size_m", observed=list(geometry.size_m), unit="m"))
    if geometry.mesh is not None and geometry.mesh.unit is not None \
            and geometry.mesh.unit not in MESH_UNITS:
        found.append(_error("DEFINITION_UNKNOWN_UNIT",
                            f"{geometry.mesh.unit!r} is not a length unit of a mesh",
                            path=f"{where}.mesh.unit", observed=geometry.mesh.unit,
                            expected=sorted(MESH_UNITS),
                            next_action="Give m, mm, cm or in, or leave it out if unknown."))
    return found


def _joint(joint: Joint, where: str, joints: Mapping[str, Joint]) -> list[Diagnostic]:
    found = []
    if joint.axis is not None:
        norm = math.sqrt(sum(v * v for v in joint.axis))
        if abs(norm - 1) > AXIS_TOLERANCE:
            found.append(_error("DEFINITION_AXIS_NOT_UNIT",
                                f"the axis of {joint.id} has length {norm:.9g}, not 1",
                                path=f"{where}.axis", entity=joint.id, observed=list(joint.axis),
                                next_action="Give a unit vector in the child link frame."))
        if joint.type == "fixed":
            found.append(_error("DEFINITION_AXIS_ON_FIXED", f"{joint.id} is fixed: no axis",
                                severity="warning", path=f"{where}.axis", entity=joint.id,
                                next_action="Remove the axis or change the joint type."))
    limit = joint.limit
    if limit is not None and limit.lower is not None and limit.upper is not None \
            and limit.lower > limit.upper:
        found.append(_error("DEFINITION_LIMIT_ORDER",
                            f"the lower limit of {joint.id} is above its upper limit",
                            path=f"{where}.limit.lower", entity=joint.id,
                            observed=[limit.lower, limit.upper],
                            next_action="Swap them, or correct one."))
    if limit is not None and joint.type == "fixed":
        found.append(_error("DEFINITION_LIMIT_ON_FIXED", f"{joint.id} is fixed: no limits",
                            severity="warning", path=f"{where}.limit", entity=joint.id))
    if joint.coupling is not None:
        lead = joints.get(joint.coupling.joint)
        if lead is None:
            found.append(_unknown("DEFINITION_UNKNOWN_JOINT", f"{where}.coupling.joint",
                                  joint.coupling.joint, "joint"))
        elif joint.type == "fixed" or lead.type == "fixed":
            found.append(_error("DEFINITION_COUPLING_FIXED", "a fixed joint cannot be coupled",
                                path=f"{where}.coupling", entity=joint.id,
                                next_action="Couple two moving joints."))
        else:
            chain: list[str] = [joint.id]
            here: Joint | None = lead
            while here is not None and here.coupling is not None and here.id not in chain:
                chain.append(here.id)
                here = joints.get(here.coupling.joint)
            if here is not None and here.id in chain:
                found.append(_error(
                    "DEFINITION_COUPLING_CYCLE", "the couplings form a loop: "
                    + " -> ".join([*chain, here.id]), path=f"{where}.coupling.joint",
                    entity=joint.id, observed=[*chain, here.id],
                    next_action="Let one joint of the loop move by itself."))
    return found


def _cycles(definition: RobotDefinition, parents: Mapping[str, int]) -> list[Diagnostic]:
    found, reported = [], set()
    for start in parents:
        seen: list[str] = []
        here: str | None = start
        while here is not None and here in parents and here not in seen:
            seen.append(here)
            here = definition.joints[parents[here]].parent
        if here is not None and here in seen and here not in reported:
            loop = seen[seen.index(here):]
            reported.update(loop)
            index = parents[loop[0]]
            found.append(_error(
                "DEFINITION_CYCLE", "the joints form a loop: " + " -> ".join([*loop, here]),
                path=f"joints[{index}].parent", entity=definition.joints[index].id,
                observed=[*loop, here],
                next_action="A definition is a tree: give one joint of the loop another parent."))
    return found


def _provenance(definition: RobotDefinition, ids: Mapping[str, str]) -> list[Diagnostic]:
    found = []
    collections: dict[str, tuple[Link, ...] | tuple[Joint, ...] | tuple[Frame, ...]] = {
        "links": definition.links, "joints": definition.joints,
                   "frames": definition.frames}
    sources = {source.id for source in definition.sources}
    for key, trace in definition.provenance.items():
        parts = key.split(".")
        top = parts[0]
        if top in collections:
            if len(parts) < 2 or not any(item.id == parts[1] for item in collections[top]):
                found.append(_error("DEFINITION_UNKNOWN_PROVENANCE_PATH",
                                    f"{key} names no {top[:-1]} of this definition",
                                    path=f"provenance.{key}", entity=key,
                                    next_action="Name a field by the id of its owner."))
        elif top not in RobotDefinition.model_fields and top != "schema":
            found.append(_error("DEFINITION_UNKNOWN_PROVENANCE_PATH",
                                f"{key} names no field of a definition",
                                path=f"provenance.{key}", entity=key))
        if trace.source is not None and trace.source.startswith("source:") \
                and trace.source.removeprefix("source:") not in sources:
            found.append(_unknown("DEFINITION_UNKNOWN_SOURCE", f"provenance.{key}.source",
                                  trace.source.removeprefix("source:"), "source"))
    return found


# Readiness: which facts a profile still needs ----------------------------------------------

# Facets: kinematic (tree, origins, axes, position limits, frames), geometry (mesh files, units,
# placements, sizes), drive (effort and velocity limits, which URDF requires), collision (a
# collision shape on every moving link), inertial (mass, centre of mass, inertia).
PROFILES: dict[str, tuple[str, ...]] = {
    "kinematic": ("kinematic",),
    "geometry": ("geometry",),
    "urdf": ("kinematic", "geometry", "drive"),
    "planning": ("kinematic", "geometry", "drive", "collision"),
    "dynamic": ("kinematic", "geometry", "drive", "inertial"),
}
# Every target of the registry has one (#495): webots_proto and isaac_lab_cfg simulate, so
# they need what the other simulators need; ros2_control_mock needs each joint's effort and
# velocity; gltf_scene draws the parts at their places, so it needs only their geometry (the
# kinematic structure itself is checked by validation, at every profile).
TARGET_PROFILES = {
    "ros2_description": "urdf", "urdf": "urdf", "urdf_bundle": "urdf", "xacro": "urdf",
    "moveit_config": "planning", "mjcf": "dynamic", "sdf": "dynamic", "usd_stage": "dynamic",
    "isaac_sim_usd": "dynamic", "isaac_lab_cfg": "dynamic", "webots_proto": "dynamic",
    "ros2_control_mock": "urdf", "gltf_scene": "geometry",
}
REQUIRED_FRAMES: dict[str, tuple[str, ...]] = {
    "arm": ("mount", "flange"), "end_effector": ("mount", "tcp"), "tool": ("mount", "tcp"),
    "base": ("mount", "flange"), "fixture": ("mount",), "other": ("mount",),
}


def _ask(code: str, message: str, path: str, entity: str | None, action: str,
         **extra: Any) -> Diagnostic:
    return Diagnostic(code=code, message=message, path=path, entity=entity,
                      next_action=action, **extra)


CLOSED_CHAIN = "rdsa.closed_chain"  # extensions key of joints that would close a loop


def _kinematic(d: RobotDefinition) -> list[Diagnostic]:
    found = []
    if d.extensions.get(CLOSED_CHAIN):
        loop = [j.get("id") for j in d.extensions[CLOSED_CHAIN] if isinstance(j, Mapping)]
        found.append(Diagnostic(
            code="DEFINITION_CLOSED_CHAIN", path=f"extensions.{CLOSED_CHAIN}",
            observed=loop, message="the component has a closed kinematic chain, which a tree "
            "cannot hold; the joints that close it are kept, not used",
            next_action="Model it as a tree with coupled joints, or wait for closed-chain "
                        "support. No profile is ready while it is there."))
    if not d.links:
        found.append(_ask("DEFINITION_MISSING_LINKS", "the definition has no links", "links",
                          None, "Add the links of the component."))
    if d.root is None:
        roots = sorted({link.id for link in d.links} - {j.child for j in d.joints})
        found.append(_ask("DEFINITION_MISSING_ROOT", "which link is the root is not given",
                          "root", None, "Name the root link.", expected=roots))
    else:
        reached, grew = {d.root}, True
        while grew:
            grew = False
            for joint in d.joints:
                if joint.parent in reached and joint.child not in reached:
                    reached.add(joint.child)
                    grew = True
        for i, link in enumerate(d.links):
            if link.id not in reached:
                found.append(_ask("DEFINITION_DISCONNECTED",
                                  f"{link.id} is not connected to the root {d.root}",
                                  f"links[{i}]", link.id,
                                  "Join it to the tree with a joint, or remove it."))
    for i, joint in enumerate(d.joints):
        where = f"joints[{i}]"
        if joint.origin is None:
            found.append(_ask("DEFINITION_MISSING_ORIGIN", f"the origin of {joint.id} is unknown",
                              f"{where}.origin", joint.id,
                              "Give the child link frame in the parent link frame at zero."))
        if joint.type in MOVING and joint.axis is None:
            found.append(_ask("DEFINITION_MISSING_AXIS", f"the axis of {joint.id} is unknown",
                              f"{where}.axis", joint.id,
                              "Give the joint axis as a unit vector in the child link frame."))
        if joint.type in LIMITED:
            unit = "rad" if joint.type == "revolute" else "m"
            for end in ("lower", "upper"):
                if joint.limit is None or getattr(joint.limit, end) is None:
                    found.append(_ask("DEFINITION_MISSING_LIMIT",
                                      f"the {end} limit of {joint.id} is unknown",
                                      f"{where}.limit.{end}", joint.id,
                                      f"Give the {end} position limit.", unit=unit))
    for i, frame in enumerate(d.frames):
        if frame.transform is None:
            found.append(_ask("DEFINITION_MISSING_TRANSFORM",
                              f"where {frame.id} is on {frame.link} is unknown",
                              f"frames[{i}].transform", frame.id,
                              "Give the frame in its link frame."))
    roles = {frame.role for frame in d.frames}
    for role in REQUIRED_FRAMES[d.kind]:
        if role not in roles:
            found.append(_ask("DEFINITION_MISSING_FRAME", f"a {d.kind} needs a {role} frame",
                              "frames", None, f"Add a frame with the role {role}.",
                              expected=role))
    return found


def _geometry_facts(d: RobotDefinition) -> list[Diagnostic]:
    found = []
    for i, link in enumerate(d.links):
        for j, g in enumerate(link.geometry):
            where = f"links[{i}].geometry[{j}]"
            entity = f"{link.id}.{g.id}"
            if g.origin is None:
                found.append(_ask("DEFINITION_MISSING_ORIGIN", f"where {entity} sits is unknown",
                                  f"{where}.origin", entity, "Give the geometry in its link."))
            if g.shape == "mesh":
                if g.mesh is None or g.mesh.path is None:
                    found.append(_ask("DEFINITION_MISSING_MESH", f"{entity} names no mesh file",
                                      f"{where}.mesh.path", entity, "Name the mesh file."))
                if g.mesh is None or g.mesh.unit is None:
                    found.append(_ask(
                        "DEFINITION_MISSING_UNIT",
                        f"the length unit of the mesh of {entity} is unknown",
                        f"{where}.mesh.unit", entity,
                        "Say whether the file's numbers are m, mm, cm or in.",
                        expected=sorted(MESH_UNITS)))
            needs = {"box": ("size_m",), "sphere": ("radius_m",),
                     "cylinder": ("radius_m", "length_m")}.get(g.shape, ())
            for name in needs:
                if getattr(g, name) is None:
                    found.append(_ask("DEFINITION_MISSING_SIZE",
                                      f"the {name} of {entity} is unknown", f"{where}.{name}",
                                      entity, f"Give {name} in metres.", unit="m"))
    return found


def _drive(d: RobotDefinition) -> list[Diagnostic]:
    found = []
    for i, joint in enumerate(d.joints):
        if joint.type not in LIMITED:
            continue
        units = {"effort": "N m", "velocity": "rad/s"} if joint.type == "revolute" \
            else {"effort": "N", "velocity": "m/s"}
        for name, unit in units.items():
            if joint.limit is None or getattr(joint.limit, name) is None:
                found.append(_ask("DEFINITION_MISSING_LIMIT",
                                  f"the {name} limit of {joint.id} is unknown",
                                  f"joints[{i}].limit.{name}", joint.id,
                                  f"Give the {name} limit from the drive's data.", unit=unit))
    return found


def _moved(d: RobotDefinition) -> set[str]:
    """Links that move relative to the root."""
    moving, grew = {j.child for j in d.joints if j.type in MOVING}, True
    while grew:
        grew = False
        for joint in d.joints:
            if joint.parent in moving and joint.child not in moving:
                moving.add(joint.child)
                grew = True
    return moving


def _collision(d: RobotDefinition) -> list[Diagnostic]:
    moving = _moved(d)
    return [_ask("DEFINITION_MISSING_COLLISION", f"{link.id} moves but has no collision shape",
                 f"links[{i}].geometry", link.id, "Add a collision geometry to the link.")
            for i, link in enumerate(d.links)
            if link.id in moving and not any(g.role in ("collision", "both")
                                             for g in link.geometry)]


def _inertial(d: RobotDefinition) -> list[Diagnostic]:
    found = []
    for i, link in enumerate(d.links):
        if link.id == d.root:
            continue  # held by whatever the component is mounted on
        where, inertial = f"links[{i}].inertial", link.inertial
        if inertial is None or inertial.mass_kg is None:
            found.append(_ask("DEFINITION_MISSING_MASS", f"the mass of {link.id} is unknown",
                              f"{where}.mass_kg", link.id,
                              "Give the mass, or have it estimated with a stated density.",
                              unit="kg"))
        if inertial is None or inertial.center_of_mass is None:
            found.append(_ask("DEFINITION_MISSING_CENTER_OF_MASS",
                              f"the centre of mass of {link.id} is unknown",
                              f"{where}.center_of_mass", link.id,
                              "Give the centre of mass in the link frame."))
        if inertial is None or inertial.inertia is None:
            found.append(_ask("DEFINITION_MISSING_INERTIA",
                              f"the inertia of {link.id} is unknown", f"{where}.inertia",
                              link.id, "Give the inertia about the centre of mass.",
                              unit="kg m^2"))
        elif not _physical(inertial.inertia):
            found.append(_ask("DEFINITION_INERTIA_INVALID",
                              f"the inertia of {link.id} is not a physical one",
                              f"{where}.inertia", link.id,
                              "Give positive principal moments where each is at most the sum "
                              "of the other two.", unit="kg m^2"))
    return found


def principal_moments(inertia: Inertia) -> tuple[float, float, float]:
    """Eigenvalues of the symmetric tensor, ascending (closed form for 3 x 3)."""
    a, b, c = inertia.ixx, inertia.iyy, inertia.izz
    xy, xz, yz = inertia.ixy, inertia.ixz, inertia.iyz
    off = xy * xy + xz * xz + yz * yz
    if off == 0:
        return tuple(sorted((a, b, c)))  # type: ignore[return-value]
    q = (a + b + c) / 3
    p = math.sqrt(((a - q) ** 2 + (b - q) ** 2 + (c - q) ** 2 + 2 * off) / 6)
    m = [[(a - q) / p, xy / p, xz / p], [xy / p, (b - q) / p, yz / p],
         [xz / p, yz / p, (c - q) / p]]
    det = (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
           - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
           + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    phi = math.acos(max(-1.0, min(1.0, det / 2))) / 3
    high = q + 2 * p * math.cos(phi)
    low = q + 2 * p * math.cos(phi + 2 * math.pi / 3)
    return (low, 3 * q - high - low, high)


def _physical(inertia: Inertia, tolerance: float = 1e-12) -> bool:
    """Positive principal moments, each at most the sum of the other two."""
    low, mid, high = principal_moments(inertia)
    return low > 0 and high <= low + mid + tolerance * max(high, 1e-300)


FACETS: dict[str, Callable[[RobotDefinition], list[Diagnostic]]] = {
    "kinematic": _kinematic, "geometry": _geometry_facts, "drive": _drive,
    "collision": _collision, "inertial": _inertial,
}


def readiness(definition: RobotDefinition, profile: str) -> Readiness:
    """The facts ``profile`` (one of PROFILES, or a target id of TARGET_PROFILES) still needs.
    Ready means every fact is given and consistent; it says nothing about whether the values
    are right, which the verifiers check on the exported files."""
    name = TARGET_PROFILES.get(profile, profile)
    if name not in PROFILES:
        raise DiagnosticError([_error(
            "DEFINITION_UNKNOWN_PROFILE", f"no readiness profile {profile}", observed=profile,
            expected=sorted(PROFILES), next_action="Name a profile or a target id.")])
    questions: list[Diagnostic] = []
    for facet in PROFILES[name]:
        for question in FACETS[facet](definition):
            if question not in questions:
                questions.append(question)
    return Readiness(profile=name, status="needs_input" if questions else "ready",
                     questions=tuple(questions))


def approve(definition: RobotDefinition, profile: str) -> Component:
    """The component, if ``profile`` has every fact it needs; else DiagnosticError with the
    questions. An incomplete draft never gets this handle."""
    ready = readiness(definition, profile)
    if ready.questions:
        raise DiagnosticError(ready.questions)
    return Component(identity=identity(definition), profile=ready.profile, definition=definition)


def questions(definition: RobotDefinition, profiles: Iterable[str] = tuple(PROFILES)
              ) -> dict[str, Readiness]:
    return {name: readiness(definition, name) for name in profiles}
