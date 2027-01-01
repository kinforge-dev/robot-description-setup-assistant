"""Export targets from other installed packages (#478): adapter protocol 1.

An adapter is a Python distribution that declares, in its package metadata, two entry points
per target (docs/target-adapters.md):

    [project.entry-points."rdsa.targets"]
    fixture_text = "rdsa_fixture_target:target"       # a callable that returns a Target

    [project.entry-points."rdsa.target_protocols"]
    fixture_text = "rdsa.targets.protocol:v1"          # the adapter protocol it implements

Nothing is loaded unless the operator names the target (rdsa-mcp --target-plugin fixture_text,
rdsa --target-plugin ..., Client(target_plugins=...)). Before the module is imported, its
metadata is read: the protocol it declares must be one this RDSA speaks, and its id must not be
a built-in's or another adapter's. Then the callable runs once and must return a Target with
that id. A refusal at any step leaves the built-in targets as they were and is reported by
get_capabilities. Installed code is trusted operator software: RDSA does not install it, fetch
it or take it from a project file.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from importlib import metadata
from typing import Any, Literal

from rdsa.contracts.diagnostics import Diagnostic, DiagnosticError

PROTOCOL = "1"  # the adapter protocol: a Target (rdsa.targets) and the ExportOutput it returns
PROTOCOLS = ("1",)  # the ones this RDSA loads
GROUP = "rdsa.targets"
PROTOCOL_GROUP = "rdsa.target_protocols"
State = Literal["enabled", "disabled", "refused"]


@dataclass(frozen=True)
class Adapter:
    """One installed adapter and what became of it."""
    id: str
    state: State
    distribution: str | None = None
    version: str | None = None
    protocol: str | None = None
    entry: str | None = None
    diagnostics: tuple[Diagnostic, ...] = field(default=())

    def summary(self) -> dict[str, Any]:
        return {"id": self.id, "state": self.state, "distribution": self.distribution,
                "version": self.version, "protocol": self.protocol,
                "diagnostics": [d.model_dump(mode="json", exclude_none=True)
                                for d in self.diagnostics]}


def _problem(code: str, target: str, message: str, next_action: str, **extra: Any
             ) -> Diagnostic:
    return Diagnostic(code=code, entity=target, category="environment", message=message,
                      next_action=next_action, **extra)


def installed() -> dict[str, list[metadata.EntryPoint]]:
    """Each adapter id with its entry points, read from metadata; nothing is imported."""
    found: dict[str, list[metadata.EntryPoint]] = {}
    for entry in metadata.entry_points(group=GROUP):
        found.setdefault(entry.name, []).append(entry)
    return found


def protocol_of(value: str) -> str:
    """The protocol an entry point declares: rdsa.targets.protocol:v1 is "1". Anything else is
    kept as written, so a refusal can show it; no version is ever imported to read it."""
    found = re.fullmatch(r"\s*rdsa\.targets\.protocol\s*:\s*v(\d+)\s*", value)
    return found.group(1) if found else value.strip()


def _protocols() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for entry in metadata.entry_points(group=PROTOCOL_GROUP):
        found.setdefault(entry.name, []).append(protocol_of(entry.value))
    return found


def _distribution(entry: metadata.EntryPoint) -> tuple[str | None, str | None]:
    dist = getattr(entry, "dist", None)
    if dist is None:
        return None, None
    return dist.metadata.get("Name"), dist.version


def load(registry: Any, enabled: Iterable[str]) -> list[Adapter]:
    """Register the enabled adapters on registry, in the order given; every other installed
    adapter is listed as disabled. A refused adapter registers nothing."""
    wanted = list(dict.fromkeys(enabled))
    entries, protocols = installed(), _protocols()
    report: list[Adapter] = []
    for name in sorted(set(entries) - set(wanted)):
        dist, version = _distribution(entries[name][0])
        report.append(Adapter(id=name, state="disabled", distribution=dist, version=version,
                              protocol=",".join(protocols.get(name, [])) or None,
                              entry=entries[name][0].value))
    for name in wanted:
        report.append(_one(registry, name, entries.get(name, []), protocols.get(name, [])))
    return report


def _one(registry: Any, name: str, entries: list[metadata.EntryPoint],
         protocols: list[str]) -> Adapter:
    def refused(*problems: Diagnostic, **known: Any) -> Adapter:
        return Adapter(id=name, state="refused", diagnostics=problems, **known)

    if not entries:
        return refused(_problem(
            "PLUGIN_NOT_INSTALLED", name, f"no installed package provides the target {name}",
            "Install the adapter's package in this environment, or remove the flag."))
    dist, version = _distribution(entries[0])
    known: dict[str, Any] = {"distribution": dist, "version": version,
                             "entry": entries[0].value}
    if len(entries) > 1:
        names = sorted({str(_distribution(e)[0]) for e in entries})
        return refused(_problem(
            "PLUGIN_DUPLICATE_ID", name, f"{len(entries)} installed packages provide the target "
            f"{name}: {', '.join(names)}", "Uninstall all but one of them.",
            observed=names), **known)
    if name in registry.ids():
        return refused(_problem(
            "PLUGIN_DUPLICATE_ID", name, f"{name} is a target of RDSA already; an adapter "
            "cannot replace it", "Give the adapter's target another id.",
            observed=dist), **known)
    declared = protocols[0] if len(protocols) == 1 else None
    if declared not in PROTOCOLS:
        return refused(_problem(
            "PLUGIN_VERSION_MISMATCH", name, f"{name} declares the adapter protocol "
            f"{', '.join(protocols) or 'nothing'}; this RDSA loads {', '.join(PROTOCOLS)}",
            "Install a version of the adapter for this RDSA, or an RDSA for the adapter.",
            expected=list(PROTOCOLS), observed=protocols or None), **known)
    known["protocol"] = declared
    try:
        made = entries[0].load()()
    except Exception as error:  # the adapter's own code: it must not take the server down
        return refused(_problem(
            "PLUGIN_LOAD_FAILED", name, f"loading {name} failed: {type(error).__name__}: "
            f"{str(error)[:200]}", "Fix or uninstall the adapter; the built-in targets work."),
            **known)
    from rdsa.targets import Target

    if not isinstance(made, Target) or made.id != name:
        return refused(_problem(
            "PLUGIN_INVALID", name, f"{entries[0].value} did not return a Target with the id "
            f"{name}", "The entry point's callable must return rdsa.targets.Target with the "
            "id of the entry point.", observed=getattr(made, "id", type(made).__name__)),
            **known)
    try:
        registry.register(made)
    except DiagnosticError as error:
        return refused(*error.diagnostics, **known)
    return Adapter(id=name, state="enabled", **known)
