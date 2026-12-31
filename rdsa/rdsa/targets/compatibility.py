"""One answer to "can this model go to this target, here?", before anything is written (#470).

``assess`` keeps apart what the issue keeps apart:

- the source: whether the target can be written from what the model is made of (SourceKind);
- the options: whether they are the target's;
- the model: what the target does with each feature, which ones it cannot hold (unsupported,
  in strict mode) and which approximations still need the caller's consent by name;
- export here: the target's own probe, only when asked (``probe``);
- verification here: for each level, whether its runtime is here (the verifier's probe) and
  whether the operator allows it (``authorize``, the policy of this process).

A missing runtime or a refused level never blocks an export: the export stays possible and the
level is reported as not available or not permitted, never as passed. Probes only look at files
and the PATH; nothing here starts a job, imports a simulator or fetches a package. A recipe's or
an agent's arguments cannot change ``authorize``: it is the operator's.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

from rdsa.contracts.diagnostics import Contract, Diagnostic, DiagnosticError

from . import Loss, Preflight, Probe, _probe

NETWORK_LEVELS = ("build", "runtime")  # as rdsa.service.artifacts: they fetch pinned sources


class LevelReadiness(Contract):
    """One verification level of the target, in this environment."""

    level: str
    checks: tuple[str, ...] = ()  # what the level requires
    available: bool  # its runtime is here
    permitted: bool  # the operator allows it here
    network: bool  # it fetches the pinned sources (or reads an offline bundle)
    missing: tuple[Diagnostic, ...] = ()  # what the runtime lacks
    refused: tuple[Diagnostic, ...] = ()  # why the operator's policy refuses it


class Compatibility(Contract):
    target: str
    source: str  # the SourceKind it was assessed for
    strict: bool
    allowed: tuple[str, ...] = ()  # approximations the caller allowed
    features_checked: bool  # False: no model was given, so its features are not known yet
    losses: tuple[Loss, ...] = ()
    source_refused: tuple[Diagnostic, ...] = ()
    options_invalid: tuple[Diagnostic, ...] = ()
    unsupported: tuple[Diagnostic, ...] = ()  # features the target cannot hold (strict)
    approximations: tuple[Diagnostic, ...] = ()  # approximations without consent
    export: Probe | None = None  # None: not probed
    verify: tuple[LevelReadiness, ...] | None = None  # None: not probed, or no verifier
    verifier_missing: bool = False
    next_actions: tuple[str, ...] = ()

    @property
    def blocked(self) -> tuple[Diagnostic, ...]:
        """What stops the export, in the order the export reports it."""
        return (*self.source_refused, *self.options_invalid, *self.unsupported,
                *self.approximations)

    @property
    def exportable(self) -> bool:
        """Nothing in the request stops the export. Whether the runtime is here is ``export``."""
        return not self.blocked

    def preflight(self) -> Preflight:
        """The feature part, as Registry.preflight gives it."""
        return Preflight(target=self.target, strict=self.strict, allowed=self.allowed,
                         losses=self.losses, blocked=(*self.unsupported, *self.approximations))


def assess(registry: Any, model: Any, target_id: str, *, source: str = "catalog",
           options: Mapping[str, Any] | None = None, strict: bool = True,
           allow: tuple[str, ...] | frozenset[str] = (), probe: bool = False,
           authorize: Callable[[str], Any] | None = None) -> Compatibility:
    """The compatibility of a model (None: not resolved yet) with one target. options None: not
    checked. authorize(level) raises DiagnosticError when the operator refuses the level; None
    with probe means no policy is known, so no level is permitted."""
    target = registry.get(target_id)
    refused = registry.source_check(target.id, source)
    invalid: tuple[Diagnostic, ...] = ()
    if options is not None:
        try:
            registry.options(target.id, options)
        except DiagnosticError as error:
            invalid = tuple(error.diagnostics)
    pre = registry.preflight(model, target.id, strict=strict, allow=allow) \
        if model is not None else None
    blocked = pre.blocked if pre is not None else ()
    unsupported = tuple(d for d in blocked if d.code == "TARGET_FEATURE_UNSUPPORTED")
    approximations = tuple(d for d in blocked if d.code != "TARGET_FEATURE_UNSUPPORTED")
    export = _probe(target.probe) if probe else None
    levels: tuple[LevelReadiness, ...] | None = None
    if probe and target.verifier is not None:
        levels = tuple(_level(target.verifier, level, authorize)
                       for level in target.verifier.levels)
    actions = [d.next_action for d in (*refused, *invalid, *unsupported, *approximations)
               if d.next_action]
    if export is not None and not export.available:
        actions += [d.next_action for d in export.missing if d.next_action]
    return Compatibility(
        target=target.id, source=source, strict=strict, allowed=tuple(sorted(allow)),
        features_checked=pre is not None, losses=pre.losses if pre is not None else (),
        source_refused=refused, options_invalid=invalid, unsupported=unsupported,
        approximations=approximations, export=export, verify=levels,
        verifier_missing=target.verifier is None,
        next_actions=tuple(dict.fromkeys(actions)))


def _level(verifier: Any, level: str, authorize: Callable[[str], Any] | None) -> LevelReadiness:
    found = _probe(partial(verifier.probe, level))
    refused: tuple[Diagnostic, ...] = ()
    if authorize is None:
        refused = (Diagnostic(
            code="OPERATION_POLICY_UNKNOWN", severity="warning", category="policy",
            entity=level, message="no operator policy was given, so no level is permitted",
            next_action="Ask through a server or client that has the operator's flags."),)
    else:
        try:
            authorize(level)
        except DiagnosticError as error:
            refused = tuple(error.diagnostics)
    return LevelReadiness(level=level, checks=tuple(verifier.levels[level]),
                          available=found.available, permitted=not refused,
                          network=level in NETWORK_LEVELS, missing=found.missing,
                          refused=refused)
