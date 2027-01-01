"""The Isaac Lab asset configuration of a verified Isaac Sim stage (#259). EXPERIMENTAL.

``isaac_lab_cfg`` writes the ``isaac_sim_usd`` stage (#256) as it is, and beside it, in a folder
of its own so that the stage keeps its digest:

- ``<name>_cfg.py``: an ``ArticulationCfg`` for Isaac Lab, prim path ``{ENV_REGEX_NS}/Robot``,
  the USD file by a path relative to itself, the initial root and joint state and one
  ``ImplicitActuatorCfg`` per actuator group. On import it reads the stage's digest again and
  refuses to load other bytes;
- ``isaac_lab.json``: the USD digest, the runtime pair, joint and body names, limits, initial
  state, the groups and which DOFs each one drives, and for every value where it came from
  (``caller``, ``model`` or ``rdsa``).

Nothing is guessed: every moving joint that is not a mimic follower is in exactly one group,
each group gives stiffness and damping (zero for both is the deliberate ``passive`` policy), and
an initial joint value outside the limits must come from the caller. Rewards, observations and
policies are not part of this target.

Levels: ``config`` (CPU: the record against the stage, the groups, the Python compiles, the
digest) and ``runtime`` (the Isaac Sim runtime check of #256 on the same bytes, then a headless
Isaac Lab scene with two clones: reset, a bounded input to one, isolation, finite state and
deterministic initialisation). No Isaac Sim, no Isaac Lab or another pair: ``not_run``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from rdsa.contracts.diagnostics import Check, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import Runtime, identify

from . import ANY_SOURCE, ExportJob, ExportOutput, Options, Probe, Target, Verifier
from .isaac import (
    ACTIVE,
    ISAAC_LAB_VERSION,
    ISAAC_SIM_VERSION,
    NOTES,
    SUPPORT,
    IsaacOptions,
    export_isaac,
    find_stage,
)

SCHEMA = "rdsa.isaac-lab/1"
LEVELS: dict[str, tuple[str, ...]] = {
    "config": ("isaac_lab_config",),
    "runtime": ("isaac_lab_config", "isaac_stage", "isaac_runtime", "isaac_lab_runtime"),
}


class Actuators(Options):
    """One Isaac Lab actuator group, SI units (per rad or per m)."""

    joints: tuple[str, ...] = Field(min_length=1, description="Regular expressions over "
                                                              "whole joint names")
    policy: Literal["actuated", "passive"]
    stiffness: float | None = Field(default=None, ge=0)
    damping: float | None = Field(default=None, ge=0)
    effort_limit: float | None = Field(default=None, gt=0)
    velocity_limit: float | None = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _gains(self) -> Actuators:
        if self.policy == "actuated" and (self.stiffness is None or self.damping is None):
            raise ValueError("an actuated group needs stiffness and damping")
        if self.policy == "passive" and (self.stiffness or self.damping):
            raise ValueError("a passive group has stiffness and damping 0 or none")
        return self


class InitialState(Options):
    pos: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rot: tuple[float, float, float, float] = (1.0, 0.0, 0.0, 0.0)  # w x y z, as Isaac Lab
    joint_pos: dict[str, float] = Field(default_factory=dict,
                                        description="Joint name -> rad or m; others zero")


class LabOptions(Options):
    isaac: IsaacOptions = Field(default_factory=IsaacOptions,
                                description="The options of the isaac_sim_usd stage")
    actuators: dict[str, Actuators] = Field(default_factory=dict)
    init_state: InitialState | None = None
    isaac_lab_version: Literal["3.0"] = "3.0"
    steps: int = Field(default=120, ge=1, le=5000)
    timeout_s: float = Field(default=900, gt=0, le=3600)


def groups(model, actuators: dict[str, Actuators]) -> tuple[dict[str, str], list[Diagnostic]]:
    """Group of each DOF; unmatched expressions, overlaps, joints in no group."""
    names = [j.name for j in model.joints]
    owner: dict[str, str] = {}
    problems: list[Diagnostic] = []
    for group, spec in sorted(actuators.items()):
        for pattern in spec.joints:
            try:
                matched = [n for n in names if re.fullmatch(pattern, n)]
            except re.error as error:
                problems.append(Diagnostic(code="TARGET_ACTUATOR_PATTERN", entity=group,
                                           observed=pattern, message=str(error)))
                continue
            if not matched:
                problems.append(Diagnostic(
                    code="TARGET_ACTUATOR_UNMATCHED", entity=group, observed=pattern,
                    path=f"options.actuators.{group}.joints", expected=names[:20],
                    message=f"{pattern!r} of group {group} matches no joint",
                    next_action="Correct the expression; Isaac Lab would fail or skip it."))
            for name in matched:
                joint = model.joint(name)
                if joint.type not in ACTIVE or joint.mimic is not None:
                    problems.append(Diagnostic(
                        code="TARGET_ACTUATOR_NOT_ACTIVE", entity=name, observed=joint.type,
                        message=f"{name} cannot have an actuator"))
                elif owner.get(name, group) != group:
                    problems.append(Diagnostic(
                        code="TARGET_ACTUATOR_OVERLAP", entity=name,
                        observed=[owner[name], group],
                        message=f"{name} is in groups {owner[name]} and {group}",
                        next_action="Isaac Lab takes one; put each joint in one group."))
                else:
                    owner[name] = group
                    if spec.policy == "actuated" and spec.effort_limit is None and (
                            joint.limit is None or not joint.limit.effort):
                        problems.append(Diagnostic(
                            code="TARGET_ACTUATOR_EFFORT_UNKNOWN", entity=name,
                            path=f"options.actuators.{group}.effort_limit",
                            message=f"{name} has no effort limit and {group} gives none"))
    for joint in model.joints:
        if joint.type in ACTIVE and joint.mimic is None and joint.name not in owner:
            problems.append(Diagnostic(
                code="TARGET_ACTUATOR_MISSING", entity=joint.name, path="options.actuators",
                message=f"{joint.name} is in no actuator group",
                next_action="Add it, with policy passive if nothing drives it."))
    return owner, problems


def initial_state(model, given: InitialState | None) -> tuple[dict[str, Any], list[Diagnostic]]:
    """Each value with its source; a default of zero outside the limits is refused."""
    state = given or InitialState()
    problems = []
    joints: dict[str, dict[str, Any]] = {}
    known = {j.name for j in model.joints}
    for name in sorted(state.joint_pos):
        if name not in known:
            problems.append(Diagnostic(code="TARGET_INIT_UNKNOWN_JOINT", entity=name,
                                       path=f"options.init_state.joint_pos.{name}",
                                       message=f"{name} is not a joint of the model"))
    for joint in model.joints:
        if joint.type not in ACTIVE or joint.mimic is not None:
            continue
        caller = joint.name in state.joint_pos
        value = state.joint_pos.get(joint.name, 0.0)
        limit = joint.limit
        inside = limit is None or ((limit.lower is None or value >= limit.lower - 1e-12)
                                   and (limit.upper is None or value <= limit.upper + 1e-12))
        if not inside:
            problems.append(Diagnostic(
                code="TARGET_INIT_OUTSIDE_LIMITS", entity=joint.name, observed=value,
                expected=[limit.lower, limit.upper] if limit else None,
                path=f"options.init_state.joint_pos.{joint.name}",
                message=f"the initial value of {joint.name} is outside its limits"
                        + ("" if caller else ", and zero was not given by you"),
                next_action="Give an initial value inside the limits."))
        joints[joint.name] = {"value": value, "source": "caller" if caller else "rdsa: zero"}
    return {"pos": {"value": list(state.pos), "source": "caller" if given else "rdsa"},
            "rot_wxyz": {"value": list(state.rot), "source": "caller" if given else "rdsa"},
            "joint_pos": joints}, problems


def record_of(model, options: LabOptions, owner: dict[str, str], init: dict[str, Any],
              stage: Path, digest: str) -> dict[str, Any]:
    isaac = json.loads((stage / "isaac.json").read_text(encoding="utf-8"))
    mapping: dict[str, list[str]] = {}
    for name, group in sorted(owner.items()):
        mapping.setdefault(group, []).append(name)
    actuators = {}
    for group, spec in sorted(options.actuators.items()):
        efforts = {n: model.joint(n).limit.effort for n in mapping.get(group, [])
                   if model.joint(n).limit is not None}
        actuators[group] = {
            "policy": spec.policy, "joints_expr": list(spec.joints),
            "dofs": mapping.get(group, []),
            "stiffness": {"value": spec.stiffness or 0.0,
                          "source": "caller" if spec.stiffness is not None else "rdsa: passive"},
            "damping": {"value": spec.damping or 0.0,
                        "source": "caller" if spec.damping is not None else "rdsa: passive"},
            "effort_limit": {"value": spec.effort_limit, "source": "caller"}
            if spec.effort_limit is not None else {"value": efforts, "source": "model"},
            "velocity_limit": {"value": spec.velocity_limit, "source": "caller"}
            if spec.velocity_limit is not None else {"value": None, "source": "model (USD)"},
        }
    return {
        "schema": SCHEMA, "experimental": True,
        "runtime_pair": {"isaac_sim": ISAAC_SIM_VERSION, "isaac_lab": ISAAC_LAB_VERSION},
        "usd": {"folder": stage.name, "layer": isaac["layer"], "digest": digest},
        "prim_path": "{ENV_REGEX_NS}/Robot",
        "root_attachment": isaac["root_attachment"]["kind"],
        "joints": {j.name: {"type": j.type,
                            "lower": j.limit.lower if j.limit else None,
                            "upper": j.limit.upper if j.limit else None,
                            "mimic": j.mimic.joint if j.mimic else None}
                   for j in model.joints if j.type in ACTIVE},
        "bodies": sorted(isaac["links"]),
        "init_state": init, "actuators": actuators,
        "steps": options.steps,
    }


def python_of(name: str, record: dict[str, Any]) -> str:
    """The configuration module. Values are written as Python literals from the record."""
    actuators = []
    for group, spec in record["actuators"].items():
        effort = spec["effort_limit"]["value"]
        actuators.append(
            f"        {group!r}: ImplicitActuatorCfg(\n"
            f"            joint_names_expr={spec['joints_expr']!r},\n"
            f"            stiffness={spec['stiffness']['value']!r},\n"
            f"            damping={spec['damping']['value']!r},\n"
            + (f"            effort_limit_sim={effort!r},\n" if effort is not None else "")
            + (f"            velocity_limit_sim={spec['velocity_limit']['value']!r},\n"
               if spec["velocity_limit"]["value"] is not None else "")
            + "        ),")
    joint_pos = {n: v["value"] for n, v in record["init_state"]["joint_pos"].items()}
    return f'''"""Isaac Lab configuration of {name}, written by RDSA (isaac_lab_cfg, EXPERIMENTAL).

