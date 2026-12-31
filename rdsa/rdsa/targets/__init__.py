"""Exporters, their verifiers and what a conversion loses (#238).

A target is registered with an id, a format, the version of the runtime it is for, an options
model, what it does with each feature of a model, a probe for what it needs, an exporter and an
optional verifier. MCP, HTTP and the CLI only look targets up here, so a new target needs no edit
of them. Heavy libraries are imported by a target's own functions, when they run.

Before anything is written, ``preflight`` says what happens to each feature of the model:
preserved, mapped (the same meaning in another form), approximated, unsupported, or unchecked
(the target does not say). In strict mode an unsupported feature stops the export, and an
approximation always needs the caller to allow it by name; both are kept in the loss report.

Version policy: an id names one meaning. A target that changes what it writes for the same
options gets a new ``version``; reports name it (rdsa.contracts.evidence.Producer.exporter).
"""
from __future__ import annotations

import fnmatch
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from rdsa.contracts.diagnostics import Check, Contract, Diagnostic, DiagnosticError
from rdsa.contracts.evidence import Runtime
from rdsa.contracts.model import ResolvedModel

Support = Literal["preserved", "mapped", "approximated", "unsupported", "unchecked"]
SHOWN = 20  # entities named per loss; the count says how many there are


class Options(BaseModel):
    """The base of a target's options: unknown keys and non-finite numbers are refused."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Loss(Contract):
    kind: Support
    feature: str  # such as joint.mimic, geometry.mesh.collision, extension.gazebo
    source_entities: tuple[str, ...] = ()  # links, joints, frames of the model
    count: int = 0
    target_entity: str | None = None
    detail: str | None = None


class Probe(Contract):
    """What a target needs, and whether it is here. Never starts a simulator."""

    available: bool
    runtimes: tuple[Runtime, ...] = ()
    missing: tuple[Diagnostic, ...] = ()


class Preflight(Contract):
    target: str
    strict: bool
    allowed: tuple[str, ...] = ()  # approximations the caller allowed
    losses: tuple[Loss, ...] = ()
    blocked: tuple[Diagnostic, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.blocked


class ExportOutput(Contract):
    files: tuple[str, ...]  # relative to the destination
    assumptions: tuple[str, ...] = ()
    losses: tuple[Loss, ...] = ()
    entry: str | None = None  # the file a user opens first, such as the package folder
    # Source address -> path of its copy under the destination, for each mesh copied as it was,
    # so that each copy is checked against its own source (#453). None: found by path.
    staged: dict[str, str] | None = None


@dataclass(frozen=True)
class ExportJob:
    model: ResolvedModel
    options: Options
    destination: Path  # an empty folder the caller owns; it publishes it afterwards
    source: Any = None  # what the target needs beside the model, such as rdsa.service.Model


@dataclass(frozen=True)
class Verifier:
    # The checks each level requires, such as {"generated": (...), "build": (...)}.
    levels: Mapping[str, tuple[str, ...]]
    verify: Callable[[Path, str, Options], list[Check]]
    probe: Callable[[str], Probe] = field(default=lambda _level: Probe(available=True))
    runtime: Callable[[], tuple[Runtime, ...]] = field(default=tuple)


@dataclass(frozen=True)
class Target:
    id: str
    format: str  # such as "ROS 2 package", "URDF"
    title: str
    version: str  # of what it writes: a new version when the output changes
    target_version: str  # the runtime or format version it is for, such as jazzy
    options: type[Options]
    support: Mapping[str, Support]  # feature pattern -> support; fnmatch patterns allowed
    export: Callable[[ExportJob], ExportOutput]
    probe: Callable[[], Probe] = field(default=lambda: Probe(available=True))
    verifier: Verifier | None = None
    notes: Mapping[str, str] = field(default_factory=dict)  # feature pattern -> what happens

    def support_of(self, feature: str) -> tuple[Support, str | None]:
        for pattern, support in self.support.items():
            if fnmatch.fnmatchcase(feature, pattern):
                note = next((n for p, n in self.notes.items()
                             if fnmatch.fnmatchcase(feature, p)), None)
                return support, note
        return "unchecked", None


def features(model: ResolvedModel) -> dict[str, list[str]]:
    """The features of a model, each with the entities that have it."""
    found: dict[str, list[str]] = {}

    def add(feature: str, entity: str) -> None:
        found.setdefault(feature, []).append(entity)

    for joint in model.joints:
        add(f"joint.{joint.type}", joint.name)
        if joint.mimic is not None:
            add("joint.mimic", joint.name)
    for link in model.links:
        if link.inertial is not None:
            add("inertial", link.name)
        for geometry in link.geometry:
            if geometry.shape == "mesh":
                add(f"geometry.mesh.{geometry.role}", link.name)
            elif geometry.shape != "none":
                add(f"geometry.{geometry.shape}.{geometry.role}", link.name)
            if geometry.material:
                add("material", link.name)
    for frame in model.frames:
        if frame.name.endswith(".tcp"):
            add("frame.tcp", frame.name)
    for extension in model.extensions:
        add(f"extension.{extension.tag}", extension.name or extension.tag)
    # Each joint that closes a loop (ResolvedModel 1.1 relations); a 1.0 model names the link.
    for relation in model.relations:
        if relation.kind == "loop_closure":
            add("kinematic.closed_loop", relation.joint)
    if not model.relations:
        for problem in model.unsupported:
            if problem.code == "KINEMATIC_LOOP_UNSUPPORTED":
                add("kinematic.closed_loop", problem.entity or "")
    return dict(sorted(found.items()))


class Registry:
    def __init__(self) -> None:
        self._targets: dict[str, Target] = {}

    def register(self, target: Target) -> Target:
        if target.id in self._targets:
            raise DiagnosticError([Diagnostic(
                code="TARGET_DUPLICATE", entity=target.id, category="internal",
                message=f"a target with the id {target.id} is registered already",
                next_action="Give the new target its own id.")])
        if not target.id or not target.id.replace("_", "").isalnum() or not target.id.islower():
            raise DiagnosticError([Diagnostic(code="TARGET_ID_INVALID", entity=target.id,
                                              category="internal",
                                              message="a target id is lower case, digits and _")])
        self._targets[target.id] = target
        return target

    def ids(self) -> list[str]:
        return sorted(self._targets)

    def get(self, target_id: str) -> Target:
        target = self._targets.get(target_id)
        if target is None:
            raise DiagnosticError([Diagnostic(
                code="TARGET_UNKNOWN", entity=target_id, expected=self.ids(),
                observed=target_id, message=f"there is no target {target_id}",
                next_action=f"Use one of {', '.join(self.ids())}.")])
        return target

    def options(self, target_id: str, given: Mapping[str, Any] | None) -> Options:
        target = self.get(target_id)
        try:
            return target.options.model_validate(dict(given or {}))
        except ValidationError as error:
            raise DiagnosticError([Diagnostic(
                code="TARGET_OPTIONS_INVALID", entity=target_id,
                path="options." + ".".join(map(str, item["loc"])), message=item["msg"],
                next_action="Correct the option; capabilities list the schema.")
                for item in error.errors()]) from error

    def preflight(self, model: ResolvedModel, target_id: str, *, strict: bool = True,
                  allow: tuple[str, ...] | frozenset[str] = ()) -> Preflight:
        """What the target does with each feature, before anything is written."""
        target = self.get(target_id)
        losses, blocked = [], []
        for feature, entities in features(model).items():
            support, note = target.support_of(feature)
            losses.append(Loss(kind=support, feature=feature, count=len(entities),
                               source_entities=tuple(entities[:SHOWN]), detail=note))
            if support == "unsupported" and strict:
                blocked.append(Diagnostic(
                    code="TARGET_FEATURE_UNSUPPORTED", entity=entities[0], observed=feature,
                    message=f"{target.id} cannot hold {feature} ({len(entities)} in the model)",
                    next_action="Choose another target, change the model, or export in "
                                "non-strict mode to drop it with a loss report."))
            elif support == "approximated" and feature not in allow:
                blocked.append(Diagnostic(
                    code="TARGET_APPROXIMATION_NEEDS_CONSENT", entity=entities[0],
                    observed=feature, message=f"{target.id} approximates {feature}"
                    + (f": {note}" if note else ""),
                    next_action=f"Allow the approximation of {feature} by name, or choose "
                                "another target."))
        return Preflight(target=target.id, strict=strict, allowed=tuple(sorted(allow)),
                         losses=tuple(losses), blocked=tuple(blocked))

    def capabilities(self) -> list[dict[str, Any]]:
        """Each target, whether it can export here, and whether and at which levels it can be
        verified here. A probe that breaks makes its own target unavailable, not the others."""
        found = []
        for target_id in self.ids():
            target = self._targets[target_id]
            export = _probe(target.probe)
            verifier = None
            if target.verifier is not None:
                verifier = {level: _probe(partial(target.verifier.probe, level)
                                          ).model_dump(mode="json")
                            for level in target.verifier.levels}
            found.append({
                "id": target.id, "format": target.format, "title": target.title,
                "version": target.version, "target_version": target.target_version,
                "options": target.options.model_json_schema(),
                "export": export.model_dump(mode="json"),
                "verify": verifier,
                "verifier_missing": target.verifier is None,
            })
        return found


def _probe(function: Callable[[], Probe]) -> Probe:
    try:
        return function()
    except Exception as error:  # a broken probe is a missing runtime
        return Probe(available=False, missing=(Diagnostic(
            code="RUNTIME_PROBE_FAILED", category="environment",
            message=f"the probe failed: {type(error).__name__}: {error}",
            next_action="Install or repair the runtime; other targets are not affected."),))
