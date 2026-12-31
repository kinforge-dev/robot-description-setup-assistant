"""Repair plans for a robot description (#250): what to change, why, and what is still needed.

A plan is bound to the digest of the files inspection read and to the ids of the diagnostics it
addresses. It lists exact edits, each with its expected effect and how sure it is, and what the
user must supply. It never guesses a link name, a mass, an inertia, a joint limit or a TCP:

- A missing mesh is mapped only by a choice of the user (``mappings``), or when exactly one
  file in the inspected folder ends with the same last folder and file name, as after a
  package was renamed or moved ("unambiguous"). A match by file name alone is never applied
  (#158): it is a question with the candidates.
- A missing or impossible inertial is changed only with the values the user gives
  (``inertials``); otherwise it is a question.
- Everything else stays a finding that the plan does not address.

Planning only reads. rdsa.repair.apply applies a plan to a copy.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import math
import posixpath
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError
from rdsa.workspace.roots import Workspace

SCHEMA = "rdsa.repair-plan/1"
SHOWN = 10  # candidates in a question at most
DIFF = 20_000  # characters of a diff in a plan at most
MESH_CODES = ("MESH_MISSING",)
INERTIAL_CODES = ("INERTIAL_MISSING", "MASS_NOT_POSITIVE", "INERTIA_MISSING",
                  "INERTIA_NOT_POSITIVE_DEFINITE", "INERTIA_TRIANGLE_INEQUALITY")


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)


class InertialIn(Model):
    mass_kg: float = Field(gt=0)
    inertia: tuple[float, float, float, float, float, float] = Field(
        description="ixx, ixy, ixz, iyy, iyz, izz in kg m^2, about the centre of mass")
    origin_xyz_m: tuple[float, float, float] = Field(description="Centre of mass in the link")
    origin_rpy_rad: tuple[float, float, float] = (0.0, 0.0, 0.0)
    source: str = Field(description="Where the values come from, such as a CAD export")


class PlanInput(Model):
    path: str = Field(description="A URDF or a package folder, relative to the input folder")
    entry: str | None = Field(default=None, description="Which URDF, when there are several")
    mappings: dict[str, str] = Field(
        default_factory=dict, description="Mesh address as the URDF writes it -> the file that "
        "is meant, relative to path. Only what the user confirmed")
    inertials: dict[str, InertialIn] = Field(
        default_factory=dict, description="Link -> its mass and inertia, as the user gives them")
    target: str | None = Field(default=None, description="Also check what this target needs, "
                               "such as mujoco; its runtime stays not_run")


class Edit(Model):
    id: str
    file: str = Field(description="Relative to path")
    kind: Literal["set_mesh", "set_inertial"]
    entity: str = Field(description="The mesh address or the link")
    before: str
    after: str
    occurrences: int
    addresses: tuple[str, ...] = Field(description="Ids of the diagnostics it removes")
    effect: str
    confidence: Literal["user", "unambiguous"]
    evidence: str


class Need(Model):
    diagnostic: str
    field: str = Field(description="What to give in plan_repair, such as mappings[<address>]")
    question: str
    options: tuple[str, ...] = ()


class RepairPlan(Model):
    schema_version: Literal["rdsa.repair-plan/1"] = "rdsa.repair-plan/1"
    id: str = Field(description="sha256 of what the plan binds")
    input: str
    entry: str
    input_digest: str = Field(description="Of the files read when planning; apply refuses others")
    files: dict[str, str] = Field(description="sha256 of each file the edits change, before")
    diagnostics: dict[str, str] = Field(description="Id -> code: message of every finding")
    edits: tuple[Edit, ...]
    inertials: dict[str, InertialIn] = Field(description="The values the inertial edits write")
    needs: tuple[Need, ...]
    unaddressed: tuple[str, ...] = Field(description="Ids of findings no edit or need covers")
    diff: str
    diff_truncated: bool
    target: str | None


def diagnostic_id(d: Diagnostic) -> str:
    """The same finding of the same file has the same id in every inspection."""
    key = json.dumps([d.code, d.path, d.entity, d.role, d.observed], sort_keys=True,
                     default=str)
    return "dg_" + hashlib.sha256(key.encode()).hexdigest()[:16]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _scope(workspace: Workspace, path: str) -> Path:
    """The folder a repair copies: the folder that was named, or the folder of the URDF."""
    base = workspace.input_path(path)
    return base if base.is_dir() else base.parent


def _link_of(d: Diagnostic) -> str:
    return (d.entity or "").removeprefix("link:")


def _mesh_pattern(address: str) -> re.Pattern[str]:
    return re.compile(r"(\bfilename\s*=\s*)([\"'])" + re.escape(address) + r"\2")


def _replacer(new: str) -> Any:
    def replace(match: re.Match[str]) -> str:
        return f"{match.group(1)}{match.group(2)}{new}{match.group(2)}"
    return replace


def _link_block(name: str) -> re.Pattern[str]:
    return re.compile(r"<link\b[^>]*?\bname\s*=\s*([\"'])" + re.escape(name)
                      + r"\1[^>]*?(?:/>|>.*?</link\s*>)", re.S)


def _format(value: float) -> str:
    return repr(float(value) + 0.0)


def inertial_xml(values: InertialIn) -> str:
    xyz = " ".join(map(_format, values.origin_xyz_m))
    rpy = " ".join(map(_format, values.origin_rpy_rad))
    keys = ("ixx", "ixy", "ixz", "iyy", "iyz", "izz")
    inertia = " ".join(f'{k}="{_format(v)}"' for k, v in zip(keys, values.inertia, strict=True))
    return (f'<inertial><origin xyz="{xyz}" rpy="{rpy}"/><mass value="{_format(values.mass_kg)}"'
            f"/><inertia {inertia}/></inertial>")


def set_inertial(text: str, link: str, values: InertialIn) -> tuple[str, int]:
    """The text with this link's <inertial> replaced or added, and how many links changed."""
    block = _link_block(link)
    found = list(block.finditer(text))
    if len(found) != 1:
        return text, len(found)
    match = found[0]
    element = match.group(0)
    new_inertial = inertial_xml(values)
    if element.endswith("/>"):
        changed = element[:-2].rstrip() + f">{new_inertial}</link>"
    elif re.search(r"<inertial\b", element):
        changed = re.sub(r"<inertial\b.*?(?:</inertial\s*>|/>)", lambda _m: new_inertial,
                         element, count=1, flags=re.S)
    else:
        close = re.search(r"</link\s*>$", element)
        assert close is not None
        changed = element[:close.start()] + new_inertial + element[close.start():]
    return text[:match.start()] + changed + text[match.end():], 1


