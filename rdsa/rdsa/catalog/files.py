"""Find and read catalog.yaml, the file in which a ROS package lists its robots.

docs/catalog.md explains the format. Needs only PyYAML, so that the check of the robot
packages can use it too.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, fields
from pathlib import Path

import yaml

FILE_NAME = "catalog.yaml"
VERSION = 1
# The link of each kind of part that the next part goes on. frontend/src/parts.ts has the same.
FLANGES = {"arm": "tool0", "end_effector": "", "base": "mount_point"}
KINDS = {"arm": "robot", "end_effector": "end-effector", "base": "base"}


class CatalogError(ValueError):
    """A catalog.yaml that does not follow the format."""


@dataclass(frozen=True)
class Specifications:
    """Data sheet values. Zero means that the value is not known."""

    axes: int = 0
    payload_kg: float = 0.0
    reach_mm: float = 0.0
    weight_kg: float = 0.0
    repeatability_mm: float = 0.0
    collaborative: bool = False


@dataclass(frozen=True)
class Brand:
    id: str
    name: str
    website: str = ""
    repository: str = ""


@dataclass(frozen=True)
class Part:
    """An arm, end-effector or base, and the xacro macro that draws it."""

    id: str
    name: str
    brand: str
    type: str
    description: str
    specifications: Specifications
    image: Path
    package: str
    xacro: str  # path in the package
    macro: str
    prefix: str  # name of the macro's parameter for the prefix
    flange: str  # link that the next part goes on
    child: str = ""  # name of the parameter for a link that the macro puts at its end
    root: str = ""  # first link of a macro that has no parameters for parent and origin
    flange_rpy: str = "0 0 0"  # turns the next part, if the z axis of the flange is not out
    args: dict[str, str] = field(default_factory=dict)
    repository: str = ""
    # Of a gripper: its tool point, "x y z" in metres from where it is mounted. The assembly
    # puts a link <id>_tcp there (#215). Empty if the catalog gives none.
    tcp: str = ""


SPECIFICATIONS = {f.name: f.type for f in fields(Specifications)}
BRAND_KEYS = {"name", "website", "repository"}
MODEL_KEYS = {"type", "package", "xacro", "macro", "prefix", "flange", "child", "root",
              "flange_rpy", "args", "description", "tcp"}


def find_files() -> list[Path]:
    """The catalog.yaml of every package in the sourced ROS workspaces."""
    from ament_index_python.packages import get_packages_with_prefixes

    paths = (Path(prefix, "share", name, FILE_NAME)
             for name, prefix in sorted(get_packages_with_prefixes().items()))
    return [path for path in paths if path.is_file()]


def _kind(node: object) -> str:
    """What a YAML value is, for a message."""
    for types, name in ((dict, "a mapping"), (list, "a list"), (str, "text"), (bool, "yes or no"),
                        ((int, float), "a number")):
        if isinstance(node, types):
            return name
    return "nothing" if node is None else type(node).__name__


def _mapping(node: object, where: str) -> dict:
    if not isinstance(node, dict):
        raise CatalogError(f"{where}: expected a mapping, not {_kind(node)}")
    return node


def _known(node: object, allowed: set[str], where: str) -> dict:
    unknown = sorted(map(str, set(_mapping(node, where)) - allowed))
    if unknown:
        raise CatalogError(f"{where}: unknown key {', '.join(unknown)}")
    return node  # type: ignore[return-value]  # _mapping checked it


def _model(node: dict, where: str) -> None:
    """Check the values that a brand and a part have in common, and the text of a brand."""
    for key in (MODEL_KEYS | BRAND_KEYS) & node.keys() - {"args"}:
        _text(node[key], f"{where}: {key}")
    if "args" in node:
        for key, value in _mapping(node["args"], f"{where}: args").items():
            if not isinstance(value, list):  # xacro can take one
                _text(value, f"{where}: args: {key}")


def _text(node: object, where: str) -> None:
    """Numbers and booleans are fine, because YAML makes them of unquoted text."""
    if not isinstance(node, (str, int, float)):
        raise CatalogError(f"{where}: expected text, not {_kind(node)}")


def _specifications(node: dict, where: str) -> Specifications:
    values = {}
    for name in SPECIFICATIONS.keys() & node.keys():
        value, wanted = node[name], type(getattr(Specifications, name))
        allowed = (int, float) if wanted is float else wanted
        if not isinstance(value, allowed) or (
                wanted is not bool and (isinstance(value, bool) or not 0 < value < math.inf)):
            raise CatalogError(f"{where}: {name} cannot be {value!r}")
        values[name] = wanted(value)
    return Specifications(**values)


def _rpy(text: str, where: str, key: str = "flange_rpy") -> str:
    """Three finite numbers, written so that no turn is always "0 0 0"."""
    try:
        values = [float(word) for word in text.split()]
    except ValueError:
        values = []
    if len(values) != 3 or not all(map(math.isfinite, values)):
        raise CatalogError(f"{where}: {key} must be three numbers, not {text!r}")
    return " ".join(repr(value + 0.0).removesuffix(".0") for value in values)


def _part(part_id: str, own: dict, brand: Brand, shared: dict, package: str, folder: Path) -> Part:
    where = f"{folder / FILE_NAME}: {part_id}"
    if not re.fullmatch(r"[a-z][a-z0-9_]*", str(part_id)):
        raise CatalogError(f"{where}: an id is made of a-z, 0-9 and _")
    _known(own, MODEL_KEYS | SPECIFICATIONS.keys() | {"name"}, where)
    if not own.get("name"):
        raise CatalogError(f"{where}: name is missing")
    _model(own, where)

    def value(key: str, default: str) -> str:
        return str(own.get(key, shared.get(key, default))).replace("{id}", part_id)

    kind = value("type", "arm")
    if kind not in FLANGES:
        raise CatalogError(f"{where}: type cannot be {kind!r}")
    specifications = _specifications(own, where)
    tcp = value("tcp", "")
    if tcp and kind != "end_effector":
        raise CatalogError(f"{where}: only an end-effector has a tcp")
    working = "collaborative " if specifications.collaborative else "industrial "
    in_package = value("package", package)
    args = {**shared.get("args", {}), **own.get("args", {})}
    return Part(
        id=part_id,
        name=str(own["name"]),
        brand=brand.id,
        type=kind,
        description=value(
            "description", f"{brand.name} {working if kind == 'arm' else ''}{KINDS[kind]}"),
        specifications=specifications,
        image=folder / "images" / f"{part_id}.webp",
        package=in_package,
        xacro=value("xacro", "urdf/{id}_macro.xacro"),
        macro=value("macro", "{id}"),
        prefix=value("prefix", "prefix"),
        flange=value("flange", FLANGES[kind]),
        child=value("child", ""),
        root=value("root", ""),
        flange_rpy=_rpy(value("flange_rpy", "0 0 0"), where),
        args={key: str(text).replace("{id}", part_id).replace("{package}", in_package)
              for key, text in args.items()},
        repository=brand.repository,
        tcp=_rpy(tcp, where, "tcp") if tcp else "",
    )


def read_file(path: Path, package: str) -> tuple[list[Brand], list[Part]]:
    """Read one catalog.yaml. Raise CatalogError if it breaks the format."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise CatalogError(f"{path}: {error}") from error
    data = _known(data, {"catalog_version", "brands"}, str(path))
    if data.get("catalog_version") != VERSION:
        raise CatalogError(f"{path}: catalog_version must be {VERSION}")
    brands, parts = [], []
    for brand_id, node in _mapping(data.get("brands"), f"{path}: brands").items():
        where = f"{path}: {brand_id}"
        if not isinstance(brand_id, str):
            raise CatalogError(f"{where}: expected text as the id, not {_kind(brand_id)}")
        _known(node, BRAND_KEYS | MODEL_KEYS | {"parts"}, where)
        if not node.get("name"):
            raise CatalogError(f"{where}: name is missing")
        _model(node, where)
        brand = Brand(brand_id, **{key: str(node[key]) for key in BRAND_KEYS & node.keys()})
        brands.append(brand)
        entries = {} if node.get("parts") is None else node["parts"]
        parts += [_part(part_id, _mapping(own, f"{where}: {part_id}"),
                        brand, node, package, path.parent)
                  for part_id, own in _mapping(entries, f"{where}: parts").items()]
    return brands, parts