Isaac Sim {record["runtime_pair"]["isaac_sim"]},
Isaac Lab {record["runtime_pair"]["isaac_lab"]}.
isaac_lab.json beside this file says where each value came from. Do not edit the values here
without editing it; the USD is refused if its bytes are not the ones this was written for.
"""
import hashlib
import os

import isaaclab.sim as sim_utils
from isaaclab.actuators import ImplicitActuatorCfg
from isaaclab.assets import ArticulationCfg

HERE = os.path.dirname(os.path.abspath(__file__))
STAGE = os.path.normpath(os.path.join(HERE, "..", {record["usd"]["folder"]!r}))
USD_PATH = os.path.join(STAGE, {record["usd"]["layer"]!r})
USD_DIGEST = {record["usd"]["digest"]!r}


def stage_digest(top=STAGE):
    """rdsa.contracts.evidence.inventory_digest of the stage folder."""
    lines = []
    for folder, folders, names in os.walk(top):
        folders.sort()
        for file in names:
            path = os.path.join(folder, file)
            with open(path, "rb") as stream:
                digest = hashlib.sha256(stream.read()).hexdigest()
            shown = os.path.relpath(path, top).replace(os.sep, "/")
            lines.append((shown, f"{{digest}} {{os.path.getsize(path)}} {{shown}}\\n"))
    text = "".join(line for _, line in sorted(lines))
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


if os.environ.get("RDSA_SKIP_DIGEST") != "1" and stage_digest() != USD_DIGEST:
    raise RuntimeError(f"{{STAGE}} is not the USD this configuration was written for")

ROBOT_CFG = ArticulationCfg(
    prim_path={record["prim_path"]!r},
    spawn=sim_utils.UsdFileCfg(usd_path=USD_PATH),
    init_state=ArticulationCfg.InitialStateCfg(
        pos={tuple(record["init_state"]["pos"]["value"])!r},
        rot={tuple(record["init_state"]["rot_wxyz"]["value"])!r},
        joint_pos={joint_pos!r},
        joint_vel={{".*": 0.0}},
    ),
    actuators={{
{chr(10).join(actuators)}
    }},
)
'''


def _isaac_export(job: ExportJob, destination: Path) -> ExportOutput:
    options: LabOptions = job.options  # type: ignore[assignment]
    return export_isaac(ExportJob(model=job.model, options=options.isaac,
                                  destination=destination, source=job.source))


def export_lab(job: ExportJob) -> ExportOutput:
    options: LabOptions = job.options  # type: ignore[assignment]
    owner, problems = groups(job.model, options.actuators)
    init, more = initial_state(job.model, options.init_state)
    if problems + more:
        raise DiagnosticError(problems + more)
    base = _isaac_export(job, job.destination)
    stage = find_stage(job.destination)
    digest = identify(stage).digest
    record = record_of(job.model, options, owner, init, stage, digest)
    folder = job.destination / f"{stage.name}_isaac_lab"
    folder.mkdir()
    name = stage.name
    (folder / "isaac_lab.json").write_text(json.dumps(record, indent=1, sort_keys=True) + "\n",
                                           encoding="utf-8")
    (folder / f"{name}_cfg.py").write_text(python_of(name, record), encoding="utf-8")
    prefix = folder.relative_to(job.destination).as_posix()
    return ExportOutput(
        files=tuple(sorted(base.files + (f"{prefix}/isaac_lab.json", f"{prefix}/{name}_cfg.py"))),
        entry=f"{prefix}/{name}_cfg.py", losses=base.losses,
        assumptions=tuple(base.assumptions) + (
            f"Written for Isaac Lab {ISAAC_LAB_VERSION} with Isaac Sim {ISAAC_SIM_VERSION}; "
            "EXPERIMENTAL until a runtime verification has passed.",
            "Isaac Lab actuators replace the USD drives of the stage when the scene starts.",
            "No rewards, observations or policies are configured."))


def find_config(path: Path) -> Path:
    if (path / "isaac_lab.json").is_file():
        return path
    found = [c for c in path.iterdir() if (c / "isaac_lab.json").is_file()] \
        if path.is_dir() else []
    if len(found) != 1:
        raise DiagnosticError([Diagnostic(code="ARTIFACT_NOT_FOUND", entity=path.name,
                                          message="no single folder with isaac_lab.json here")])
    return found[0]


def config_check(folder: Path) -> Check:
    """CPU: the configuration against the stage beside it."""
    problems: list[Diagnostic] = []
    record = json.loads((folder / "isaac_lab.json").read_text(encoding="utf-8"))
    stage = folder.parent / record["usd"]["folder"]
    if not stage.is_dir():
        return Check(id="isaac_lab_config", status="fail", diagnostics=(Diagnostic(
            code="ARTIFACT_NOT_FOUND", entity=record["usd"]["folder"],
            message="the USD stage is not beside the configuration"),))
    digest = identify(stage).digest
    if digest != record["usd"]["digest"]:
        problems.append(Diagnostic(
            code="ARTIFACT_CHANGED", entity=record["usd"]["folder"],
            expected=record["usd"]["digest"], observed=digest,
            message="the USD is not the one the configuration was written for",
            next_action="Export again; never point a configuration at other bytes."))
    pair = record["runtime_pair"]
    if pair != {"isaac_sim": ISAAC_SIM_VERSION, "isaac_lab": ISAAC_LAB_VERSION}:
        problems.append(Diagnostic(code="RUNTIME_ISAAC_PAIR_MISMATCH", observed=pair,
                                   expected=[ISAAC_SIM_VERSION, ISAAC_LAB_VERSION],
                                   message="the configuration is for another runtime pair"))
    dofs = [n for n, j in record["joints"].items() if j["mimic"] is None]
    seen: dict[str, str] = {}
    for group, spec in record["actuators"].items():
        for pattern in spec["joints_expr"]:
            matched = [n for n in record["joints"] if re.fullmatch(pattern, n)]
            if not matched:
                problems.append(Diagnostic(code="TARGET_ACTUATOR_UNMATCHED", entity=group,
                                           observed=pattern,
                                           message=f"{pattern!r} matches no joint"))
            for name in matched:
                if seen.get(name, group) != group:
                    problems.append(Diagnostic(code="TARGET_ACTUATOR_OVERLAP", entity=name,
                                               observed=[seen[name], group],
                                               message=f"{name} is in two groups"))
                seen[name] = group
        for key in ("stiffness", "damping"):
            if spec[key]["value"] is None:
                problems.append(Diagnostic(code="TARGET_ACTUATOR_GAIN_UNKNOWN", entity=group,
                                           message=f"{key} of {group} is not known"))
    for name in dofs:
        if name not in seen:
            problems.append(Diagnostic(code="TARGET_ACTUATOR_MISSING", entity=name,
                                       message=f"{name} is in no actuator group"))
    names = json.loads((stage / "names.json").read_text(encoding="utf-8"))
    for name in record["joints"]:
        if name not in names["joints"]:
            problems.append(Diagnostic(code="JOINT_PRIM_MISSING", entity=name,
                                       message=f"{name} is not in the stage's names.json"))
    module = next(folder.glob("*_cfg.py"), None)
    if module is None:
        problems.append(Diagnostic(code="ARTIFACT_NOT_FOUND", entity="*_cfg.py",
                                   message="the configuration module is missing"))
    else:
        source = module.read_text(encoding="utf-8")
        try:
            compile(source, module.name, "exec")
        except SyntaxError as error:
            problems.append(Diagnostic(code="ARTIFACT_SYNTAX", entity=module.name,
                                       message=str(error)))
        if record["usd"]["digest"] not in source:
            problems.append(Diagnostic(code="ARTIFACT_CHANGED", entity=module.name,
                                       message="the module names another USD digest"))
    summary = (f"{len(record['actuators'])} groups over {len(seen)} DOFs, USD "
               f"{record['usd']['digest'][:19]}; CPU check only, not an Isaac Lab result")
    return Check(id="isaac_lab_config", status="fail" if problems else "pass",
                 summary=summary, diagnostics=tuple(problems))


def lab_verify(path: Path, level: str, options: Options) -> list[Check]:
    from .isaac import isaac_verify

    if level not in LEVELS:
        raise ValueError(f"no level {level}: one of {', '.join(LEVELS)}")
    folder = find_config(path)
    checks = [config_check(folder)]
    if level == "runtime":
        record = json.loads((folder / "isaac_lab.json").read_text(encoding="utf-8"))
        stage = folder.parent / record["usd"]["folder"]
        lab: LabOptions = options  # type: ignore[assignment]
        sim = isaac_verify(stage, "runtime", getattr(lab, "isaac", IsaacOptions()))
        checks += sim
        if checks[0].status != "pass" or sim[-1].status != "pass":
            checks.append(Check(id="isaac_lab_runtime", status="not_run",
                                summary="the configuration or the Isaac Sim run did not pass "
                                        "on these bytes"))
        else:
            from rdsa.verify.isaac_lab import runtime_check

            checks.append(runtime_check(folder, record, lab))
    return checks


def lab_probe(level: str) -> Probe:
    if level == "config":
        return Probe(available=True)
    from rdsa.verify.isaac_lab import probe

    return probe()


def lab_runtimes() -> tuple[Runtime, ...]:
    from rdsa.verify.isaac_lab import probe

    return probe().runtimes


def isaac_lab_cfg() -> Target:
    from .isaac import usd_probe

    return Target(
        id="isaac_lab_cfg", format="Isaac Lab ArticulationCfg",
        title="Isaac Lab asset configuration (experimental)", version="rdsa.isaac-lab/1",
        target_version=ISAAC_LAB_VERSION, options=LabOptions, support=SUPPORT,
        export=export_lab, probe=usd_probe,
        verifier=Verifier(levels=LEVELS, verify=lab_verify, probe=lab_probe,
                          runtime=lab_runtimes),
        notes=NOTES, sources=ANY_SOURCE)  # the stage it wraps copies every mesh