def _valid_inertial(link: str, values: InertialIn) -> list[Diagnostic]:
    from rdsa.inspection.inspect import eigenvalues

    numbers = (values.mass_kg, *values.inertia, *values.origin_xyz_m, *values.origin_rpy_rad)
    if not all(math.isfinite(v) for v in numbers):
        return [Diagnostic(code="REPAIR_VALUE_INVALID", entity=link, role="inertial",
                           message="the values are not finite")]
    moments = eigenvalues(*values.inertia)
    if min(moments) <= 0:
        return [Diagnostic(code="REPAIR_VALUE_INVALID", entity=link, role="inertial",
                           observed=moments, unit="kg m^2",
                           message="the inertia you gave is not positive definite",
                           next_action="Check the tensor; it is used as you give it.")]
    a, b, c = sorted(moments)
    if a + b < c * (1 - 1e-6):
        return [Diagnostic(code="REPAIR_VALUE_INVALID", entity=link, role="inertial",
                           observed=[a, b, c], unit="kg m^2",
                           message="the inertia you gave breaks the triangle inequality",
                           next_action="Check the tensor; it is used as you give it.")]
    return []


def _address(scope: Path, urdf: Path, target: Path, packages: dict[str, Path],
             original: str) -> str:
    """How the URDF should name target: as package:// if the original did and target is in a
    package of the folder, else relative to the URDF."""
    if original.startswith("package://"):
        for name, folder in sorted(packages.items(), key=lambda p: -len(p[1].parts)):
            if folder == target or folder in target.parents:
                return f"package://{name}/{target.relative_to(folder).as_posix()}"
    return posixpath.relpath(target.as_posix(), urdf.parent.as_posix())


def _candidates(files: list[Path], scope: Path, address: str) -> tuple[list[Path], int]:
    """Files whose path ends with the most trailing parts of the address, and how many."""
    tail = [p for p in address.split("://", 1)[-1].split("/") if p]
    best: list[Path] = []
    depth = 0
    for file in files:
        parts = file.relative_to(scope).parts
        n = 0
        while n < min(len(parts), len(tail)) and parts[-1 - n] == tail[-1 - n]:
            n += 1
        if n == 0:
            continue
        if n > depth:
            best, depth = [file], n
        elif n == depth:
            best.append(file)
    return best, depth


def plan(workspace: Workspace, args: PlanInput) -> tuple[RepairPlan | None, Any]:
    """The plan, and the inspection it rests on. None and the report when there is no single
    URDF to repair."""
    from rdsa.inspection import inspect_description

    report = inspect_description(workspace, args.path, entry=args.entry, target=args.target)
    if report.needs_choice or report.entry is None or report.entry.endswith(".xacro"):
        return None, report
    scope = _scope(workspace, args.path)
    entry_file = workspace.input_root.joinpath(*report.entry.split("/"))
    entry = entry_file.relative_to(scope).as_posix()
    packages = {p.name: workspace.input_root.joinpath(*p.path.split("/")) if p.path not in
                ("", ".") else workspace.input_root for p in report.packages}
    files, _links = workspace.files(workspace.relative(scope))
    meshes = [f for f in files if f.suffix.lower() in (".stl", ".dae", ".obj", ".glb",
                                                       ".gltf", ".ply")]
    text = entry_file.read_text(encoding="utf-8")
    original = text
    ids = {diagnostic_id(d): d for d in report.diagnostics}
    edits: list[Edit] = []
    needs: list[Need] = []
    covered: set[str] = set()
    problems: list[Diagnostic] = []
    by_address: dict[str, list[str]] = {}
    for key, d in ids.items():
        if d.code in MESH_CODES and isinstance(d.observed, str) and d.path == report.entry:
            by_address.setdefault(d.observed, []).append(key)
    for address, keys in sorted(by_address.items()):
        chosen = args.mappings.get(address)
        target: Path | None = None
        confidence: Literal["user", "unambiguous"] = "user"
        evidence = "the user chose it"
        if chosen is not None:
            from rdsa.workspace.roots import relative_parts

            target = scope.joinpath(*relative_parts(chosen, "mapping"))
            if not target.is_file() or target.resolve() not in {m.resolve() for m in meshes}:
                problems.append(Diagnostic(
                    code="REPAIR_MAPPING_INVALID", entity=address, observed=chosen,
                    message=f"{chosen} is not a mesh file of {args.path}",
                    next_action="Name a mesh file inside the folder being repaired."))
                continue
        else:
            found, depth = _candidates(meshes, scope, address)
            shown = tuple(f.relative_to(scope).as_posix() for f in found[:SHOWN])
            if len(found) == 1 and depth >= 2:
                target, confidence = found[0], "unambiguous"
                evidence = (f"the only file of {args.path} whose last {depth} path parts are "
                            f"those of the address")
            else:
                why = ("no file of the folder fits" if not found else
                       "only files of the same name fit, which may be other meshes (#158)"
                       if depth < 2 else "several files fit equally well")
                for key in keys:
                    needs.append(Need(
                        diagnostic=key, field=f"mappings[{address}]",
                        question=f"which file is {address}? {why}; give it, or add the file",
                        options=shown))
                    covered.add(key)
                continue
        new = _address(scope, entry_file, target, packages, address)
        pattern = _mesh_pattern(address)
        count = len(pattern.findall(text))
        text = pattern.sub(_replacer(new), text)
        roles = sorted({f"{ids[k].role} of {_link_of(ids[k])}" for k in keys})
        edits.append(Edit(
            id="", file=entry, kind="set_mesh", entity=address, before=address, after=new,
            occurrences=count, addresses=tuple(sorted(keys)),
            effect=f"the {', '.join(roles)} reads {target.relative_to(scope).as_posix()}; "
                   "nothing else changes",
            confidence=confidence, evidence=evidence))
        covered.update(keys)
    inertial_keys: dict[str, list[str]] = {}
    for key, d in ids.items():
        if d.code in INERTIAL_CODES and d.path == report.entry:
            inertial_keys.setdefault(_link_of(d), []).append(key)
    for link, values in sorted(args.inertials.items()):
        invalid = _valid_inertial(link, values)
        if invalid:
            problems += invalid
            continue
        text, count = set_inertial(text, link, values)
        if count != 1:
            problems.append(Diagnostic(
                code="REPAIR_TARGET_UNCLEAR", entity=link,
                message=f"the URDF has {count} links named {link}, not one",
                next_action="Name a link the URDF has once."))
            continue
        keys = inertial_keys.get(link, [])
        edits.append(Edit(
            id="", file=entry, kind="set_inertial", entity=link, before="", after=inertial_xml(
                values), occurrences=1, addresses=tuple(sorted(keys)),
            effect=f"link {link} gets the mass {values.mass_kg:g} kg and the inertia you gave",
            confidence="user", evidence=values.source))
        covered.update(keys)
    for link, keys in sorted(inertial_keys.items()):
        if link in args.inertials:
            continue
        for key in keys:
            needs.append(Need(
                diagnostic=key, field=f"inertials[{link}]",
                question=f"what are the mass, inertia and centre of mass of link {link}? "
                         "They are never assumed", options=()))
            covered.add(key)
    if problems:
        raise DiagnosticError(problems)
    diff = "".join(difflib.unified_diff(
        original.splitlines(keepends=True), text.splitlines(keepends=True),
        fromfile=f"a/{entry}", tofile=f"b/{entry}"))
    numbered = []
    for index, edit in enumerate(edits):
        numbered.append(edit.model_copy(update={"id": f"edit_{index + 1}"}))
    binding = {"input_digest": report.input_digest, "entry": entry,
               "edits": [e.model_dump(mode="json") for e in numbered], "target": args.target}
    plan_id = "sha256:" + _sha(json.dumps(binding, sort_keys=True).encode())
    return RepairPlan(
        id=plan_id, input=args.path, entry=entry, input_digest=report.input_digest,
        files={entry: _sha(original.encode())},
        diagnostics={k: f"{d.code}: {d.message}" for k, d in ids.items()},
        edits=tuple(numbered), needs=tuple(needs),
        inertials={e.entity: args.inertials[e.entity] for e in numbered
                   if e.kind == "set_inertial"},
        unaddressed=tuple(sorted(k for k, d in ids.items()
                                 if k not in covered and d.severity != "info")),
        diff=diff[:DIFF], diff_truncated=len(diff) > DIFF, target=args.target), report


def edited(text: str, edits: tuple[Edit, ...], inertials: dict[str, InertialIn]) -> str:
    """The text with these edits applied, as planned. ``edits`` may be a part of a plan's."""
    for edit in edits:
        if edit.kind == "set_mesh":
            text = _mesh_pattern(edit.before).sub(_replacer(edit.after), text)
        else:
            text, _count = set_inertial(text, edit.entity, inertials[edit.entity])
    return text
